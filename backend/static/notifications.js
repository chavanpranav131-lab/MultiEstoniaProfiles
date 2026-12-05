(() => {
  const alertKeys = {
    SLOT_DETECTED: "slot_detected",
    BOOKED: "booked",
    ERROR: "error",
  };
  let alertPreferences = {
    slot_detected: true,
    booked: true,
    error: true,
    quiet_start: null,
    quiet_end: null,
    timezone: "local",
  };
  const cursorKey = "profileDashboardNotificationCursor";
  const unreadKey = "profileDashboardUnreadNotifications";
  const soundKey = "profileDashboardAlertSound";
  const pushEnabledKey = "profileDashboardPushEnabled";
  function getStorage(key) {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function setStorage(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (error) {
      console.error("Could not save notification preference:", error);
    }
  }

  const storedCursor = getStorage(cursorKey);
  let cursor = Number(storedCursor);
  let initialized = storedCursor !== null && Number.isFinite(cursor);
  let recentInitialized = false;
  let unread = readStored(unreadKey, []);
  let recent = [...unread];
  let soundEnabled = getStorage(soundKey) === "true";
  let pushEnabled = getStorage(pushEnabledKey) === "true";
  let pushConfigured = false;
  let pushSupported = false;
  let pushStateLoaded = false;
  let audioContext;

  function readStored(key, fallback) {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "null");
      return Array.isArray(value) ? value : fallback;
    } catch {
      return fallback;
    }
  }

  function displayTime(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
  }

  function persistUnread() {
    setStorage(unreadKey, JSON.stringify(unread.slice(-200)));
    notifyUnreadChanged();
  }

  function notifyUnreadChanged() {
    window.dispatchEvent(new CustomEvent("profile-notifications-updated", {
      detail: {
        count: unread.length,
        byProfile: unread.reduce((counts, event) => {
          counts[event.profile_id] = (counts[event.profile_id] || 0) + 1;
          return counts;
        }, {}),
      },
    }));
    renderMenus();
  }

  function showToast(message, type = "success") {
    const container = document.querySelector("#toast-container");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    toast.setAttribute("role", type === "error" ? "alert" : "status");
    toast.textContent = message;
    container.append(toast);
    requestAnimationFrame(() => toast.classList.add("toast-visible"));
    setTimeout(() => {
      toast.classList.remove("toast-visible");
      setTimeout(() => toast.remove(), 220);
    }, 5000);
  }

  function playAlertSound() {
    if (!soundEnabled || !audioContext) return;
    const oscillator = audioContext.createOscillator();
    const gain = audioContext.createGain();
    oscillator.type = "sine";
    oscillator.frequency.value = 880;
    gain.gain.setValueAtTime(0.0001, audioContext.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.12, audioContext.currentTime + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, audioContext.currentTime + 0.32);
    oscillator.connect(gain);
    gain.connect(audioContext.destination);
    oscillator.start();
    oscillator.stop(audioContext.currentTime + 0.34);
  }

  function renderMenus() {
    document.querySelectorAll(".notification-count").forEach((badge) => {
      badge.textContent = unread.length > 99 ? "99+" : unread.length;
      badge.hidden = unread.length === 0;
    });

    document.querySelectorAll(".notification-items").forEach((items) => {
      items.replaceChildren();
      if (!recent.length) {
        const empty = document.createElement("p");
        empty.className = "notification-empty";
        empty.textContent = "No alerts yet.";
        items.append(empty);
        return;
      }

      for (const event of recent.slice(-8).reverse()) {
        const link = document.createElement("a");
        link.className = `notification-item${unread.some((item) => item.id === event.id) ? " notification-unread" : ""}`;
        link.href = `/profile/${encodeURIComponent(event.profile_id)}`;
        const heading = document.createElement("strong");
        heading.textContent = `${event.event_type.replaceAll("_", " ")} · ${event.profile_id}`;
        const message = document.createElement("span");
        message.textContent = event.message;
        const time = document.createElement("time");
        time.textContent = displayTime(event.created_at);
        link.append(heading, message, time);
        items.append(link);
      }
    });

    document.querySelectorAll(".toggle-alert-sound").forEach((button) => {
      button.textContent = soundEnabled ? "Turn sound off" : "Turn sound on";
    });
    document.querySelectorAll(".enable-desktop-alerts").forEach((button) => {
      const permission = "Notification" in window ? Notification.permission : "unsupported";
      button.textContent = permission === "granted"
        ? "Desktop alerts enabled"
        : "Enable desktop alerts";
      button.disabled = permission !== "default";
    });
    document.querySelectorAll(".enable-push-alerts").forEach((button) => {
      button.textContent = pushEnabled
        ? "Disable push alerts"
        : !pushSupported
          ? "Push not supported"
          : pushConfigured
            ? "Enable push alerts"
            : "Push setup required";
      button.disabled = !pushConfigured || !pushSupported;
      button.title = !pushSupported
        ? "This browser does not support service-worker push notifications."
        : !pushConfigured
          ? "Push alerts require VAPID keys in the backend environment."
          : "";
    });
  }

  function base64UrlToBytes(value) {
    const padded = value + "=".repeat((4 - value.length % 4) % 4);
    const decoded = atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(decoded, (character) => character.charCodeAt(0));
  }

  async function loadPushState() {
    try {
      const [configResponse, registration] = await Promise.all([
        fetch("/api/push/config"),
        window.pwaReady,
      ]);
      if (!configResponse.ok) {
        throw new Error(`Could not load push configuration (${configResponse.status})`);
      }
      const config = await configResponse.json();
      pushSupported = Boolean(registration?.pushManager);
      pushConfigured = Boolean(config.enabled && config.public_key);
      if (registration?.pushManager) {
        const subscription = await registration.pushManager.getSubscription();
        pushEnabled = Boolean(subscription);
        setStorage(pushEnabledKey, String(pushEnabled));
      } else {
        pushEnabled = false;
        setStorage(pushEnabledKey, "false");
      }
    } catch (error) {
      pushConfigured = false;
      console.error("Could not initialize push notifications:", error);
    } finally {
      pushStateLoaded = true;
      renderMenus();
    }
  }

  async function togglePushAlerts() {
    const buttons = [...document.querySelectorAll(".enable-push-alerts")];
    buttons.forEach((button) => { button.disabled = true; });
    try {
      const registration = await window.pwaReady;
      if (!registration?.pushManager) {
        throw new Error("Push notifications are not supported by this browser.");
      }

      const configResponse = await fetch("/api/push/config");
      if (!configResponse.ok) {
        throw new Error(`Could not load push configuration (${configResponse.status})`);
      }
      const config = await configResponse.json();
      if (!config.enabled || !config.public_key) {
        throw new Error("Push notifications need VAPID keys configured on the server.");
      }
      pushConfigured = true;
      let subscription = await registration.pushManager.getSubscription();

      if (subscription) {
        const response = await fetch("/api/push/subscriptions", {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ endpoint: subscription.endpoint }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "Could not disable push alerts.");
        await subscription.unsubscribe();
        pushEnabled = false;
        setStorage(pushEnabledKey, "false");
        showToast("Push alerts disabled on this device.");
      } else {
        if (!("Notification" in window)) {
          throw new Error("This browser does not support notifications.");
        }
        const permission = await Notification.requestPermission();
        if (permission !== "granted") {
          throw new Error("Notification permission was not granted.");
        }
        subscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: base64UrlToBytes(config.public_key),
        });
        const response = await fetch("/api/push/subscriptions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(subscription.toJSON()),
        });
        const result = await response.json();
        if (!response.ok) {
          await subscription.unsubscribe();
          throw new Error(result.detail || "Could not save this device for push alerts.");
        }
        pushEnabled = true;
        setStorage(pushEnabledKey, "true");
        showToast("Push alerts enabled on this device.");
      }
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      renderMenus();
    }
  }

  function alertFor(event) {
    const profileName = event.profile_name || event.profile_id;
    const message = `${event.event_type.replaceAll("_", " ")} · ${profileName}: ${event.message}`;
    showToast(message, event.event_type === "ERROR" ? "error" : "success");
    playAlertSound();
    if (!pushEnabled && "Notification" in window && Notification.permission === "granted") {
      const title = `${event.event_type.replaceAll("_", " ")} · ${profileName}`;
      const url = `/profile/${encodeURIComponent(event.profile_id)}`;
      window.pwaReady.then((registration) => {
        if (registration) {
          return registration.showNotification(title, {
            body: event.message,
            tag: `profile-event-${event.id}`,
            data: { url },
          });
        }
        const notification = new Notification(title, { body: event.message });
        notification.onclick = () => {
          window.focus();
          window.location.href = url;
        };
        return undefined;
      }).catch((error) => console.error("Could not display desktop notification:", error));
    }
  }

  function currentTimeInZone(timeZone) {
    try {
      const parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: timeZone || undefined,
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      }).formatToParts(new Date());
      const hour = Number(parts.find((part) => part.type === "hour").value);
      const minute = Number(parts.find((part) => part.type === "minute").value);
      return hour * 60 + minute;
    } catch {
      const now = new Date();
      return now.getHours() * 60 + now.getMinutes();
    }
  }

  function shouldAlert(event) {
    const preference = alertKeys[event.event_type];
    if (!preference || !alertPreferences[preference]) return false;
    const { quiet_start: start, quiet_end: end } = alertPreferences;
    if (!start || !end || start === end) return true;
    const now = currentTimeInZone(alertPreferences.timezone);
    const startMinutes = Number(start.slice(0, 2)) * 60 + Number(start.slice(3, 5));
    const endMinutes = Number(end.slice(0, 2)) * 60 + Number(end.slice(3, 5));
    const quiet = startMinutes < endMinutes
      ? now >= startMinutes && now < endMinutes
      : now >= startMinutes || now < endMinutes;
    return !quiet;
  }

  function renderAlertPreferences() {
    document.querySelectorAll("[data-alert-rule]").forEach((input) => {
      input.checked = Boolean(alertPreferences[input.dataset.alertRule]);
    });
    const start = document.querySelector("#quiet-start");
    const end = document.querySelector("#quiet-end");
    if (start) start.value = alertPreferences.quiet_start || "";
    if (end) end.value = alertPreferences.quiet_end || "";
  }

  async function loadAlertPreferences() {
    try {
      const response = await fetch("/api/alerts/preferences");
      if (!response.ok) throw new Error(`Could not load alert preferences (${response.status})`);
      alertPreferences = await response.json();
      renderAlertPreferences();
    } catch (error) {
      console.error(error);
    }
  }

  async function poll() {
    try {
      if (!pushStateLoaded) await loadPushState();
      if (!recentInitialized) {
        const recentResponse = await fetch("/api/notifications/recent?limit=30");
        if (!recentResponse.ok) {
          throw new Error(`Could not load recent alerts (${recentResponse.status})`);
        }
        recent = await recentResponse.json();
        recentInitialized = true;
        renderMenus();
        if (!initialized) {
          cursor = recent.reduce((latest, event) => Math.max(latest, event.id), 0);
          initialized = true;
          setStorage(cursorKey, String(cursor));
          return;
        }
      }

      const response = await fetch(`/api/notifications?after_id=${cursor}`);
      if (!response.ok) throw new Error(`Notification polling failed (${response.status})`);
      const events = await response.json();
      for (const event of events) {
        cursor = Math.max(cursor, event.id);
        if (!recent.some((item) => item.id === event.id)) recent.push(event);
        if (alertKeys[event.event_type]) {
          const isNewAlert = !unread.some((item) => item.id === event.id);
          if (isNewAlert) {
            unread.push(event);
            if (shouldAlert(event)) alertFor(event);
          }
        }
      }
      recent = recent.slice(-30);
      setStorage(cursorKey, String(cursor));
      if (events.length) persistUnread();
      else renderMenus();
    } catch (error) {
      console.error(error);
    }
  }

  document.querySelectorAll(".notification-bell").forEach((button) => {
    button.addEventListener("click", () => {
      const menu = button.parentElement.querySelector(".notification-menu");
      const willOpen = menu.hidden;
      menu.hidden = !willOpen;
      button.setAttribute("aria-expanded", String(willOpen));
    });
  });

  document.querySelectorAll(".mark-notifications-read").forEach((button) => {
    button.addEventListener("click", () => {
      unread = [];
      persistUnread();
    });
  });

  document.querySelectorAll(".enable-desktop-alerts").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!("Notification" in window)) {
        showToast("Desktop notifications are not supported by this browser.", "error");
        return;
      }
      const permission = await Notification.requestPermission();
      renderMenus();
      showToast(permission === "granted"
        ? "Desktop alerts enabled."
        : "Desktop notification permission was not granted.",
      permission === "granted" ? "success" : "error");
    });
  });

  document.querySelectorAll(".enable-push-alerts").forEach((button) => {
    button.addEventListener("click", togglePushAlerts);
  });

  document.querySelectorAll(".toggle-alert-sound").forEach((button) => {
    button.addEventListener("click", async () => {
      soundEnabled = !soundEnabled;
      setStorage(soundKey, String(soundEnabled));
      if (soundEnabled && "AudioContext" in window) {
        audioContext = audioContext || new AudioContext();
        await audioContext.resume();
      }
      renderMenus();
      showToast(soundEnabled ? "Alert sound enabled." : "Alert sound disabled.");
      if (soundEnabled) playAlertSound();
    });
  });

  document.querySelectorAll(".save-alert-rules").forEach((button) => {
    button.addEventListener("click", async () => {
      const preferences = {
        slot_detected: true,
        booked: true,
        error: true,
        quiet_start: document.querySelector("#quiet-start").value || null,
        quiet_end: document.querySelector("#quiet-end").value || null,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "local",
      };
      document.querySelectorAll("[data-alert-rule]").forEach((input) => {
        preferences[input.dataset.alertRule] = input.checked;
      });
      button.disabled = true;
      try {
        const response = await fetch("/api/alerts/preferences", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(preferences),
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || `Save failed (${response.status})`);
        alertPreferences = payload;
        renderAlertPreferences();
        showToast("Smart alert rules saved.");
      } catch (error) {
        showToast(`Could not save alert rules: ${error.message}`, "error");
      } finally {
        button.disabled = false;
      }
    });
  });

  window.addEventListener("storage", (event) => {
    if (event.key === unreadKey) {
      unread = readStored(unreadKey, []);
      notifyUnreadChanged();
    }
  });

  window.profileNotifications = {
    showToast,
    getUnreadCount(profileId) {
      return unread.filter((event) => event.profile_id === profileId).length;
    },
    markProfileRead(profileId) {
      unread = unread.filter((event) => event.profile_id !== profileId);
      persistUnread();
    },
    removeProfile(profileId) {
      unread = unread.filter((event) => event.profile_id !== profileId);
      recent = recent.filter((event) => event.profile_id !== profileId);
      persistUnread();
    },
  };

  renderMenus();
  loadAlertPreferences();
  loadPushState();
  poll();
  setInterval(poll, 10000);
})();
