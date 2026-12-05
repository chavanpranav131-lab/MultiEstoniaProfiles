const profileId = decodeURIComponent(window.location.pathname.split("/").filter(Boolean).pop() || "");
const applicantInfo = document.querySelector("#applicant-info");
const timeline = document.querySelector("#activity-timeline");
const timelineEmpty = document.querySelector("#timeline-empty");
const timelineFilter = document.querySelector("#timeline-filter");
const timelineCount = document.querySelector("#timeline-count");
const timelineContent = document.querySelector("#activity-timeline-content");
const timelineToggle = document.querySelector("#toggle-activity-timeline");
const timelineClear = document.querySelector("#clear-activity-timeline");
let profile;
let latestEventId = 0;
let timelineRequestVersion = 0;
let confirmHandler;
let renderedScreenshotIds = "";
let activeScreenshot;
let selectedRun;
let replayTimer;
let lastRunsFingerprint = "";
let logsPollTimer = null;
let logsFetchInFlight = false;
let logsCompletedAt = 0;
let sseRefreshTimer = null;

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

function renderTelemetry() {
  const strip = document.querySelector("#profile-telemetry");
  if (!strip) return;
  if (profile.status !== "RUNNING") {
    strip.hidden = true;
    return;
  }
  strip.hidden = false;
  const stageEl = document.querySelector("#profile-stage");
  const captchaEl = document.querySelector("#profile-captcha-state");
  const pollEl = document.querySelector("#profile-poll-ms");
  const heartbeatEl = document.querySelector("#profile-heartbeat");

  stageEl.textContent = (profile.current_stage || "RUNNING").replaceAll("_", " ");
  captchaEl.textContent = profile.captcha_armed ? "CAPTCHA ARMED" : "Solving CAPTCHA";
  captchaEl.classList.toggle("is-armed", Boolean(profile.captcha_armed));

  if (typeof profile.poll_ms === "number" && profile.poll_ms > 0) {
    pollEl.hidden = false;
    pollEl.textContent = `${profile.poll_ms}ms poll`;
  } else {
    pollEl.hidden = true;
  }

  if (profile.last_heartbeat_at) {
    heartbeatEl.hidden = false;
    heartbeatEl.textContent = `Heartbeat ${new Date(profile.last_heartbeat_at).toLocaleTimeString()}`;
  } else {
    heartbeatEl.hidden = true;
  }
}

function renderProfile() {
  document.querySelector("#profile-name").textContent = `${profile.first_name} ${profile.surname}`.trim();
  document.querySelector("#profile-city").textContent = profile.city;
  document.querySelector("#profile-id").textContent = profile.id;
  document.title = `${profile.first_name} ${profile.surname} · Profile`;
  setStatus(profile.status);
  const roleBadge = document.querySelector("#profile-monitor-role");
  const monitorRole = profile.status === "RUNNING" ? profile.monitor_role : null;
  roleBadge.hidden = !monitorRole;
  roleBadge.textContent = monitorRole || "";
  roleBadge.classList.toggle("role-master", monitorRole === "MASTER");
  roleBadge.classList.toggle("role-follower", monitorRole === "FOLLOWER");

  renderTelemetry();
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
  const timestamp = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`;
  const date = new Date(timestamp);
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
    const card = document.createElement("article");
    card.className = "screenshot-card";
    const preview = document.createElement("button");
    preview.className = "screenshot-preview-button";
    preview.type = "button";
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
    preview.append(image, content);
    preview.addEventListener("click", () => openScreenshot(shot));
    const actions = document.createElement("div");
    actions.className = "screenshot-card-actions";
    const remove = document.createElement("button");
    remove.className = "button button-danger";
    remove.type = "button";
    remove.textContent = "Delete image";
    remove.addEventListener("click", () => deleteScreenshot(shot));
    actions.append(remove);
    card.append(preview, actions);
    grid.append(card);
  }
}

function openScreenshot(shot) {
  activeScreenshot = shot;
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

async function deleteScreenshot(shot) {
  const confirmed = await confirmAction({
    title: "Delete this screenshot?",
    message: "This permanently removes the selected image from this profile.",
    checklist: [
      ["Stage", shot.stage.replaceAll("_", " ")],
      ["Captured", formatTime(shot.created_at)],
      ["Caption", shot.caption || "No caption"],
    ],
    acceptText: "Delete image",
    danger: true,
  });
  if (!confirmed) return;

  try {
    await api(
      `/api/profiles/${encodeURIComponent(profile.id)}/screenshots/${shot.id}`,
      { method: "DELETE" },
    );
    if (activeScreenshot?.id === shot.id) {
      document.querySelector("#screenshot-dialog").close();
      activeScreenshot = null;
    }
    showToast("Screenshot deleted.");
    await refreshProfile();
  } catch (error) {
    showToast(`Could not delete screenshot: ${error.message}`, "error");
  }
}

function timelineCategory(eventType) {
  if (["CAPTCHA_SOLVED", "CAPTCHA_RETRY"].includes(eventType)) return "captcha";
  if (["SLOT_DETECTED", "SLOT_TAKEN", "NO_DATES_YET"].includes(eventType)) return "availability";
  if (eventType === "BOOKED") return "booking";
  if (["ERROR", "SESSION_EXPIRED"].includes(eventType)) return "errors";
  if (["BOT_STARTED", "BOT_STOPPED", "RUNNING", "STOPPED"].includes(eventType)) {
    return "runner";
  }
  return "other";
}

function applyTimelineFilter() {
  const filter = timelineFilter.value;
  const items = [...timeline.querySelectorAll(".activity-item")];
  let visibleCount = 0;

  for (const item of items) {
    const visible = filter === "all" || item.dataset.eventCategory === filter;
    item.hidden = !visible;
    if (visible) visibleCount += 1;
  }

  const totalCount = items.length;
  timelineCount.textContent = `Showing ${visibleCount} of ${totalCount} events`;
  if (totalCount === 0) {
    timelineEmpty.textContent = "No activity yet. Events will appear here as the runner reports them.";
  } else if (visibleCount === 0) {
    const selectedLabel = timelineFilter.selectedOptions[0].textContent;
    timelineEmpty.textContent = `${selectedLabel} has no matching events in the latest activity.`;
  }
  timelineEmpty.hidden = visibleCount > 0;
}

function addTimelineEvent(event) {
  const item = document.createElement("li");
  item.className = "activity-item";
  item.dataset.eventCategory = timelineCategory(event.event_type);
  const dot = document.createElement("span");
  dot.className = `activity-dot event-${event.event_type.toLowerCase()}`;
  dot.setAttribute("aria-hidden", "true");
  const body = document.createElement("div");
  body.className = "activity-body";
  const heading = document.createElement("strong");
  if (event.event_type === "NO_DATES_YET") {
    heading.className = "activity-event-badge event-waiting";
    heading.textContent = "WAITING FOR DATES";
  } else {
    heading.textContent = event.event_type.replaceAll("_", " ");
  }
  const message = document.createElement("p");
  message.textContent = event.message;
  const time = document.createElement("time");
  time.dateTime = event.created_at;
  time.textContent = formatTime(event.created_at);
  body.append(heading, message, time);
  item.append(dot, body);
  timeline.prepend(item);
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
  const requestVersion = timelineRequestVersion;
  try {
    const events = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/notifications?after_id=${latestEventId}`,
    );
    if (requestVersion !== timelineRequestVersion) return;
    for (const event of events) {
      latestEventId = Math.max(latestEventId, event.id);
      addTimelineEvent(event);
    }
    applyTimelineFilter();
    if (window.profileNotifications.getUnreadCount(profileId)) {
      window.profileNotifications.markProfileRead(profileId);
    }
  } catch (error) {
    console.error("Could not load profile activity:", error);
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
  source.addEventListener("profile_update", (event) => {
    try {
      const data = JSON.parse(event.data || "{}");
      if (data.id && data.id !== profileId) return;
      clearTimeout(sseRefreshTimer);
      sseRefreshTimer = setTimeout(() => {
        refreshProfile();
        refreshTimeline();
        const logsPanel = document.querySelector("#github-logs-panel");
        if (logsPanel?.open && data.has_logs) {
          fetchGithubLogs();
        }
      }, 200);
    } catch {
      // Ignore malformed SSE frames
    }
  });
  source.onerror = () => {
    if (sseBadge) {
      sseBadge.textContent = "Reconnecting…";
      sseBadge.classList.remove("is-connected");
      sseBadge.classList.add("is-disconnected");
    }
  };
}

async function clearTimeline() {
  const confirmed = await confirmAction({
    title: "Permanently clear this activity timeline?",
    message: "This deletes the stored activity entries for this profile from the dashboard and notification feed. It does not delete run replay events, availability history, screenshots, or the applicant profile.",
    checklist: [
      ["Profile", profile ? `${profile.first_name} ${profile.surname} (${profileId})` : profileId],
      ["Action", "Delete all stored timeline entries"],
    ],
    acceptText: "Clear timeline",
    danger: true,
  });
  if (!confirmed) return;

  timelineClear.disabled = true;
  timelineRequestVersion += 1;
  try {
    const result = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/notifications`,
      { method: "DELETE" },
    );
    timeline.replaceChildren();
    timelineFilter.value = "all";
    applyTimelineFilter();
    window.profileNotifications.removeProfile(profileId);
    showToast(`Cleared ${result.deleted_count} timeline entries. Run replay and availability history were kept.`);
  } catch (error) {
    showToast(`Could not clear activity timeline: ${error.message}`, "error");
  } finally {
    timelineClear.disabled = false;
  }
}

function setReplayPosition(index) {
  if (!selectedRun || !selectedRun.events.length) return;
  const safeIndex = Math.max(0, Math.min(index, selectedRun.events.length - 1));
  const slider = document.querySelector("#replay-position");
  slider.value = safeIndex;
  const event = selectedRun.events[safeIndex];
  const elapsed = Math.max(
    0,
    new Date(event.created_at).getTime() - new Date(selectedRun.started_at).getTime(),
  );
  const elapsedSeconds = Math.floor(elapsed / 1000);
  const elapsedTime = [
    String(Math.floor(elapsedSeconds / 3600)).padStart(2, "0"),
    String(Math.floor((elapsedSeconds % 3600) / 60)).padStart(2, "0"),
    String(elapsedSeconds % 60).padStart(2, "0"),
  ].join(":");
  document.querySelector("#replay-meta").textContent =
    `Event ${safeIndex + 1} of ${selectedRun.events.length} · ${elapsedTime} elapsed · ${selectedRun.status}`;
  document.querySelector("#replay-event").textContent =
    `${formatTime(event.created_at)} · ${event.event_type.replaceAll("_", " ")}: ${event.message}`;
  document.querySelectorAll("#replay-timeline li").forEach((item, itemIndex) => {
    item.classList.toggle("is-active", itemIndex === safeIndex);
  });
  updateReplayControlState();
}

function updateReplayControlState() {
  const hasEvents = Boolean(selectedRun?.events.length);
  const position = Number(document.querySelector("#replay-position").value);
  document.querySelector("#replay-previous").disabled = !hasEvents || position <= 0;
  document.querySelector("#replay-next").disabled =
    !hasEvents || position >= selectedRun.events.length - 1;
  document.querySelector("#replay-play").disabled = !hasEvents || Boolean(replayTimer);
  document.querySelector("#replay-pause").disabled = !replayTimer;
  document.querySelector("#replay-export").disabled = !hasEvents;
}

function stopReplay() {
  clearInterval(replayTimer);
  replayTimer = null;
  updateReplayControlState();
}

function startReplay() {
  if (!selectedRun?.events.length || replayTimer) return;
  let position = Number(document.querySelector("#replay-position").value);
  if (position >= selectedRun.events.length - 1) {
    position = 0;
    setReplayPosition(position);
  }
  const speed = Number(document.querySelector("#replay-speed").value);
  replayTimer = setInterval(() => {
    position += 1;
    setReplayPosition(position);
    if (position >= selectedRun.events.length - 1) stopReplay();
  }, 1200 / speed);
  updateReplayControlState();
}

function exportSelectedRun() {
  if (!selectedRun?.events.length) return;
  const fields = [
    "run_id",
    "run_status",
    "run_started_at",
    "run_finished_at",
    "event_number",
    "event_type",
    "event_time",
    "message",
  ];
  const quoteCsv = (value) => `"${String(value ?? "").replaceAll('"', '""')}"`;
  const rows = [
    fields,
    ...selectedRun.events.map((event, index) => [
      selectedRun.run_id,
      selectedRun.status,
      selectedRun.started_at,
      selectedRun.finished_at || "",
      index + 1,
      event.event_type,
      event.created_at,
      event.message,
    ]),
  ];
  const content = `\ufeff${rows.map((row) => row.map(quoteCsv).join(",")).join("\r\n")}`;
  const objectUrl = URL.createObjectURL(new Blob([content], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = `run-${selectedRun.run_id.replace(/[^A-Za-z0-9_-]/g, "_")}.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function renderSelectedRun() {
  const selector = document.querySelector("#run-selector");
  selectedRun = window.profileRuns?.find((run) => run.run_id === selector.value);
  const slider = document.querySelector("#replay-position");
  const timelineList = document.querySelector("#replay-timeline");
  timelineList.replaceChildren();
  stopReplay();
  if (!selectedRun || !selectedRun.events.length) {
    slider.disabled = true;
    document.querySelector("#replay-position").value = 0;
    slider.max = 0;
    document.querySelector("#replay-event").textContent =
      selectedRun ? "No events were recorded for this run." : "Run events will appear here.";
    document.querySelector("#replay-meta").textContent = "No replay events available.";
    updateReplayControlState();
    return;
  }

  slider.disabled = false;
  slider.max = selectedRun.events.length - 1;
  for (const [index, event] of selectedRun.events.entries()) {
    const item = document.createElement("li");
    const jump = document.createElement("button");
    jump.className = "replay-event-button";
    jump.type = "button";
    jump.textContent =
      `${formatTime(event.created_at)} · ${event.event_type.replaceAll("_", " ")}: ${event.message}`;
    jump.addEventListener("click", () => {
      stopReplay();
      setReplayPosition(index);
    });
    item.append(jump);
    timelineList.append(item);
  }
  setReplayPosition(0);
}

async function refreshRuns() {
  try {
    const runs = await api(`/api/profiles/${encodeURIComponent(profileId)}/runs`);
    const selector = document.querySelector("#run-selector");
    const previousPosition = Number(document.querySelector("#replay-position").value);
    const previous = selector.value;
    const fingerprint = JSON.stringify(runs.map((run) => [
      run.run_id,
      run.status,
      run.events.map((event) => [event.id, event.event_type, event.created_at]),
    ]));
    if (fingerprint === lastRunsFingerprint) return;
    lastRunsFingerprint = fingerprint;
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
    if (selector.value === previous && selectedRun?.events.length) {
      setReplayPosition(previousPosition);
    }
  } catch (error) {
    console.error("Could not load run replay:", error);
  }
}

function stopGithubLogsPolling() {
  clearInterval(logsPollTimer);
  logsPollTimer = null;
}

async function fetchGithubLogs() {
  if (logsFetchInFlight) return;
  logsFetchInFlight = true;
  const stepsList = document.querySelector("#github-steps-list");
  const output = document.querySelector("#github-logs-output");
  const runLink = document.querySelector("#github-run-link");
  const status = document.querySelector("#github-logs-status");

  try {
    const data = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/github-logs`,
    );
    status.textContent = `Run ${data.run_id} · ${data.status || "unknown"}${data.conclusion ? ` · ${data.conclusion}` : ""}`;
    if (data.html_url) {
      runLink.href = data.html_url;
      runLink.hidden = false;
    }

    stepsList.replaceChildren();
    for (const step of data.steps || []) {
      const item = document.createElement("li");
      item.textContent = `${step.name} — ${step.status}${step.conclusion ? ` (${step.conclusion})` : ""}`;
      stepsList.append(item);
    }
    if (!data.steps?.length) {
      const item = document.createElement("li");
      item.textContent = "Waiting for GitHub to assign a runner.";
      stepsList.append(item);
    }

    output.textContent = data.logs || "No console output yet.";
    output.scrollTop = output.scrollHeight;
    if (data.status === "completed") {
      if (!logsCompletedAt) logsCompletedAt = Date.now();
      if (data.logs_available || Date.now() - logsCompletedAt >= 120000) {
        stopGithubLogsPolling();
      }
    } else {
      logsCompletedAt = 0;
    }
  } catch (error) {
    status.textContent = "Unable to load run";
    output.textContent = error.message;
  } finally {
    logsFetchInFlight = false;
  }
}

function openGithubLogs() {
  const panel = document.querySelector("#github-logs-panel");
  if (!panel.open) panel.showModal();
  logsCompletedAt = 0;
  fetchGithubLogs();
  if (!logsPollTimer) logsPollTimer = setInterval(fetchGithubLogs, 4000);
}

function closeGithubLogs() {
  stopGithubLogsPolling();
  document.querySelector("#github-logs-panel").close();
}

async function clearReplay() {
  const confirmed = await confirmAction({
    title: "Permanently clear run replay?",
    message: "This permanently deletes this profile's recorded runs and replay events. Availability history and screenshots will be kept.",
    checklist: [
      ["Profile", profile ? `${profile.first_name} ${profile.surname} (${profileId})` : profileId],
      ["Action", "Delete all run replay records and events"],
    ],
    acceptText: "Clear replay",
    danger: true,
  });
  if (!confirmed) return;

  const clearButton = document.querySelector("#clear-replay");
  clearButton.disabled = true;
  try {
    const result = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/runs`,
      { method: "DELETE" },
    );
    stopReplay();
    window.profileRuns = [];
    selectedRun = null;
    lastRunsFingerprint = "";
    await refreshRuns();
    showToast(
      `Cleared ${result.deleted_run_count} runs and ${result.deleted_event_count} replay events.`,
    );
  } catch (error) {
    showToast(`Could not clear run replay: ${error.message}`, "error");
  } finally {
    clearButton.disabled = false;
  }
}

async function clearScreenshots() {
  const screenshotCount = profile?.screenshots?.length || 0;
  if (!screenshotCount) {
    showToast("There are no images to clear.");
    return;
  }

  const confirmed = await confirmAction({
    title: "Permanently clear all screenshots?",
    message: "This permanently deletes every screenshot record and stored image for this profile. Run replay and availability history will be kept.",
    checklist: [
      ["Profile", profile ? `${profile.first_name} ${profile.surname} (${profileId})` : profileId],
      ["Images", `${screenshotCount} screenshot${screenshotCount === 1 ? "" : "s"}`],
    ],
    acceptText: "Clear images",
    danger: true,
  });
  if (!confirmed) return;

  const clearButton = document.querySelector("#clear-screenshots");
  clearButton.disabled = true;
  try {
    const result = await api(
      `/api/profiles/${encodeURIComponent(profileId)}/screenshots`,
      { method: "DELETE" },
    );
    if (activeScreenshot) {
      document.querySelector("#screenshot-dialog").close();
      activeScreenshot = null;
    }
    renderedScreenshotIds = "";
    await refreshProfile();
    showToast(`Cleared ${result.deleted_count} screenshots.`);
  } catch (error) {
    showToast(`Could not clear screenshots: ${error.message}`, "error");
  } finally {
    clearButton.disabled = false;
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
timelineFilter.addEventListener("change", applyTimelineFilter);
timelineClear.addEventListener("click", clearTimeline);
timelineToggle.addEventListener("click", () => {
  const expanded = timelineToggle.getAttribute("aria-expanded") === "true";
  timelineContent.hidden = expanded;
  timelineToggle.setAttribute("aria-expanded", String(!expanded));
  timelineToggle.textContent = expanded ? "Expand" : "Minimize";
});
document.querySelector("#run-selector").addEventListener("change", renderSelectedRun);
document.querySelector("#replay-position").addEventListener("input", (event) => {
  stopReplay();
  setReplayPosition(Number(event.target.value));
});
document.querySelector("#replay-play").addEventListener("click", startReplay);
document.querySelector("#replay-pause").addEventListener("click", stopReplay);
document.querySelector("#replay-previous").addEventListener("click", () => {
  stopReplay();
  setReplayPosition(Number(document.querySelector("#replay-position").value) - 1);
});
document.querySelector("#replay-next").addEventListener("click", () => {
  stopReplay();
  setReplayPosition(Number(document.querySelector("#replay-position").value) + 1);
});
document.querySelector("#replay-speed").addEventListener("change", () => {
  if (!replayTimer) return;
  stopReplay();
  startReplay();
});
document.querySelector("#replay-export").addEventListener("click", exportSelectedRun);
document.querySelector("#clear-replay").addEventListener("click", clearReplay);
document.querySelector("#clear-screenshots").addEventListener("click", clearScreenshots);
document.querySelector("#btn-live-logs").addEventListener("click", openGithubLogs);
document.querySelector("#btn-close-logs").addEventListener("click", closeGithubLogs);
document.querySelector("#github-logs-panel").addEventListener("cancel", stopGithubLogsPolling);
document.querySelector("#delete-screenshot").addEventListener("click", () => {
  if (activeScreenshot) deleteScreenshot(activeScreenshot);
});
document.querySelector("#close-screenshot").addEventListener("click", () => {
  activeScreenshot = null;
  document.querySelector("#screenshot-dialog").close();
});

refreshProfile();
refreshTimeline();
refreshRuns();
connectEventStream();
setInterval(refreshProfile, 15000);
setInterval(refreshTimeline, 15000);
setInterval(refreshRuns, 30000);