(() => {
  let installPrompt = null;
  const isStandalone = () => (
    window.matchMedia("(display-mode: standalone)").matches
    || window.navigator.standalone === true
  );
  const isIos = () => /iphone|ipad|ipod/i.test(window.navigator.userAgent);

  function showInstallHelp(message) {
    document.querySelectorAll(".pwa-help").forEach((element) => {
      element.textContent = message;
      element.hidden = false;
    });
  }

  function updateInstallButtons() {
    document.querySelectorAll(".install-pwa").forEach((button) => {
      button.hidden = isStandalone();
      button.textContent = installPrompt ? "Install app" : "How to install";
    });
  }

  window.pwaReady = "serviceWorker" in navigator
    ? navigator.serviceWorker.register("/service-worker.js", { scope: "/" })
      .catch((error) => {
        console.error("Could not register the app service worker:", error);
        return null;
      })
    : Promise.resolve(null);

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    installPrompt = event;
    updateInstallButtons();
  });

  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    updateInstallButtons();
    showInstallHelp("The dashboard app was installed.");
  });

  document.querySelectorAll(".install-pwa").forEach((button) => {
    button.addEventListener("click", async () => {
      if (installPrompt) {
        installPrompt.prompt();
        const choice = await installPrompt.userChoice;
        if (choice.outcome === "accepted") {
          showInstallHelp("Installing the dashboard app…");
        }
        installPrompt = null;
        updateInstallButtons();
        return;
      }

      showInstallHelp(isIos()
        ? "In Safari, tap Share, then choose Add to Home Screen."
        : "Open your browser menu and choose Install app or Add to Home screen. The exact wording depends on your browser."
      );
    });
  });

  updateInstallButtons();
})();
