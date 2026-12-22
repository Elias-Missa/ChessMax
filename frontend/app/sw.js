/* Lets ChessMax be installed, and open without a connection. The network always
 * comes first, so nobody is left on an old version; the copy kept here is only
 * for when there is none. Answers from the API are never kept. */
const KEPT = "chessmax-v1";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  const page = request.mode === "navigate";
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (/^\/(api|analyze)\//.test(url.pathname)) return; // also when opened directly, like a PGN download
  if (!page && !url.pathname.startsWith("/static/") && !url.pathname.startsWith("/vendor/")) return;
  // Every page is the same document.
  const key = page ? "/" : request;
  event.respondWith((async () => {
    const cache = await caches.open(KEPT);
    try {
      const response = await fetch(request);
      if (response.ok && response.status === 200) event.waitUntil(cache.put(key, response.clone()));
      return response;
    } catch (error) {
      const kept = await cache.match(key);
      if (kept) return kept;
      throw error;
    }
  })());
});
