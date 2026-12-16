/* global Cesium */
// UAV 3D Tiles 模型 + DoD 沖淤圖層 —— CesiumJS 範例
(async function main() {
  const CFG = window.APP_CONFIG;
  const $ = (id) => document.getElementById(id);
  $("title").textContent = CFG.title;
  $("subtitle").textContent = CFG.subtitle || "";

  if (CFG.ionToken) Cesium.Ion.defaultAccessToken = CFG.ionToken;

  // ---------------------------------------------------------------- 底圖
  function makeBaseLayer(name) {
    const nlsc = (layer) =>
      new Cesium.UrlTemplateImageryProvider({
        url: `https://wmts.nlsc.gov.tw/wmts/${layer}/default/GoogleMapsCompatible/{z}/{y}/{x}`,
        maximumLevel: 19,
        credit: "© 內政部國土測繪中心",
      });
    switch (name) {
      case "nlsc-photo": return new Cesium.ImageryLayer(nlsc("PHOTO2"));
      case "nlsc-emap": return new Cesium.ImageryLayer(nlsc("EMAP"));
      case "osm":
        return new Cesium.ImageryLayer(new Cesium.OpenStreetMapImageryProvider({
          url: "https://tile.openstreetmap.org/",
        }));
      default: return false;
    }
  }

  const viewer = new Cesium.Viewer("cesiumContainer", {
    baseLayer: makeBaseLayer(CFG.basemap),
    terrain: CFG.ionToken ? Cesium.Terrain.fromWorldTerrain() : undefined,
    baseLayerPicker: false,
    geocoder: false,
    animation: false,
    timeline: false,
    sceneModePicker: false,
    navigationHelpButton: false,
    infoBox: false,
    selectionIndicator: false,
  });
  const scene = viewer.scene;
  scene.globe.depthTestAgainstTerrain = true;
  scene.globe.baseColor = Cesium.Color.fromCssColorString("#2b3036");

  const showMsg = (text) => {
    $("msg").textContent = text;
    $("msg").style.display = "block";
    console.warn(text);
  };

  // ---------------------------------------------------------------- 1. UAV 3D Tiles
  let tileset = null;
  try {
    const opts = { maximumScreenSpaceError: CFG.tileset.maximumScreenSpaceError ?? 4 };
    if (CFG.tileset.ionAssetId) {
      tileset = await Cesium.Cesium3DTileset.fromIonAssetId(CFG.tileset.ionAssetId, opts);
    } else if (CFG.tileset.url) {
      tileset = await Cesium.Cesium3DTileset.fromUrl(CFG.tileset.url, opts);
    }
  } catch (err) {
    showMsg(`模型載入失敗：${err.message || err}`);
  }

  // 以包圍球中心為基準做垂直平移（修正正高/橢球高差或系統偏移）
  function setHeightOffset(h) {
    if (!tileset) return;
    const center = Cesium.Cartographic.fromCartesian(tileset.boundingSphere.center);
    const surface = Cesium.Cartesian3.fromRadians(center.longitude, center.latitude, 0);
    const offset = Cesium.Cartesian3.fromRadians(center.longitude, center.latitude, h);
    const t = Cesium.Cartesian3.subtract(offset, surface, new Cesium.Cartesian3());
    tileset.modelMatrix = Cesium.Matrix4.fromTranslation(t);
  }

  // ---------------------------------------------------------------- 2. DoD 圖層
  let meta = null;
  let grid = null;
  const dodLayers = { model: null, globe: null };
  try {
    meta = await (await fetch(CFG.dod.meta)).json();
    const b = meta.bounds;
    const rect = Cesium.Rectangle.fromDegrees(b.west, b.south, b.east, b.north);

    const asLayer = (provider) => {
      const layer = new Cesium.ImageryLayer(provider, { alpha: CFG.dod.opacity });
      layer.magnificationFilter = Cesium.TextureMagnificationFilter.NEAREST; // 保留網格感
      return layer;
    };
    // 同一張影像分別疊到「地表」與「模型」
    dodLayers.globe = asLayer(await Cesium.SingleTileImageryProvider.fromUrl(CFG.dod.image, { rectangle: rect }));
    viewer.imageryLayers.add(dodLayers.globe);
    if (tileset) {
      // 披覆到 3D Tiles 時，SingleTileImageryProvider（maximumLevel = 0）會被算成
      // 沒有覆蓋範圍，因此改用「只有一張瓦片」的 UrlTemplate 提供者：
      // 範圍即 DoD 外框、第 0 層只有 1×1 張，網址固定指向 dod.png。
      dodLayers.model = asLayer(new Cesium.UrlTemplateImageryProvider({
        url: CFG.dod.image,
        rectangle: rect,
        tilingScheme: new Cesium.GeographicTilingScheme({
          rectangle: rect, numberOfLevelZeroTilesX: 1, numberOfLevelZeroTilesY: 1,
        }),
        tileWidth: meta.width,
        tileHeight: meta.height,
        maximumLevel: 1, // 披覆時實際只會用到第 0 層
      }));
      tileset.imageryLayers.add(dodLayers.model);
    }

    const buf = await (await fetch(CFG.dod.grid)).arrayBuffer();
    grid = new Float32Array(buf);
    if (grid.length !== meta.width * meta.height) throw new Error("dod_grid.bin 尺寸與 meta 不符");
  } catch (err) {
    showMsg(`DoD 圖層載入失敗：${err.message || err}（請以 http 伺服器開啟，勿直接雙擊 html）`);
  }
  // 先掛好披覆圖層再把模型加入場景：瓦片內容載入時才會建立披覆用的著色器
  if (tileset) scene.primitives.add(tileset);

  // ---------------------------------------------------------------- 3. 色階（與 Python 端相同）
  function colorOf(dz) {
    const { stops, floor } = meta.colormap;
    const s = Math.sign(dz) * (floor + (1 - floor) *
      Math.min(Math.max((Math.abs(dz) - meta.lod) / (meta.vmax - meta.lod), 0), 1));
    for (let i = 1; i < stops.length; i++) {
      if (s <= stops[i][0]) {
        const [p0, c0] = stops[i - 1];
        const [p1, c1] = stops[i];
        const k = (s - p0) / (p1 - p0);
        return c0.map((v, j) => Math.round(v + (c1[j] - v) * k));
      }
    }
    return stops[stops.length - 1][1];
  }

  function drawLegend() {
    const cv = $("legendBar");
    const ctx = cv.getContext("2d");
    const { vmax, lod } = meta;
    for (let x = 0; x < cv.width; x++) {
      const dz = -vmax + (2 * vmax * x) / (cv.width - 1);
      if (Math.abs(dz) < lod) {
        ctx.fillStyle = (x >> 2) % 2 ? "#555" : "#777"; // 棋盤格表示透明
      } else {
        const [r, g, b] = colorOf(dz);
        ctx.fillStyle = `rgb(${r},${g},${b})`;
      }
      ctx.fillRect(x, 0, 1, cv.height);
    }
    const fmt = (v) => (v > 0 ? "+" : "") + +v.toFixed(2);
    $("legendTicks").innerHTML = [-vmax, -vmax / 2, 0, vmax / 2, vmax].map((v) => `<span>${fmt(v)}</span>`).join("");
  }

  function fillStats() {
    const s = meta.stats;
    const n0 = (v) => v.toLocaleString("zh-TW", { maximumFractionDigits: 0 });
    const ha = (v) => (v / 10000).toLocaleString("zh-TW", { maximumFractionDigits: 2 });
    $("stats").innerHTML = `
      <tr><td class="ero">沖刷量</td><td class="ero">${n0(s.erosion_volume_m3)} m³</td></tr>
      <tr><td class="dep">淤積量</td><td class="dep">+${n0(s.deposition_volume_m3)} m³</td></tr>
      <tr><td>淨土砂變化</td><td>${s.net_volume_m3 > 0 ? "+" : ""}${n0(s.net_volume_m3)} m³</td></tr>
      <tr><td class="ero">沖刷面積</td><td>${ha(s.erosion_area_m2)} ha</td></tr>
      <tr><td class="dep">淤積面積</td><td>${ha(s.deposition_area_m2)} ha</td></tr>
      <tr><td>穩定面積</td><td>${ha(s.stable_area_m2)} ha</td></tr>
      <tr><td>最大沖刷深</td><td>${s.max_erosion_m.toFixed(2)} m</td></tr>
      <tr><td>最大淤積厚</td><td>+${s.max_deposition_m.toFixed(2)} m</td></tr>`;
    $("lodNote").textContent = `LoD = ${meta.lod.toFixed(3)} m（${meta.lod_method}）`;
  }

  // ---------------------------------------------------------------- 4. 點選查詢
  function sampleDz(lonDeg, latDeg) {
    const b = meta.bounds;
    const col = Math.floor(((lonDeg - b.west) / (b.east - b.west)) * meta.width);
    const row = Math.floor(((b.north - latDeg) / (b.north - b.south)) * meta.height);
    if (col < 0 || row < 0 || col >= meta.width || row >= meta.height) return undefined;
    return grid[row * meta.width + col];
  }

  const marker = viewer.entities.add({
    show: false,
    point: { pixelSize: 9, color: Cesium.Color.YELLOW, outlineColor: Cesium.Color.BLACK, outlineWidth: 2,
             disableDepthTestDistance: Number.POSITIVE_INFINITY },
  });

  new Cesium.ScreenSpaceEventHandler(scene.canvas).setInputAction((e) => {
    if (!meta || !grid) return;
    let pos;
    const picked = scene.pick(e.position);
    if (Cesium.defined(picked) && scene.pickPositionSupported) pos = scene.pickPosition(e.position);
    if (!Cesium.defined(pos)) pos = scene.globe.pick(viewer.camera.getPickRay(e.position), scene);
    if (!Cesium.defined(pos)) return;

    const c = Cesium.Cartographic.fromCartesian(pos);
    const lon = Cesium.Math.toDegrees(c.longitude);
    const lat = Cesium.Math.toDegrees(c.latitude);
    const dz = sampleDz(lon, lat);

    marker.position = pos;
    marker.show = true;
    $("pick").style.display = "block";
    $("pickLL").textContent = `${lat.toFixed(6)}°N, ${lon.toFixed(6)}°E`;
    if (dz === undefined || Number.isNaN(dz)) {
      $("pickVal").textContent = "無資料";
      $("pickClass").textContent = "點位不在 DoD 範圍內";
      return;
    }
    $("pickVal").textContent = `${dz > 0 ? "+" : ""}${dz.toFixed(2)} m`;
    const cls = dz <= -meta.lod ? ["沖刷", "ero"] : dz >= meta.lod ? ["淤積", "dep"] : ["穩定（|Δz| < LoD）", ""];
    $("pickClass").innerHTML = `<span class="${cls[1]}">${cls[0]}</span>`;
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

  // ---------------------------------------------------------------- 5. 控制面板
  const showModel = $("showModel");
  const dodOnModel = $("dodOnModel");
  const dodOnGlobe = $("dodOnGlobe");
  const opacity = $("opacity");
  const heightOffset = $("heightOffset");

  showModel.disabled = heightOffset.disabled = dodOnModel.disabled = !tileset;
  showModel.checked = !!tileset;
  dodOnModel.checked = !!tileset;
  dodOnGlobe.checked = !tileset;   // 沒有模型時改披覆在地表

  function sync() {
    if (tileset) tileset.show = showModel.checked;
    if (dodLayers.model) dodLayers.model.show = dodOnModel.checked;
    if (dodLayers.globe) dodLayers.globe.show = dodOnGlobe.checked;
    for (const l of Object.values(dodLayers)) if (l) l.alpha = +opacity.value;
    $("opacityVal").textContent = `${Math.round(opacity.value * 100)}%`;
    $("heightOffsetVal").textContent = `${(+heightOffset.value).toFixed(1)} m`;
    setHeightOffset(+heightOffset.value);
  }
  opacity.value = CFG.dod.opacity;
  heightOffset.value = CFG.tileset.heightOffset || 0;
  [showModel, dodOnModel, dodOnGlobe, opacity, heightOffset].forEach((el) => el.addEventListener("input", sync));
  sync();

  // ---------------------------------------------------------------- 6. 相機
  async function goHome(duration = 1.5) {
    if (tileset) {
      await viewer.flyTo(tileset, {
        duration,
        offset: new Cesium.HeadingPitchRange(Cesium.Math.toRadians(-20), Cesium.Math.toRadians(-40), tileset.boundingSphere.radius * 2.0),
      });
    } else if (meta) {
      const b = meta.bounds;
      viewer.camera.flyTo({ destination: Cesium.Rectangle.fromDegrees(b.west, b.south, b.east, b.north), duration });
    }
  }
  $("home").addEventListener("click", () => goHome());

  if (meta) { drawLegend(); fillStats(); } else { $("legend").style.display = "none"; }
  await goHome(0);
  window.__app = { viewer, tileset, meta, dodLayers, ready: true }; // 方便除錯
})();
