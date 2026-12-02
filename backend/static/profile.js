const profileId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean).pop() || "");
const applicantInfo = document.querySelector("#applicant-info");
const timeline = document.querySelector("#activity-timeline");
const timelineEmpty = document.querySelector("#timeline-empty");
let profile;
let latestEventId = 0;
let confirmHandler;
let renderedScreenshotIds = "";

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

function setStatus(status) {
  const badge = document.querySelector("#profile-status");
  badge.textContent = status;
  badge.className = `status-badge status-${status.toLowerCase()}`;
  document.querySelector("#start-profile").disabled =
    status === "RUNNING" || status === "BOOKED" || Boolean(profile.active_run_id);
  document.querySelector("#rehearse-profile").disabled =
    status === "RUNNING" || status === "BOOKED" || Boolean(profile.active_run_id);
  document.querySelector("#stop-profile").disabled =
    status !== "RUNNING" && !profile.active_run_id;
  document.querySelector("#delete-profile").disabled =
    status === "RUNNING" || Boolean(profile.active_run_id);
}

function renderProfile() {
  document.querySelector("#profile-name").textContent = `${profile.first_name} ${profile.surname}`.trim();
  document.querySelector("#profile-city").textContent = profile.city;
  document.querySelector("#profile-id").textContent = profile.id;
  document.title = `${profile.first_name} ${profile.surname} · Profile`;
  setStatus(profile.status);
  renderScreenshots();
  applicantInfo.replaceChildren();

  const fields = [
    ["First name", profile.first_name],
    ["Surname", profile.surname],
    ["Date of birth", profile.dob],
    ["Phone", profile.phone],
    ["Email", profile.email],
    ["Visa application number", profile.visa_app_no],
    ["City / embassy", profile.city],
    ["Service match", profile.service_match],
    ["Note text", profile.note_text],
  ];

  for (const [label, value] of fields) {
    const row = document.createElement("div");
    row.className = "info-row";
    const content = document.createElement("div");
    content.className = "info-copy";
    const heading = document.createElement("strong");
    heading.textContent = label;
    const text = document.createElement("span");
    text.textContent = value || "Not set";
    const copy = document.createElement("button");
    copy.className = "copy-button";
    copy.type = "button";
    copy.textContent = "Copy";
    copy.setAttribute("aria-label", `Copy ${label}`);
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(value || "");
        showToast("Copied to clipboard.");
      } catch {
        showToast("Clipboard access was denied by the browser.", "error");
      }
    });
    content.append(heading, text);
    row.append(content, copy);
    applicantInfo.append(row);
  }
}

function formatTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString();
}

function renderScreenshots() {
  const screenshots = profile.screenshots || [];
  const grid = document.querySelector("#screenshot-grid");
  const empty = document.querySelector("#screenshot-empty");
  document.querySelector("#screenshot-count").textContent =
    `${screenshots.length} capture${screenshots.length === 1 ? "" : "s"}`;
  empty.hidden = screenshots.length > 0;

  const ids = screenshots.map((shot) => shot.id).join(",");
  if (ids === renderedScreenshotIds) return;
  renderedScreenshotIds = ids;
  grid.replaceChildren();

  for (const shot of screenshots) {
    const card = document.createElement("button");
    card.className = "screenshot-card";
    card.type = "button";
    const image = document.createElement("img");
    image.className = "screenshot-thumbnail";
    image.src = shot.image_url;
    image.alt = `${shot.stage} screenshot`;
    image.loading = "lazy";

    const content = document.createElement("span");
    content.className = "screenshot-card-content";
    const stage = document.createElement("strong");
    stage.className = "screenshot-stage";
    stage.textContent = shot.stage.replaceAll("_", " ");
    const caption = document.createElement("span");
    caption.className = "screenshot-caption";
    caption.textContent = shot.caption || "No caption";
    const createdAt = document.createElement("time");
    createdAt.dateTime = shot.created_at;
    createdAt.textContent = formatTime(shot.created_at);
    content.append(stage, caption, createdAt);
    card.append(image, content);
    card.addEventListener("click", () => openScreenshot(shot));
    grid.append(card);
  }
}

function openScreenshot(shot) {
  document.querySelector("#screenshot-title").textContent = shot.stage.replaceAll("_", " ");
  document.querySelector("#screenshot-caption").textContent = shot.caption || "No caption";
  const createdAt = document.querySelector("#screenshot-created-at");
  createdAt.dateTime = shot.created_at;
  createdAt.textContent = formatTime(shot.created_at);

  const image = document.querySelector("#screenshot-preview-image");
  image.src = shot.image_url;
  image.alt = `${shot.stage} screenshot`;

  const download = document.querySelector("#screenshot-download");
  download.href = shot.image_url;
  download.download = shot.image_url.split("/").pop() || "screenshot.png";
  document.querySelector("#screenshot-dialog").showModal();
}

function addTimelineEvent(event) {
  const item = document.createElement("li");
  item.className = "activity-item";
  const dot = document.createElement("span");
  dot.className = `activity-dot event-${event.event_type.toLowerCase()}`;
  dot.setAttribute("aria-hidden", "true");
  const body = document.createElement("div");
  body.className = "activity-body";
  const heading = document.createElement("strong");
  heading.textContent = event.event_type.replaceAll("_", " ");
  const message = document.createElement("p");
  message.textContent = event.message;
  const time = document.createElement("time");
  time.dateTime = event.created_at;
  time.textContent = formatTime(event.created_at);
  body.append(heading, message, time);
  item.append(dot, body);
  timeline.prepend(item);
  timelineEmpty.hidden = true;
}

async function refreshProfile() {
  try {
    profile = await api(`/api/profiles/${encodeURIComponent(profileId)}`);
    renderProfile();
    document.querySelector("#detail-error").hidden = true;
  } catch (error) {
    const errorBanner = document.querySelector("#detail-error");
    errorBanner.textContent = `Could not load profile: ${error.message}`;
    errorBanner.hidden = false;
  }
}

async function refreshTimeline() {
  try {
    const events = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/notifications?after_id=${latestEventId}`,
    );
    for (const event of events) {
      latestEventId = Math.max(latestEventId, event.id);
      addTimelineEvent(event);
    }
    if (window.profileNotifications.getUnreadCount(profileId)) {
      window.profileNotifications.markProfileRead(profileId);
    }
  } catch (error) {
    console.error("Could not load profile activity:", error);
  }
}

async function runAction(action, rehearsal = false) {
  const suffix = rehearsal ? "?rehearsal=true" : "";
  const path = `/api/${action}/${encodeURIComponent(profile.id)}${suffix}`;
  try {
    await api(path, { method: "POST" });
    const message = rehearsal
      ? "Rehearsal started."
      : action === "start"
        ? "Bot started."
        : "Bot stop requested.";
    showToast(message);
    await refreshProfile();
  } catch (error) {
    showToast(`Could not ${action} profile: ${error.message}`, "error");
  }
}

async function startProfile(rehearsal = false) {
  if (!profile) return;
  const confirmed = await confirmAction({
    title: rehearsal
      ? `Run a rehearsal for ${profile.first_name} ${profile.surname}?`
      : `Start live monitoring for ${profile.first_name} ${profile.surname}?`,
    message: rehearsal
      ? "This sends this profile's details to the appointment site and captures screenshots, then stops before the final CAPTCHA. It will not submit a booking."
      : "This dispatches a live workflow. Please verify the profile details before continuing.",
    checklist: [
      ["Embassy / city", profile.city],
      ["Application number", profile.visa_app_no],
      ["Note text", profile.note_text],
    ],
    acceptText: rehearsal ? "Start rehearsal" : "Start live monitoring",
  });
  if (confirmed) await runAction("start", rehearsal);
}

async function deleteProfile() {
  if (!profile) return;
  const confirmed = await confirmAction({
    title: "Confirm delete profile?",
    message: `Delete ${profile.first_name} ${profile.surname} (${profile.id})? Its activity history will also be removed.`,
    acceptText: "Delete profile",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/profiles/${encodeURIComponent(profile.id)}`, { method: "DELETE" });
    window.profileNotifications.removeProfile(profile.id);
    window.location.href = "/";
  } catch (error) {
    showToast(`Could not delete profile: ${error.message}`, "error");
  }
}

document.querySelector("#start-profile").addEventListener("click", startProfile);
document.querySelector("#rehearse-profile").addEventListener("click", () => startProfile(true));
document.querySelector("#stop-profile").addEventListener("click", () => runAction("stop"));
document.querySelector("#edit-profile").addEventListener("click", () => {
  window.location.href = `/?edit=${encodeURIComponent(profileId)}`;
});
document.querySelector("#delete-profile").addEventListener("click", deleteProfile);
document.querySelector("#confirm-close").addEventListener("click", () => closeConfirmation(false));
document.querySelector("#confirm-cancel").addEventListener("click", () => closeConfirmation(false));
document.querySelector("#confirm-accept").addEventListener("click", () => closeConfirmation(true));
document.querySelector("#confirm-dialog").addEventListener("cancel", () => {
  if (confirmHandler) {
    confirmHandler(false);
    confirmHandler = null;
  }
});
document.querySelector("#close-screenshot").addEventListener("click", () => {
  document.querySelector("#screenshot-dialog").close();
});

refreshProfile();
refreshTimeline();
setInterval(refreshProfile, 15000);
setInterval(refreshTimeline, 10000);
