#!/usr/bin/env python3
"""
產生「合成」示範資料（非真實地形），讓網頁在沒有自己資料時也能完整跑起來：

  data/demo/before_dem.tif   災前 DEM（TWD97 / EPSG:3826，1 m）
  data/demo/after_dem.tif    災後 DEM（河道外彎沖刷、內彎點沙洲淤積、支流土砂扇）
  data/tileset/tileset.json  由災後 DEM 製作的 3D Tiles（模擬 UAV 實景模型）
  data/tileset/model.glb

用法：
  python tools/make_demo_data.py            # 於 cesium-uav-dod/ 目錄下執行
"""
import json
import math
import os
import struct

import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_transform

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEMO_DIR = os.path.join(ROOT, "data", "demo")
TILE_DIR = os.path.join(ROOT, "data", "tileset")

CRS = "EPSG:3826"          # TWD97 / TM2 zone 121
X0, Y0 = 227500.0, 2687000.0   # 左上角（示範位置，地形為合成）
W, H = 600, 400            # 600 m × 400 m
RES = 1.0
BASE_Z = 20.0              # 基準高程（m）

rng = np.random.default_rng(42)


# ---------------------------------------------------------------- 合成地形
def centerline(x, amp):
    return 200.0 + amp * np.sin(2 * np.pi * x / 400.0)


def terrain(amp, bed_shift=0.0):
    xs = (np.arange(W) + 0.5) * RES
    ys = (np.arange(H) + 0.5) * RES           # 由北往南
    X, Y = np.meshgrid(xs, ys)
    d = Y - centerline(X, amp)                 # 主深槽位置（隨事件改變）
    dv = Y - centerline(X, 55.0)               # 谷地軸線（兩期相同）
    valley = BASE_Z + 0.004 * (W - X)          # 縱坡 0.4 %，水往東流
    banks = 0.06 * np.maximum(np.abs(dv) - 45, 0) ** 1.25  # 谷壁
    channel = -2.8 * np.exp(-(d / 18.0) ** 2) + bed_shift  # 主深槽
    return valley + banks + channel, X, Y, d


def make_dems():
    before, X, Y, d0 = terrain(amp=55.0)
    after, _, _, d1 = terrain(amp=68.0)        # 曲流振幅加大 → 外彎沖、內彎淤

    # 點沙洲：內彎額外堆積
    inner = np.exp(-((d1 + np.sign(np.sin(2 * np.pi * X / 400)) * 28) / 14.0) ** 2)
    after += 0.6 * inner

    # 右岸支流土砂扇（颱風後淤積）
    fan = np.exp(-(((X - 380) / 45.0) ** 2 + ((Y - 330) / 35.0) ** 2))
    after += 2.2 * fan

    # 下游段河床整體刷深
    after -= 0.5 * np.clip((X - 450) / 150.0, 0, 1) * np.exp(-(d1 / 25.0) ** 2)

    # 量測雜訊（σ ≈ 3–4 cm，模擬 UAV DSM 精度）
    before += rng.normal(0, 0.03, before.shape)
    after += rng.normal(0, 0.04, after.shape)
    return before.astype("float32"), after.astype("float32")


def write_tif(path, arr):
    profile = dict(driver="GTiff", width=W, height=H, count=1, dtype="float32",
                   crs=CRS, transform=from_origin(X0, Y0, RES, RES),
                   nodata=-9999.0, compress="deflate")
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(arr, 1)


# ---------------------------------------------------------------- 3D Tiles
A_WGS = 6378137.0
F_WGS = 1 / 298.257223563
E2 = F_WGS * (2 - F_WGS)


def geodetic_to_ecef(lon, lat, h):
    lon, lat = np.radians(lon), np.radians(lat)
    n = A_WGS / np.sqrt(1 - E2 * np.sin(lat) ** 2)
    x = (n + h) * np.cos(lat) * np.cos(lon)
    y = (n + h) * np.cos(lat) * np.sin(lon)
    z = (n * (1 - E2) + h) * np.sin(lat)
    return np.stack([x, y, z], axis=-1)


def enu_frame(lon, lat):
    lon, lat = math.radians(lon), math.radians(lat)
    e = np.array([-math.sin(lon), math.cos(lon), 0.0])
    n = np.array([-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat)])
    u = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    return e, n, u


def make_tileset(dem, step=4):
    os.makedirs(TILE_DIR, exist_ok=True)
    z = dem[::step, ::step].astype("float64")
    rows, cols = z.shape
    xs = X0 + (np.arange(cols) * step + 0.5) * RES
    ys = Y0 - (np.arange(rows) * step + 0.5) * RES
    GX, GY = np.meshgrid(xs, ys)

    lon, lat = warp_transform(CRS, "EPSG:4326", GX.ravel().tolist(), GY.ravel().tolist())
    lon, lat = np.array(lon), np.array(lat)
    # 示範：直接把 DEM 高程當作橢球高（真實資料需加大地起伏 N）
    ecef = geodetic_to_ecef(lon, lat, z.ravel())

    clon, clat = float(lon.mean()), float(lat.mean())
    origin = geodetic_to_ecef(np.array(clon), np.array(clat), np.array(0.0))
    e, n, u = enu_frame(clon, clat)
    rel = ecef - origin
    enu = np.stack([rel @ e, rel @ n, rel @ u], axis=-1).reshape(rows, cols, 3)

    # 法向量（ENU）
    de = np.gradient(enu, axis=1)
    dn = np.gradient(enu, axis=0)
    nor = np.cross(de, dn)
    nor *= np.where(nor[..., 2:3] < 0, -1, 1)
    nor /= np.linalg.norm(nor, axis=-1, keepdims=True)

    # 頂點色：河床礫石灰 / 植生綠，乘上山影，模擬正射紋理
    sun = np.array([-0.5, 0.5, 0.7]); sun /= np.linalg.norm(sun)
    shade = np.clip(nor @ sun, 0.25, 1.0)[..., None]
    zz = z
    local_floor = BASE_Z + 0.004 * (W - (np.arange(cols) * step))[None, :]
    wet = np.clip((local_floor - zz + 0.3) / 1.2, 0, 1)[..., None]
    veg = np.array([84, 112, 62]) + rng.normal(0, 10, (rows, cols, 1))
    gravel = np.array([158, 150, 136]) + rng.normal(0, 8, (rows, cols, 1))
    rgb = (wet * gravel + (1 - wet) * veg) * (0.55 + 0.6 * shade)
    rgba = np.concatenate([np.clip(rgb, 0, 255), np.full((rows, cols, 1), 255)], -1).astype("uint8")

    # glTF 為 Y-up：(east, up, -north)
    pos = np.stack([enu[..., 0], enu[..., 2], -enu[..., 1]], -1).reshape(-1, 3).astype("float32")
    nrm = np.stack([nor[..., 0], nor[..., 2], -nor[..., 1]], -1).reshape(-1, 3).astype("float32")
    col = rgba.reshape(-1, 4)

    idx = []
    for r in range(rows - 1):
        a = r * cols + np.arange(cols - 1)
        b, c, d_ = a + 1, a + cols, a + cols + 1
        idx.append(np.stack([a, c, b, b, c, d_], -1))
    ind = np.concatenate(idx).ravel().astype("uint32")

    write_glb(os.path.join(TILE_DIR, "model.glb"), pos, nrm, col, ind)

    # tileset.json
    mn, mx = enu.reshape(-1, 3).min(0), enu.reshape(-1, 3).max(0)
    c, h = (mn + mx) / 2, (mx - mn) / 2 + 1.0
    T = np.eye(4)
    T[:3, 0], T[:3, 1], T[:3, 2], T[:3, 3] = e, n, u, origin
    tileset = {
        "asset": {"version": "1.1", "generator": "make_demo_data.py (synthetic)"},
        "geometricError": 200,
        "root": {
            "transform": T.T.ravel().tolist(),   # column-major
            "boundingVolume": {"box": [*c, h[0], 0, 0, 0, h[1], 0, 0, 0, h[2]]},
            "geometricError": 0,
            "refine": "ADD",
            "content": {"uri": "model.glb"},
        },
    }
    with open(os.path.join(TILE_DIR, "tileset.json"), "w") as f:
        json.dump(tileset, f, indent=1)


def write_glb(path, pos, nrm, col, ind):
    def pad(b, fill=b"\x00"):
        return b + fill * ((4 - len(b) % 4) % 4)

    parts = [pos.tobytes(), nrm.tobytes(), col.tobytes(), ind.tobytes()]
    views, offset, blob = [], 0, b""
    for i, p in enumerate(parts):
        p = pad(p)
        view = {"buffer": 0, "byteOffset": offset, "byteLength": len(p)}
        view["target"] = 34963 if i == 3 else 34962
        views.append(view)
        blob += p
        offset += len(p)

    n = len(pos)
    gltf = {
        "asset": {"version": "2.0", "generator": "make_demo_data.py"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{
            "attributes": {"POSITION": 0, "NORMAL": 1, "COLOR_0": 2},
            "indices": 3, "material": 0, "mode": 4}]}],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1],
                                                "metallicFactor": 0, "roughnessFactor": 1}}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": n, "type": "VEC3",
             "min": pos.min(0).tolist(), "max": pos.max(0).tolist()},
            {"bufferView": 1, "componentType": 5126, "count": n, "type": "VEC3"},
            {"bufferView": 2, "componentType": 5121, "count": n, "type": "VEC4", "normalized": True},
            {"bufferView": 3, "componentType": 5125, "count": len(ind), "type": "SCALAR"},
        ],
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    js = pad(json.dumps(gltf, separators=(",", ":")).encode(), b" ")
    total = 12 + 8 + len(js) + 8 + len(blob)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A)); f.write(js)
        f.write(struct.pack("<II", len(blob), 0x004E4942)); f.write(blob)


if __name__ == "__main__":
    os.makedirs(DEMO_DIR, exist_ok=True)
    before, after = make_dems()
    write_tif(os.path.join(DEMO_DIR, "before_dem.tif"), before)
    write_tif(os.path.join(DEMO_DIR, "after_dem.tif"), after)
    make_tileset(after)
    print("示範資料已產生：")
    print("  data/demo/before_dem.tif, data/demo/after_dem.tif")
    print("  data/tileset/tileset.json, data/tileset/model.glb")
    print("下一步：python tools/dod_to_cesium.py --before data/demo/before_dem.tif "
          "--after data/demo/after_dem.tif --sigma-before 0.03 --sigma-after 0.04")
