/* Service worker for Nahovnost metr. */

const CACHE_NAME = "nahovnost-v5";
const APP_SHELL = [
  "/",
  "/emergency",
  "/manifest.json",
  "/static/style.css",
  "/static/app.js",
  "/static/logo.png",
  "/static/icon-192.png",
  "/static/icon-180.png",
  "/static/icon-maskable-512.png",
  "/static/fonts/inter-latin-wght-normal.woff2",
  "/static/fonts/inter-latin-ext-wght-normal.woff2",
  "/static/fonts/manrope-latin-wght-normal.woff2",
  "/static/fonts/manrope-latin-ext-wght-normal.woff2",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (
    url.pathname.startsWith("/api/") ||
    url.pathname === "/docs" ||
    url.pathname === "/openapi.json"
  ) {
    return;
  }

  if (request.mode === "navigate") {
    const fallback = /^\/emergency\/?$/.test(url.pathname)
      ? "/emergency"
      : "/";
    event.respondWith(networkFirst(request, fallback, false));
    return;
  }

  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.json") {
    event.respondWith(networkFirst(request));
  }
});

async function networkFirst(request, fallbackUrl = null, cacheResponse = true) {
  const cache = await caches.open(CACHE_NAME);

  try {
    const response = await fetch(request);
    if (cacheResponse && response.ok) {
      cache.put(request, response.clone());
    }
    return response;
  } catch (error) {
    const cached = await cache.match(request);
    if (cached) return cached;

    if (fallbackUrl) {
      const fallback = await cache.match(fallbackUrl);
      if (fallback) return fallback;
    }

    throw error;
  }
}
