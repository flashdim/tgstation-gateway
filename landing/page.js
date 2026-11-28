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
      card.target = "_blank";
      card.rel = "noopener noreferrer";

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
      const update = inUse => {
        const known = typeof inUse === "boolean";
        card.href = inUse === true ? watchUrl.href : url.href;
        status.className = `slot-status ${known ? (inUse ? "in-use" : "open") : "unknown"}`;
        status.textContent = `SLOT [${known ? (inUse ? "IN USE" : "OPEN") : "UNKNOWN"}]`;
        action.textContent = known ? (inUse ? "Watch" : "Play") : "Open player";
      };
      update(slot.in_use);
      updates.set(slot.account, update);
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
      for (const update of updates.values()) update(null);
    } finally {
      setTimeout(refresh, 5000);
    }
  };
  refresh();
})();
