// Keeps the app opening when the connection is bad. Your data always comes from the server.
const CACHE = "shell-1";
const SHELL = ["/", "/app/app.js", "/app/words.js", "/app/nl.js", "/app/app.css", "/shared/ui.js", "/shared/style.css", "/shared/bricolage.woff2", "/shared/atkinson.woff2"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(k => Promise.all(k.filter(x => x !== CACHE).map(x => caches.delete(x)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || u.pathname.startsWith("/api/")) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(u.pathname, copy)); }
    return r;
  }).catch(() => caches.match(u.pathname).then(r => r ?? Response.error())));
});
