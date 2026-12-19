/**
 * Acquiral Progressive Web App Service Worker (Security-First for Accounting)
 *
 * Strict financial data policy:
 * - NEVER caches authenticated HTML pages, tenant accounting data, API JSON,
 *   POST/PUT/DELETE requests, or /ops/* operator routes.
 * - ONLY caches public static shell assets and the branded /offline fallback
 *   screen so installed desktop/mobile apps load rapidly and handle offline
 *   states gracefully without ever leaving sensitive financial data cached on
 *   shared devices.
 */
const SHELL_CACHE = "acquiral-shell-v1";
const OFFLINE_URL = "/offline";
const PRECACHE_URLS = [
  OFFLINE_URL,
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/logo-full-white.png?v=3",
  "/static/vendor/bootstrap/bootstrap.min.css",
  "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
  "/static/js/pwa-install.js?v=1",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) =>
      Promise.all(
        PRECACHE_URLS.map((url) =>
          cache.add(new Request(url, { cache: "reload" })).catch(() => null)
        )
      )
    )
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

function isCacheableStatic(url) {
  if (url.origin !== self.location.origin) return false;
  if (!url.pathname.startsWith("/static/")) return false;
  // Never cache tenant-uploaded branding or sensitive exports
  if (url.pathname.includes("/uploads/") || url.pathname.includes("/exports/")) return false;
  return true;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Never touch Ops Console or API routes
  if (url.pathname.startsWith("/ops/") || url.pathname.startsWith("/api/")) return;

  // Navigation requests: strictly network-first (NEVER cache authenticated pages),
  // falling back to branded /offline screen only when the network is unreachable.
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match(OFFLINE_URL))
    );
    return;
  }

  // Static shell assets: stale-while-revalidate for fast app startup
  if (isCacheableStatic(url)) {
    event.respondWith(
      caches.open(SHELL_CACHE).then((cache) =>
        cache.match(req).then((cached) => {
          const networkPromise = fetch(req)
            .then((resp) => {
              if (resp && resp.status === 200 && resp.type === "basic") {
                cache.put(req, resp.clone());
              }
              return resp;
            })
            .catch(() => cached);
          return cached || networkPromise;
        })
      )
    );
  }
});
