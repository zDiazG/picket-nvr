// Picket service worker. It caches nothing and serves no requests: it only opens the app
// when a notification is clicked, and gives Android browsers a registration to show
// notifications from. Web Push will add a `push` handler here.

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const route = typeof data.route === 'string' && data.route.startsWith('/') ? data.route : '/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windows) => {
      const open = windows.find((w) => new URL(w.url).origin === self.location.origin);
      if (open) {
        open.postMessage({ type: 'picket.open', route });
        return open.focus();
      }
      return self.clients.openWindow('/#' + route);
    }),
  );
});
