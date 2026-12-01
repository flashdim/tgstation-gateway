(() => {
  const key = "gateway_session_token";
  const token = () => sessionStorage.getItem(key);
  const playerPath = /^\/LGplayer[0-9]{2}\//;
  navigator.serviceWorker?.addEventListener("message", event => {
    if (event.data === "gateway-token" && event.ports[0]) {
      event.ports[0].postMessage(token());
    }
  });

  const NativeWebSocket = window.gatewayNativeWebSocket ||= window.WebSocket;
  window.WebSocket = class extends NativeWebSocket {
    constructor(url, protocols = []) {
      const target = new URL(url, location.href);
      const selected = typeof protocols === "string" ? [protocols] : [...protocols];
      if (target.origin === location.origin.replace(/^http/, "ws") &&
          playerPath.test(target.pathname) && token()) {
        selected.push(`gateway.token.${token()}`);
      }
      super(url, selected);
    }
  };

  if (!document.currentScript.hasAttribute("data-bootstrap")) return;
  (async () => {
    if (token()) {
      if (!navigator.serviceWorker) throw new Error("Guest streaming requires service workers.");
      await navigator.serviceWorker.register("/_gateway/session-worker.js", {scope: "/"});
      await navigator.serviceWorker.ready;
      if (!navigator.serviceWorker.controller) {
        await new Promise(resolve => {
          navigator.serviceWorker.addEventListener("controllerchange", resolve, {once: true});
        });
      }
    }
    const response = await fetch(`${location.pathname}index.html`, {
      headers: token() ? {Authorization: "Bearer " + token()} : {},
      cache: "no-store",
    });
    if (!response.ok) throw new Error("Session unavailable. Return to the landing page and try again.");
    const html = await response.text();
    document.open();
    document.write(html);
    document.close();
  })().catch(error => {
    document.getElementById("gateway-error").textContent = error.message;
  });
})();
