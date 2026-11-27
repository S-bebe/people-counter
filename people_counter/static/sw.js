/* Offline shell: the app opens from cache when the laptop is off; data comes from IndexedDB. */
const CACHE = "pc-shell-v1";
const SHELL = [
  "/",
  "/static/app.js",
  "/static/app.css",
  "/static/vendor/chart.umd.min.js",
  "/static/vendor/leaflet.min.js",
  "/static/vendor/leaflet.min.css",
  "/static/icon-192.png",
  "/manifest.webmanifest",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  // Map tiles: cache what was seen, so the map partly works offline.
  if (url.hostname.endsWith("tile.openstreetmap.org")) {
    e.respondWith(
      caches.open("pc-tiles").then(async (c) => {
        const hit = await c.match(e.request);
        if (hit) return hit;
        const r = await fetch(e.request);
        if (r.ok) c.put(e.request, r.clone());
        return r;
      }),
    );
    return;
  }
  if (url.origin !== location.origin) return;
  // API is never cached here (offline data lives in IndexedDB).
  const isShell = url.pathname === "/" || url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest";
  if (!isShell) return;
  // Network first (fresh code when the laptop is on), cache fallback when it is off.
  e.respondWith(
    fetch(e.request)
      .then((r) => {
        if (r.ok) caches.open(CACHE).then((c) => c.put(url.pathname === "/" ? "/" : e.request, r.clone()));
        return r;
      })
      .catch(() => caches.match(url.pathname === "/" ? "/" : e.request)),
  );
});
