(() => {
  const list = document.getElementById("slots");
  const error = document.getElementById("config-error");
  const slots = window.GATEWAY_SLOTS;
  const updates = new Map();
  let invalid = !Array.isArray(slots) || slots.length === 0;

  if (Array.isArray(slots)) {
    list.style.setProperty("--columns", Math.max(1, Math.ceil(Math.sqrt(slots.length))));
    for (const slot of slots) {
      let url;
      try {
        if (!slot || typeof slot.account !== "string" || !slot.account.trim() ||
            typeof slot.url !== "string" || !slot.url.trim()) {
          throw new Error("Invalid slot");
        }
        url = new URL(slot.url, document.baseURI);
        if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
          throw new Error("Invalid URL");
        }
      } catch {
        invalid = true;
        continue;
      }

      const card = document.createElement("a");
      card.className = "slot";
      const watchUrl = new URL(url.href);
      watchUrl.hash = "shared";
      if (!window.GATEWAY_AUTH_ENABLED) {
        card.target = "_blank";
        card.rel = "noopener noreferrer";
      }

      const icon = document.createElement("span");
      icon.className = "slot-icon";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = "+";

      const details = document.createElement("span");
      details.className = "slot-details";
      const status = document.createElement("span");
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      const account = document.createElement("strong");
      account.textContent = slot.account;
      const action = document.createElement("span");
      action.className = "slot-action";
      let currentInUse = slot.in_use;
      let currentOwnership = "unknown";
      const update = value => {
        if (window.GATEWAY_AUTH_ENABLED) {
          currentOwnership = value;
          const known = ["free", "yours", "occupied"].includes(value);
          status.className = `slot-status ${known ? (value === "free" || value === "yours" ? "open" : "in-use") : "unknown"}`;
          status.textContent = `SLOT [${known ? value.toUpperCase() : "UNKNOWN"}]`;
          action.textContent = value === "free" ? "Play"
            : value === "yours" ? "Reconnect"
              : value === "occupied" ? "Watch" : "Unavailable";
          card.href = url.href;
          return;
        }
        currentInUse = value;
        const known = typeof value === "boolean";
        card.href = value === true ? watchUrl.href : url.href;
        status.className = `slot-status ${known ? (value ? "in-use" : "open") : "unknown"}`;
        status.textContent = `SLOT [${known ? (value ? "IN USE" : "OPEN") : "UNKNOWN"}]`;
        action.textContent = known ? (value ? "Watch" : "Play") : "Open player";
      };
      update(window.GATEWAY_AUTH_ENABLED ? "unknown" : slot.in_use);
      updates.set(slot.account, update);
      if (window.GATEWAY_AUTH_ENABLED) {
        card.addEventListener("click", async event => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          card.setAttribute("aria-busy", "true");
          action.textContent = "Connecting…";
          try {
            if (!["free", "yours", "occupied"].includes(currentOwnership)) {
              throw new Error("Slot ownership is unavailable. Refresh and try again.");
            }
            const response = await fetch(`/slots/${encodeURIComponent(slot.account)}/join`, {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ intent: currentOwnership === "occupied" ? "watch" : "play" }),
              signal: AbortSignal.timeout(5000),
            });
            if (response.status === 401) {
              window.location.assign("/_gateway/login");
              return;
            }
            if (!response.ok) throw new Error("This slot is not available. Refresh and try again.");
            const result = await response.json();
            const destination = new URL(result.stream_path, window.location.origin);
            if (!["controller", "viewer"].includes(result.role) ||
                destination.origin !== window.location.origin || destination.pathname !== url.pathname ||
                destination.search || destination.hash) {
              throw new Error("The gateway returned an invalid stream route.");
            }
            window.location.assign(destination.href);
          } catch (error) {
            status.className = "slot-status unknown";
            status.textContent = error.message || "Could not join this slot.";
            action.textContent = "Retry";
          } finally {
            card.removeAttribute("aria-busy");
          }
        });
      }
      details.append(status, account, action);

      const arrow = document.createElement("span");
      arrow.className = "arrow";
      arrow.setAttribute("aria-hidden", "true");
      arrow.textContent = "→";
      card.append(icon, details, arrow);
      list.append(card);
    }
  }

  if (invalid) {
    error.hidden = false;
    error.textContent = "One or more slots are missing or invalid. Check the test configuration.";
  }

  const refresh = async () => {
    try {
      if (window.GATEWAY_AUTH_ENABLED) {
        const response = await fetch("/_gateway/ownership", {
          credentials: "same-origin",
          cache: "no-store",
          signal: AbortSignal.timeout(4000),
        });
        if (response.status === 401) {
          window.location.assign("/_gateway/login");
          return;
        }
        if (!response.ok) throw new Error("Ownership unavailable");
        const ownership = await response.json();
        if (!ownership || typeof ownership !== "object" || Array.isArray(ownership) ||
            Object.values(ownership).some(value => !["free", "yours", "occupied", "unknown"].includes(value))) {
          throw new Error("Invalid ownership status");
        }
        for (const [account, update] of updates) update(ownership[account] || "unknown");
        return;
      }
      const response = await fetch("slots.json", {
        cache: "no-store",
        signal: AbortSignal.timeout(4000),
      });
      if (!response.ok) throw new Error("Slot status unavailable");
      const snapshot = await response.json();
      if (!Array.isArray(snapshot)) throw new Error("Invalid slot status");
      const occupancy = new Map();
      for (const slot of snapshot) {
        if (!slot || typeof slot.account !== "string" ||
            (slot.in_use !== null && typeof slot.in_use !== "boolean")) {
          throw new Error("Invalid slot status");
        }
        occupancy.set(slot.account, slot.in_use);
      }
      for (const [account, update] of updates) update(occupancy.get(account));
    } catch {
      for (const update of updates.values()) update(window.GATEWAY_AUTH_ENABLED ? "unknown" : null);
    } finally {
      setTimeout(refresh, 5000);
    }
  };
  refresh();
})();
