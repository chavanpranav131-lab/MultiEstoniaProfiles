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

function renderProfiles() {
  profileList.replaceChildren();
  document.querySelector("#empty-state").hidden = profiles.length > 0;
  document.querySelector("#total-count").textContent = profiles.length;
  document.querySelector("#running-count").textContent =
    profiles.filter((profile) => profile.status === "RUNNING").length;
  document.querySelector("#attention-count").textContent =
    profiles.filter((profile) => profile.status === "ERROR").length;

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
    card.querySelector(".profile-last-activity").textContent = profile.last_activity_at
      ? `Last activity: ${new Date(profile.last_activity_at).toLocaleString()}`
      : "No recorded activity yet";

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
  renderOperations();
}

function renderOperations() {
  const container = document.querySelector("#operations-list");
  container.replaceChildren();
  document.querySelector("#board-updated").textContent =
    `Updated ${new Date().toLocaleTimeString()}`;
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
    const runLabel = profile.active_run_id ? ` · Run ${profile.active_run_id}` : "";
    state.textContent = `${profile.status}${runLabel}`;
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

function svgElement(name, attributes = {}) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}

async function refreshAvailabilityHistory() {
  const days = document.querySelector("#history-days").value;
  const chart = document.querySelector("#availability-chart");
  const empty = document.querySelector("#availability-empty");
  try {
    const result = await api(`/api/availability/history?days=${encodeURIComponent(days)}`);
    chart.replaceChildren();
    if (!result.observations.length) {
      empty.hidden = false;
      return;
    }
    empty.hidden = true;
    const width = 800;
    const height = 220;
    const padding = { top: 16, right: 24, bottom: 30, left: 36 };
    const innerWidth = width - padding.left - padding.right;
    const innerHeight = height - padding.top - padding.bottom;
    const cities = new Map();
    for (const row of result.observations) {
      if (!cities.has(row.city)) cities.set(row.city, []);
      cities.get(row.city).push(row);
    }
    const allDays = [...new Set(result.observations.map((row) => row.date))].sort();
    const maxValue = Math.max(1, ...result.observations.map((row) => row.available_checks));
    const svg = svgElement("svg", {
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": `Available appointment observations across ${days} days`,
    });
    for (let tick = 0; tick <= 4; tick += 1) {
      const y = padding.top + innerHeight * tick / 4;
      svg.append(svgElement("line", {
        x1: padding.left, y1: y, x2: width - padding.right, y2: y, class: "chart-axis",
      }));
      const label = svgElement("text", {
        x: padding.left - 8, y: y + 4, class: "chart-label", "text-anchor": "end",
      });
      label.textContent = String(Math.round(maxValue * (4 - tick) / 4));
      svg.append(label);
    }
    const colors = ["#4059db", "#16835d", "#b64c59", "#8b5fc0"];
    [...cities.entries()].forEach(([city, rows], cityIndex) => {
      const points = rows.map((row) => {
        const x = padding.left + (allDays.length < 2 ? innerWidth / 2 :
          allDays.indexOf(row.date) / (allDays.length - 1) * innerWidth);
        const y = padding.top + innerHeight -
          row.available_checks / maxValue * innerHeight;
        return { x, y, row };
      });
      const line = svgElement("polyline", {
        points: points.map((point) => `${point.x},${point.y}`).join(" "),
        class: "chart-line",
        stroke: colors[cityIndex % colors.length],
      });
      svg.append(line);
      for (const point of points) {
        const marker = svgElement("circle", {
          cx: point.x, cy: point.y, r: 4, class: "chart-point",
          stroke: colors[cityIndex % colors.length],
        });
        const title = svgElement("title");
        title.textContent =
          `${point.row.date} · ${city}: ${point.row.available_checks} available checks, ${point.row.checks} total checks · ${point.row.services.join(", ") || "No options"}`;
        marker.append(title);
        svg.append(marker);
      }
    });
    for (const index of [0, Math.floor((allDays.length - 1) / 2), allDays.length - 1]) {
      const day = allDays[index];
      if (!day) continue;
      const label = svgElement("text", {
        x: padding.left + (allDays.length < 2 ? innerWidth / 2 :
          index / (allDays.length - 1) * innerWidth),
        y: height - 7,
        class: "chart-label",
        "text-anchor": index === 0 ? "start" : index === allDays.length - 1 ? "end" : "middle",
      });
      label.textContent = day;
      svg.append(label);
    }
    const legend = document.createElement("div");
    legend.className = "chart-legend";
    [...cities.keys()].forEach((city, index) => {
      const entry = document.createElement("span");
      const color = document.createElement("i");
      color.style.background = colors[index % colors.length];
      entry.append(color, document.createTextNode(city));
      legend.append(entry);
    });
    chart.append(svg, legend);
  } catch (error) {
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
document.querySelector("#refresh").addEventListener("click", refreshProfiles);
document.querySelector("#history-days").addEventListener("change", refreshAvailabilityHistory);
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
setInterval(refreshProfiles, 10000);
setInterval(refreshAvailabilityHistory, 60000);
