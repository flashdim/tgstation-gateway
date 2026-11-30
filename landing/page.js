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

      const card = document.createElement(window.GATEWAY_AUTH_ENABLED ? "button" : "a");
      card.className = "slot";
      const watchUrl = new URL(url.href);
      watchUrl.hash = "shared";
      if (window.GATEWAY_AUTH_ENABLED) {
        card.type = "button";
      } else {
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
      const ownershipStatus = document.createElement("span");
      ownershipStatus.className = "slot-ownership";
      let currentOwnership = "unknown";
      let connecting = false;
      const updateOccupancy = value => {
        const known = typeof value === "boolean";
        status.className = `slot-status ${known ? (value ? "in-use" : "open") : "unknown"}`;
        status.textContent = `SLOT [${known ? (value ? "IN USE" : "OPEN") : "UNKNOWN"}]`;
        if (!window.GATEWAY_AUTH_ENABLED) {
          card.href = value === true ? watchUrl.href : url.href;
          action.textContent = known ? (value ? "Watch" : "Play") : "Open player";
        }
      };
      const updateOwnership = value => {
        currentOwnership = value;
        const known = ["free", "yours", "occupied"].includes(value);
        ownershipStatus.textContent = `OWNERSHIP [${known ? value.toUpperCase() : "UNKNOWN"}]`;
        card.disabled = !known || connecting;
        action.textContent = connecting ? "Connecting…"
          : value === "free" ? "Play"
            : value === "yours" ? "Reconnect"
              : value === "occupied" ? "Watch" : "Unavailable";
      };
      updateOccupancy(slot.in_use);
      updates.set(slot.account, { updateOccupancy, updateOwnership });
      if (window.GATEWAY_AUTH_ENABLED) {
        updateOwnership("unknown");
        card.addEventListener("click", async () => {
          if (connecting || !["free", "yours", "occupied"].includes(currentOwnership)) return;
          connecting = true;
          updateOwnership(currentOwnership);
          card.setAttribute("aria-busy", "true");
          try {
            const response = await fetch(`/_gateway/slots/${encodeURIComponent(slot.account)}/join`, {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ intent: currentOwnership === "occupied" ? "watch" : "play" }),
              signal: AbortSignal.timeout(5000),
            });
            if (response.status === 401) {
              for (const update of updates.values()) update.updateOwnership("unknown");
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
            currentOwnership = "unknown";
            ownershipStatus.textContent = error.message || "Could not join this slot.";
          } finally {
            connecting = false;
            card.removeAttribute("aria-busy");
            if (currentOwnership === "unknown") {
              card.disabled = true;
              action.textContent = "Unavailable";
            } else {
              updateOwnership(currentOwnership);
            }
          }
        });
      }
      details.append(status, account);
      if (window.GATEWAY_AUTH_ENABLED) details.append(ownershipStatus);
      details.append(action);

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
    const refreshOwnership = async () => {
      if (!window.GATEWAY_AUTH_ENABLED) return;
      try {
        const response = await fetch("/_gateway/ownership", {
          credentials: "same-origin",
          cache: "no-store",
          signal: AbortSignal.timeout(4000),
        });
        if (response.status === 401) {
          for (const update of updates.values()) update.updateOwnership("unknown");
          window.location.assign("/_gateway/login");
          return;
        }
        if (!response.ok) throw new Error("Ownership unavailable");
        const ownership = await response.json();
        if (!ownership || typeof ownership !== "object" || Array.isArray(ownership) ||
            Object.values(ownership).some(value => !["free", "yours", "occupied", "unknown"].includes(value))) {
          throw new Error("Invalid ownership status");
        }
        for (const [account, update] of updates) update.updateOwnership(ownership[account] || "unknown");
      } catch {
        for (const update of updates.values()) update.updateOwnership("unknown");
      }
    };
    const refreshOccupancy = async () => {
      try {
        const response = await fetch(window.GATEWAY_AUTH_ENABLED ? "/_gateway/occupancy" : "slots.json", {
          credentials: "same-origin",
          cache: "no-store",
          signal: AbortSignal.timeout(4000),
        });
        if (!response.ok) throw new Error("Slot status unavailable");
        const snapshot = await response.json();
        const occupancy = new Map();
        if (window.GATEWAY_AUTH_ENABLED) {
          if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot) ||
              Object.values(snapshot).some(value => value !== null && typeof value !== "boolean")) {
            throw new Error("Invalid slot status");
          }
          for (const [account, value] of Object.entries(snapshot)) occupancy.set(account, value);
        } else {
          if (!Array.isArray(snapshot)) throw new Error("Invalid slot status");
          for (const slot of snapshot) {
            if (!slot || typeof slot.account !== "string" ||
                (slot.in_use !== null && typeof slot.in_use !== "boolean")) {
              throw new Error("Invalid slot status");
            }
            occupancy.set(slot.account, slot.in_use);
          }
        }
        for (const [account, update] of updates) update.updateOccupancy(occupancy.get(account));
      } catch {
        for (const update of updates.values()) update.updateOccupancy(null);
      }
    };
    await Promise.all([refreshOwnership(), refreshOccupancy()]);
    setTimeout(refresh, 5000);
  };
  refresh();
})();
