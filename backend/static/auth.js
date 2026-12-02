(() => {
  const nativeFetch = window.fetch.bind(window);
  const stateRequest = nativeFetch("/api/auth/me");
  const loginUrl = `/login?next=${encodeURIComponent(
    `${window.location.pathname}${window.location.search}`,
  )}`;

  stateRequest.then(async (response) => {
    if (!response.ok) throw new Error(`Authentication check failed (${response.status})`);
    const state = await response.json();
    if (!state.configured || !state.authenticated) window.location.replace(loginUrl);
  }).catch((error) => console.error(error));

  window.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (url.startsWith("/api/") && !url.startsWith("/api/auth/")) {
      await stateRequest;
    }
    const response = await nativeFetch(input, init);
    if (response.status === 401 && !window.location.pathname.startsWith("/login")) {
      window.location.replace(loginUrl);
    }
    return response;
  };

  window.dashboardAuth = {
    async logout() {
      await nativeFetch("/api/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      window.location.replace("/login");
    },
  };

  document.addEventListener("click", (event) => {
    if (event.target.closest(".sign-out-button")) {
      window.dashboardAuth.logout().catch((error) => console.error("Could not sign out:", error));
    }
  });
})();
