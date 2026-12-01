self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
const tokens = new Map();
self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin || !/^\/LGplayer[0-9]{2}\//.test(url.pathname) ||
      event.request.mode === "navigate") return;
  event.respondWith((async () => {
    const client = await self.clients.get(event.clientId);
    if (!client) return new Response(null, {status: 401});
    let token = tokens.get(client.id);
    if (!token) token = await new Promise(resolve => {
      const channel = new MessageChannel();
      const timeout = setTimeout(() => {
        channel.port1.close();
        resolve(null);
      }, 2000);
      channel.port1.onmessage = event => {
        clearTimeout(timeout);
        channel.port1.close();
        resolve(event.data);
      };
      client.postMessage("gateway-token", [channel.port2]);
    });
    const headers = new Headers(event.request.headers);
    if (typeof token === "string" && /^[A-Za-z0-9_-]{43}$/.test(token)) {
      if (tokens.size >= 100) tokens.delete(tokens.keys().next().value);
      tokens.set(client.id, token);
      headers.set("Authorization", "Bearer " + token);
    }
    return fetch(new Request(event.request, {mode: "same-origin", headers, cache: "no-store"}));
  })());
});
