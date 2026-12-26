(() => {
  "use strict";

  const canvas = document.getElementById("ref-map-canvas");
  if (!canvas) return;

  const embedFrame = document.getElementById("ref-map-embed");
  const modePinsBtn = document.getElementById("ref-mode-pins");
  const modeGmapsBtn = document.getElementById("ref-mode-gmaps");
  const statusEl = document.getElementById("ref-map-status");
  const detailsEl = document.getElementById("ref-map-details");
  const noticeEl = document.getElementById("detect-location-status");
  const countEl = document.getElementById("nearby-count");
  const emptyEl = document.getElementById("nearby-empty");
  const externalEl = document.getElementById("nearby-external");
  const grid = document.getElementById("services-directory-grid");

  const gpsBtn = document.getElementById("dir-gps-sort-btn");
  const detectBtn = document.getElementById("detect-location-btn");
  const nearby25Btn = document.getElementById("dir-nearby-25-toggle");
  const lowBtn = document.getElementById("dir-low-queue-toggle");

  const cards = [...document.querySelectorAll("[data-dir-card]")];
  const entries = cards
    .map((card) => ({
      card,
      id: card.dataset.centerId || "",
      name: card.dataset.refName || "Provider",
      wait: card.dataset.refWait || "10",
      city: card.dataset.city || "",
      state: card.dataset.state || "",
      area: card.dataset.area || "",
      category: card.dataset.category || "",
      address: card.dataset.address || "",
      accent: card.dataset.accent || "#6C47FF",
      directions: card.dataset.directions || "",
      queueStatus: card.dataset.queueStatus || "Low",
      lat: Number(card.dataset.lat),
      lng: Number(card.dataset.lng),
      km: null,
      leafletMarker: null,
      googleMarker: null,
    }))
    .filter(
      (e) =>
        e.card.dataset.lat &&
        e.card.dataset.lng &&
        Number.isFinite(e.lat) &&
        Number.isFinite(e.lng) &&
        Math.abs(e.lat) <= 90 &&
        Math.abs(e.lng) <= 180
    );

  let userLocation = null; // [lat, lng]
  let onlyLow = false;
  let onlyWithin25 = false;
  let forceFocusUser = false;
  let selectedEntry = null;
  let mapMode = "pins"; // "pins" | "gmaps"

  const urlParams = new URLSearchParams(window.location.search);
  const nearParam = (urlParams.get("near") || "").trim().toLowerCase() === "me";
  const hasLocationFilter = Boolean(
    (urlParams.get("city") || "").trim() || (urlParams.get("state") || "").trim()
  );
  if (nearParam) forceFocusUser = true;

  const getFitPoints = (visible) => {
    if (userLocation && (forceFocusUser || !hasLocationFilter)) {
      const nearbyPts = visible
        .filter((e) => e.km !== null && e.km <= 50)
        .map((e) => [e.lat, e.lng]);
      return { pts: [userLocation, ...nearbyPts], isUserFocus: true };
    }
    return {
      pts: visible.map((e) => [e.lat, e.lng]),
      isUserFocus: false,
    };
  };

  let leafletMap = null;
  let leafletTileLayer = null;
  let leafletMarkersLayer = null;
  let leafletUserMarker = null;
  let leafletTileFallbackUsed = false;
  let leafletOfflineMode = false;

  let googleMap = null;
  let googleUserMarker = null;

  const esc = (s) =>
    String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const distanceKm = (lat1, lng1, lat2, lng2) => {
    const r = Math.PI / 180;
    const h =
      Math.sin(((lat2 - lat1) * r) / 2) ** 2 +
      Math.cos(lat1 * r) *
        Math.cos(lat2 * r) *
        Math.sin(((lng2 - lng1) * r) / 2) ** 2;
    return 6371 * 2 * Math.asin(Math.sqrt(Math.min(1, h)));
  };

  const getInitialCenterAndZoom = (visible) => {
    if (userLocation) return { center: userLocation, zoom: 12 };
    if (visible.length === 1) return { center: [visible[0].lat, visible[0].lng], zoom: 13 };
    if (visible.length > 1) return { center: [visible[0].lat, visible[0].lng], zoom: 11 };

    const params = new URLSearchParams(window.location.search);
    const cityParam = (params.get("city") || "").trim().toLowerCase();
    const coordsList = Array.isArray(window.INDIA_CITY_COORDS) ? window.INDIA_CITY_COORDS : [];
    const matchedCity = coordsList.find((c) => (c.city || "").toLowerCase() === cityParam);
    if (matchedCity && typeof matchedCity.lat === "number" && typeof matchedCity.lng === "number") {
      return { center: [matchedCity.lat, matchedCity.lng], zoom: 12 };
    }
    return { center: [22.9734, 78.6569], zoom: 5 };
  };

  const getVisibleEntries = () =>
    entries.filter((e) => {
      if (onlyLow && !["Low", "Normal"].includes(e.queueStatus)) return false;
      if (onlyWithin25 && (!userLocation || e.km === null || e.km > 25)) return false;
      return true;
    });

  const canUseGoogleMapsJs = () =>
    Boolean(
      window.HAS_GOOGLE_MAPS_KEY &&
        !window.GOOGLE_MAPS_AUTH_FAILED &&
        window.google &&
        window.google.maps
    );

  const updateDetailsPanel = (entry) => {
    if (!detailsEl) return;
    if (!entry) {
      detailsEl.textContent = "Select a provider to view its location.";
      return;
    }
    const distPart = entry.km !== null ? ` · ${entry.km.toFixed(1)} km away` : "";
    const locPart = [entry.area, entry.city].filter(Boolean).join(", ");
    const dirUrl =
      entry.directions ||
      `https://www.google.com/maps/dir/?api=1&destination=${entry.lat},${entry.lng}`;

    detailsEl.innerHTML = `
      <div class="ref-details-head">
        <div>
          <strong>${esc(entry.name)}</strong>
          <p>${esc(entry.category ? entry.category + " · " : "")}${esc(locPart)} · Est. wait: ~${esc(entry.wait)} min${esc(distPart)}</p>
        </div>
        <button type="button" class="ref-details-close" aria-label="Dismiss details">✕</button>
      </div>
      <div class="ref-details-actions">
        <a href="/service/${encodeURIComponent(entry.id)}">Details →</a>
        <a href="${esc(dirUrl)}" target="_blank" rel="noopener noreferrer">Directions ↗</a>
        <a href="/booking?center_id=${encodeURIComponent(entry.id)}" class="ref-details-book">Book Slot →</a>
      </div>`;

    const closeBtn = detailsEl.querySelector(".ref-details-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        detailsEl.textContent = "Click any map pin or provider card to view details.";
      });
    }
  };

  const updateGoogleEmbed = (visible) => {
    if (!embedFrame) return;
    let query = "Meerut, Uttar Pradesh";
    let zoom = 12;

    if (selectedEntry) {
      query = [selectedEntry.name, selectedEntry.area, selectedEntry.city, selectedEntry.state]
        .filter(Boolean)
        .join(", ");
      zoom = 15;
    } else if (userLocation) {
      query = `${userLocation[0].toFixed(5)},${userLocation[1].toFixed(5)}`;
      zoom = 13;
    } else if (visible.length > 0) {
      const first = visible[0];
      query = [first.city, first.state].filter(Boolean).join(", ") || `${first.lat},${first.lng}`;
      zoom = 12;
    } else {
      const params = new URLSearchParams(window.location.search);
      const city = params.get("city") || "";
      const state = params.get("state") || "";
      if (city || state) {
        query = [city, state, "India"].filter(Boolean).join(", ");
      } else {
        query = "India";
        zoom = 5;
      }
    }

    const nextSrc = `https://maps.google.com/maps?q=${encodeURIComponent(query)}&z=${zoom}&output=embed`;
    if (embedFrame.getAttribute("src") !== nextSrc) {
      embedFrame.setAttribute("src", nextSrc);
    }
  };

  const addTileLayerWithFallback = () => {
    if (!leafletMap || typeof L === "undefined") return;
    if (leafletTileLayer) {
      leafletMap.removeLayer(leafletTileLayer);
    }
    const primaryUrl = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
    const fallbackUrl =
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}";

    const useFallback = leafletTileFallbackUsed;
    leafletTileLayer = L.tileLayer(useFallback ? fallbackUrl : primaryUrl, {
      attribution: useFallback
        ? "© Esri, Maxar, Earthstar Geographics"
        : "© OpenStreetMap contributors",
      maxZoom: 19,
    });

    let errorCount = 0;
    leafletTileLayer.on("tileerror", () => {
      errorCount += 1;
      if (!leafletTileFallbackUsed && errorCount >= 3) {
        leafletTileFallbackUsed = true;
        addTileLayerWithFallback();
      } else if (leafletTileFallbackUsed && errorCount >= 6 && !leafletOfflineMode) {
        leafletOfflineMode = true;
        renderVectorFallback(getVisibleEntries());
      }
    });

    leafletTileLayer.addTo(leafletMap);
  };

  const renderVectorFallback = (visible) => {
    if (leafletMap) {
      try {
        leafletMap.remove();
      } catch (e) {}
      leafletMap = null;
    }
    let minLat = 28.45,
      maxLat = 29.15,
      minLng = 77.15,
      maxLng = 77.85;
    if (visible.length > 0) {
      const lats = visible.map((e) => e.lat);
      const lngs = visible.map((e) => e.lng);
      const padLat = Math.max(0.06, (Math.max(...lats) - Math.min(...lats)) * 0.25);
      const padLng = Math.max(0.08, (Math.max(...lngs) - Math.min(...lngs)) * 0.25);
      minLat = Math.min(...lats) - padLat;
      maxLat = Math.max(...lats) + padLat;
      minLng = Math.min(...lngs) - padLng;
      maxLng = Math.max(...lngs) + padLng;
    }

    const pinsHtml = visible
      .map((e) => {
        const yPct = Math.max(12, Math.min(84, 100 - ((e.lat - minLat) / (maxLat - minLat)) * 74 - 12));
        const xPct = Math.max(10, Math.min(90, ((e.lng - minLng) / (maxLng - minLng)) * 80 + 10));
        const isSel = selectedEntry && selectedEntry.id === e.id;
        return `
          <button type="button" data-vector-pin="${esc(e.id)}" style="top:${yPct}%;left:${xPct}%;" class="ref-vector-pin">
            <span class="sms-map-pin ${isSel ? "is-selected" : ""}">
              <span class="w-2 h-2 rounded-full" style="background:${esc(e.accent)}"></span>
              <span>${esc(e.city ? `${e.area || e.name}, ${e.city}` : e.name)}</span>
              <span class="font-mono-num">~${esc(e.wait)}m</span>
            </span>
          </button>`;
      })
      .join("");

    canvas.innerHTML = `
      <div class="ref-vector-stage">
        <svg class="ref-vector-grid" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <pattern id="ref-grid-pat" width="44" height="44" patternUnits="userSpaceOnUse">
              <path d="M 44 0 L 0 0 0 44" fill="none" stroke="currentColor" stroke-width="0.6" />
            </pattern>
          </defs>
          <rect width="100%" height="100%" fill="url(#ref-grid-pat)" />
        </svg>
        ${pinsHtml}
      </div>`;

    canvas.querySelectorAll("[data-vector-pin]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const found = entries.find((e) => e.id === btn.dataset.vectorPin);
        if (found) selectEntry(found, false);
      });
    });
    if (statusEl) {
      statusEl.textContent = `Offline pin view · ${visible.length} provider${visible.length === 1 ? "" : "s"} (Switch to Google Maps tab for live tiles)`;
    }
  };

  const renderGoogleMapsJs = (visible, shouldFit) => {
    if (leafletMap) {
      try {
        leafletMap.remove();
      } catch (e) {}
      leafletMap = null;
      leafletTileLayer = null;
      leafletMarkersLayer = null;
      leafletUserMarker = null;
    }

    const init = getInitialCenterAndZoom(visible);
    if (!googleMap) {
      canvas.innerHTML = "";
      googleMap = new google.maps.Map(canvas, {
        center: { lat: init.center[0], lng: init.center[1] },
        zoom: init.zoom,
        mapTypeControl: true,
        streetViewControl: false,
      });
    }

    entries.forEach((e) => {
      if (e.googleMarker) {
        e.googleMarker.setMap(null);
        e.googleMarker = null;
      }
    });
    if (googleUserMarker) {
      googleUserMarker.setMap(null);
      googleUserMarker = null;
    }

    const bounds = new google.maps.LatLngBounds();
    visible.forEach((e) => {
      const marker = new google.maps.Marker({
        position: { lat: e.lat, lng: e.lng },
        map: googleMap,
        title: `${e.name} (~${e.wait}m)`,
      });
      marker.addListener("click", () => selectEntry(e, true));
      e.googleMarker = marker;
      bounds.extend(marker.getPosition());
    });

    if (userLocation) {
      googleUserMarker = new google.maps.Marker({
        position: { lat: userLocation[0], lng: userLocation[1] },
        map: googleMap,
        title: "Your location",
        icon: {
          path: google.maps.SymbolPath.CIRCLE,
          scale: 8,
          fillColor: "#2563eb",
          fillOpacity: 1,
          strokeColor: "#ffffff",
          strokeWeight: 3,
        },
      });
      bounds.extend(googleUserMarker.getPosition());
    }

    if (shouldFit) {
      const { pts, isUserFocus } = getFitPoints(visible);
      if (isUserFocus && pts.length === 1) {
        googleMap.setCenter({ lat: pts[0][0], lng: pts[0][1] });
        googleMap.setZoom(12);
      } else if (pts.length > 1) {
        const fitBounds = new google.maps.LatLngBounds();
        pts.forEach((p) => fitBounds.extend({ lat: p[0], lng: p[1] }));
        googleMap.fitBounds(fitBounds);
      } else if (pts.length === 1) {
        googleMap.setCenter({ lat: pts[0][0], lng: pts[0][1] });
        googleMap.setZoom(13);
      }
    }
  };

  const renderLeafletMap = (visible, shouldFit) => {
    if (typeof L === "undefined" || leafletOfflineMode) {
      renderVectorFallback(visible);
      return;
    }

    if (googleMap) {
      googleMap = null;
      canvas.innerHTML = "";
    }

    const init = getInitialCenterAndZoom(visible);
    if (!leafletMap) {
      canvas.innerHTML = "";
      leafletMap = L.map(canvas, { zoomControl: true }).setView(init.center, init.zoom);
      addTileLayerWithFallback();
      leafletMarkersLayer = L.layerGroup().addTo(leafletMap);
      if (typeof ResizeObserver !== "undefined") {
        let lastW = 0;
        let lastH = 0;
        new ResizeObserver((entriesObs) => {
          const rect = entriesObs[0] && entriesObs[0].contentRect;
          if (!rect || !leafletMap) return;
          if (Math.abs(rect.width - lastW) > 4 || Math.abs(rect.height - lastH) > 4) {
            lastW = rect.width;
            lastH = rect.height;
            leafletMap.invalidateSize(false);
          }
        }).observe(canvas);
      }
    }

    leafletMap.invalidateSize(false);
    leafletMarkersLayer.clearLayers();

    if (userLocation) {
      const userIcon = L.divIcon({
        className: "sms-leaflet-pin-wrapper",
        html: '<div class="ref-user-pulse" title="Your current location"></div>',
        iconSize: [0, 0],
      });
      leafletUserMarker = L.marker(userLocation, {
        icon: userIcon,
        interactive: true,
        zIndexOffset: 900,
      })
        .addTo(leafletMarkersLayer)
        .bindTooltip("Your location", { direction: "top", offset: [0, -10] });
    }

    const compactPins = visible.length > 14;
    visible.forEach((e) => {
      const isSelected = selectedEntry && selectedEntry.id === e.id;
      const labelText = e.city ? `${e.area || e.name}, ${e.city}` : e.name;
      const pinHtml = (!compactPins || isSelected)
        ? `<div class="sms-map-pin ${isSelected ? "is-selected" : ""}">
            <span class="w-2 h-2 rounded-full shrink-0" style="background:${esc(e.accent)}"></span>
            <span>${esc(labelText)}</span>
            <span class="font-mono-num opacity-85">~${esc(e.wait)}m</span>
          </div>`
        : `<div class="sms-map-dot" style="border-color:${esc(e.accent)}"><span style="background:${esc(e.accent)}"></span></div>`;
      const icon = L.divIcon({
        className: "sms-leaflet-pin-wrapper",
        html: pinHtml,
        iconSize: [0, 0],
      });
      const marker = L.marker([e.lat, e.lng], {
        icon,
        zIndexOffset: isSelected ? 600 : 100,
      });
      if (compactPins && !isSelected) {
        marker.bindTooltip(`${e.name} · ${e.city} (~${e.wait}m)`, { direction: "top", offset: [0, -10] });
      }
      marker.on("click", () => selectEntry(e, true));
      marker.addTo(leafletMarkersLayer);
      e.leafletMarker = marker;
    });

    if (shouldFit) {
      const { pts, isUserFocus } = getFitPoints(visible);
      if (isUserFocus && pts.length === 1) {
        leafletMap.setView(pts[0], 12);
      } else if (pts.length === 1) {
        leafletMap.setView(pts[0], 13);
      } else if (pts.length > 1) {
        leafletMap.fitBounds(pts, { padding: [48, 48], maxZoom: 13 });
      }
    }
  };

  const renderMap = (shouldFit = false) => {
    const visible = getVisibleEntries();

    if (mapMode === "gmaps") {
      canvas.hidden = true;
      if (embedFrame) embedFrame.hidden = false;
      updateGoogleEmbed(visible);
      if (statusEl) {
        statusEl.textContent = selectedEntry
          ? `Google Maps · ${selectedEntry.name}`
          : `Google Maps · ${visible.length} provider${visible.length === 1 ? "" : "s"}`;
      }
      return;
    }

    canvas.hidden = false;
    if (embedFrame) embedFrame.hidden = true;

    if (canUseGoogleMapsJs()) {
      renderGoogleMapsJs(visible, shouldFit);
    } else {
      renderLeafletMap(visible, shouldFit);
    }

    if (statusEl && !leafletOfflineMode) {
      const engine = canUseGoogleMapsJs() ? "Google Maps JS" : "Interactive Map";
      if (userLocation && onlyWithin25) {
        statusEl.textContent = `${engine} · ${visible.length} within 25 km`;
      } else if (userLocation) {
        const nearbyCnt = visible.filter((e) => e.km !== null && e.km <= 25).length;
        statusEl.textContent = nearbyCnt
          ? `${engine} · Your location (${nearbyCnt} within 25 km)`
          : `${engine} · Your location (${visible.length} providers)`;
      } else {
        statusEl.textContent = `${engine} · ${visible.length} provider${visible.length === 1 ? "" : "s"} shown`;
      }
    }
  };

  const selectEntry = (entry, focusMap = true) => {
    selectedEntry = entry;
    cards.forEach((c) => c.classList.toggle("is-selected", c === entry.card));
    updateDetailsPanel(entry);

    if (mapMode === "gmaps") {
      updateGoogleEmbed(getVisibleEntries());
      if (statusEl) statusEl.textContent = `Google Maps · ${entry.name}`;
      return;
    }

    if (focusMap) {
      if (canUseGoogleMapsJs() && googleMap) {
        googleMap.panTo({ lat: entry.lat, lng: entry.lng });
        const curZ = googleMap.getZoom();
        if (!Number.isFinite(curZ) || curZ < 13) googleMap.setZoom(13);
      } else if (leafletMap) {
        const curZ = leafletMap.getZoom();
        const targetZoom = Number.isFinite(curZ) ? Math.max(curZ, 13) : 13;
        leafletMap.setView([entry.lat, entry.lng], targetZoom, { animate: true });
      }
    }
    renderMap(false);
  };

  const refresh = (shouldFit = false) => {
    const visible = getVisibleEntries();
    cards.forEach((c) => {
      c.hidden = !visible.some((e) => e.card === c);
    });

    if (selectedEntry && selectedEntry.card.hidden) {
      selectedEntry = visible[0] || null;
      cards.forEach((c) => c.classList.toggle("is-selected", selectedEntry && c === selectedEntry.card));
      updateDetailsPanel(selectedEntry);
    } else if (!selectedEntry && visible.length > 0) {
      selectedEntry = visible[0];
      cards.forEach((c) => c.classList.toggle("is-selected", c === selectedEntry.card));
      updateDetailsPanel(selectedEntry);
    } else if (visible.length === 0) {
      updateDetailsPanel(null);
    }

    if (emptyEl) {
      emptyEl.hidden = visible.length > 0;
      if (visible.length === 0) {
        emptyEl.textContent = onlyWithin25
          ? "No registered providers within 25 km of your location. Disable 'Within 25 km' to view all cities."
          : "No providers matched the active filters.";
      }
    }

    if (countEl) {
      if (userLocation && onlyWithin25) {
        countEl.textContent = `${visible.length} nearby provider${visible.length === 1 ? "" : "s"} (within 25 km)`;
      } else {
        countEl.textContent = `${visible.length} registered provider${visible.length === 1 ? "" : "s"}`;
      }
    }

    renderMap(shouldFit);
  };

  const resolveNearestCityAndSyncDropdowns = (lat, lng) => {
    const coordsList = Array.isArray(window.INDIA_CITY_COORDS) ? window.INDIA_CITY_COORDS : [];
    let best = null;
    let bestDist = Infinity;
    coordsList.forEach((meta) => {
      if (!meta.city || typeof meta.lat !== "number" || typeof meta.lng !== "number") return;
      const d = distanceKm(lat, lng, meta.lat, meta.lng);
      if (d < bestDist) {
        bestDist = d;
        best = meta;
      }
    });
    if (!best) return null;

    const stateSel = document.getElementById("search-state-select");
    const citySel = document.getElementById("search-city-select");
    if (stateSel && best.state) {
      stateSel.value = best.state;
      stateSel.dispatchEvent(new Event("change"));
    }
    if (citySel && best.city) {
      const hasOpt = [...citySel.options].some((o) => o.value.toLowerCase() === best.city.toLowerCase());
      if (!hasOpt) {
        const opt = document.createElement("option");
        opt.value = best.city;
        opt.textContent = best.city;
        citySel.appendChild(opt);
      }
      citySel.value = best.city;
    }
    return best;
  };

  const applyUserLocation = (lat, lng, syncDropdowns) => {
    userLocation = [lat, lng];
    entries.forEach((e) => {
      e.km = distanceKm(lat, lng, e.lat, e.lng);
      const label = e.card.querySelector(`[data-dir-distance="${e.id}"]`) || e.card.querySelector("[data-dir-distance]");
      if (label) label.textContent = ` · ${e.km.toFixed(1)} km`;
    });
    entries.sort((a, b) => (a.km ?? Infinity) - (b.km ?? Infinity));
    if (grid) entries.forEach((e) => grid.appendChild(e.card));

    if (externalEl) {
      externalEl.href =
        "https://www.google.com/maps/search/?api=1&query=" +
        encodeURIComponent("services near " + lat.toFixed(5) + "," + lng.toFixed(5));
      externalEl.hidden = false;
    }

    const nearestCity = syncDropdowns ? resolveNearestCityAndSyncDropdowns(lat, lng) : null;
    const within25Count = entries.filter((e) => e.km !== null && e.km <= 25).length;

    if (noticeEl) {
      if (nearestCity) {
        noticeEl.textContent = `Detected near ${nearestCity.city}, ${nearestCity.state} · sorted nearest first`;
      } else if (within25Count > 0) {
        noticeEl.textContent = `Location detected · ${within25Count} provider${within25Count === 1 ? "" : "s"} within 25 km`;
      } else {
        noticeEl.textContent = "Location detected · sorted nearest first";
      }
    }

    if (entries.length > 0) {
      selectedEntry = entries[0];
      updateDetailsPanel(selectedEntry);
    }
    if (gpsBtn) gpsBtn.setAttribute("aria-pressed", "true");
    if (nearParam && within25Count > 0 && !onlyWithin25) {
      onlyWithin25 = true;
      if (nearby25Btn) nearby25Btn.setAttribute("aria-pressed", "true");
    }
    refresh(true);
  };

  const locate = (syncDropdowns = false, enableNearbyFilter = false) => {
    if (!navigator.geolocation) {
      if (noticeEl) noticeEl.textContent = "Browser geolocation unavailable. Showing all providers.";
      return;
    }
    if (gpsBtn) gpsBtn.disabled = true;
    if (detectBtn) detectBtn.disabled = true;
    if (noticeEl) noticeEl.textContent = "Detecting your location…";

    navigator.geolocation.getCurrentPosition(
      (pos) => {
        if (gpsBtn) gpsBtn.disabled = false;
        if (detectBtn) detectBtn.disabled = false;
        if (enableNearbyFilter) {
          onlyWithin25 = true;
          if (nearby25Btn) nearby25Btn.setAttribute("aria-pressed", "true");
        }
        applyUserLocation(pos.coords.latitude, pos.coords.longitude, syncDropdowns);
      },
      (err) => {
        if (gpsBtn) gpsBtn.disabled = false;
        if (detectBtn) detectBtn.disabled = false;
        if (noticeEl) {
          noticeEl.textContent =
            err.code === 1
              ? "Location permission denied — showing all providers."
              : "Could not detect GPS location — showing all providers.";
        }
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 }
    );
  };

  // Wire card click interactions
  entries.forEach((e) => {
    e.card.addEventListener("click", (ev) => {
      if (!ev.target.closest("a, button")) {
        selectEntry(e, true);
      }
    });
  });

  // Wire map mode toggle buttons
  const setMapMode = (nextMode) => {
    mapMode = nextMode;
    if (modePinsBtn) modePinsBtn.setAttribute("aria-pressed", String(nextMode === "pins"));
    if (modeGmapsBtn) modeGmapsBtn.setAttribute("aria-pressed", String(nextMode === "gmaps"));
    renderMap(nextMode === "pins");
    if (nextMode === "pins" && leafletMap) {
      setTimeout(() => leafletMap.invalidateSize(), 60);
    }
  };

  if (modePinsBtn) modePinsBtn.addEventListener("click", () => setMapMode("pins"));
  if (modeGmapsBtn) modeGmapsBtn.addEventListener("click", () => setMapMode("gmaps"));

  if (gpsBtn) {
    gpsBtn.addEventListener("click", () => {
      forceFocusUser = true;
      if (userLocation) refresh(true);
      locate(false, false);
    });
  }
  if (detectBtn) {
    detectBtn.addEventListener("click", () => {
      forceFocusUser = true;
      locate(true, false);
    });
  }

  if (nearby25Btn) {
    nearby25Btn.addEventListener("click", () => {
      if (!onlyWithin25 && !userLocation) {
        locate(false, true);
        return;
      }
      onlyWithin25 = !onlyWithin25;
      nearby25Btn.setAttribute("aria-pressed", String(onlyWithin25));
      refresh(true);
    });
  }

  if (lowBtn) {
    lowBtn.addEventListener("click", () => {
      onlyLow = !onlyLow;
      lowBtn.setAttribute("aria-pressed", String(onlyLow));
      refresh(true);
    });
  }

  // React to theme changes, Google Maps async script load, or auth failure
  window.addEventListener("sms:theme-changed", () => {
    if (leafletMap && !leafletOfflineMode) addTileLayerWithFallback();
  });
  window.addEventListener("slotnow:gmaps-ready", () => {
    if (mapMode === "pins") renderMap(true);
  });
  window.addEventListener("slotnow:gmaps-auth-failed", () => {
    googleMap = null;
    if (mapMode === "pins") renderMap(true);
  });
  window.addEventListener("resize", () => {
    if (leafletMap) leafletMap.invalidateSize();
  });

  // Initial render immediately with all matching providers & valid map bounds
  refresh(true);

  // Auto-center only if user explicitly asked for ?near=me or already granted geolocation previously
  if (nearParam) {
    locate(false, false);
  } else if (!hasLocationFilter && navigator.permissions && navigator.permissions.query) {
    navigator.permissions
      .query({ name: "geolocation" })
      .then((res) => {
        if (res.state === "granted") {
          locate(false, false);
        }
      })
      .catch(() => {});
  }
})();
