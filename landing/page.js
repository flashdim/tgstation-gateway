(() => {
  const list = document.getElementById("slots");
  const error = document.getElementById("config-error");
  const slots = window.GATEWAY_SLOTS;
  const updates = new Map();
  let invalid = !Array.isArray(slots) || slots.length === 0;
  const tokenKey = "gateway_session_token";
  let initializing;
  let retryAt = 0;
  const getToken = async () => {
    const stored = sessionStorage.getItem(tokenKey);
    if (stored && /^[A-Za-z0-9_-]{43}$/.test(stored)) return stored;
    const wait = Math.ceil((retryAt - Date.now()) / 1000);
    if (wait > 0) {
      throw new Error(`Guest session initialization failed. Please try again in ${wait} seconds.`);
    }
    if (!initializing) {
      initializing = (async () => {
        let response;
        try {
          response = await fetch("/api/session/init", {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            signal: AbortSignal.timeout(4000),
          });
        } catch {
          retryAt = Date.now() + 10000;
          throw new Error("Guest session initialization failed (network error). Please try again.");
        }
        if (!response.ok) {
          const delay = Number.parseInt(response.headers.get("Retry-After"), 10);
          retryAt = Date.now() + 1000 * (Number.isSafeInteger(delay) && delay > 0 ? Math.min(delay, 300) : 10);
          throw new Error(`Guest session initialization failed (HTTP ${response.status}). Please try again.`);
        }
        const result = await response.json();
        if (!result || typeof result.token !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(result.token)) {
          throw new Error("The gateway returned an invalid guest token.");
        }
        sessionStorage.setItem(tokenKey, result.token);
        if (!invalid) error.hidden = true;
        return result.token;
      })().finally(() => { initializing = null; });
    }
    return initializing;
  };
  window.gatewayFetch = async (url, options = {}) => {
    if (!window.GATEWAY_AUTH_ENABLED) return fetch(url, options);
    const target = new URL(url, document.baseURI);
    if (target.origin !== new URL(document.baseURI).origin) throw new Error("Invalid API origin.");
    let token;
    try {
      token = await getToken();
    } catch (failure) {
      error.hidden = false;
      error.textContent = failure.message || "Guest session storage is unavailable.";
      throw failure;
    }
    const response = await fetch(url, {
      ...options,
      headers: {...options.headers, Authorization: "Bearer " + token},
    });
    if (response.status === 401) {
      if (sessionStorage.getItem(tokenKey) === token) sessionStorage.removeItem(tokenKey);
      throw new Error("Guest session expired. Please try again.");
    }
    return response;
  };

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

      const details = document.createElement("span");
      details.className = "slot-details";
      const account = document.createElement("strong");
      account.textContent = slot.account;
      const status = document.createElement("span");
      status.className = "slot-status";
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      const ownershipError = document.createElement("span");
      ownershipError.className = "slot-error";
      ownershipError.setAttribute("role", "status");
      const actionGroup = document.createElement("span");
      actionGroup.className = "slot-action-group";
      const icon = document.createElement("span");
      icon.className = "slot-icon";
      icon.setAttribute("aria-hidden", "true");
      const action = document.createElement("span");
      action.className = "slot-action";
      let currentOwnership = "unknown";
      let currentOccupancy = null;
      let idleUntil = null;
      let connecting = false;
      let starting = false;
      const formatIdle = () => {
        const remaining = Math.max(0, Math.ceil((idleUntil - Date.now()) / 1000));
        const minutes = String(Math.floor(remaining / 60)).padStart(2, "0");
        const seconds = String(remaining % 60).padStart(2, "0");
        return `idle...${minutes}:${seconds}`;
      };
      const updateAction = () => {
        if (window.GATEWAY_AUTH_ENABLED) {
          action.textContent = starting ? "Starting…" : connecting ? "Connecting…"
            : currentOwnership === "free" ? "Play"
              : currentOwnership === "parked" ? "Resume"
              : currentOwnership === "yours"
                ? idleUntil === null ? "Reconnect" : formatIdle()
                : currentOwnership === "occupied" ? "Watch" : "Unavailable";
        } else {
          action.textContent = typeof currentOccupancy === "boolean"
            ? currentOccupancy ? "Watch" : "Play"
            : "Open player";
        }
      };
      const updateCardState = state => {
        card.className = `slot ${state}`;
      };
      const updateOccupancy = value => {
        if (window.GATEWAY_AUTH_ENABLED) return;
        currentOccupancy = value;
        const known = typeof value === "boolean";
        const label = known ? (value ? "IN USE" : "OPEN") : "UNKNOWN";
        updateCardState(known ? (value ? "occupied" : "playable") : "unknown");
        status.className = `slot-status ${known ? (value ? "in-use" : "open") : "unknown"}`;
        status.textContent = `Slot is [${label}]`;
        icon.textContent = known ? (value ? "🔎" : "🎮") : "❔";
        card.href = value === true ? watchUrl.href : url.href;
        updateAction();
      };
      const updateOwnership = (value, seconds = undefined) => {
        currentOwnership = value;
        if (seconds !== undefined) {
          idleUntil = Number.isSafeInteger(seconds) && seconds >= 0
            ? Date.now() + seconds * 1000 : null;
        }
        const labels = {free: "OPEN", yours: "YOURS", occupied: "IN USE", parked: "PARKED"};
        const known = Object.hasOwn(labels, value);
        if (known) ownershipError.textContent = "";
        updateCardState(value === "free" || value === "parked" ? "playable"
          : value === "occupied" || value === "yours" && idleUntil === null ? "occupied"
            : value === "yours" ? "expiring" : "unknown");
        status.className = `slot-status ${value === "free" || value === "parked" ? "open"
          : value === "occupied" ? "in-use" : value === "yours" ? "yours" : "unknown"}`;
        status.textContent = `Slot is [${known ? labels[value] : "UNKNOWN"}]`;
        icon.textContent = value === "free" || value === "parked" || value === "yours" && idleUntil === null ? "🎮"
          : value === "yours" ? "⏳"
            : value === "occupied" ? "🔎" : "❔";
        card.disabled = !known || connecting;
        updateAction();
      };
      updateOccupancy(slot.in_use);
      updates.set(slot.account, {
        updateOccupancy,
        updateOwnership,
        updateCountdown: () => {
          if (currentOwnership === "yours" && idleUntil !== null && !connecting) {
            updateAction();
          }
        },
      });
      if (window.GATEWAY_AUTH_ENABLED) {
        updateOwnership("unknown");
        card.addEventListener("click", async () => {
          if (connecting || !["free", "yours", "occupied", "parked"].includes(currentOwnership)) return;
          connecting = true;
          updateOwnership(currentOwnership);
          card.setAttribute("aria-busy", "true");
          try {
            const join = () => window.gatewayFetch(`/_gateway/slots/${encodeURIComponent(slot.account)}/join`, {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ intent: currentOwnership === "occupied" ? "watch" : "play" }),
              signal: AbortSignal.timeout(5000),
            });
            let response = await join();
            // 202: the manager is resuming the parked container; keep asking.
            let giveUp = Infinity;
            while (response.status === 202) {
              const pending = await response.json();
              const deadline = Number(pending.wake_deadline);
              const serverTime = Number(pending.server_time);
              if (!Number.isSafeInteger(deadline) || !Number.isSafeInteger(serverTime)) {
                throw new Error("The slot is taking too long to start. Try again later.");
              }
              giveUp = Math.min(giveUp, Date.now() + Math.max(0, deadline - serverTime));
              if (giveUp <= Date.now()) {
                throw new Error("The slot is taking too long to start. Try again later.");
              }
              starting = true;
              updateAction();
              await new Promise(resolve => setTimeout(resolve, Math.min(2000, giveUp - Date.now())));
              response = await join();
            }
            starting = false;
            if (!response.ok) {
              const failure = await response.json().catch(() => ({}));
              throw new Error(failure.state === "limit"
                ? "Too many slots are running right now. Try again later."
                : failure.state === "failed" || failure.state === "timeout"
                  ? "The slot could not be started. Try again."
                  : "This slot is not available. Refresh and try again.");
            }
            const result = await response.json();
            const destination = new URL(result.stream_path, window.location.origin);
            if (!["controller", "viewer"].includes(result.role) ||
                destination.origin !== window.location.origin || destination.pathname !== url.pathname ||
                destination.search || destination.hash) {
              throw new Error("The gateway returned an invalid stream route.");
            }
            window.location.assign(destination.href);
          } catch (error) {
            updateOwnership("unknown", null);
            ownershipError.textContent = error.message || "Could not join this slot.";
            details.append(ownershipError);
          } finally {
            connecting = false;
            starting = false;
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
      details.append(account, status);
      actionGroup.append(icon, action);
      card.append(details, actionGroup);
      list.append(card);
    }
  }

  if (window.GATEWAY_AUTH_ENABLED) {
    setInterval(() => {
      for (const update of updates.values()) update.updateCountdown();
    }, 1000);
  }

  if (invalid) {
    error.hidden = false;
    error.textContent = "One or more slots are missing or invalid. Check the test configuration.";
  }

  const refresh = async () => {
    const refreshOwnership = async () => {
      if (!window.GATEWAY_AUTH_ENABLED) return;
      try {
        const response = await window.gatewayFetch("/_gateway/ownership", {
          credentials: "same-origin",
          cache: "no-store",
          signal: AbortSignal.timeout(4000),
        });
        if (!response.ok) throw new Error("Ownership unavailable");
        const snapshot = await response.json();
        if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot) ||
            !snapshot.ownership || typeof snapshot.ownership !== "object" ||
            Array.isArray(snapshot.ownership) ||
            !snapshot.idle_seconds || typeof snapshot.idle_seconds !== "object" ||
            Array.isArray(snapshot.idle_seconds) ||
            Object.values(snapshot.ownership).some(value => !["free", "yours", "occupied", "parked", "unknown"].includes(value)) ||
            Object.values(snapshot.idle_seconds).some(value => value !== null &&
              (!Number.isSafeInteger(value) || value < 0))) {
          throw new Error("Invalid ownership status");
        }
        for (const [account, update] of updates) {
          update.updateOwnership(
            snapshot.ownership[account] || "unknown",
            snapshot.idle_seconds[account] ?? null,
          );
        }
      } catch {
        for (const update of updates.values()) update.updateOwnership("unknown");
      }
    };
    const refreshOccupancy = async () => {
      try {
        const response = await window.gatewayFetch(window.GATEWAY_AUTH_ENABLED ? "/_gateway/occupancy" : "slots.json", {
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
