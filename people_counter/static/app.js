/* People Counter — phone camera client + dashboard (PWA, offline copy in IndexedDB). */
"use strict";

// ---------- token & fetch ----------
const TOKEN_KEY = "pc_token";
function lsGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } }
(function captureToken() {
  const u = new URL(location.href);
  const t = u.searchParams.get("t");
  if (t) {
    lsSet(TOKEN_KEY, t);
    ["t", "ca", "fp"].forEach((k) => u.searchParams.delete(k));
    history.replaceState(null, "", u.pathname + u.search + u.hash);
  }
})();
const token = () => lsGet(TOKEN_KEY) || "";

async function api(path) {
  const r = await fetch(path, { headers: { "X-Token": token() }, cache: "no-store" });
  if (r.status === 401) throw Object.assign(new Error("unauthorized"), { status: 401 });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

// ---------- IndexedDB (offline copy) ----------
const DB_NAME = "people-counter";
let dbp = null;
function db() {
  if (!dbp) {
    dbp = new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const d = req.result;
        d.createObjectStore("events", { keyPath: "id" });
        d.createObjectStore("kv");
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    }).catch(() => null);
  }
  return dbp;
}
async function idb(store, mode, fn) {
  const d = await db();
  if (!d) return null;
  return new Promise((resolve, reject) => {
    const tx = d.transaction(store, mode);
    const res = fn(tx.objectStore(store));
    tx.oncomplete = () => resolve(res && "result" in res ? res.result : res);
    tx.onerror = () => reject(tx.error);
  });
}
const kvGet = (k) => idb("kv", "readonly", (s) => s.get(k)).catch(() => null);
const kvSet = (k, v) => idb("kv", "readwrite", (s) => s.put(v, k)).catch(() => null);
const putEvents = (rows) => idb("events", "readwrite", (s) => rows.forEach((r) => s.put(r))).catch(() => null);
const allEvents = () => idb("events", "readonly", (s) => s.getAll()).catch(() => []);

// ---------- state ----------
const state = {
  cfg: null, stats: null, online: false, lastSync: null, tab: null,
  camera: { stream: null, ws: null, timer: null, pending: new Set(), unacked: 0, lastResult: null, editingLine: false, tapPoints: [] },
  gps: { watch: null, last: null, sentAt: 0 },
  charts: {}, map: null, mapLayer: null,
};

const $ = (s) => document.querySelector(s);
const fmtInt = (n) => (n == null ? "—" : Number(n).toLocaleString("ru-RU"));
const fmtAge = (a) => (a == null ? "—" : `${Math.round(a)}`);
const GENDER = { M: "муж.", F: "жен." };
const fmtGender = (g) => (g && GENDER[g] ? ` · ${GENDER[g]}` : "");
const genderKpi = (gd) => {
  const m = gd?.M || 0, f = gd?.F || 0, n = m + f;
  const pct = (x) => (n ? ` (${Math.round((100 * x) / n)}%)` : "");
  return kpiHtml("Мужчины / женщины", `${fmtInt(m)} / ${fmtInt(f)}`, n ? `муж.${pct(m)}, жен.${pct(f)}` : "пол не определён");
};
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" }) : "—");
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

function setStatus(online, text) {
  state.online = online;
  const el = $("#status");
  el.classList.toggle("online", online);
  el.classList.toggle("offline", !online);
  $("#status-text").textContent = text;
}

// ---------- tabs ----------
function showTab(name) {
  state.tab = name;
  document.querySelectorAll(".tab").forEach((s) => (s.hidden = s.id !== `tab-${name}`));
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  lsSet("pc_tab", name);
  if (name === "map") renderMap();
  if (name === "stats") renderStats();
  if (name === "events") renderEvents();
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------- sync ----------
async function sync() {
  try {
    const [stats, locs] = await Promise.all([api("/stats"), api("/locations")]);
    state.stats = stats;
    await kvSet("stats", stats);
    await kvSet("locations", locs);
    // Incremental events: only rows updated since the last sync.
    let since = (await kvGet("events_since")) || null;
    for (let page = 0; page < 50; page++) {
      const q = new URLSearchParams({ limit: String(state.cfg?.events_page_size || 200) });
      if (since) q.set("updated_since", since);
      const r = await api(`/events?${q}`);
      if (!r.events.length) break;
      await putEvents(r.events);
      since = r.events[r.events.length - 1].updated_at;
      await kvSet("events_since", since);
      if (r.events.length < Number(q.get("limit"))) break;
    }
    state.lastSync = new Date();
    await kvSet("last_sync", state.lastSync.toISOString());
    setStatus(true, `онлайн · ${stats.source || "—"}`);
  } catch (e) {
    const last = await kvGet("last_sync");
    state.stats = state.stats || (await kvGet("stats"));
    if (e.status === 401) setStatus(false, "нужен QR-код с ноутбука");
    else setStatus(false, last ? `офлайн · данные на ${fmtTime(last)}` : "офлайн · данных пока нет");
  }
  if (state.tab === "stats") renderStats();
  if (state.tab === "events") renderEvents();
  if (state.tab === "map") renderMap();
}

// ---------- statistics ----------
function kpiHtml(label, value, hint) {
  return `<div class="kpi"><span class="kpi-label">${label}</span><span class="kpi-value">${value}</span>${hint ? `<span class="kpi-hint">${hint}</span>` : ""}</div>`;
}

function renderStats() {
  const s = state.stats;
  const labels = state.cfg?.age_groups || s?.age_groups || [];
  $("#hist-hours").textContent = state.cfg?.history_hours || 24;
  const live = s?.live;
  $("#live-kpis").innerHTML = live
    ? kpiHtml("В кадре", fmtInt(live.current_in_frame)) + kpiHtml("Уникальных", fmtInt(live.unique_people)) +
      kpiHtml("Вход / выход", `${fmtInt(live.ins)} / ${fmtInt(live.outs)}`) +
      kpiHtml("Средний возраст", fmtAge(live.mean_age), `по ${fmtInt(live.age_confirmed)} подтв.`) +
      genderKpi(live.gender_distribution)
    : `<div class="note">Нет связи с ноутбуком — показаны сохранённые данные.</div>`;
  const t = s?.totals;
  $("#total-kpis").innerHTML = t
    ? kpiHtml("Уникальных", fmtInt(t.unique_people), `${fmtInt(t.sessions)} сесс.`) +
      kpiHtml("Вход", fmtInt(t.ins)) + kpiHtml("Выход", fmtInt(t.outs)) +
      kpiHtml("Средний возраст", fmtAge(t.mean_age), `по ${fmtInt(t.age_confirmed)} подтв.`) +
      genderKpi(t.gender_distribution)
    : `<div class="note">Данных пока нет.</div>`;
  if (!t || typeof Chart === "undefined") return;

  // Age distribution: one series -> one hue, no legend (title names it).
  const dist = labels.map((l) => t.age_distribution?.[l] || 0);
  drawChart("age", "#chart-age", {
    type: "bar",
    data: { labels, datasets: [{ label: "Людей", data: dist, backgroundColor: css("--series-1"),
      borderRadius: { topLeft: 4, topRight: 4 }, borderSkipped: "bottom", maxBarThickness: 36 }] },
    options: baseOptions({ legend: false }),
  });
  $("#tbl-age").innerHTML = "<tr><th>Группа</th><th>Людей</th></tr>" +
    labels.map((l, i) => `<tr><td>${l}</td><td>${dist[i]}</td></tr>`).join("");

  // Hourly: three count series on ONE axis (same unit), grouped bars, legend shown.
  const hours = state.cfg?.history_hours || 24;
  // Relative to the newest data, not "now": memory-card recordings may be days old.
  const newest = Math.max(0, ...(s.hourly || []).map((h) => Date.parse(h.hour)));
  const cutoff = (newest || Date.now()) - (hours - 1) * 3600e3;
  const rows = (s.hourly || []).filter((h) => Date.parse(h.hour) >= cutoff);
  const hl = rows.map((h) => new Date(h.hour).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }));
  const ds = (label, key, color) => ({ label, data: rows.map((h) => h[key]), backgroundColor: color,
    borderRadius: { topLeft: 4, topRight: 4 }, borderSkipped: "bottom", maxBarThickness: 18 });
  drawChart("hourly", "#chart-hourly", {
    type: "bar",
    data: { labels: hl, datasets: [ds("Уникальных", "unique_people", css("--series-1")), ds("Вход", "ins", css("--series-2")), ds("Выход", "outs", css("--series-3"))] },
    options: baseOptions({ legend: true }),
  });
  $("#tbl-hourly").innerHTML = "<tr><th>Час</th><th>Уник.</th><th>Вход</th><th>Выход</th><th>Ср. возраст</th><th>М / Ж</th></tr>" +
    rows.map((h, i) => `<tr><td>${hl[i]}</td><td>${h.unique_people}</td><td>${h.ins}</td><td>${h.outs}</td><td>${fmtAge(h.mean_age)}</td><td>${h.male || 0} / ${h.female || 0}</td></tr>`).join("");
}

function baseOptions({ legend }) {
  const ink2 = css("--ink-2"), muted = css("--muted"), grid = css("--grid");
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: legend, position: "top", align: "start", labels: { color: ink2, boxWidth: 12, boxHeight: 12, useBorderRadius: true, borderRadius: 3 } },
      tooltip: { padding: 10, boxPadding: 4 },
    },
    datasets: { bar: { borderColor: css("--surface"), borderWidth: { left: 1, right: 1 } } },
    scales: {
      x: { grid: { display: false }, ticks: { color: muted, maxRotation: 0, autoSkip: true }, border: { color: css("--axis") } },
      y: { beginAtZero: true, grid: { color: grid }, ticks: { color: muted, precision: 0 }, border: { display: false } },
    },
  };
}

function drawChart(key, sel, config) {
  const old = state.charts[key];
  if (old) {
    old.data = config.data;
    old.options = config.options;
    old.update("none");
    return;
  }
  state.charts[key] = new Chart($(sel), config);
}

// ---------- events ----------
async function renderEvents() {
  const rows = (await allEvents()) || [];
  rows.sort((a, b) => (a.first_seen < b.first_seen ? 1 : -1));
  $("#events-note").textContent = `${rows.length} записей сохранено на этом телефоне` + (state.online ? "" : " (офлайн)");
  const dir = { in: "вход", out: "выход" };
  $("#events").innerHTML = rows.slice(0, 300).map((e) => `
    <div class="row">
      <span class="r-main">#${e.track_id} · ${e.confirmed ? `~${fmtAge(e.age)} (${e.age_group})${fmtGender(e.gender)}` : "возраст не подтверждён"}</span>
      <span class="r-side">${e.direction ? `<span class="tag">${dir[e.direction]}</span>` : ""}</span>
      <span class="r-sub">${fmtTime(e.first_seen)} — ${fmtTime(e.last_seen)} · сессия ${e.session_id}</span>
      <span class="r-sub r-side">${e.lat != null ? `${e.lat.toFixed(4)}, ${e.lon.toFixed(4)}` : ""}</span>
    </div>`).join("") || `<div class="note">Событий пока нет.</div>`;
}

// ---------- map ----------
async function renderMap() {
  if (!state.cfg?.map_enabled || typeof L === "undefined") {
    $("#map-off").hidden = !!state.cfg?.map_enabled;
    $("#map").hidden = true;
    return;
  }
  const data = (await kvGet("locations")) || { locations: [] };
  if (!state.map) {
    state.map = L.map("map", { zoomControl: true }).setView([41.31, 69.28], 11);
    L.tileLayer(state.cfg.map_tile_url, { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(state.map);
    state.mapLayer = L.layerGroup().addTo(state.map);
  }
  setTimeout(() => state.map.invalidateSize(), 50);
  state.mapLayer.clearLayers();
  const pts = [];
  for (const l of data.locations) {
    const ll = [l.lat, l.lon];
    pts.push(ll);
    L.circleMarker(ll, { radius: 8, weight: 2, color: css("--surface"), fillColor: css("--series-1"), fillOpacity: 1 })
      .bindPopup(`<b>${fmtTime(l.ts)}</b><br>Людей: ${l.unique_people}<br>Вход/выход: ${l.ins}/${l.outs}<br>Ср. возраст: ${fmtAge(l.mean_age)}<br>Источник: ${l.provider}`)
      .addTo(state.mapLayer);
  }
  if (pts.length) state.map.fitBounds(pts, { maxZoom: 16, padding: [30, 30] });
  $("#loc-list").innerHTML = data.locations.slice().reverse().slice(0, 50).map((l) => `
    <div class="row"><span class="r-main">${l.lat.toFixed(4)}, ${l.lon.toFixed(4)}</span><span class="r-side">${l.unique_people} чел.</span>
    <span class="r-sub">${fmtTime(l.ts)} · ${l.provider}${l.accuracy_m ? ` · ±${Math.round(l.accuracy_m)} м` : ""}</span><span class="r-sub r-side">вход ${l.ins} / выход ${l.outs}</span></div>`).join("")
    || `<div class="note">Координат пока нет. Разрешите доступ к геолокации на телефоне или задайте location.static в config.yaml.</div>`;
}

// ---------- phone camera ----------
const video = $("#video");
const overlay = $("#overlay");
const sendCanvas = document.createElement("canvas");
let wakeLock = null;

function videoRect() {
  // Rect of the displayed video inside the element (object-fit: contain).
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  const vw = video.videoWidth || 1, vh = video.videoHeight || 1;
  const s = Math.min(cw / vw, ch / vh);
  const w = vw * s, h = vh * s;
  return { x: (cw - w) / 2, y: (ch - h) / 2, w, h };
}

function drawOverlay() {
  const dpr = window.devicePixelRatio || 1;
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  if (overlay.width !== cw * dpr || overlay.height !== ch * dpr) { overlay.width = cw * dpr; overlay.height = ch * dpr; }
  const g = overlay.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, cw, ch);
  const r = videoRect();
  const res = state.camera.lastResult;
  const geo = res?.geometry;
  // counting line / zone
  const pts = state.camera.editingLine ? state.camera.tapPoints : (geo?.points || []);
  g.strokeStyle = "#ffd400"; g.lineWidth = 3; g.fillStyle = "#ffd400";
  if (pts.length) {
    g.beginPath();
    pts.forEach(([x, y], i) => { const px = r.x + x * r.w, py = r.y + y * r.h; i ? g.lineTo(px, py) : g.moveTo(px, py); });
    if (geo?.mode === "zone" && !state.camera.editingLine) g.closePath();
    g.stroke();
    pts.forEach(([x, y]) => { g.beginPath(); g.arc(r.x + x * r.w, r.y + y * r.h, 5, 0, 7); g.fill(); });
  }
  if (!res) return;
  const sx = r.w / res.w, sy = r.h / res.h;
  g.font = "600 13px system-ui, sans-serif";
  for (const t of res.tracks) {
    const [x1, y1, x2, y2] = t.box;
    const bx = r.x + x1 * sx, by = r.y + y1 * sy, bw = (x2 - x1) * sx, bh = (y2 - y1) * sy;
    const color = t.counted ? "#2fd47a" : "#bbbbbb";
    g.strokeStyle = color; g.lineWidth = 2; g.strokeRect(bx, by, bw, bh);
    const label = `#${t.id} ${t.age == null ? "возраст ?" : t.confirmed ? `~${t.age} (${t.group})${t.gender ? ` ${t.gender === "M" ? "М" : "Ж"}` : ""}` : `~${t.age}?`}`;
    const tw = g.measureText(label).width + 8;
    const ly = Math.max(0, by - 20);
    g.fillStyle = "rgba(0,0,0,0.7)"; g.fillRect(bx, ly, tw, 19);
    g.fillStyle = color; g.fillText(label, bx + 4, ly + 14);
  }
}

function updateCamCounters(c) {
  document.querySelectorAll("#cam-counters [data-k]").forEach((el) => (el.textContent = fmtInt(c[el.dataset.k])));
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/camera?t=${encodeURIComponent(token())}`);
  ws.binaryType = "arraybuffer";
  state.camera.ws = ws;
  state.camera.pending.clear();
  state.camera.unacked = 0;
  ws.onopen = () => setStatus(true, "камера → ноутбук");
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "ack") {
      state.camera.unacked = Math.max(0, state.camera.unacked - 1);
      state.camera.pending.add(m.seq);
    }
    else if (m.type === "result") {
      for (const s of state.camera.pending) if (s <= m.seq) state.camera.pending.delete(s);
      state.camera.lastResult = m;
      state.camera.lastResultAt = performance.now();
      updateCamCounters(m.counters);
      $("#cam-fps").textContent = `FPS ${m.fps} · шаг ${m.stride}`;
      drawOverlay();
    } else if (m.type === "hello") {
      state.camera.lastResult = { geometry: m.geometry, tracks: [], w: 1, h: 1, counters: {} };
      drawOverlay();
    }
  };
  ws.onclose = (ev) => {
    state.camera.ws = null;
    const why = { 4401: "нет доступа — отсканируйте QR", 4409: "на ноутбуке выбран другой источник", 4429: "камера уже подключена с другого телефона" }[ev.code];
    if (why) { setStatus(false, why); stopCamera(); return; }
    if (state.camera.stream) { setStatus(false, "нет связи с ноутбуком, переподключение…"); setTimeout(() => state.camera.stream && connectWs(), 2000); }
  };
}

function sendFrame() {
  const cam = state.camera, ws = cam.ws, cfg = state.cfg;
  if (!ws || ws.readyState !== 1 || !video.videoWidth) return;
  // Self-throttle: never more than max_in_flight unanswered frames (no latency build-up).
  if (cam.pending.size + cam.unacked >= cfg.max_in_flight) {
    if (performance.now() - (cam.lastResultAt || 0) > 3000) { cam.pending.clear(); cam.unacked = 0; }
    return;
  }
  if (ws.bufferedAmount > 512 * 1024) return;
  const w = Math.min(cfg.send_width, video.videoWidth);
  const h = Math.round((video.videoHeight / video.videoWidth) * w);
  if (sendCanvas.width !== w) { sendCanvas.width = w; sendCanvas.height = h; }
  sendCanvas.getContext("2d").drawImage(video, 0, 0, w, h);
  cam.unacked += 1; // counted until the server's ack assigns it a seq
  sendCanvas.toBlob((b) => {
    if (b && ws.readyState === 1) ws.send(b);
    else cam.unacked = Math.max(0, cam.unacked - 1);
  }, "image/jpeg", cfg.jpeg_quality);
  sendGps();
}

function sendGps() {
  const g = state.gps, ws = state.camera.ws;
  if (!g.last || !ws || ws.readyState !== 1) return;
  const now = Date.now();
  if (now - g.sentAt < state.cfg.gps_interval_s * 1000) return;
  g.sentAt = now;
  const c = g.last.coords;
  ws.send(JSON.stringify({ type: "gps", lat: c.latitude, lon: c.longitude, acc: c.accuracy, ts: g.last.timestamp }));
}

function startGps() {
  if (!state.cfg.gps_enabled || !("geolocation" in navigator) || state.gps.watch != null) return;
  state.gps.watch = navigator.geolocation.watchPosition(
    (pos) => { state.gps.last = pos; $("#cam-gps").textContent = `GPS ±${Math.round(pos.coords.accuracy)} м`; },
    (err) => { $("#cam-gps").textContent = err.code === 1 ? "GPS запрещён" : "GPS недоступен"; },
    { enableHighAccuracy: true, maximumAge: 10000, timeout: 30000 },
  );
}

async function startCamera() {
  if (!window.isSecureContext) {
    setStatus(false, "нужен HTTPS (откройте ссылку из QR)");
    return;
  }
  try {
    state.camera.stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false,
    });
  } catch (e) {
    setStatus(false, "нет доступа к камере");
    return;
  }
  video.srcObject = state.camera.stream;
  await video.play().catch(() => {});
  connectWs();
  startGps();
  state.camera.timer = setInterval(sendFrame, 1000 / state.cfg.send_fps);
  try { wakeLock = await navigator.wakeLock?.request("screen"); } catch { /* not supported */ }
  $("#btn-cam").textContent = "Выключить камеру";
}

function stopCamera() {
  const cam = state.camera;
  clearInterval(cam.timer);
  cam.timer = null;
  cam.stream?.getTracks().forEach((t) => t.stop());
  cam.stream = null;
  video.srcObject = null;
  if (cam.ws) { const ws = cam.ws; cam.ws = null; ws.onclose = null; ws.close(); }
  if (state.gps.watch != null) { navigator.geolocation.clearWatch(state.gps.watch); state.gps.watch = null; }
  wakeLock?.release?.();
  wakeLock = null;
  $("#btn-cam").textContent = "Включить камеру";
}

$("#btn-cam").addEventListener("click", () => (state.camera.stream ? stopCamera() : startCamera()));
$("#btn-line").addEventListener("click", () => {
  const cam = state.camera;
  cam.editingLine = !cam.editingLine;
  cam.tapPoints = [];
  $("#line-hint").hidden = !cam.editingLine;
  $("#btn-line").classList.toggle("active", cam.editingLine);
  drawOverlay();
});
overlay.addEventListener("click", (ev) => {
  const cam = state.camera;
  if (!cam.editingLine) return;
  const b = overlay.getBoundingClientRect(), r = videoRect();
  const x = (ev.clientX - b.left - r.x) / r.w, y = (ev.clientY - b.top - r.y) / r.h;
  if (x < 0 || x > 1 || y < 0 || y > 1) return;
  cam.tapPoints.push([+x.toFixed(4), +y.toFixed(4)]);
  if (cam.tapPoints.length === 2) {
    cam.ws?.readyState === 1 && cam.ws.send(JSON.stringify({ type: "line", points: cam.tapPoints }));
    if (cam.lastResult?.geometry) cam.lastResult.geometry = { mode: "line", points: cam.tapPoints };
    cam.editingLine = false;
    $("#line-hint").hidden = true;
    $("#btn-line").classList.remove("active");
  }
  drawOverlay();
});
window.addEventListener("resize", drawOverlay);
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState === "visible" && state.camera.stream && !wakeLock) {
    try { wakeLock = await navigator.wakeLock?.request("screen"); } catch { /* ignore */ }
  }
});

// ---------- boot ----------
async function boot() {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  try {
    state.cfg = await api("/client-config");
    await kvSet("client_config", state.cfg);
  } catch {
    state.cfg = (await kvGet("client_config")) || { mobile_source: false, map_enabled: true, map_tile_url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", history_hours: 24, events_page_size: 200, age_groups: [], sync_interval_s: 30 };
  }
  const camOk = state.cfg.mobile_source && !!navigator.mediaDevices?.getUserMedia;
  $("#camera-unavailable").hidden = camOk;
  $("#camera-wrap").hidden = !state.cfg.mobile_source;
  $("#btn-cam").disabled = !camOk;
  $("#btn-line").disabled = !camOk;
  if (!state.cfg.mobile_source) {
    $("#camera-unavailable").textContent = "Сейчас на ноутбуке выбран другой источник (веб-камера / RTSP / файл). Камера телефона не используется — смотрите вкладку «Статистика».";
  } else if (!camOk) {
    $("#camera-unavailable").textContent = "Браузер не даёт доступ к камере. Откройте ссылку из QR-кода (HTTPS) в Chrome.";
  }
  showTab(lsGet("pc_tab") || (state.cfg.mobile_source ? "camera" : "stats"));
  await sync();
  setInterval(sync, Math.max(5, state.cfg.sync_interval_s) * 1000);
  // Live counters refresh more often than the full offline sync.
  setInterval(async () => {
    if (state.tab !== "stats" || !state.online) return;
    try { state.stats = await api("/stats"); renderStats(); } catch { /* next sync will flag offline */ }
  }, 3000);
}
boot();
