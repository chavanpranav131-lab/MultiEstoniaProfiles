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

    const unreadCount = window.profileNotifications.getUnreadCount(profile.id);
    const alertBadge = card.querySelector(".card-alert-count");
    if (unreadCount) {
      alertBadge.textContent = `${unreadCount} unread alert${unreadCount === 1 ? "" : "s"}`;
      alertBadge.hidden = false;
    }

    card.querySelector('[data-action="start"]').disabled =
      profile.status === "RUNNING" || profile.status === "BOOKED" || Boolean(profile.active_run_id);
    card.querySelector('[data-action="rehearsal"]').disabled =
      profile.status === "RUNNING" || profile.status === "BOOKED" || Boolean(profile.active_run_id);
    card.querySelector('[data-action="stop"]').disabled =
      profile.status !== "RUNNING" && !profile.active_run_id;
    card.querySelector('[data-action="delete"]').disabled =
      profile.status === "RUNNING" || Boolean(profile.active_run_id);
    card.querySelector('[data-action="start"]').addEventListener("click", () => startProfile(profile));
    card.querySelector('[data-action="rehearsal"]').addEventListener("click", () => startProfile(profile, true));
    card.querySelector('[data-action="stop"]').addEventListener("click", () => runAction(profile, "stop"));
    card.querySelector('[data-action="edit"]').addEventListener("click", () => openDialog(profile));
    card.querySelector('[data-action="delete"]').addEventListener("click", () => deleteProfile(profile));
    profileList.append(card);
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

async function startProfile(profile, rehearsal = false) {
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
  if (confirmed) await runAction(profile, "start", rehearsal);
}

async function runAction(profile, action, rehearsal = false) {
  const verb = action === "start" ? "start" : "stop";
  const suffix = rehearsal ? "?rehearsal=true" : "";
  const path = `/api/${verb}/${encodeURIComponent(profile.id)}${suffix}`;
  try {
    await api(path, { method: "POST" });
    const message = rehearsal
      ? "Rehearsal started."
      : action === "start"
        ? "Bot started."
        : "Bot stop requested.";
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
setInterval(refreshProfiles, 30000);
