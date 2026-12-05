const profileList = document.querySelector("#profile-list");
const profileTemplate = document.querySelector("#profile-template");
const profileDialog = document.querySelector("#profile-dialog");
const profileForm = document.querySelector("#profile-form");
const saveButton = document.querySelector("#save-profile");
const formError = document.querySelector("#form-error");
const noteText = document.querySelector("#note-text");
const noteCount = document.querySelector("#note-count");
let profiles = [];
let editingId = null;
let confirmHandler;
let availabilityRequestId = 0;
let sseRefreshTimer = null;

function parseDateValue(value) {
  if (value instanceof Date) return value;
  if (!value) return new Date(NaN);
  const str = String(value);
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(str) ? str : `${str}Z`;
  return new Date(normalized);
}

function formatDateTime12h(value) {
  const date = parseDateValue(value);
  if (Number.isNaN(date.getTime())) return "Time unavailable";
  return date.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
}

function formatTime12h(value) {
  const date = parseDateValue(value);
  if (Number.isNaN(date.getTime())) return "Time unavailable";
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  const payload = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(payload?.detail || `Request failed (${response.status})`);
  return payload;
}

function showToast(message, type = "success") {
  window.profileNotifications.showToast(message, type);
}

function confirmAction({ title, message, checklist = [], acceptText = "Confirm", danger = false }) {
  const dialog = document.querySelector("#confirm-dialog");
  const list = document.querySelector("#confirm-checklist");
  document.querySelector("#confirm-title").textContent = title;
  document.querySelector("#confirm-message").textContent = message;
  document.querySelector("#confirm-accept").textContent = acceptText;
  document.querySelector("#confirm-accept").classList.toggle("confirm-danger", danger);
  list.replaceChildren();
  list.hidden = checklist.length === 0;
  for (const [label, value] of checklist) {
    const item = document.createElement("li");
    const heading = document.createElement("strong");
    const text = document.createElement("span");
    heading.textContent = label;
    text.textContent = value || "Not set";
    item.append(heading, text);
    list.append(item);
  }

  return new Promise((resolve) => {
    confirmHandler = resolve;
    dialog.showModal();
  });
}

function closeConfirmation(accepted) {
  const dialog = document.querySelector("#confirm-dialog");
  if (!dialog.open) return;
  dialog.close();
  if (confirmHandler) {
    confirmHandler(accepted);
    confirmHandler = null;
  }
}

function formatStageLabel(stage) {
  if (!stage || stage === "IDLE") return "Idle";
  return stage.replaceAll("_", " ");
}

function formatDuration(seconds, ongoing = false) {
  if (!seconds || seconds < 60) {
    return ongoing ? "< 1 min (ongoing)" : "< 1 min";
  }
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const parts = [];
  if (days) parts.push(`${days}d`);
  if (hours) parts.push(`${hours}h`);
  if (minutes || !parts.length) parts.push(`${minutes}m`);
  return ongoing ? `${parts.join(" ")} (ongoing)` : parts.join(" ");
}

function renderProfiles() {
  profileList.replaceChildren();
  document.querySelector("#empty-state").hidden = profiles.length > 0;
  document.querySelector("#total-count").textContent = profiles.length;
  const runningProfiles = profiles.filter((profile) => profile.status === "RUNNING");
  const armedProfiles = runningProfiles.filter((profile) => profile.captcha_armed);
  document.querySelector("#running-count").textContent = runningProfiles.length;
  document.querySelector("#armed-count").textContent = armedProfiles.length;
  document.querySelector("#attention-count").textContent =
    profiles.filter((profile) => profile.status === "ERROR").length;

  const readyToStart = profiles.filter(
    (p) => p.status !== "RUNNING" && p.status !== "BOOKED" && !p.active_run_id && p.readiness?.ready,
  );
  const startAllBtn = document.querySelector("#start-all-ready");
  const stopAllBtn = document.querySelector("#stop-all-running");
  if (startAllBtn) startAllBtn.disabled = readyToStart.length === 0;
  if (stopAllBtn) stopAllBtn.disabled = runningProfiles.length === 0;

  for (const profile of profiles) {
    const card = profileTemplate.content.firstElementChild.cloneNode(true);
    const fullName = `${profile.first_name} ${profile.surname}`.trim();
    const badge = card.querySelector(".status-badge");
    const nameLink = card.querySelector(".person-name");
    nameLink.textContent = fullName;
    nameLink.href = `/profile/${encodeURIComponent(profile.id)}`;
    card.querySelector(".avatar").textContent =
      `${profile.first_name[0] || ""}${profile.surname[0] || ""}`.toUpperCase();
    card.querySelector(".profile-id-label").textContent = profile.id;
    card.querySelector(".profile-city").textContent = profile.city;
    card.querySelector(".profile-application").textContent = profile.visa_app_no;
    badge.textContent = profile.status;
    badge.classList.add(`status-${profile.status.toLowerCase()}`);

    const roleBadge = card.querySelector(".coordination-badge");
    const monitorRole = profile.status === "RUNNING" ? profile.monitor_role : null;
    roleBadge.hidden = !monitorRole;
    roleBadge.textContent = monitorRole || "";
    roleBadge.classList.toggle("role-master", monitorRole === "MASTER");
    roleBadge.classList.toggle("role-follower", monitorRole === "FOLLOWER");

    const telemetryStrip = card.querySelector(".telemetry-strip");
    if (profile.status === "RUNNING") {
      telemetryStrip.hidden = false;
      const stagePill = card.querySelector(".telemetry-stage");
      stagePill.textContent = formatStageLabel(profile.current_stage);
      const captchaPill = card.querySelector(".telemetry-captcha");
      captchaPill.hidden = false;
      captchaPill.textContent = profile.captcha_armed ? "CAPTCHA ARMED" : "Solving CAPTCHA";
      captchaPill.classList.toggle("is-armed", Boolean(profile.captcha_armed));
      const pollPill = card.querySelector(".telemetry-poll");
      if (typeof profile.poll_ms === "number" && profile.poll_ms > 0) {
        pollPill.hidden = false;
        pollPill.textContent = `${profile.poll_ms}ms poll`;
      } else {
        pollPill.hidden = true;
      }
    } else {
      telemetryStrip.hidden = true;
    }

    const readiness = profile.readiness;
    const readinessPercent = card.querySelector(".readiness-score");
    readinessPercent.textContent = `${readiness.score}%`;
    const meter = card.querySelector(".readiness-meter span");
    meter.style.width = `${readiness.score}%`;
    meter.classList.toggle("is-ready", readiness.ready);
    const issueCount = readiness.checks.filter((check) => !check.passed).length;
    card.querySelector(".readiness-caption").textContent = issueCount
      ? `${issueCount} readiness check${issueCount === 1 ? "" : "s"} need attention`
      : "Ready to start";

    const heartbeatText = profile.last_heartbeat_at
      ? `Heartbeat: ${formatTime12h(profile.last_heartbeat_at)}`
      : null;
    const activityText = profile.last_activity_at
      ? `Last activity: ${formatDateTime12h(profile.last_activity_at)}`
      : "No recorded activity yet";
    card.querySelector(".profile-last-activity").textContent =
      profile.status === "RUNNING" && heartbeatText ? `${heartbeatText} · ${activityText}` : activityText;

    const unreadCount = window.profileNotifications.getUnreadCount(profile.id);
    const alertBadge = card.querySelector(".card-alert-count");
    if (unreadCount) {
      alertBadge.textContent = `${unreadCount} unread alert${unreadCount === 1 ? "" : "s"}`;
      alertBadge.hidden = false;
    }

    card.querySelector('[data-action="start"]').disabled =
      profile.status === "RUNNING" || profile.status === "BOOKED" ||
      Boolean(profile.active_run_id) || !readiness.ready;
    if (!readiness.ready) {
      card.querySelector('[data-action="start"]').title = "Fix readiness checks before starting";
    }
    card.querySelector('[data-action="stop"]').disabled =
      profile.status !== "RUNNING" && !profile.active_run_id;
    card.querySelector('[data-action="delete"]').disabled =
      profile.status === "RUNNING" || Boolean(profile.active_run_id);
    card.querySelector('[data-action="start"]').addEventListener("click", () => startProfile(profile));
    card.querySelector('[data-action="stop"]').addEventListener("click", () => runAction(profile, "stop"));
    card.querySelector('[data-action="edit"]').addEventListener("click", () => openDialog(profile));
    card.querySelector('[data-action="delete"]').addEventListener("click", () => deleteProfile(profile));
    profileList.append(card);
  }
  syncAvailabilityFilterOptions();
  renderOperations();
}

function syncAvailabilityFilterOptions() {
  const profileSelect = document.querySelector("#history-profile");
  const citySelect = document.querySelector("#history-city");
  const previousProfile = profileSelect.value;
  const previousCity = citySelect.value;
  const profileOptions = profiles.map((profile) => [
    profile.id,
    `${profile.first_name} ${profile.surname}`.trim() + ` · ${profile.id}`,
  ]);
  const cityOptions = [...new Set(profiles.map((profile) => profile.city))].sort();
  profileSelect.replaceChildren(new Option("All applicants", ""));
  for (const [value, label] of profileOptions) profileSelect.add(new Option(label, value));
  citySelect.replaceChildren(new Option("All cities", ""));
  for (const city of cityOptions) citySelect.add(new Option(city, city));
  if (profileOptions.some(([value]) => value === previousProfile)) {
    profileSelect.value = previousProfile;
  }
  if (cityOptions.includes(previousCity)) citySelect.value = previousCity;
  if ((previousProfile && profileSelect.value !== previousProfile) ||
      (previousCity && citySelect.value !== previousCity)) {
    refreshAvailabilityHistory();
  }
}

function renderOperations() {
  const container = document.querySelector("#operations-list");
  container.replaceChildren();
  document.querySelector("#board-updated").textContent =
    `Updated ${formatTime12h(new Date())}`;
  if (!profiles.length) {
    const empty = document.createElement("p");
    empty.className = "timeline-empty";
    empty.textContent = "Add a profile to see live run status here.";
    container.append(empty);
    return;
  }

  for (const profile of profiles) {
    const item = document.createElement("article");
    item.className = "operation-item";
    const indicator = document.createElement("span");
    indicator.className = "operation-indicator";
    if (profile.status === "RUNNING") indicator.classList.add("is-running");
    if (profile.status === "ERROR") indicator.classList.add("is-error");
    const details = document.createElement("div");
    details.className = "operation-copy";
    const name = document.createElement("strong");
    name.textContent = `${profile.first_name} ${profile.surname}`.trim();
    const state = document.createElement("span");
    const stagePart = profile.status === "RUNNING" && profile.current_stage
      ? ` · ${formatStageLabel(profile.current_stage)}`
      : "";
    const armedPart = profile.status === "RUNNING" && profile.captcha_armed ? " · ARMED" : "";
    const pollPart = profile.status === "RUNNING" && profile.poll_ms ? ` · ${profile.poll_ms}ms` : "";
    state.textContent = `${profile.status}${stagePart}${armedPart}${pollPart}`;
    const link = document.createElement("a");
    link.className = "operation-open";
    link.href = `/profile/${encodeURIComponent(profile.id)}`;
    link.textContent = "Open";
    details.append(name, state);
    item.append(indicator, details, link);
    container.append(item);
  }
}

async function refreshProfiles() {
  try {
    profiles = await api("/api/profiles");
    renderProfiles();
    const editId = new URLSearchParams(window.location.search).get("edit");
    if (editId && !window.editQueryHandled) {
      window.editQueryHandled = true;
      const profile = profiles.find((item) => item.id === editId);
      if (profile) openDialog(profile);
    }
  } catch (error) {
    showToast(`Could not load profiles: ${error.message}`, "error");
  }
}

function connectEventStream() {
  const sseBadge = document.querySelector("#sse-status");
  if (!window.EventSource) {
    if (sseBadge) sseBadge.textContent = "Polling";
    return;
  }
  const source = new EventSource("/api/events/stream");
  source.addEventListener("connected", () => {
    if (sseBadge) {
      sseBadge.textContent = "Live SSE";
      sseBadge.classList.add("is-connected");
      sseBadge.classList.remove("is-disconnected");
    }
  });
  source.addEventListener("profile_update", () => {
    clearTimeout(sseRefreshTimer);
    sseRefreshTimer = setTimeout(refreshProfiles, 200);
  });
  source.onerror = () => {
    if (sseBadge) {
      sseBadge.textContent = "Reconnecting…";
      sseBadge.classList.remove("is-connected");
      sseBadge.classList.add("is-disconnected");
    }
  };
}

async function refreshAvailabilityHistory() {
  const days = document.querySelector("#history-days").value;
  const empty = document.querySelector("#availability-empty");
  const recordsBody = document.querySelector("#history-records");
  const requestId = ++availabilityRequestId;

  try {
    const params = new URLSearchParams({ days });
    const profileId = document.querySelector("#history-profile").value;
    const city = document.querySelector("#history-city").value;
    if (profileId) params.set("profile_id", profileId);
    if (city) params.set("city", city);
    const result = await api(`/api/availability/history?${params}`);
    if (requestId !== availabilityRequestId) return;

    const windows = result.windows || [];
    recordsBody.replaceChildren();

    for (const win of windows) {
      const row = document.createElement("tr");

      const cityCell = document.createElement("td");
      cityCell.textContent = win.city;

      const serviceCell = document.createElement("td");
      const serviceTitle = document.createElement("strong");
      serviceTitle.className = "history-available";
      serviceTitle.textContent = win.matched_service || win.service_match;
      serviceCell.append(serviceTitle);

      const fromCell = document.createElement("td");
      const fromTime = document.createElement("time");
      fromTime.dateTime = win.start_at;
      fromTime.title = `UTC: ${win.start_at}`;
      fromTime.textContent = formatDateTime12h(win.start_at);
      fromCell.append(fromTime);

      const untilCell = document.createElement("td");
      if (win.ongoing) {
        const liveLabel = document.createElement("strong");
        liveLabel.className = "history-available";
        liveLabel.textContent = "Available now";
        untilCell.append(liveLabel);
      } else {
        const untilTime = document.createElement("time");
        untilTime.dateTime = win.end_at;
        untilTime.title = `UTC: ${win.end_at}`;
        untilTime.textContent = formatDateTime12h(win.end_at);
        untilCell.append(untilTime);
      }

      const durationCell = document.createElement("td");
      durationCell.textContent = formatDuration(win.duration_seconds, win.ongoing);

      row.append(cityCell, serviceCell, fromCell, untilCell, durationCell);
      recordsBody.append(row);
    }

    document.querySelector("#history-count").textContent =
      result.total_windows
        ? `${result.total_windows} availability window${result.total_windows === 1 ? "" : "s"}`
        : "No availability windows";
    document.querySelector("#history-timezone").textContent =
      `Times shown in ${Intl.DateTimeFormat().resolvedOptions().timeZone || "local time"} (12-hour AM/PM)`;
    empty.hidden = windows.length > 0;
  } catch (error) {
    if (requestId !== availabilityRequestId) return;
    empty.hidden = false;
    empty.textContent = `Could not load availability history: ${error.message}`;
  }
}

function openDialog(profile = null) {
  editingId = profile?.id || null;
  profileForm.reset();
  formError.hidden = true;
  document.querySelector("#dialog-title").textContent = profile ? "Edit profile" : "Add profile";
  document.querySelector("#profile-id").readOnly = Boolean(profile);

  if (profile) {
    for (const [key, value] of Object.entries(profile)) {
      const field = profileForm.elements.namedItem(key);
      if (field && typeof value === "string") field.value = value;
    }
  } else {
    profileForm.elements.namedItem("city").value = "New Delhi";
    profileForm.elements.namedItem("service_match").value = "Long-stay";
    profileForm.elements.namedItem("note_text").value = "Long-stay visa (D-visa) application";
  }

  updateNoteCount();
  profileDialog.showModal();
  if (!profile) profileForm.elements.namedItem("id").focus();
}

function updateNoteCount() {
  noteCount.textContent = noteText.value.length;
  noteCount.closest(".counter").classList.toggle("counter-warning", noteText.value.length >= 240);
}

async function saveProfile(event) {
  event.preventDefault();
  formError.hidden = true;
  if (noteText.value.length > 250) {
    formError.textContent = "Note text must be 250 characters or fewer.";
    formError.hidden = false;
    noteText.focus();
    return;
  }
  if (!profileForm.reportValidity()) return;

  saveButton.disabled = true;
  saveButton.textContent = "Saving…";
  const data = Object.fromEntries(new FormData(profileForm).entries());
  if (editingId) data.id = editingId;

  try {
    await api("/api/profiles", { method: "POST", body: JSON.stringify(data) });
    profileDialog.close();
    showToast("Profile saved.");
    await refreshProfiles();
  } catch (error) {
    formError.textContent = error.message;
    formError.hidden = false;
    showToast(`Could not save profile: ${error.message}`, "error");
  } finally {
    saveButton.disabled = false;
    saveButton.textContent = "Save profile";
  }
}

async function startProfile(profile) {
  const failedChecks = profile.readiness.checks.filter((check) => !check.passed);
  if (failedChecks.length) {
    showToast(`Cannot start: fix ${failedChecks.map((check) => check.label).join(", ")} first.`, "error");
    return;
  }
  const confirmed = await confirmAction({
    title: `Start live monitoring for ${profile.first_name} ${profile.surname}?`,
    message: "This dispatches a live workflow. Please verify the profile details before continuing.",
    checklist: [
      ["Embassy / city", profile.city],
      ["Application number", profile.visa_app_no],
      ["Note text", profile.note_text],
    ],
    acceptText: "Start live monitoring",
  });
  if (confirmed) await runAction(profile, "start");
}

async function startAllReady() {
  const targets = profiles.filter(
    (p) => p.status !== "RUNNING" && p.status !== "BOOKED" && !p.active_run_id && p.readiness?.ready,
  );
  if (!targets.length) return;
  const confirmed = await confirmAction({
    title: `Start ${targets.length} ready profile${targets.length === 1 ? "" : "s"}?`,
    message: "This dispatches live workflows in parallel for all ready profiles.",
    checklist: targets.map((p) => [p.id, `${p.first_name} ${p.surname} · ${p.city}`]),
    acceptText: `Start ${targets.length} profile${targets.length === 1 ? "" : "s"}`,
  });
  if (!confirmed) return;
  for (const profile of targets) {
    try {
      await api(`/api/start/${encodeURIComponent(profile.id)}`, { method: "POST" });
    } catch (error) {
      showToast(`Could not start ${profile.id}: ${error.message}`, "error");
    }
  }
  showToast(`Dispatched ${targets.length} profile${targets.length === 1 ? "" : "s"}.`);
  await refreshProfiles();
}

async function stopAllRunning() {
  const targets = profiles.filter((p) => p.status === "RUNNING" || Boolean(p.active_run_id));
  if (!targets.length) return;
  const confirmed = await confirmAction({
    title: `Stop ${targets.length} running profile${targets.length === 1 ? "" : "s"}?`,
    message: "This cancels all active GitHub Actions runs immediately.",
    checklist: targets.map((p) => [p.id, `${p.first_name} ${p.surname}`]),
    acceptText: "Stop all",
    danger: true,
  });
  if (!confirmed) return;
  for (const profile of targets) {
    try {
      await api(`/api/stop/${encodeURIComponent(profile.id)}`, { method: "POST" });
    } catch (error) {
      showToast(`Could not stop ${profile.id}: ${error.message}`, "error");
    }
  }
  showToast(`Stopped ${targets.length} profile${targets.length === 1 ? "" : "s"}.`);
  await refreshProfiles();
}

async function runAction(profile, action) {
  const verb = action === "start" ? "start" : "stop";
  const path = `/api/${verb}/${encodeURIComponent(profile.id)}`;
  try {
    await api(path, { method: "POST" });
    const message = action === "start" ? "Bot started." : "Bot stop requested.";
    showToast(message);
    await refreshProfiles();
  } catch (error) {
    showToast(`Could not ${verb} profile: ${error.message}`, "error");
  }
}

async function deleteProfile(profile) {
  const confirmed = await confirmAction({
    title: "Confirm delete profile?",
    message: `Delete ${profile.first_name} ${profile.surname} (${profile.id})? This also removes its activity history and cannot be undone.`,
    acceptText: "Delete profile",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/profiles/${encodeURIComponent(profile.id)}`, { method: "DELETE" });
    window.profileNotifications.removeProfile(profile.id);
    showToast("Profile deleted.");
    await refreshProfiles();
  } catch (error) {
    showToast(`Could not delete profile: ${error.message}`, "error");
  }
}

document.querySelector("#add-profile").addEventListener("click", () => openDialog());
document.querySelector("#empty-add-profile").addEventListener("click", () => openDialog());
document.querySelector("#start-all-ready").addEventListener("click", startAllReady);
document.querySelector("#stop-all-running").addEventListener("click", stopAllRunning);
document.querySelector("#refresh").addEventListener("click", refreshProfiles);
document.querySelector("#history-days").addEventListener("change", refreshAvailabilityHistory);
document.querySelector("#history-profile").addEventListener("change", refreshAvailabilityHistory);
document.querySelector("#history-city").addEventListener("change", refreshAvailabilityHistory);
document.querySelector("#close-dialog").addEventListener("click", () => profileDialog.close());
document.querySelector("#cancel-dialog").addEventListener("click", () => profileDialog.close());
document.querySelector("#confirm-close").addEventListener("click", () => closeConfirmation(false));
document.querySelector("#confirm-cancel").addEventListener("click", () => closeConfirmation(false));
document.querySelector("#confirm-accept").addEventListener("click", () => closeConfirmation(true));
document.querySelector("#confirm-dialog").addEventListener("cancel", () => {
  if (confirmHandler) {
    confirmHandler(false);
    confirmHandler = null;
  }
});
profileForm.addEventListener("submit", saveProfile);
noteText.addEventListener("input", updateNoteCount);
window.addEventListener("profile-notifications-updated", renderProfiles);
refreshProfiles();
refreshAvailabilityHistory();
connectEventStream();
setInterval(refreshProfiles, 15000);
setInterval(refreshAvailabilityHistory, 60000);