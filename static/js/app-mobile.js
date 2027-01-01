/* SlotNow PWA install hint (iOS Safari) + when-card behaviour. */
(function () {
  "use strict";
  // When-cards filter turn cards by max wait (same contract as premium chips).
  document.querySelectorAll("[data-app-whencards]").forEach(function (group) {
    var cards = group.querySelectorAll(".app-whencard[data-max-wait]");
    cards.forEach(function (card) {
      card.addEventListener("click", function () {
        cards.forEach(function (c) { c.classList.remove("is-on"); c.setAttribute("aria-pressed", "false"); });
        card.classList.add("is-on"); card.setAttribute("aria-pressed", "true");
        var max = parseInt(card.getAttribute("data-max-wait"), 10);
        document.querySelectorAll(".pm-turn-card").forEach(function (row) {
          var wait = parseInt(row.getAttribute("data-wait") || "999", 10);
          row.style.display = wait <= max ? "" : "none";
        });
      });
    });
  });
  // iOS install hint: only Safari on iPhone/iPad, not already installed, dismissible.
  var hint = document.getElementById("app-install-hint");
  if (!hint) return;
  var ua = navigator.userAgent || "";
  var isIOS = /iPhone|iPad|iPod/.test(ua);
  var isSafari = /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS/.test(ua);
  var standalone = window.navigator.standalone === true ||
    (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
  var dismissed = false;
  try { dismissed = localStorage.getItem("slotnow_install_hint_dismissed") === "1"; } catch (e) {}
  if (isIOS && isSafari && !standalone && !dismissed) hint.classList.add("show");
  var close = hint.querySelector("button");
  if (close) close.addEventListener("click", function () {
    hint.classList.remove("show");
    try { localStorage.setItem("slotnow_install_hint_dismissed", "1"); } catch (e) {}
  });
})();
