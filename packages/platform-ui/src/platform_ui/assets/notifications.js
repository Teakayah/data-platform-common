(() => {
  const host = document.currentScript.previousElementSibling;
  const model = JSON.parse(host.dataset.notifications);
  const button = host.querySelector("button");
  const status = host.querySelector('[role="status"]');
  const supported = window.isSecureContext && typeof window.Notification === "function" && navigator.locks;
  const storageKey = `platform-notifications:${model.scope}`;

  function displayPending() {
    if (!host.isConnected || Notification.permission !== "granted") return;
    navigator.locks.request(storageKey, () => {
      if (!host.isConnected || Notification.permission !== "granted") return;
      let recent;
      try {
        const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
        recent = new Set(Array.isArray(saved) ? saved : []);
      } catch {
        status.textContent = model.messages.storage_unavailable;
        return;
      }
      const pending = [];
      for (const event of model.events) {
        if (recent.has(event.id)) continue;
        recent.add(event.id);
        pending.push(event);
      }
      if (!pending.length) return;
      try {
        localStorage.setItem(storageKey, JSON.stringify([...recent].slice(-128)));
      } catch {
        status.textContent = model.messages.storage_unavailable;
        return;
      }
      for (const event of pending) {
        const notification = new Notification(event.title, {body: event.body, tag: event.id});
        notification.onclick = () => {
          notification.close();
          window.focus();
          const target = new URL(window.location.href);
          target.hash = "";
          target.search = "";
          for (const [name, value] of Object.entries(model.query)) target.searchParams.set(name, value);
          window.location.assign(target);
        };
      }
    }).catch(() => {
      if (host.isConnected) status.textContent = model.messages.unsupported;
    });
  }

  function updateStatus() {
    if (!host.isConnected) return;
    button.hidden = !supported || Notification.permission !== "default";
    if (!supported) status.textContent = model.messages.unsupported;
    else if (Notification.permission === "denied") status.textContent = model.messages.blocked;
    else if (Notification.permission === "granted") {
      status.textContent = model.messages.enabled;
      displayPending();
    } else status.textContent = "";
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await Notification.requestPermission();
      updateStatus();
    } catch {
      status.textContent = model.messages.unsupported;
    } finally {
      button.disabled = false;
    }
  });
  updateStatus();
})();
