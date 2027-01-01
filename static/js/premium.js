/* SlotNow Premium interactions: when-chips filtering, countdown ring, Leaflet map pins.
   Progressive enhancement only — every page works without this file. */
(function () {
  "use strict";

  /* ---- Generic chip groups: [data-pm-chips] container, .pm-chip children ---- */
  document.querySelectorAll("[data-pm-chips]").forEach(function (group) {
    group.addEventListener("click", function (e) {
      var chip = e.target.closest(".pm-chip");
      if (!chip) return;
      group.querySelectorAll(".pm-chip").forEach(function (c) {
        c.classList.toggle("is-on", c === chip);
        c.setAttribute("aria-pressed", c === chip ? "true" : "false");
      });
      var maxWait = chip.getAttribute("data-max-wait");
      var targetSel = group.getAttribute("data-filter-target");
      if (maxWait !== null && targetSel) {
        var limit = parseInt(maxWait, 10);
        document.querySelectorAll(targetSel).forEach(function (card) {
          var wait = parseInt(card.getAttribute("data-wait") || "999", 10);
          card.style.display = (isNaN(limit) || wait <= limit) ? "" : "none";
        });
      }
    });
  });

  /* ---- Countdown ring(s): [data-pm-countdown="YYYY-MM-DDTHH:MM"] ---- */
  document.querySelectorAll("[data-pm-countdown]").forEach(function (ring) {
    var target = new Date(ring.getAttribute("data-pm-countdown"));
    var timeEl = ring.querySelector(".pm-ring-time");
    var turnEl = ring.querySelector(".pm-ring-turn");
    if (isNaN(target.getTime()) || !timeEl) return;
    var totalWindow = 60 * 60 * 1000; /* ring fills over the final hour */
    function tick() {
      var diff = target.getTime() - Date.now();
      if (diff <= 0) {
        timeEl.textContent = "Now";
        if (turnEl) turnEl.textContent = "Your turn time";
        ring.style.setProperty("--pm-ring-pct", "100%");
        return;
      }
      var mins = Math.floor(diff / 60000);
      var secs = Math.floor((diff % 60000) / 1000);
      timeEl.textContent = mins >= 60
        ? Math.floor(mins / 60) + "h " + String(mins % 60).padStart(2, "0") + "m"
        : mins + ":" + String(secs).padStart(2, "0");
      var pct = Math.min(100, Math.max(4, 100 - (diff / totalWindow) * 100));
      ring.style.setProperty("--pm-ring-pct", pct.toFixed(1) + "%");
      setTimeout(tick, 1000);
    }
    tick();
  });

  /* ---- Leaflet map with price + wait pins; graceful fallback ---- */
  var mapEl = document.getElementById("pm-map");
  var dataEl = document.getElementById("pm-map-data");
  if (mapEl && dataEl) {
    var centers = [];
    try { centers = JSON.parse(dataEl.textContent || "[]"); } catch (e) { centers = []; }
    var valid = centers.filter(function (c) {
      return isFinite(c.lat) && isFinite(c.lng) && Math.abs(c.lat) <= 90 && Math.abs(c.lng) <= 180;
    });
    function pinHtml(c, sel) {
      var label = "";
      if (c.price) label += "₹" + c.price;
      var sub = "";
      if (c.time) sub += c.time;
      if (c.wait !== null && c.wait !== undefined) sub += (sub ? " · " : "") + c.wait + " min wait";
      if (sub) label += "<small>" + sub + "</small>";
      if (!label && c.rating) label = "★ " + c.rating;
      return '<a class="pm-pin' + (sel ? " sel" : "") + '" href="' + c.url + '">' + label + "</a>";
    }
    function fallback() {
      /* Styled map background + relatively positioned pins; list below stays usable. */
      var wrap = document.createElement("div");
      wrap.className = "pm-fallback-pins";
      valid.slice(0, 8).forEach(function (c, i) {
        var spots = [[63, 38], [27, 34], [79, 56], [20, 62], [48, 24], [86, 30], [38, 72], [70, 76]];
        var s = spots[i % spots.length];
        var holder = document.createElement("div");
        holder.innerHTML = pinHtml(c, i === 0);
        var pin = holder.firstChild;
        pin.style.left = s[0] + "%";
        pin.style.top = s[1] + "%";
        pin.title = c.name;
        wrap.appendChild(pin);
      });
      mapEl.appendChild(wrap);
    }
    if (window.L && valid.length) {
      try {
        var map = L.map(mapEl, { scrollWheelZoom: false, attributionControl: true });
        var tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 18,
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
        });
        var tileFailed = false;
        tiles.on("tileerror", function () {
          if (!tileFailed) { tileFailed = true; map.remove(); fallback(); }
        });
        tiles.addTo(map);
        var bounds = [];
        valid.slice(0, 40).forEach(function (c, i) {
          var icon = L.divIcon({
            className: "pm-pin-icon",
            html: pinHtml(c, i === 0),
            iconSize: null,
            iconAnchor: [30, 34]
          });
          L.marker([c.lat, c.lng], { icon: icon, title: c.name }).addTo(map);
          bounds.push([c.lat, c.lng]);
        });
        if (bounds.length === 1) map.setView(bounds[0], 14);
        else {
          /* Frame only the fastest nearby turns so the map opens at street
             level instead of zooming out to the whole country. */
          var focus = bounds.slice(0, 6);
          map.fitBounds(focus, { padding: [36, 36], maxZoom: 13 });
          if (map.getZoom() < 11) map.setView(bounds[0], 12);
        }
      } catch (e) {
        fallback();
      }
    } else {
      fallback();
    }
  }
})();
