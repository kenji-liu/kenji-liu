#!/usr/bin/env python3
"""
DoD（DEM of Difference）→ CesiumJS 圖層轉檔工具

輸入二選一：
  (A) 兩期 DEM/DSM：--before pre.tif --after post.tif
      災後會重採樣到災前網格後相減（dz = after − before）
  (B) 已算好的差分：--dod dod.tif

輸出（預設 data/dod/）：
  dod.png        WGS84（EPSG:4326）RGBA 色彩圖，供 SingleTileImageryProvider 披覆
  dod_grid.bin   同尺寸 Float32 網格（NaN 為無資料），供網頁點選查詢 dz
  dod_meta.json  範圍、色階、門檻與沖淤統計

沖淤量在「原始投影座標」（如 TWD97）以原始解析度計算，不受網頁降採樣影響。

偵測門檻 LoD（Level of Detection）：
  --lod 0.10                               直接指定（m）
  --sigma-before 0.03 --sigma-after 0.04   以誤差傳播 LoD = t·√(σ1²+σ2²)，t 預設 1.96（95 %）
  |dz| < LoD 視為「穩定」，不計入體積，圖上為透明。

範例：
  python tools/dod_to_cesium.py --before pre.tif --after post.tif --sigma-before 0.05 --sigma-after 0.05
  python tools/dod_to_cesium.py --dod dod.tif --lod 0.15 --vmax 2
"""
import argparse
import json
import math
import os
import sys

import numpy as np
import rasterio
from PIL import Image
from rasterio.warp import Resampling, calculate_default_transform, reproject

# 發散色階（RdBu）：負值（沖刷）紅、正值（淤積）藍
# 位置 s ∈ [-1, 1]；網頁圖例使用同一組數值
STOPS = [
    [-1.00, [103, 0, 31]],
    [-0.66, [178, 24, 43]],
    [-0.33, [239, 138, 98]],
    [0.00, [247, 247, 247]],
    [0.33, [103, 169, 207]],
    [0.66, [33, 102, 172]],
    [1.00, [5, 48, 97]],
]
FLOOR = 0.15   # 剛超過 LoD 的值對應 |s| = FLOOR，避免顏色太接近白色


def read_band(path):
    with rasterio.open(path) as src:
        arr = src.read(1, masked=True).astype("float64").filled(np.nan)
        return arr, src.profile, src.crs, src.transform


def align_to(path, crs, transform, shape):
    with rasterio.open(path) as src:
        dst = np.full(shape, np.nan, dtype="float64")
        reproject(
            source=rasterio.band(src, 1), destination=dst,
            src_nodata=src.nodata, dst_nodata=np.nan,
            dst_crs=crs, dst_transform=transform,
            resampling=Resampling.bilinear,
        )
    return dst


def cell_area(crs, transform, arr):
    if crs is not None and crs.is_projected:
        unit = (crs.linear_units or "metre").lower()
        f = 1.0 if unit in ("metre", "meter", "m") else 0.3048 if "foot" in unit else 1.0
        return abs(transform.a * transform.e) * f * f
    # 地理座標：以中心緯度近似
    rows = arr.shape[0]
    lat = transform.f + transform.e * rows / 2
    return abs(transform.a * 111320 * math.cos(math.radians(lat)) * transform.e * 110540)


def colorize(dz, lod, vmax):
    s = np.sign(dz) * (FLOOR + (1 - FLOOR) * np.clip((np.abs(dz) - lod) / (vmax - lod), 0, 1))
    xs = [p for p, _ in STOPS]
    rgb = np.stack([np.interp(s, xs, [c[i] for _, c in STOPS]) for i in range(3)], -1)
    alpha = np.where(np.isnan(dz) | (np.abs(dz) < lod), 0, 255)
    rgba = np.concatenate([np.nan_to_num(rgb), alpha[..., None]], -1)
    return rgba.astype("uint8")


def nice(v):
    if v <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_argument_group("輸入")
    g.add_argument("--dod", help="已計算的差分影像 GeoTIFF")
    g.add_argument("--before", help="災前 DEM/DSM")
    g.add_argument("--after", help="災後 DEM/DSM")
    ap.add_argument("--lod", type=float, help="偵測門檻（m）")
    ap.add_argument("--sigma-before", type=float, help="災前高程誤差 σ（m）")
    ap.add_argument("--sigma-after", type=float, help="災後高程誤差 σ（m）")
    ap.add_argument("--t", type=float, default=1.96, help="信賴係數（預設 1.96）")
    ap.add_argument("--vmax", type=float, help="色階上限 |dz|（m），預設取 98 百分位")
    ap.add_argument("--max-pixels", type=int, default=2048, help="網頁影像最長邊像素")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "dod"))
    a = ap.parse_args()

    if a.dod:
        dz, profile, crs, tf = read_band(a.dod)
        source = {"dod": os.path.basename(a.dod)}
    elif a.before and a.after:
        before, profile, crs, tf = read_band(a.before)
        after = align_to(a.after, crs, tf, before.shape)
        dz = after - before
        source = {"before": os.path.basename(a.before), "after": os.path.basename(a.after)}
    else:
        ap.error("請提供 --dod，或同時提供 --before 與 --after")

    if a.lod is not None:
        lod, lod_note = a.lod, "指定值"
    elif a.sigma_before is not None and a.sigma_after is not None:
        lod = a.t * math.hypot(a.sigma_before, a.sigma_after)
        lod_note = f"t·√(σ1²+σ2²)，t={a.t}, σ1={a.sigma_before}, σ2={a.sigma_after}"
    else:
        lod, lod_note = 0.10, "預設值（建議依兩期精度設定）"
        print("⚠ 未指定 LoD，暫用 0.10 m。建議以 --lod 或 --sigma-before/--sigma-after 設定。", file=sys.stderr)

    # ---------------- 統計（原始座標、原始解析度）
    area = cell_area(crs, tf, dz)
    valid = ~np.isnan(dz)
    ero = valid & (dz <= -lod)
    dep = valid & (dz >= lod)
    stable = valid & ~ero & ~dep
    n_valid = int(valid.sum())
    if n_valid == 0:
        sys.exit("差分結果全為無資料，請確認兩期影像範圍與座標系統是否重疊。")

    stats = {
        "cell_size_m2": area,
        "valid_area_m2": n_valid * area,
        "erosion_volume_m3": float(dz[ero].sum() * area),
        "deposition_volume_m3": float(dz[dep].sum() * area),
        "erosion_area_m2": float(ero.sum() * area),
        "deposition_area_m2": float(dep.sum() * area),
        "stable_area_m2": float(stable.sum() * area),
        "mean_dz_m": float(np.nanmean(dz)),
        "max_erosion_m": float(np.nanmin(dz)),
        "max_deposition_m": float(np.nanmax(dz)),
    }
    stats["net_volume_m3"] = stats["erosion_volume_m3"] + stats["deposition_volume_m3"]

    changed = np.abs(dz[valid & ~stable])
    vmax = a.vmax or nice(float(np.percentile(changed, 98)) if changed.size else lod * 2)
    vmax = max(vmax, lod * 1.5)

    # ---------------- 重投影到 WGS84
    h, w = dz.shape
    left, top = tf.c, tf.f
    right, bottom = left + tf.a * w, top + tf.e * h
    dst_tf, dw, dh = calculate_default_transform(crs, "EPSG:4326", w, h, left, bottom, right, top)
    scale = max(dw, dh) / a.max_pixels
    if scale > 1:
        dst_tf, dw, dh = calculate_default_transform(
            crs, "EPSG:4326", w, h, left, bottom, right, top,
            dst_width=int(round(dw / scale)), dst_height=int(round(dh / scale)))
    geo = np.full((dh, dw), np.nan, dtype="float32")
    reproject(source=dz.astype("float32"), destination=geo,
              src_crs=crs, src_transform=tf, src_nodata=np.nan,
              dst_crs="EPSG:4326", dst_transform=dst_tf, dst_nodata=np.nan,
              resampling=Resampling.bilinear)

    west, north = dst_tf.c, dst_tf.f
    east, south = west + dst_tf.a * dw, north + dst_tf.e * dh

    os.makedirs(a.out, exist_ok=True)
    Image.fromarray(colorize(geo, lod, vmax), "RGBA").save(os.path.join(a.out, "dod.png"), optimize=True)
    geo.astype("<f4").tofile(os.path.join(a.out, "dod_grid.bin"))

    meta = {
        "source": source,
        "source_crs": crs.to_string() if crs else None,
        "bounds": {"west": west, "south": south, "east": east, "north": north},
        "width": dw, "height": dh,
        "unit": "m",
        "lod": lod, "lod_method": lod_note,
        "vmax": vmax,
        "colormap": {"stops": STOPS, "floor": FLOOR},
        "stats": stats,
    }
    with open(os.path.join(a.out, "dod_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    print(f"LoD = {lod:.3f} m（{lod_note}），色階 ±{vmax} m")
    print(f"沖刷量  {stats['erosion_volume_m3']:>12,.1f} m³   面積 {stats['erosion_area_m2']:>10,.0f} m²")
    print(f"淤積量  {stats['deposition_volume_m3']:>12,.1f} m³   面積 {stats['deposition_area_m2']:>10,.0f} m²")
    print(f"淨變化  {stats['net_volume_m3']:>12,.1f} m³   穩定 {stats['stable_area_m2']:>10,.0f} m²")
    print(f"輸出：{a.out}/dod.png, dod_grid.bin, dod_meta.json（{dw}×{dh} px）")


if __name__ == "__main__":
    main()
