const profileId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean).pop() || "");
const applicantInfo = document.querySelector("#applicant-info");
const timeline = document.querySelector("#activity-timeline");
const timelineEmpty = document.querySelector("#timeline-empty");
let profile;
let latestEventId = 0;
let confirmHandler;
let renderedScreenshotIds = "";
let selectedRun;
let replayTimer;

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
  renderReadiness(profile.readiness);
  document.querySelector("#download-report").href =
    `/api/profiles/${encodeURIComponent(profile.id)}/report`;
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

function renderReadiness(readiness) {
  if (!readiness) return;
  document.querySelector("#readiness-score").textContent = `${readiness.score}%`;
  const meter = document.querySelector("#readiness-meter-fill");
  meter.style.width = `${readiness.score}%`;
  meter.classList.toggle("is-ready", readiness.ready);
  const list = document.querySelector("#readiness-checks");
  list.replaceChildren();
  for (const check of readiness.checks) {
    const item = document.createElement("li");
    item.classList.toggle("is-passed", check.passed);
    item.textContent = `${check.label}: ${check.message}`;
    list.append(item);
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

function setReplayPosition(index) {
  if (!selectedRun || !selectedRun.events.length) return;
  const safeIndex = Math.max(0, Math.min(index, selectedRun.events.length - 1));
  const slider = document.querySelector("#replay-position");
  slider.value = safeIndex;
  document.querySelector("#replay-event").textContent =
    `${formatTime(selectedRun.events[safeIndex].created_at)} · ` +
    `${selectedRun.events[safeIndex].event_type.replaceAll("_", " ")}: ` +
    selectedRun.events[safeIndex].message;
  document.querySelectorAll("#replay-timeline li").forEach((item, itemIndex) => {
    item.classList.toggle("is-active", itemIndex === safeIndex);
  });
}

function renderSelectedRun() {
  const selector = document.querySelector("#run-selector");
  selectedRun = window.profileRuns?.find((run) => run.run_id === selector.value);
  const slider = document.querySelector("#replay-position");
  const play = document.querySelector("#replay-play");
  const pause = document.querySelector("#replay-pause");
  const timelineList = document.querySelector("#replay-timeline");
  timelineList.replaceChildren();
  clearInterval(replayTimer);
  replayTimer = null;
  if (!selectedRun || !selectedRun.events.length) {
    slider.disabled = true;
    play.disabled = true;
    pause.disabled = true;
    document.querySelector("#replay-event").textContent =
      selectedRun ? "No events were recorded for this run." : "Run events will appear here.";
    return;
  }

  slider.disabled = false;
  play.disabled = false;
  pause.disabled = false;
  slider.max = selectedRun.events.length - 1;
  for (const event of selectedRun.events) {
    const item = document.createElement("li");
    item.textContent =
      `${formatTime(event.created_at)} · ${event.event_type.replaceAll("_", " ")}: ${event.message}`;
    timelineList.append(item);
  }
  setReplayPosition(0);
}

async function refreshRuns() {
  try {
    const runs = await api(`/api/profiles/${encodeURIComponent(profileId)}/runs`);
    const selector = document.querySelector("#run-selector");
    const previous = selector.value;
    selector.replaceChildren();
    window.profileRuns = runs;
    if (!runs.length) {
      selector.add(new Option("No runs recorded", ""));
      selector.disabled = true;
      renderSelectedRun();
      return;
    }
    selector.disabled = false;
    for (const run of runs) {
      const option = new Option(
        `${run.status} · ${formatTime(run.started_at)} · ${run.run_id}`,
        run.run_id,
      );
      selector.add(option);
    }
    selector.value = runs.some((run) => run.run_id === previous)
      ? previous
      : runs[0].run_id;
    renderSelectedRun();
  } catch (error) {
    console.error("Could not load run replay:", error);
  }
}

async function runAction(action) {
  const path = `/api/${action}/${encodeURIComponent(profile.id)}`;
  try {
    await api(path, { method: "POST" });
    const message = action === "start" ? "Bot started." : "Bot stop requested.";
    showToast(message);
    await refreshProfile();
  } catch (error) {
    showToast(`Could not ${action} profile: ${error.message}`, "error");
  }
}

async function startProfile() {
  if (!profile) return;
  if (!profile.readiness?.ready) {
    showToast("Resolve the booking-readiness checks before starting.", "error");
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
  if (confirmed) await runAction("start");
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
document.querySelector("#run-selector").addEventListener("change", renderSelectedRun);
document.querySelector("#replay-position").addEventListener("input", (event) => {
  setReplayPosition(Number(event.target.value));
});
document.querySelector("#replay-play").addEventListener("click", () => {
  if (!selectedRun?.events.length || replayTimer) return;
  let position = Number(document.querySelector("#replay-position").value);
  if (position >= selectedRun.events.length - 1) position = -1;
  replayTimer = setInterval(() => {
    position += 1;
    setReplayPosition(position);
    if (position >= selectedRun.events.length - 1) {
      clearInterval(replayTimer);
      replayTimer = null;
    }
  }, 1200);
});
document.querySelector("#replay-pause").addEventListener("click", () => {
  clearInterval(replayTimer);
  replayTimer = null;
});
document.querySelector("#close-screenshot").addEventListener("click", () => {
  document.querySelector("#screenshot-dialog").close();
});

refreshProfile();
refreshTimeline();
refreshRuns();
setInterval(refreshProfile, 15000);
setInterval(refreshTimeline, 10000);
setInterval(refreshRuns, 30000);
