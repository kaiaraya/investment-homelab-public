/* RichMeWell Alert Hub Service Worker */

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  let data = {};
  if (event.data) {
    try {
      data = event.data.json();
    } catch {
      try {
        data = { body: event.data.text() };
      } catch {
        data = {};
      }
    }
  }

  const room = data.room || "trade";
  const title = data.title || "RichMeWell Alert Hub";
  const body = data.body || "";
  const scopeUrl = self.registration && self.registration.scope ? self.registration.scope : "/";
  const iconUrl = new URL("icons/icon-192.png", scopeUrl).href;
  const targetUrl = data.action_url || new URL(`?room=${encodeURIComponent(room)}`, scopeUrl).href;

  const options = {
    body,
    icon: iconUrl,
    badge: iconUrl,
    tag: data.tag || `rmw-${room}-${data.alert_id || Date.now()}`,
    renotify: true,
    data: {
      action_url: targetUrl,
      room,
      alert_id: data.alert_id || "",
      severity: data.severity || "info",
    },
  };

  // Always show a visible notification on every push event (required by iOS Safari & Chrome)
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const scopeUrl = self.registration && self.registration.scope ? self.registration.scope : "/";
  const targetUrl = data.action_url || scopeUrl;

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientsList) => {
      for (const client of clientsList) {
        if ("focus" in client) {
          return client.focus().then((focused) => {
            if (focused && "navigate" in focused && targetUrl) {
              return focused.navigate(targetUrl).catch(() => focused);
            }
            return focused;
          });
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
      return undefined;
    })
  );
});
