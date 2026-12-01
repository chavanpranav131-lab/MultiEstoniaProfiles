const profileList = document.querySelector("#profile-list");
const profileTemplate = document.querySelector("#profile-template");
const profileDialog = document.querySelector("#profile-dialog");
const profileForm = document.querySelector("#profile-form");
const notice = document.querySelector("#notice");
const saveButton = document.querySelector("#save-profile");
const formError = document.querySelector("#form-error");
const noteText = document.querySelector("#note-text");
const noteCount = document.querySelector("#note-count");

let profiles = [];
let editingId = null;
let noticeTimer;

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  const payload = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    throw new Error(payload?.detail || `Request failed (${response.status})`);
  }
  return payload;
}

function showNotice(message, type = "success") {
  clearTimeout(noticeTimer);
  notice.textContent = message;
  notice.className = `notice notice-${type}`;
  notice.hidden = false;
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 5000);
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
    card.querySelector(".avatar").textContent =
      `${profile.first_name[0] || ""}${profile.surname[0] || ""}`.toUpperCase();
    card.querySelector(".person-name").textContent = fullName;
    card.querySelector(".profile-id-label").textContent = profile.id;
    card.querySelector(".profile-city").textContent = profile.city;
    card.querySelector(".profile-application").textContent = profile.visa_app_no;
    badge.textContent = profile.status;
    badge.classList.add(`status-${profile.status.toLowerCase()}`);
    card.querySelector('[data-action="start"]').disabled =
      profile.status === "RUNNING" || profile.status === "BOOKED" || Boolean(profile.active_run_id);
    card.querySelector('[data-action="stop"]').disabled =
      profile.status !== "RUNNING" && !profile.active_run_id;
    card.querySelector('[data-action="delete"]').disabled =
      profile.status === "RUNNING" || Boolean(profile.active_run_id);

    card.querySelector('[data-action="start"]').addEventListener("click", () => {
      runAction(profile, "start");
    });
    card.querySelector('[data-action="stop"]').addEventListener("click", () => {
      runAction(profile, "stop");
    });
    card.querySelector('[data-action="edit"]').addEventListener("click", () => openDialog(profile));
    card.querySelector('[data-action="delete"]').addEventListener("click", () => deleteProfile(profile));
    profileList.append(card);
  }
}

async function refreshProfiles() {
  try {
    profiles = await api("/api/profiles");
    renderProfiles();
  } catch (error) {
    showNotice(`Could not load profiles: ${error.message}`, "error");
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
}

async function saveProfile(event) {
  event.preventDefault();
  formError.hidden = true;
  saveButton.disabled = true;
  saveButton.textContent = "Saving…";

  const data = Object.fromEntries(new FormData(profileForm).entries());
  if (editingId) data.id = editingId;

  try {
    await api("/api/profiles", { method: "POST", body: JSON.stringify(data) });
    profileDialog.close();
    showNotice(editingId ? "Profile updated." : "Profile added.");
    await refreshProfiles();
  } catch (error) {
    formError.textContent = error.message;
    formError.hidden = false;
  } finally {
    saveButton.disabled = false;
    saveButton.textContent = "Save profile";
  }
}

async function runAction(profile, action) {
  const verb = action === "start" ? "start" : "stop";
  try {
    await api(`/api/${verb}/${encodeURIComponent(profile.id)}`, { method: "POST" });
    showNotice(`${profile.first_name} ${profile.surname}: ${action === "start" ? "workflow started" : "stop requested"}.`);
    await refreshProfiles();
  } catch (error) {
    showNotice(`Could not ${verb} profile: ${error.message}`, "error");
  }
}

async function deleteProfile(profile) {
  if (!window.confirm(`Delete the profile for ${profile.first_name} ${profile.surname}?`)) return;
  try {
    await api(`/api/profiles/${encodeURIComponent(profile.id)}`, { method: "DELETE" });
    showNotice("Profile deleted.");
    await refreshProfiles();
  } catch (error) {
    showNotice(`Could not delete profile: ${error.message}`, "error");
  }
}

document.querySelector("#add-profile").addEventListener("click", () => openDialog());
document.querySelector("#empty-add-profile").addEventListener("click", () => openDialog());
document.querySelector("#refresh").addEventListener("click", refreshProfiles);
document.querySelector("#close-dialog").addEventListener("click", () => profileDialog.close());
document.querySelector("#cancel-dialog").addEventListener("click", () => profileDialog.close());
profileForm.addEventListener("submit", saveProfile);
noteText.addEventListener("input", updateNoteCount);
refreshProfiles();
setInterval(refreshProfiles, 30000);
