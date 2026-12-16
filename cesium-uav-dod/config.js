// =============================================================
//  設定檔：換成自己的資料時，只需要改這個檔案
// =============================================================
window.APP_CONFIG = {
  title: "UAV 三維模型 × DoD 沖淤圖層",
  subtitle: "示範資料為合成地形，非真實觀測",

  // 選填：Cesium ion Token。有填才會載入 Cesium World Terrain 地形，
  // 也才能用 tileset.ionAssetId 載入上傳到 ion 的模型。
  ionToken: "",

  // 底圖：nlsc-photo（國土測繪中心正射影像）| nlsc-emap（臺灣通用電子地圖）| osm | none
  basemap: "nlsc-photo",

  tileset: {
    // UAV 實景模型（3D Tiles）的 tileset.json 路徑或網址；留空則不載入模型
    url: "data/tileset/tileset.json",
    // 若模型放在 Cesium ion，改填 asset ID（數字），url 會被忽略
    ionAssetId: null,
    // 高程平移（m）。模型高程若為正高（TWVD2001），需加上大地起伏 N
    // 才會對上橢球高地形；臺灣 N 約 +17～+27 m，依地點而異。
    heightOffset: 0,
    // 越小越精細（也越吃效能），UAV 模型建議 2～8
    maximumScreenSpaceError: 4,
  },

  dod: {
    // 由 tools/dod_to_cesium.py 產生的三個檔案
    meta: "data/dod/dod_meta.json",
    image: "data/dod/dod.png",
    grid: "data/dod/dod_grid.bin",
    opacity: 0.8,
  },
};
