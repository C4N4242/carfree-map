"use strict";

const MIN_COLORS = ["#0b3c49", "#14606b", "#1f8a84", "#4fb0a3", "#8fd0c2", "#cdebe3"]; // 0–5, 5–10, …, 25–30 分
const LATEST_CLASSES = [
  { label: "歩いて戻れる", color: "#0b3c49", test: (m) => m < 0 },
  { label: "22時以降も戻れる", color: "#1f8a84", test: (m) => m >= 22 * 60 },
  { label: "21時台まで", color: "#8fd0c2", test: (m) => m >= 21 * 60 },
  { label: "20時台まで", color: "#f2c46d", test: (m) => m >= 20 * 60 },
  { label: "19時台まで", color: "#e98a4a", test: (m) => m >= 19 * 60 },
  { label: "18時台以前", color: "#c0562a", test: () => true },
];
const DEFAULT_WEIGHTS = { medical: 3, grocery: 3, commercial: 2, convenience: 1, entertainment: 1, food: 1 };
const MODE_LABEL = { walk: "徒歩", bus: "バス＋徒歩", bike: "自転車", latest: "バス＋徒歩" };

const PIN_COLORS = { medical: "#d6336c", grocery: "#2f9e44", commercial: "#7048e8", convenience: "#f08c00", entertainment: "#1c7ed6", food: "#e8590c" };

const state = { data: null, pois: [], contours: null, view: "iso", hub: null, mode: "bus", hourIndex: 0, weights: loadWeights(), pinCats: new Set() };
const $ = (id) => document.getElementById(id);

function loadWeights() {
  try {
    return { ...DEFAULT_WEIGHTS, ...JSON.parse(localStorage.getItem("carfree-weights") || "{}") };
  } catch {
    return { ...DEFAULT_WEIGHTS };
  }
}
function saveWeights() {
  try { localStorage.setItem("carfree-weights", JSON.stringify(state.weights)); } catch { /* 保存できなくても動作は続ける */ }
}

async function loadData() {
  const params = new URLSearchParams(location.search);
  let region = params.get("region");
  if (!region) {
    const list = await fetch("data/regions.json").then((r) => (r.ok ? r.json() : []));
    region = list[0];
  }
  if (!region) throw new Error("表示できる地域のデータがありません。");
  const res = await fetch(`data/${encodeURIComponent(region)}/reach.json`);
  if (!res.ok) throw new Error(`地域 ${region} のデータを読み込めませんでした。`);
  const data = await res.json();
  // 等時線（なければ格子で表示する）
  try {
    const cr = await fetch(`data/${encodeURIComponent(region)}/contours.json`);
    state.contours = cr.ok ? await cr.json() : null;
  } catch { state.contours = null; }
  // 施設の一覧（なくてもアプリは動く）
  try {
    const pr = await fetch(`data/${encodeURIComponent(region)}/pois.json`);
    state.pois = pr.ok ? await pr.json() : [];
  } catch { state.pois = []; }
  return data;
}

const map = new maplibregl.Map({
  container: "map",
  style: {
    version: 8,
    sources: {
      pale: {
        type: "raster",
        tiles: ["https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png"],
        tileSize: 256,
        maxzoom: 18,
        attribution: '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noopener">地理院タイル</a> | 道路・施設 © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
      },
    },
    layers: [{ id: "pale", type: "raster", source: "pale" }],
  },
  center: [133.06, 35.46],
  zoom: 12,
  attributionControl: { compact: true },
});
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");

function cellsFor() {
  const h = state.data.hubs[state.hub];
  if (state.mode === "latest") return h.latest;
  if (state.mode === "bus") return h.bus[String(state.data.hours[state.hourIndex])] || [];
  return h[state.mode];
}

function isoFor() {
  const h = state.contours && state.contours.hubs[state.hub];
  if (!h) return [];
  if (state.mode === "latest") return h.latest;
  if (state.mode === "bus") return h.bus[String(state.data.hours[state.hourIndex])] || [];
  return h[state.mode];
}

function isoColor(t) {
  if (state.mode === "latest") {
    if (t >= 9000) return LATEST_CLASSES[0].color;
    return LATEST_CLASSES[Math.min(5, Math.max(1, 5 - Math.round((t - 18 * 60) / 60)))].color;
  }
  return MIN_COLORS[Math.min(MIN_COLORS.length - 1, Math.max(0, t / 5 - 1))];
}

function renderIso() {
  // 面は広い範囲から順に重ねる（中心ほど濃くなる）
  const sets = [...isoFor()].sort((a, b) => (state.mode === "latest" ? a.t - b.t : b.t - a.t));
  const fills = [];
  const lines = [];
  for (const s of sets) {
    const c = isoColor(s.t);
    for (const ring of s.fill) fills.push({ type: "Feature", geometry: { type: "Polygon", coordinates: [ring] }, properties: { c } });
    for (const seg of s.line) lines.push({ type: "Feature", geometry: { type: "LineString", coordinates: seg }, properties: { c } });
  }
  map.getSource("iso-fill").setData({ type: "FeatureCollection", features: fills });
  map.getSource("iso-line").setData({ type: "FeatureCollection", features: lines });
}

function colorFor(v) {
  if (state.mode === "latest") return LATEST_CLASSES.find((c) => c.test(v)).color;
  return MIN_COLORS[Math.min(MIN_COLORS.length - 1, Math.floor(v / 5))];
}

function renderMap() {
  const features = cellsFor().map(([lon, lat, v]) => ({
    type: "Feature",
    geometry: { type: "Point", coordinates: [lon, lat] },
    properties: { c: colorFor(v) },
  }));
  map.getSource("cells").setData({ type: "FeatureCollection", features });
  const h = state.data.hubs[state.hub];
  map.getSource("hub").setData({ type: "Feature", geometry: { type: "Point", coordinates: [h.lon, h.lat] }, properties: {} });
}

// 表示中の格子（150m 四方）に入っている施設を探す。格子の中心から約110m以内を同じ格子とみなす
function poisInCells(cells) {
  const bins = new Map();
  const key = (lon, lat) => `${Math.round(lon * 500)},${Math.round(lat * 500)}`;
  for (const [lon, lat, v] of cells) {
    const k = key(lon, lat);
    if (!bins.has(k)) bins.set(k, []);
    bins.get(k).push([lon, lat, v]);
  }
  const out = [];
  for (const p of state.pois) {
    if (!state.pinCats.has(p[0])) continue;
    const bx = Math.round(p[3] * 500);
    const by = Math.round(p[2] * 500);
    let best = null;
    let bestD = 110;
    for (let dx = -1; dx <= 1; dx++) {
      for (let dy = -1; dy <= 1; dy++) {
        for (const [lon, lat, v] of bins.get(`${bx + dx},${by + dy}`) || []) {
          const d = Math.hypot((lon - p[3]) * 90800, (lat - p[2]) * 111000);
          if (d < bestD) { bestD = d; best = v; }
        }
      }
    }
    if (best !== null) out.push({ p, v: best });
  }
  return out;
}

function valueLabel(v) {
  if (state.mode === "latest") return v < 0 ? "歩いて戻れる" : `${Math.floor(v / 60)}:${String(v % 60).padStart(2, "0")} までに出れば戻れる`;
  return `${state.hub}から約${v}分`;
}

function renderPins() {
  const found = state.pinCats.size ? poisInCells(cellsFor()) : [];
  map.getSource("pins").setData({
    type: "FeatureCollection",
    features: found.map(({ p, v }) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [p[3], p[2]] },
      properties: { c: PIN_COLORS[p[0]] || "#333", name: p[1] || "（名前なし）", info: valueLabel(v) },
    })),
  });
  const names = Object.fromEntries(state.data.categories.map((k) => [k.id, k.name]));
  $("pin-count").textContent = state.pinCats.size
    ? `範囲内の${[...state.pinCats].map((c) => names[c]).join("・")}：${found.length}件（ピンを押すと名前を表示）`
    : "分類を選ぶと、範囲内の施設にピンを立てます";
}

function renderPinChips() {
  $("pin-cats").innerHTML = state.data.categories
    .map((k) => `<button type="button" class="chip ${state.pinCats.has(k.id) ? "on" : ""}" data-cat="${k.id}" aria-pressed="${state.pinCats.has(k.id)}"><i style="background:${PIN_COLORS[k.id]}"></i>${k.name}</button>`)
    .join("");
}

function renderLegend() {
  const items = state.mode === "latest"
    ? LATEST_CLASSES.map((c) => [c.color, c.label])
    : MIN_COLORS.map((c, i) => [c, `${i * 5}〜${i * 5 + 5}分`]);
  $("legend").innerHTML = items.map(([c, l]) => `<span><i style="background:${c}"></i>${l}</span>`).join("");
}

function countsNow() {
  const h = state.data.hubs[state.hub];
  const mode = state.mode === "latest" ? "bus" : state.mode;
  const hour = mode === "bus" ? String(state.data.hours[state.hourIndex]) : Object.keys(h.counts[mode])[0];
  return h.counts[mode][hour] || {};
}

function renderResult() {
  const d = state.data;
  const c = countsNow();
  const hour = d.hours[state.hourIndex];
  const total = d.categories.reduce((s, k) => s + (c[k.id] ? c[k.id][1] : 0), 0);
  const score = d.categories.reduce((s, k) => s + (c[k.id] ? c[k.id][1] : 0) * (state.weights[k.id] ?? 1), 0);
  if (state.mode === "latest") {
    $("headline").innerHTML = `色の付いた場所から、バスと徒歩で<strong>${state.hub}</strong>へ戻れる最後の出発時刻`;
    $("counts").innerHTML = "";
    return;
  }
  const when = state.mode === "bus" ? `${hour}時に出て、` : "";
  $("headline").innerHTML =
    `${state.hub}から${MODE_LABEL[state.mode]}で${when}${d.budget_min}分以内に着き、${d.stay_min}分過ごして帰ってこられる施設` +
    `<br><strong>${total.toLocaleString()}</strong> 件（車なし生活スコア ${score.toLocaleString()}）`;
  $("counts").innerHTML = d.categories
    .map((k) => `<li><small>${k.name}</small><b>${c[k.id] ? c[k.id][1] : 0}</b></li>`)
    .join("");
}

function renderWeights() {
  $("weights").innerHTML = state.data.categories
    .map((k) => `<li><span>${k.name}</span><select data-cat="${k.id}" aria-label="${k.name}の重み">${[0, 1, 2, 3]
      .map((w) => `<option value="${w}" ${state.weights[k.id] === w ? "selected" : ""}>${w}</option>`)
      .join("")}</select></li>`)
    .join("");
}

function render() {
  $("time-row").hidden = state.mode !== "bus";
  $("hour-label").textContent = `${state.data.hours[state.hourIndex]}:00`;
  document.querySelectorAll("#modes button").forEach((b) => {
    const on = b.dataset.mode === state.mode;
    b.classList.toggle("on", on);
    b.setAttribute("aria-checked", on);
    b.setAttribute("role", "radio");
  });
  renderLegend();
  const iso = state.view === "iso" && state.contours;
  map.setLayoutProperty("cells", "visibility", iso ? "none" : "visible");
  map.setLayoutProperty("iso-fill", "visibility", iso ? "visible" : "none");
  map.setLayoutProperty("iso-line", "visibility", iso ? "visible" : "none");
  document.querySelectorAll("#views button").forEach((b) => b.classList.toggle("on", b.dataset.view === state.view));
  renderMap();
  renderIso();
  renderPins();
  renderResult();
}

function nearestHub(lon, lat) {
  let best = null;
  let bestD = Infinity;
  for (const [name, h] of Object.entries(state.data.hubs)) {
    const dx = (h.lon - lon) * Math.cos((lat * Math.PI) / 180);
    const dy = h.lat - lat;
    const d = dx * dx + dy * dy;
    if (d < bestD) { bestD = d; best = name; }
  }
  return best;
}

function selectHub(name, fly = true) {
  state.hub = name;
  $("hub").value = name;
  const h = state.data.hubs[name];
  if (fly) map.flyTo({ center: [h.lon, h.lat], zoom: 13 });
  render();
}

async function init() {
  try {
    state.data = await loadData();
  } catch (e) {
    $("headline").textContent = e.message;
    return;
  }
  const d = state.data;
  $("region-name").textContent = `${d.region}（${d.date} の時刻表）`;
  $("note").textContent =
    `施設は OpenStreetMap に登録されたもの。徒歩は道路網と坂、バスは時刻表どおりの乗り継ぎ、帰りは最終便から計算しています。`;
  $("hub").innerHTML = Object.keys(d.hubs).map((n) => `<option>${n}</option>`).join("");
  const hourSlider = $("hour");
  hourSlider.max = d.hours.length - 1;
  state.hourIndex = Math.max(0, d.hours.indexOf(12));
  hourSlider.value = state.hourIndex;
  renderWeights();
  if (state.pois.length) renderPinChips(); else $("pin-box").hidden = true;
  $("views").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    state.view = b.dataset.view;
    render();
  });
  $("pin-cats").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const c = b.dataset.cat;
    if (state.pinCats.has(c)) state.pinCats.delete(c); else state.pinCats.add(c);
    renderPinChips();
    renderPins();
  });

  $("hub").addEventListener("change", (e) => selectHub(e.target.value));
  hourSlider.addEventListener("input", (e) => { state.hourIndex = Number(e.target.value); render(); });
  $("modes").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    state.mode = b.dataset.mode;
    render();
  });
  $("weights").addEventListener("change", (e) => {
    const s = e.target.closest("select");
    if (!s) return;
    state.weights[s.dataset.cat] = Number(s.value);
    saveWeights();
    renderResult();
  });
  $("locate").addEventListener("click", () => {
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition(
      (p) => selectHub(nearestHub(p.coords.longitude, p.coords.latitude)),
      () => { $("note").textContent = "現在地を取得できませんでした。起点を選んでください。"; },
      { enableHighAccuracy: false, timeout: 8000 },
    );
  });

  const start = () => {
    map.addSource("cells", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    map.addLayer({
      id: "cells",
      type: "circle",
      source: "cells",
      paint: {
        "circle-color": ["get", "c"],
        "circle-opacity": 0.78,
        // 150m 四方の格子が地図上でおおよそ隙間なく並ぶ半径
        "circle-radius": ["interpolate", ["exponential", 2], ["zoom"], 10, 0.9, 18, 230],
      },
    });
    map.addSource("iso-fill", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    map.addLayer({ id: "iso-fill", type: "fill", source: "iso-fill", paint: { "fill-color": ["get", "c"], "fill-opacity": 0.16 } }, "cells");
    map.addSource("iso-line", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    map.addLayer({ id: "iso-line", type: "line", source: "iso-line", layout: { "line-join": "round", "line-cap": "round" },
      paint: { "line-color": ["get", "c"], "line-width": ["interpolate", ["linear"], ["zoom"], 10, 1.2, 15, 2.5], "line-opacity": 0.95 } }, "cells");
    map.addSource("pins", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    map.addLayer({
      id: "pins",
      type: "circle",
      source: "pins",
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 4, 15, 8],
        "circle-color": ["get", "c"],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 2,
      },
    });
    const popup = new maplibregl.Popup({ closeButton: true, maxWidth: "260px" });
    map.on("click", "pins", (e) => {
      const f = e.features[0];
      const name = document.createElement("strong");
      name.textContent = f.properties.name;
      const info = document.createElement("div");
      info.textContent = f.properties.info;
      const box = document.createElement("div");
      box.append(name, info);
      popup.setLngLat(f.geometry.coordinates).setDOMContent(box).addTo(map);
    });
    map.on("mouseenter", "pins", () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", "pins", () => { map.getCanvas().style.cursor = ""; });
    map.addSource("hub", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    map.addLayer({
      id: "hub",
      type: "circle",
      source: "hub",
      paint: { "circle-radius": 8, "circle-color": "#ffffff", "circle-stroke-color": "#c0562a", "circle-stroke-width": 4 },
    });
    const params = new URLSearchParams(location.search);
    for (const c of (params.get("pins") || "").split(",").filter(Boolean)) state.pinCats.add(c);
    if (params.get("view") === "grid" || !state.contours) state.view = "grid";
    if (!state.contours) $("views").hidden = true;
    if (state.pois.length) renderPinChips();
    if (params.get("mode")) state.mode = params.get("mode");
    if (params.get("hour") && d.hours.includes(Number(params.get("hour")))) state.hourIndex = d.hours.indexOf(Number(params.get("hour")));
    hourSlider.value = state.hourIndex;
    const first = params.get("hub") && d.hubs[params.get("hub")] ? params.get("hub") : Object.keys(d.hubs)[0];
    const zoom = Number(params.get("zoom")) || 13;
    const h = d.hubs[first];
    map.jumpTo({ center: [h.lon, h.lat], zoom });
    selectHub(first, false);
    document.body.dataset.ready = "1";
  };
  if (map.isStyleLoaded()) start(); else map.on("load", start);
}

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("sw.js").catch(() => {}));
}
init();
