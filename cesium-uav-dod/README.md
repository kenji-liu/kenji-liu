# UAV 三維模型 × DoD 沖淤圖層（CesiumJS 範例）

在網頁上載入 UAV 實景模型（OGC 3D Tiles），把兩期地形相減（DoD）得到的沖刷／淤積分布**直接披覆在模型上**，並提供沖淤量統計和點選查詢 Δz。

![畫面](screenshot.png)

> 範例內附的地形與模型都是由 `tools/make_demo_data.py` **合成**的（曲流外彎沖刷、內彎淤積、支流土砂扇），不是真實觀測資料。

## 功能

| 功能 | 說明 |
|---|---|
| UAV 模型 | 載入 3D Tiles（本機 `tileset.json` 或 Cesium ion asset），可調高程平移 |
| DoD 披覆 | 沖淤色彩圖可疊在 **UAV 模型上**（`tileset.imageryLayers`）或**地表上**，可調透明度 |
| 沖淤統計 | 沖刷量、淤積量、淨變化、各類面積、最大沖刷深與淤積厚（以原始座標、原始解析度計算） |
| LoD 門檻 | `|Δz| < LoD` 視為穩定，圖上透明、不計入體積；可用誤差傳播 `t·√(σ₁²+σ₂²)` 計算 |
| 點選查詢 | 點模型或地表，顯示該點 Δz 與「沖刷／淤積／穩定」分類 |
| 底圖 | 國土測繪中心正射影像／臺灣通用電子地圖／OSM（`config.js` 切換） |

## 檔案結構

```
cesium-uav-dod/
├── index.html              網頁（控制面板、圖例）
├── app.js                  CesiumJS 主程式
├── config.js               ← 換成自己的資料只要改這裡
├── tools/
│   ├── dod_to_cesium.py    DoD → 網頁圖層（PNG＋查詢網格＋統計 JSON）
│   └── make_demo_data.py   產生合成示範資料
├── data/
│   ├── tileset/            3D Tiles 模型（示範）
│   └── dod/                dod.png、dod_grid.bin、dod_meta.json
└── requirements.txt
```

## 快速開始

網頁需要用 HTTP 伺服器開啟（直接雙擊 html，瀏覽器會擋 `fetch`）：

```bash
cd cesium-uav-dod
python -m http.server 8000
# 瀏覽器開 http://localhost:8000
```

## 換成自己的資料

### 1. UAV 模型轉成 3D Tiles

| 軟體 | 匯出方式 |
|---|---|
| Agisoft Metashape Pro | File → Export → Export Tiled Model → 格式選 **Cesium 3D Tiles** |
| Bentley ContextCapture／iTwin Capture Modeler | 產製時輸出格式選 **Cesium 3D Tiles**，座標系選 WGS84 (EPSG:4978) |
| Pix4Dmatic／Pix4Dmapper | 匯出 3D Tiles（依版本而定），或先匯出 OBJ／SLPK 再轉檔 |
| DJI Terra | 可輸出 B3DM（3D Tiles）；若只有 OSGB，需用轉檔工具（如 3dtile 等開源工具）轉為 3D Tiles |
| 其他（OBJ／FBX） | 上傳 Cesium ion 自動切片，再把 asset ID 填進 `config.js` |

把整個輸出資料夾放到 `data/` 底下，修改 `config.js`：

```js
tileset: { url: "data/my_site/tileset.json", heightOffset: 21.5 },
```

**高程對位**：臺灣的 UAV 成果多為 TWD97＋TWVD2001 正高，CesiumJS 使用 WGS84 橢球高，兩者差一個大地起伏 N（臺灣約 +17～+27 m，依地點而異）。模型若陷在地形下或浮在空中，用控制面板的「高程平移」滑桿調到貼合，再把數值寫回 `heightOffset`。

### 2. 兩期地形做 DoD

```bash
pip install -r requirements.txt

# A. 給兩期 DEM/DSM（災後會自動重採樣到災前網格）
python tools/dod_to_cesium.py \
    --before data/my_site/dem_2024.tif \
    --after  data/my_site/dem_2025.tif \
    --sigma-before 0.05 --sigma-after 0.05

# B. 已有差分影像
python tools/dod_to_cesium.py --dod data/my_site/dod.tif --lod 0.15 --vmax 2
```

| 參數 | 說明 |
|---|---|
| `--lod` | 直接指定偵測門檻（m） |
| `--sigma-before/--sigma-after` | 兩期高程誤差 σ（可用檢核點 RMSE_z），LoD = t·√(σ₁²+σ₂²) |
| `--t` | 信賴係數，預設 1.96（95 %） |
| `--vmax` | 色階上下限（m），預設取變化量的 98 百分位 |
| `--max-pixels` | 網頁影像最長邊（預設 2048），只影響顯示，不影響統計 |

輸出會寫到 `data/dod/`，網頁重新整理即可看到。

### 實務建議

- **兩期基準要一致**：相同平面座標系與高程基準，並以穩定區（道路、構造物頂面）檢核系統偏差；有系統偏差先扣除再算 DoD。
- **DSM 與 DTM**：植生生長或倒伏會被當成沖淤，計算土方建議用濾除植生後的 DTM，或先以範圍遮罩排除植生區。
- **水域**：水面反光、湍流會讓影像匹配失準，濕潤河道建議遮罩，或改用 LiDAR／測深資料。
- **披覆方式**：DoD 披覆在模型上可直接對照現場實景；地形起伏大時，披覆在地表（需 ion Token 開 World Terrain）較不受模型破洞影響。

## 技術備註

- CesiumJS 版本 1.148.1（由 jsDelivr CDN 載入；需離線時改用 `npm i cesium` 後的本機路徑）。
- 披覆到 3D Tiles 時，`SingleTileImageryProvider` 會被算成沒有覆蓋範圍，因此程式改用只有一張瓦片的 `UrlTemplateImageryProvider`（見 `app.js`）。
- 披覆圖層要在 tileset 加入場景**之前**掛上，瓦片內容載入時才會建立披覆用的著色器。
- 色階為發散色階（RdBu）：紅＝沖刷、藍＝淤積；Python 端與網頁圖例共用 `dod_meta.json` 中的同一組色階設定。

## 重新產生示範資料

```bash
python tools/make_demo_data.py
python tools/dod_to_cesium.py --before data/demo/before_dem.tif --after data/demo/after_dem.tif \
    --sigma-before 0.03 --sigma-after 0.04
```
