const form = document.querySelector("#login-form");
const errorBox = document.querySelector("#login-error");
const setupMessage = document.querySelector("#login-setup");
const submitButton = document.querySelector("#login-submit");

async function checkConfiguration() {
  const response = await fetch("/api/auth/me");
  const state = await response.json();
  if (!state.configured) {
    setupMessage.hidden = false;
    setupMessage.textContent =
      "Dashboard sign-in is not configured. Set DASHBOARD_USERNAME and DASHBOARD_PASSWORD_HASH on the backend, then restart it.";
    submitButton.disabled = true;
    return;
  }
  if (state.authenticated) {
    window.location.replace(safeNextPath());
  }
}

function safeNextPath() {
  const next = new URLSearchParams(window.location.search).get("next") || "/";
  return next.startsWith("/") && !next.startsWith("//") ? next : "/";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  submitButton.disabled = true;
  try {
    const data = Object.fromEntries(new FormData(form).entries());
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || `Sign in failed (${response.status})`);
    window.location.replace(safeNextPath());
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    submitButton.disabled = false;
  }
});

checkConfiguration().catch((error) => {
  setupMessage.hidden = false;
  setupMessage.textContent = `Could not check dashboard configuration: ${error.message}`;
});
