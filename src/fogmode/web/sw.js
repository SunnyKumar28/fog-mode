// Fog Mode service worker: shows alert notifications even when the page is closed.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (_) { d = {body: event.data ? event.data.text() : ""}; }
  event.waitUntil(self.registration.showNotification(d.title || "Fog Mode", {
    body: d.body || "",
    tag: d.tag || "fog-mode",
    renotify: true,                // ring again even if an older alert is still showing
    requireInteraction: !!d.urgent, // an at-risk alert stays until it is seen
    vibrate: d.urgent ? [500, 200, 500, 200, 900] : [200],
    badge: "/icon.svg",
    icon: "/icon.svg",
    data: {url: d.url || "/"},
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    for (const w of wins) {
      if (w.url === url && "focus" in w) return w.focus();
    }
    return self.clients.openWindow(url);
  })());
});
