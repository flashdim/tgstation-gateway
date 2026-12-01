(() => {
  const key = "gateway_session_token";
  const token = () => sessionStorage.getItem(key);
  const playerPath = /^\/LGplayer[0-9]{2}\//;
  navigator.serviceWorker?.addEventListener("message", event => {
    if (event.data === "gateway-token" && event.ports[0]) {
      event.ports[0].postMessage(token());
    }
  });

  const withToken = (url, protocols) => {
    const target = new URL(url, location.href);
    const selected = typeof protocols === "string" ? [protocols] : [...protocols];
    if (target.origin === location.origin.replace(/^http/, "ws") &&
        playerPath.test(target.pathname) && token() &&
        !selected.some(protocol => protocol.startsWith("gateway.token."))) {
      selected.push(`gateway.token.${token()}`);
    }
    return selected;
  };

  const NativeWebSocket = window.gatewayNativeWebSocket ||= window.WebSocket;
  window.WebSocket = class extends NativeWebSocket {
    constructor(url, protocols = []) {
      super(url, withToken(url, protocols));
    }
  };

  // Selkies opens its stream socket in a Web Worker by default, passing the
  // URL and subprotocols in an {type: "open"} message.
  const nativePostMessage = window.gatewayNativeWorkerPostMessage ||= Worker.prototype.postMessage;
  Worker.prototype.postMessage = function (message, ...rest) {
    if (message?.type === "open" && typeof message.url === "string" &&
        (message.protocols === undefined || Array.isArray(message.protocols)) &&
        URL.canParse(message.url, location.href)) {
      message = {...message, protocols: withToken(message.url, message.protocols ?? [])};
    }
    return nativePostMessage.call(this, message, ...rest);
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
