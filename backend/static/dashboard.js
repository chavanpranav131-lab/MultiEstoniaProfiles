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
let availabilityOffset = 0;
let availabilityRequestId = 0;
let availabilityDetailRequestId = 0;
let sseRefreshTimer = null;
const AVAILABILITY_PAGE_SIZE = 100;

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
      ? `Heartbeat: ${new Date(profile.last_heartbeat_at).toLocaleTimeString()}`
      : null;
    const activityText = profile.last_activity_at
      ? `Last activity: ${new Date(profile.last_activity_at).toLocaleString()}`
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
  if (previousProfile && profileSelect.value !== previousProfile ||
      previousCity && citySelect.value !== previousCity) {
    refreshAvailabilityHistory();
  }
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

function svgElement(name, attributes = {}) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}

function formatObservationTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value || "Unknown";
  return `${date.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "medium",
  })} (UTC ${date.toISOString().replace("T", " ").replace("Z", "")})`;
}

async function showAvailabilityDetail(bucket, profileId) {
  const panel = document.querySelector("#availability-detail");
  const requestId = ++availabilityDetailRequestId;
  panel.replaceChildren();
  panel.hidden = false;

  const heading = document.createElement("div");
  heading.className = "availability-detail-heading";
  const title = document.createElement("h3");
  title.textContent = `${bucket.date} · ${bucket.city}`;
  const close = document.createElement("button");
  close.type = "button";
  close.className = "button button-secondary";
  close.textContent = "Close details";
  close.addEventListener("click", () => {
    panel.hidden = true;
    panel.replaceChildren();
  });
  heading.append(title, close);

  const summary = document.createElement("dl");
  summary.className = "availability-detail-summary";
  const summaryItems = [
    ["First check", formatObservationTime(bucket.first_observed_at)],
    ["Last check", formatObservationTime(bucket.last_observed_at)],
    ["Checks", `${bucket.available_checks} with availability · ${bucket.checks} total`],
    ["Services observed", bucket.services.join(", ") || "No matching services"],
  ];
  for (const [label, value] of summaryItems) {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    item.append(term, description);
    summary.append(item);
  }

  const recordsHeading = document.createElement("h4");
  recordsHeading.textContent = "Individual checks · newest first";
  const records = document.createElement("ol");
  records.className = "availability-check-list";
  const status = document.createElement("p");
  status.className = "availability-detail-status";
  status.textContent = "Loading individual checks…";
  panel.append(heading, summary, recordsHeading, status, records);

  const params = new URLSearchParams({
    days: "90",
    from_datetime: `${bucket.date}T00:00:00.000Z`,
    to_datetime: `${bucket.date}T23:59:59.999Z`,
    city: bucket.city,
    limit: String(AVAILABILITY_PAGE_SIZE),
    offset: "0",
  });
  if (profileId) params.set("profile_id", profileId);

  let offset = 0;
  let total = 0;
  async function loadChecks() {
    try {
      const result = await api(`/api/availability/history?${params}`);
      if (requestId !== availabilityDetailRequestId) return;
      total = result.total_records;
      for (const record of result.records) {
        const item = document.createElement("li");
        const applicant = document.createElement("strong");
        applicant.textContent = record.profile_name;
        const time = document.createElement("time");
        time.dateTime = record.observed_at;
        time.title = `UTC: ${record.observed_at}`;
        time.textContent = formatObservationTime(record.observed_at);
        const outcome = document.createElement("span");
        outcome.textContent = record.available
          ? `Available · ${record.available_services.join(", ")}`
          : "No matching services";
        item.append(applicant, time, outcome);
        records.append(item);
      }
      offset += result.records.length;
      status.textContent = total
        ? `Showing ${offset} of ${total} checks for this UTC date.`
        : "No individual checks found for this date.";
      more.hidden = offset >= total;
    } catch (error) {
      if (requestId !== availabilityDetailRequestId) return;
      status.textContent = `Could not load individual checks: ${error.message}`;
      more.hidden = true;
    }
  }

  const more = document.createElement("button");
  more.type = "button";
  more.className = "button button-secondary availability-check-more";
  more.textContent = "Load more checks";
  more.hidden = true;
  more.addEventListener("click", () => {
    params.set("offset", String(offset));
    loadChecks();
  });
  panel.append(more);
  await loadChecks();
}

async function refreshAvailabilityHistory({ append = false } = {}) {
  const days = document.querySelector("#history-days").value;
  const chart = document.querySelector("#availability-chart");
  const detail = document.querySelector("#availability-detail");
  const empty = document.querySelector("#availability-empty");
  const recordsBody = document.querySelector("#history-records");
  const requestId = ++availabilityRequestId;
  if (!append) availabilityOffset = 0;

  try {
    const params = new URLSearchParams({
      days,
      limit: String(AVAILABILITY_PAGE_SIZE),
      offset: String(availabilityOffset),
    });
    const profileId = document.querySelector("#history-profile").value;
    const city = document.querySelector("#history-city").value;
    const fromDate = document.querySelector("#history-from").value;
    const toDate = document.querySelector("#history-to").value;
    if (profileId) params.set("profile_id", profileId);
    if (city) params.set("city", city);
    if (fromDate) params.set("from_datetime", new Date(fromDate).toISOString());
    if (toDate) params.set("to_datetime", new Date(toDate).toISOString());
    const result = await api(`/api/availability/history?${params}`);
    if (requestId !== availabilityRequestId) return;

    const records = result.records || [];
    if (!append) {
      chart.replaceChildren();
      detail.hidden = true;
      detail.replaceChildren();
      recordsBody.replaceChildren();
    }
    if (!append) {
      if (result.observations.length) {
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
          role: "group",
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
        [...cities.entries()].forEach(([cityName, rows], cityIndex) => {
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
              cx: point.x, cy: point.y, r: 6, class: "chart-point",
              stroke: colors[cityIndex % colors.length],
              tabindex: "0",
              role: "button",
              "aria-label": `${point.row.date}, ${cityName}: ${point.row.available_checks} available checks out of ${point.row.checks}.`,
            });
            const title = svgElement("title");
            title.textContent =
              `${point.row.date} · ${cityName}: ${point.row.available_checks} available checks, ${point.row.checks} total checks · ${point.row.services.join(", ") || "No options"}`;
            marker.append(title);
            marker.addEventListener("click", () => showAvailabilityDetail(point.row, profileId));
            marker.addEventListener("keydown", (event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                showAvailabilityDetail(point.row, profileId);
              }
            });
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
        [...cities.keys()].forEach((cityName, index) => {
          const entry = document.createElement("span");
          const color = document.createElement("i");
          color.style.background = colors[index % colors.length];
          entry.append(color, document.createTextNode(cityName));
          legend.append(entry);
        });
        chart.append(svg, legend);
      }
    }

    for (const record of records) {
      const row = document.createElement("tr");
      const timeCell = document.createElement("td");
      const time = document.createElement("time");
      time.dateTime = record.observed_at;
      time.title = `UTC: ${record.observed_at}`;
      time.textContent = new Date(record.observed_at).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "medium",
      });
      timeCell.append(time);

      const applicantCell = document.createElement("td");
      const applicantLink = document.createElement("a");
      applicantLink.href = `/profile/${encodeURIComponent(record.profile_id)}`;
      applicantLink.textContent = record.profile_name;
      applicantCell.append(applicantLink);

      const cityCell = document.createElement("td");
      cityCell.textContent = record.city;

      const observationCell = document.createElement("td");
      const resultLabel = document.createElement("strong");
      resultLabel.className = record.available ? "history-available" : "history-unavailable";
      resultLabel.textContent = record.available
        ? `Available · ${record.available_services.length} service${record.available_services.length === 1 ? "" : "s"}`
        : "No matching services";
      observationCell.append(resultLabel);
      if (record.available_services.length) {
        const services = document.createElement("span");
        services.className = "history-services";
        services.textContent = record.available_services.join(", ");
        observationCell.append(services);
      }

      const runCell = document.createElement("td");
      runCell.className = "history-run-id";
      runCell.textContent = record.run_id || "—";
      runCell.title = record.run_id || "";
      row.append(timeCell, applicantCell, cityCell, observationCell, runCell);
      recordsBody.append(row);
    }

    availabilityOffset += records.length;
    const rangeStart = records.length ? availabilityOffset - records.length + 1 : 0;
    document.querySelector("#history-count").textContent =
      result.total_records
        ? `Showing ${rangeStart}–${availabilityOffset} of ${result.total_records} checks`
        : "No checks in this range";
    document.querySelector("#history-timezone").textContent =
      `Times shown in ${Intl.DateTimeFormat().resolvedOptions().timeZone || "your local timezone"} · hover for UTC`;
    const loadMore = document.querySelector("#history-load-more");
    loadMore.hidden = availabilityOffset >= result.total_records;
    loadMore.disabled = false;
    empty.hidden = Boolean(result.observations.length || result.total_records);
    if (!result.observations.length && !result.total_records) {
      empty.textContent = "No availability checks match these filters.";
    } else {
      empty.textContent = "No availability checks have been recorded yet.";
    }
  } catch (error) {
    if (requestId !== availabilityRequestId) return;
    empty.hidden = false;
    empty.textContent = `Could not load availability history: ${error.message}`;
    document.querySelector("#history-load-more").disabled = false;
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
document.querySelector("#apply-history-filters").addEventListener("click", () => {
  const fromDate = document.querySelector("#history-from").value;
  const toDate = document.querySelector("#history-to").value;
  if (fromDate && toDate && fromDate > toDate) {
    showToast("The start date must be on or before the end date.", "error");
    return;
  }
  refreshAvailabilityHistory();
});
document.querySelector("#clear-history-filters").addEventListener("click", () => {
  document.querySelector("#history-profile").value = "";
  document.querySelector("#history-city").value = "";
  document.querySelector("#history-from").value = "";
  document.querySelector("#history-to").value = "";
  refreshAvailabilityHistory();
});
document.querySelector("#history-load-more").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  await refreshAvailabilityHistory({ append: true });
});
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