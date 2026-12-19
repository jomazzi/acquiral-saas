/**
 * Acquiral Installable App (PWA) Controller
 * - Registers /sw.js cleanly (skips /ops/ routes)
 * - Captures native beforeinstallprompt on Chrome, Edge, Android & Desktop
 * - Provides 1-click native install on all [data-pwa-install] triggers
 * - Shows a clear 2-step iOS/Safari or browser guide modal when native prompt
 *   is unavailable
 * - Automatically hides install buttons when already running as an installed app
 */
(function () {
  "use strict";

  if (window.location.pathname.indexOf("/ops/") === 0) return;

  var deferredPrompt = null;
  var isStandalone =
    (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
    window.navigator.standalone === true;

  var ua = window.navigator.userAgent || "";
  var isIOS = /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var isSafari = /Safari/i.test(ua) && !/Chrome|CriOS|Edg|FxiOS/i.test(ua);

  // Register Service Worker
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
    });
  }

  function hideInstallUI() {
    document.querySelectorAll("[data-pwa-install], [data-pwa-banner]").forEach(function (el) {
      el.style.display = "none";
    });
  }

  function showBannerIfAllowed() {
    if (isStandalone) return;
    try {
      var dismissedUntil = parseInt(localStorage.getItem("acquiral_pwa_dismissed_until") || "0", 10);
      if (dismissedUntil && Date.now() < dismissedUntil) return;
    } catch (e) {}
    var banner = document.querySelector("[data-pwa-banner]");
    if (banner) banner.classList.add("is-visible");
  }

  function openGuideModal() {
    var modalEl = document.getElementById("acquiralPwaModal");
    if (!modalEl) return;
    var iosPane = modalEl.querySelector("[data-pwa-ios]");
    var otherPane = modalEl.querySelector("[data-pwa-other]");
    if (iosPane && otherPane) {
      if (isIOS && isSafari) {
        iosPane.classList.remove("d-none");
        otherPane.classList.add("d-none");
      } else {
        iosPane.classList.add("d-none");
        otherPane.classList.remove("d-none");
      }
    }
    if (window.bootstrap && window.bootstrap.Modal) {
      window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
    } else {
      modalEl.style.display = "block";
    }
  }

  async function triggerInstall() {
    if (isStandalone) return;
    if (deferredPrompt) {
      try {
        deferredPrompt.prompt();
        var choice = await deferredPrompt.userChoice;
        deferredPrompt = null;
        if (choice && choice.outcome === "accepted") {
          hideInstallUI();
        }
        return;
      } catch (e) {
        deferredPrompt = null;
      }
    }
    openGuideModal();
  }

  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault();
    deferredPrompt = e;
    document.querySelectorAll("[data-pwa-install]").forEach(function (el) {
      el.removeAttribute("hidden");
    });
    showBannerIfAllowed();
  });

  window.addEventListener("appinstalled", function () {
    deferredPrompt = null;
    hideInstallUI();
  });

  document.addEventListener("DOMContentLoaded", function () {
    if (isStandalone) {
      hideInstallUI();
      return;
    }

    document.querySelectorAll("[data-pwa-install]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        triggerInstall();
      });
    });

    document.querySelectorAll("[data-pwa-dismiss]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var banner = document.querySelector("[data-pwa-banner]");
        if (banner) banner.classList.remove("is-visible");
        try {
          localStorage.setItem("acquiral_pwa_dismissed_until", String(Date.now() + 14 * 86400 * 1000));
        } catch (e) {}
      });
    });

    // Show gentle install banner on iOS Safari too (since iOS never fires beforeinstallprompt)
    if (isIOS && isSafari) {
      setTimeout(showBannerIfAllowed, 2500);
    }
  });
})();
