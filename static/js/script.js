/* ============================================================================
   SlotNow — Google-Connected Interactive Controller (static/js/script.js)
   ============================================================================ */

let globalCenters = [];
let userCoords = { lat: 28.9845, lng: 77.7064, isLive: false };
let activeMapCategory = "all";
let activeGoogleMapMode = "embed-road"; // 'embed-road' | 'embed-sat' | 'pins-radar'
let mapPinFocusCenter = false;
let selectedMapCenterId = 1;
let googleMapInstance = null;
let googleMarkers = [];
let leafletMap = null;
let leafletTileLayer = null;
let leafletMarkersLayer = null;
let adminQueueChart = null;
let adminCatChart = null;
let adminFinanceProvChart = null;
let adminFinanceMonthlyChart = null;
let shopkeeperEarningsChart = null;
let adminIncomeTrendChart = null;
let adminIncomeSplitChart = null;

function getMetaCsrfToken() {
  const el = document.querySelector('meta[name="csrf-token"]');
  return el ? el.getAttribute("content") || "" : "";
}

document.addEventListener("DOMContentLoaded", () => {
  if (window.Chart && window.Chart.defaults && window.Chart.defaults.font) {
    window.Chart.defaults.font.family = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "Helvetica Neue", Helvetica, Arial, sans-serif';
  }
  initTheme();
  refreshLucideIcons();
  initMobileNav();
  initCommandPalette();
  initSlotNowLocationControls();
  initHeroRadar();
  initHomepageFeatures();
  initSupportForm();
  initDirectoryEnhancements();
  initServiceDetailSelector();
  initBookingStudio();
  initAppointmentsPage();
  initAdminConsole();
  initShopkeeperEarnings();
  initAdminIncomeDashboard();
  initAnimatedCounters();
});

function initSlotNowLocationControls() {
  const statesMap = window.INDIA_STATES_MAP || {};
  const cityCoords = window.INDIA_CITY_COORDS || {};

  const populateCitiesForState = (stateSel, citySel, preferredCity) => {
    if (!stateSel || !citySel) return;
    const selectedState = (stateSel.value || "").trim();
    const keepAllOption =
      citySel.id === "search-city-select" ||
      citySel.hasAttribute("data-slotnow-city") ||
      Boolean(citySel.querySelector('option[value=""]'));

    let cities = [];
    if (selectedState && Array.isArray(statesMap[selectedState])) {
      cities = statesMap[selectedState];
    } else if (!selectedState) {
      const seen = new Set();
      Object.values(statesMap).forEach((arr) => {
        if (Array.isArray(arr)) {
          arr.forEach((cityName) => {
            if (!seen.has(cityName)) {
              seen.add(cityName);
              cities.push(cityName);
            }
          });
        }
      });
    }

    const currentVal = preferredCity !== undefined ? preferredCity : (citySel.value || citySel.dataset.current || "");
    citySel.innerHTML = "";

    if (keepAllOption) {
      const allOpt = document.createElement("option");
      allOpt.value = "";
      allOpt.textContent = "All Cities";
      citySel.appendChild(allOpt);
    }

    cities.forEach((cityName) => {
      const opt = document.createElement("option");
      opt.value = cityName;
      opt.textContent = cityName;
      if (currentVal && currentVal.toLowerCase() === cityName.toLowerCase()) {
        opt.selected = true;
      }
      citySel.appendChild(opt);
    });
  };

  // Wire all State -> City select pairs
  const stateSelects = new Set([
    ...document.querySelectorAll('#search-state-select, [data-slotnow-state], select[name="state"]'),
  ]);
  stateSelects.forEach((stateSel) => {
    if (stateSel.dataset.slotnowBound) return;
    stateSel.dataset.slotnowBound = "1";
    const form = stateSel.closest("form");
    const citySel =
      (form && (form.querySelector('#search-city-select, [data-slotnow-city], select[name="city"]'))) ||
      document.getElementById("search-city-select");
    if (!citySel) return;

    populateCitiesForState(stateSel, citySel, citySel.dataset.current || citySel.value || "");
    stateSel.addEventListener("change", () => {
      populateCitiesForState(stateSel, citySel, "");
    });
  });

  // Resolve nearest Indian city & state from lat/lng (handles both array and dict CITY_COORDINATES)
  const resolveNearestIndianCity = (lat, lng) => {
    let bestCity = "Meerut";
    let bestState = "Uttar Pradesh";
    let bestDist = Infinity;

    const coordsList = Array.isArray(cityCoords)
      ? cityCoords
      : Object.entries(cityCoords).map(([city, m]) => ({ city, ...(Array.isArray(m) ? { lat: m[0], lng: m[1] } : m) }));

    coordsList.forEach((meta) => {
      const cityName = meta.city;
      const cLat = meta.lat ?? meta.latitude;
      const cLng = meta.lng ?? meta.longitude;
      if (!cityName || typeof cLat !== "number" || typeof cLng !== "number") return;
      const d = computeDistanceKm(lat, lng, cLat, cLng);
      if (d < bestDist) {
        bestDist = d;
        bestCity = cityName;
        if (meta.state) {
          bestState = meta.state;
        } else {
          for (const [st, arr] of Object.entries(statesMap)) {
            if (Array.isArray(arr) && arr.includes(cityName)) {
              bestState = st;
              break;
            }
          }
        }
      }
    });
    return { city: bestCity, state: bestState, distKm: bestDist };
  };

  const applyDetectedCity = (cityName, stateName, lat, lng, isFallback) => {
    userCoords = { lat, lng, isLive: !isFallback };
    mapPinFocusCenter = false;
    const stateSel = document.getElementById("search-state-select") || document.querySelector("[data-slotnow-state]");
    const citySel = document.getElementById("search-city-select") || document.querySelector("[data-slotnow-city]");

    if (stateSel) {
      stateSel.value = stateName;
      if (citySel) populateCitiesForState(stateSel, citySel, cityName);
    } else if (citySel) {
      citySel.value = cityName;
    }

    const statusEl = document.getElementById("detect-location-status") || document.querySelector(".detect-location-status");
    if (statusEl) {
      statusEl.textContent = isFallback
        ? `Using hub: ${cityName}, ${stateName}`
        : `Detected: ${cityName}, ${stateName}`;
    }
    updateDistances();
    if (typeof renderNearbyRankedList === "function") renderNearbyRankedList();
    if (typeof updateGoogleMapsEmbed === "function") updateGoogleMapsEmbed();
    if (typeof renderInteractiveMap === "function") renderInteractiveMap();
    if (typeof showToast === "function") {
      showToast(`Google Maps & location centered on ${cityName}, ${stateName}`, "success");
    }
  };

  const detectButtons = new Set([
    ...document.querySelectorAll("#detect-location-btn, .detect-location-btn, [data-detect-location]"),
    ...Array.from(document.querySelectorAll("button")).filter((b) =>
      (b.textContent || "").toLowerCase().includes("detect my location")
    ),
  ]);

  detectButtons.forEach((btn) => {
    if (btn.closest(".ref-explore") || btn.dataset.slotnowDetectBound) return;
    btn.dataset.slotnowDetectBound = "1";
    btn.addEventListener("click", () => {
      const statusEl = document.getElementById("detect-location-status") || document.querySelector(".detect-location-status");
      if (!navigator.geolocation) {
        applyDetectedCity("Meerut", "Uttar Pradesh", 28.9845, 77.7064, true);
        return;
      }
      if (statusEl) statusEl.textContent = "Detecting your location...";
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          const { latitude, longitude } = pos.coords;
          const nearest = resolveNearestIndianCity(latitude, longitude);
          applyDetectedCity(nearest.city, nearest.state, latitude, longitude, false);
        },
        () => {
          applyDetectedCity("Meerut", "Uttar Pradesh", 28.9845, 77.7064, true);
        },
        { timeout: 6000 }
      );
    });
  });
}

function initHeroRadar() {
  const tabsWrap = document.getElementById("hero-radar-tabs");
  const bodyEl = document.getElementById("hero-radar-body");
  if (!tabsWrap || !bodyEl || !window.HERO_RADAR_CENTERS) return;

  const renderVerticalSpotlight = (slug) => {
    const matches = window.HERO_RADAR_CENTERS.filter((c) => c.category_slug === slug);
    if (matches.length === 0) return;
    matches.sort((a, b) => a.wait_metrics.estimated_wait_mins - b.wait_metrics.estimated_wait_mins);
    const c = matches[0];

    const gDir = (c.google_links && c.google_links.directions_url) || `https://www.google.com/maps/dir/?api=1&destination=${c.latitude},${c.longitude}`;
    bodyEl.innerHTML = `
      <div class="flex items-center gap-3.5 p-3.5 rounded-2xl bg-white/5 border border-white/10">
        <img src="${escapeHtml(c.image_url)}" alt="${escapeHtml(c.name)}" class="w-16 h-16 rounded-xl object-cover shrink-0" />
        <div class="min-w-0 flex-1">
          <div class="flex items-center justify-between gap-2">
            <span class="text-[10px] font-bold uppercase tracking-wider text-sky-400 truncate">${escapeHtml(c.category_name)}</span>
            <span class="text-[10px] font-bold text-sky-300 shrink-0 font-mono-num">₹${Math.round(c.min_price ?? 0)}/onwards</span>
          </div>
          <div class="font-semibold text-sm text-white truncate mt-0.5">${escapeHtml(c.name)}</div>
          <div class="text-xs font-light text-slate-400 truncate">${escapeHtml(c.city || c.area)} · ${escapeHtml(c.wait_metrics.current_token_number)}</div>
        </div>
      </div>

      <div class="grid grid-cols-3 gap-2.5 text-center">
        <div class="p-3 rounded-2xl bg-white/5 border border-white/10">
          <div class="text-[10px] font-light text-slate-400 uppercase">Wait</div>
          <div class="text-xl font-bold text-sky-400 font-mono-num mt-0.5">~${c.wait_metrics.estimated_wait_mins}m</div>
        </div>
        <div class="p-3 rounded-2xl bg-white/5 border border-white/10">
          <div class="text-[10px] font-light text-slate-400 uppercase">Queue</div>
          <div class="text-xl font-bold text-white font-mono-num mt-0.5">${c.wait_metrics.current_queue_length}</div>
        </div>
        <div class="p-3 rounded-2xl bg-white/5 border border-white/10">
          <div class="text-[10px] font-light text-slate-400 uppercase">Staff</div>
          <div class="text-xl font-bold text-indigo-300 font-mono-num mt-0.5">${c.wait_metrics.available_staff}/${c.wait_metrics.total_staff}</div>
        </div>
      </div>

      <div class="flex items-center justify-between gap-2 pt-1 text-xs">
        <div class="flex items-center gap-3">
          <a href="/service/${c.id}" class="font-light text-slate-300 hover:text-white">Details</a>
          <a href="${escapeHtml(gDir)}" target="_blank" rel="noopener noreferrer" class="font-light text-sky-300 hover:text-white inline-flex items-center gap-1">Maps ↗</a>
        </div>
        <a href="/booking?center_id=${c.id}" class="btn-accent text-xs px-4 py-2">Book Slot →</a>
      </div>`;
  };

  tabsWrap.querySelectorAll("[data-radar-slug]").forEach((btn) => {
    btn.addEventListener("click", () => {
      tabsWrap.querySelectorAll("[data-radar-slug]").forEach((b) => {
        b.classList.remove("bg-blue-600", "text-white", "shadow");
        b.classList.add("text-slate-300", "hover:text-white");
      });
      btn.classList.add("bg-blue-600", "text-white", "shadow");
      btn.classList.remove("text-slate-300", "hover:text-white");
      renderVerticalSpotlight(btn.getAttribute("data-radar-slug"));
    });
  });
}

function refreshLucideIcons() {
  if (window.lucide && typeof window.lucide.createIcons === "function") {
    window.lucide.createIcons();
  }
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const colors = {
    success: "bg-violet-600 text-white border-violet-500",
    error: "bg-rose-600 text-white border-rose-500",
    info: "bg-white text-slate-900 border-violet-200",
  };
  const el = document.createElement("div");
  el.className = `pointer-events-auto px-4 py-3 rounded-2xl border shadow-xl text-xs font-semibold flex items-center justify-between gap-3 transition-all duration-300 ${colors[type] || colors.info}`;
  el.innerHTML = `<span>${escapeHtml(message)}</span><button type="button" class="opacity-70 hover:opacity-100" onclick="this.parentElement.remove()">✕</button>`;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 250);
  }, 4200);
}

/* --------------------------------------------------------------------------
   1. LIGHT & DARK THEME CONTROLLER
   -------------------------------------------------------------------------- */
function initTheme() {
  document.documentElement.classList.remove("dark");
  try {
    localStorage.setItem("sms_theme", "light");
  } catch (e) {}
  const toggleBtns = document.querySelectorAll("[data-theme-toggle]");
  toggleBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      document.documentElement.classList.remove("dark");
      try {
        localStorage.setItem("sms_theme", "light");
      } catch (e) {}
      refreshLucideIcons();
      updateLeafletThemeTiles();
    });
  });
}

function initMobileNav() {
  const menuBtn = document.getElementById("mobile-menu-btn");
  const mobileMenu = document.getElementById("mobile-nav-drawer");
  if (menuBtn && mobileMenu) {
    menuBtn.addEventListener("click", () => {
      mobileMenu.classList.toggle("hidden");
    });
  }
}

/* --------------------------------------------------------------------------
   2. QUICK COMMAND PALETTE (⌘K)
   -------------------------------------------------------------------------- */
function initCommandPalette() {
  const modal = document.getElementById("cmd-palette-modal");
  const openBtn = document.getElementById("open-cmd-palette");
  const closeBtn = document.getElementById("close-cmd-palette");
  const input = document.getElementById("cmd-palette-input");
  const resultsEl = document.getElementById("cmd-palette-results");
  if (!modal || !input || !resultsEl) return;

  let cachedCenters = null;

  const openModal = async () => {
    modal.classList.remove("hidden");
    input.focus();
    if (!cachedCenters) {
      try {
        const res = await fetch("/api/centers");
        const data = await res.json();
        if (data.status === "ok") cachedCenters = data.centers;
      } catch (e) {
        cachedCenters = globalCenters;
      }
    }
    renderCmdResults("");
  };

  const closeModal = () => modal.classList.add("hidden");

  const renderCmdResults = (query) => {
    const list = cachedCenters || globalCenters || [];
    const q = query.trim().toLowerCase();
    const matches = list.filter((c) => {
      if (!q) return true;
      const svcMatch = (c.services || []).some((s) => s.name.toLowerCase().includes(q));
      return (
        c.name.toLowerCase().includes(q) ||
        c.area.toLowerCase().includes(q) ||
        c.pincode.toLowerCase().includes(q) ||
        c.category_name.toLowerCase().includes(q) ||
        svcMatch
      );
    });

    if (matches.length === 0) {
      resultsEl.innerHTML = `<div class="p-6 text-center text-xs text-slate-500">No service centers or packages matched "${escapeHtml(query)}".</div>`;
      return;
    }

    resultsEl.innerHTML = matches
      .map(
        (c) => `
      <div class="flex items-center justify-between gap-3 p-3 rounded-xl hover:bg-slate-100 transition">
        <a href="/service/${c.id}" class="flex-1 min-w-0">
          <div class="flex items-center gap-2">
            <span class="w-2 h-2 rounded-full shrink-0" style="background:${c.accent_color}"></span>
            <span class="font-bold text-xs text-slate-900 truncate">${escapeHtml(c.name)}</span>
            <span class="text-[10px] font-mono-num text-blue-600 shrink-0">~${c.wait_metrics.estimated_wait_mins}m</span>
          </div>
          <div class="text-[11px] text-slate-500 truncate mt-0.5">${escapeHtml(c.category_name)} • ${escapeHtml(c.area)} • ${c.services.length} packages</div>
        </a>
        <a href="/booking?center_id=${c.id}" class="btn-primary text-[11px] px-3 py-1.5 shrink-0">Book</a>
      </div>`
      )
      .join("");
  };

  if (openBtn) openBtn.addEventListener("click", openModal);
  if (closeBtn) closeBtn.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });
  input.addEventListener("input", () => renderCmdResults(input.value));

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (modal.classList.contains("hidden")) openModal();
      else closeModal();
    } else if (e.key === "Escape" && !modal.classList.contains("hidden")) {
      closeModal();
    }
  });
}

/* --------------------------------------------------------------------------
   3. HAVERSINE DISTANCE CALCULATION (KM)
   -------------------------------------------------------------------------- */
function computeDistanceKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) *
      Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return +(R * c).toFixed(1);
}

/* --------------------------------------------------------------------------
   4. HOMEPAGE: MAP, TELEMETRY ENGINE & WHAT-IF SIMULATOR
   -------------------------------------------------------------------------- */
async function initHomepageFeatures() {
  const mapEl = document.getElementById("google-map-canvas");
  const embedShell = document.getElementById("gmaps-embed-shell");
  if (!mapEl && !embedShell) return;

  // If Google Maps JS API Key IS configured, default directly to live Google JS Maps + Places pins
  if (window.HAS_GOOGLE_MAPS_KEY) {
    activeGoogleMapMode = "pins-radar";
  }

  window.addEventListener("slotnow:gmaps-ready", () => {
    if (typeof renderInteractiveMap === "function") renderInteractiveMap();
  });
  window.addEventListener("slotnow:gmaps-auth-failed", () => {
    googleMapInstance = null;
    googleMarkers = [];
    if (typeof renderInteractiveMap === "function") renderInteractiveMap();
  });

  try {
    const res = await fetch("/api/centers");
    const data = await res.json();
    if (data.status === "ok") {
      globalCenters = data.centers;
      updateDistances();
      renderNearbyRankedList();
      updateGoogleMapsModeUI();
      if (globalCenters.length > 0) {
        selectCenterOnMap(globalCenters[0].id);
      }
    }
  } catch (err) {
    console.error("Failed to fetch centers:", err);
  }

  // Google Maps Mode Switcher Tabs
  document.querySelectorAll("[data-gmap-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeGoogleMapMode = btn.getAttribute("data-gmap-mode");
      document.querySelectorAll("[data-gmap-mode]").forEach((b) => {
        const isOn = b.getAttribute("data-gmap-mode") === activeGoogleMapMode;
        b.classList.toggle("bg-blue-600", isOn);
        b.classList.toggle("text-white", isOn);
        b.classList.toggle("shadow-sm", isOn);
        b.classList.toggle("font-bold", isOn);
        b.classList.toggle("text-slate-600", !isOn);
        b.classList.toggle("font-semibold", !isOn);
      });
      updateGoogleMapsModeUI();
    });
  });

  // Category filter pills for Nearby & Map
  document.querySelectorAll("[data-map-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-map-filter]").forEach((b) => {
        b.classList.remove("bg-blue-600", "text-white", "font-bold");
        b.classList.add("bg-slate-100", "text-slate-700", "font-semibold");
      });
      btn.classList.remove("bg-slate-100", "text-slate-700", "font-semibold");
      btn.classList.add("bg-blue-600", "text-white", "font-bold");
      activeMapCategory = btn.getAttribute("data-map-filter");
      mapPinFocusCenter = false;
      renderNearbyRankedList();
      updateGoogleMapsEmbed();
      renderInteractiveMap();
      filterHomepageCards();
    });
  });

  const mapSearchInput = document.getElementById("map-search-input");
  const heroSearchInput = document.getElementById("hero-search-input");
  const heroCategorySelect = document.getElementById("search-category-select");

  if (mapSearchInput) {
    mapSearchInput.addEventListener("input", () => {
      mapPinFocusCenter = false;
      renderNearbyRankedList();
      updateGoogleMapsEmbed();
      renderInteractiveMap();
      filterHomepageCards();
    });
  }
  if (heroSearchInput) {
    heroSearchInput.addEventListener("input", () => {
      if (mapSearchInput) mapSearchInput.value = heroSearchInput.value;
      renderNearbyRankedList();
      renderInteractiveMap();
      filterHomepageCards();
    });
  }
  if (heroCategorySelect) {
    heroCategorySelect.addEventListener("change", () => {
      activeMapCategory = heroCategorySelect.value;
      mapPinFocusCenter = false;
      renderNearbyRankedList();
      updateGoogleMapsEmbed();
      renderInteractiveMap();
      filterHomepageCards();
    });
  }

  const geoBtn = document.getElementById("use-geolocation-btn");
  if (geoBtn) {
    geoBtn.addEventListener("click", () => {
      const statusEl = document.getElementById("geo-status-text");
      if (!navigator.geolocation) {
        if (statusEl) statusEl.textContent = "Browser geolocation unavailable — centering Google Maps on Meerut, UP.";
        updateDistances();
        renderNearbyRankedList();
        updateGoogleMapsEmbed();
        renderInteractiveMap();
        return;
      }
      if (statusEl) statusEl.textContent = "Acquiring GPS coordinates for nearby Google Maps...";
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          userCoords = { lat: pos.coords.latitude, lng: pos.coords.longitude, isLive: true };
          mapPinFocusCenter = false;
          updateDistances();
          renderNearbyRankedList();
          updateGoogleMapsEmbed();
          renderInteractiveMap();
          const nearest = getFilteredMapCenters().sort((a, b) => (a.distance_km || 0) - (b.distance_km || 0))[0];
          if (nearest) selectCenterOnMap(nearest.id);
          if (statusEl) {
            statusEl.textContent = `Live GPS (${userCoords.lat.toFixed(3)}° N, ${userCoords.lng.toFixed(3)}° E) • Nearby services sorted on Google Maps`;
          }
          showToast("Nearby services sorted & Google Maps centered on your location", "success");
        },
        () => {
          if (statusEl) statusEl.textContent = "Using Meerut, UP Hub (28.985° N, 77.706° E) for Nearby Search";
          mapPinFocusCenter = false;
          updateDistances();
          renderNearbyRankedList();
          updateGoogleMapsEmbed();
          renderInteractiveMap();
        }
      );
    });
  }

  initLiveCalculatorAndSimulator();
}

function updateGoogleMapsModeUI() {
  const embedShell = document.getElementById("gmaps-embed-shell");
  const mapEl = document.getElementById("google-map-canvas");
  if (activeGoogleMapMode === "pins-radar") {
    if (embedShell) embedShell.classList.add("hidden");
    if (mapEl) mapEl.classList.remove("hidden");
    renderInteractiveMap();
    if (leafletMap && typeof leafletMap.invalidateSize === "function") {
      setTimeout(() => leafletMap.invalidateSize(), 60);
    }
  } else {
    if (embedShell) embedShell.classList.remove("hidden");
    if (mapEl) mapEl.classList.add("hidden");
    updateGoogleMapsEmbed();
  }
}

function updateGoogleMapsEmbed() {
  const iframe = document.getElementById("gmaps-live-iframe");
  if (!iframe) return;

  const mapTypeFlag = activeGoogleMapMode === "embed-sat" ? "k" : "m";
  const selectedCenter = globalCenters.find((c) => c.id === selectedMapCenterId);
  const searchTyped = (document.getElementById("map-search-input")?.value || "").trim();
  const labelEl = document.getElementById("gmaps-active-query-label");
  const extSearch = document.getElementById("gmaps-search-external-link");
  const extDir = document.getElementById("gmaps-directions-external-link");

  let query = "";
  let zoom = 13;

  if (mapPinFocusCenter && selectedCenter) {
    query = `${selectedCenter.name}, ${selectedCenter.area}, ${selectedCenter.city}, ${selectedCenter.state}`;
    zoom = 15;
    if (labelEl) labelEl.textContent = `Google Maps focused on: ${selectedCenter.name} (${selectedCenter.city})`;
  } else if (searchTyped) {
    query = `${searchTyped} services India`;
    if (labelEl) labelEl.textContent = `Google Maps nearby search: "${searchTyped}"`;
  } else if (activeMapCategory && activeMapCategory !== "all") {
    const filtered = getFilteredMapCenters().sort((a, b) => (a.distance_km || 0) - (b.distance_km || 0));
    const catName = filtered[0] ? filtered[0].category_name : activeMapCategory.replace("-", " ");
    const locAnchor = userCoords.isLive ? `${userCoords.lat.toFixed(4)},${userCoords.lng.toFixed(4)}` : (filtered[0] ? `${filtered[0].city}, ${filtered[0].state}` : "Meerut, Uttar Pradesh");
    query = `${catName} near ${locAnchor}`;
    if (labelEl) labelEl.textContent = `Showing nearby ${catName} locations on Google Maps`;
  } else if (userCoords.isLive) {
    query = `${userCoords.lat.toFixed(5)},${userCoords.lng.toFixed(5)}`;
    zoom = 14;
    if (labelEl) labelEl.textContent = `Google Maps centered on your GPS location (${userCoords.lat.toFixed(3)}, ${userCoords.lng.toFixed(3)})`;
  } else if (selectedCenter) {
    query = `${selectedCenter.city}, ${selectedCenter.state}`;
    if (labelEl) labelEl.textContent = `Showing Google Maps services near ${selectedCenter.city}, ${selectedCenter.state}`;
  } else {
    query = "Meerut, Uttar Pradesh";
  }

  const nextSrc = `https://maps.google.com/maps?q=${encodeURIComponent(query)}&z=${zoom}&t=${mapTypeFlag}&output=embed`;
  if (iframe.getAttribute("src") !== nextSrc) {
    iframe.setAttribute("src", nextSrc);
  }
  if (extSearch) {
    extSearch.href = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
  }
  if (extDir && selectedCenter) {
    const originParam = userCoords.isLive ? `&origin=${userCoords.lat},${userCoords.lng}` : "";
    extDir.href = `https://www.google.com/maps/dir/?api=1${originParam}&destination=${selectedCenter.latitude},${selectedCenter.longitude}`;
  }
}

function renderNearbyRankedList() {
  const wrap = document.getElementById("nearby-ranked-list");
  if (!wrap) return;
  const sorted = [...getFilteredMapCenters()].sort((a, b) => (a.distance_km || 9999) - (b.distance_km || 9999));
  if (sorted.length === 0) {
    wrap.innerHTML = `<div class="text-xs text-slate-400 text-center py-4">No nearby services matched this filter.</div>`;
    return;
  }
  wrap.innerHTML = sorted
    .map((c) => {
      const isSelected = c.id === selectedMapCenterId;
      return `
        <button type="button" onclick="focusCenterOnGoogleMaps(${c.id}, false)"
          class="w-full text-left p-2.5 rounded-xl border transition flex items-center justify-between gap-2 ${
            isSelected
              ? "border-blue-600 bg-blue-600/10 ring-1 ring-blue-500/30"
              : "border-slate-200/80 bg-white hover:border-blue-400"
          }">
          <div class="min-w-0">
            <div class="text-xs font-semibold text-slate-900 truncate">${escapeHtml(c.name)}</div>
            <div class="text-[11px] font-light text-slate-400 truncate">${escapeHtml(c.city)} · ${escapeHtml(c.category_name)}</div>
          </div>
          <div class="text-right shrink-0">
            <div class="text-[11px] font-semibold text-blue-600 font-mono-num">${c.distance_km} km</div>
            <div class="text-[10px] font-light text-slate-400 font-mono-num">~${c.wait_metrics.estimated_wait_mins}m</div>
          </div>
        </button>`;
    })
    .join("");
}

window.focusCenterOnGoogleMaps = function (centerId, scrollToMap = true) {
  mapPinFocusCenter = true;
  selectCenterOnMap(centerId);
  updateGoogleMapsEmbed();
  renderNearbyRankedList();
  if (scrollToMap) {
    const mapSection = document.getElementById("google-maps-nearby");
    if (mapSection) mapSection.scrollIntoView({ behavior: "smooth", block: "start" });
  }
};

function updateDistances() {
  globalCenters.forEach((c) => {
    c.distance_km = computeDistanceKm(userCoords.lat, userCoords.lng, c.latitude, c.longitude);
  });
  document.querySelectorAll("[data-center-distance]").forEach((el) => {
    const cid = parseInt(el.getAttribute("data-center-distance"), 10);
    const found = globalCenters.find((x) => x.id === cid);
    if (found) el.textContent = `${found.distance_km} km • ~${found.wait_metrics.estimated_wait_mins}m`;
  });
}

function filterHomepageCards() {
  const q = (document.getElementById("map-search-input")?.value || "").toLowerCase().trim();
  document.querySelectorAll("[data-center-card]").forEach((card) => {
    const cat = card.getAttribute("data-category-slug") || "";
    const text = (card.getAttribute("data-search-text") || "").toLowerCase();
    const matchCat = activeMapCategory === "all" || cat === activeMapCategory;
    const matchQ = !q || text.includes(q);
    card.style.display = matchCat && matchQ ? "" : "none";
  });
}

/* --------------------------------------------------------------------------
   5. GOOGLE MAPS JS API (+ PLACES) / LEAFLET / VECTOR RADAR RENDERER
   -------------------------------------------------------------------------- */
function getFilteredMapCenters() {
  const q = (document.getElementById("map-search-input")?.value || "").toLowerCase().trim();
  return globalCenters.filter((c) => {
    const matchCat = activeMapCategory === "all" || c.category_slug === activeMapCategory;
    const matchQ =
      !q ||
      c.name.toLowerCase().includes(q) ||
      c.area.toLowerCase().includes(q) ||
      c.city.toLowerCase().includes(q) ||
      (c.state || "").toLowerCase().includes(q) ||
      c.pincode.toLowerCase().includes(q) ||
      c.address.toLowerCase().includes(q) ||
      (c.services || []).some((s) => s.name.toLowerCase().includes(q));
    return matchCat && matchQ;
  });
}

function updateLeafletThemeTiles() {
  if (!leafletMap || typeof L === "undefined") return;
  if (leafletTileLayer) {
    leafletMap.removeLayer(leafletTileLayer);
  }
  leafletTileLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
  }).addTo(leafletMap);
}

function renderInteractiveMap() {
  const mapEl = document.getElementById("google-map-canvas");
  if (!mapEl) return;

  const filtered = getFilteredMapCenters();

  // Option A: Full Google Maps JS API + Places Nearby Search (when API key configured)
  if (window.google && window.google.maps && window.HAS_GOOGLE_MAPS_KEY) {
    if (!googleMapInstance) {
      googleMapInstance = new google.maps.Map(mapEl, {
        center: { lat: userCoords.lat, lng: userCoords.lng },
        zoom: 12,
        mapTypeControl: true,
        streetViewControl: true,
      });
    }
    googleMarkers.forEach((m) => m.setMap(null));
    googleMarkers = [];
    const bounds = new google.maps.LatLngBounds();
    filtered.forEach((c) => {
      const marker = new google.maps.Marker({
        position: { lat: c.latitude, lng: c.longitude },
        map: googleMapInstance,
        title: `${c.name} (~${c.wait_metrics.estimated_wait_mins}m)`,
      });
      marker.addListener("click", () => selectCenterOnMap(c.id));
      googleMarkers.push(marker);
      bounds.extend(marker.getPosition());
    });
    if (filtered.length > 1) googleMapInstance.fitBounds(bounds);
    return;
  }

  // Option B: Real Interactive Leaflet Map
  if (typeof L !== "undefined") {
    if (!leafletMap) {
      mapEl.innerHTML = "";
      leafletMap = L.map(mapEl, { zoomControl: true }).setView([userCoords.lat, userCoords.lng], 12);
      updateLeafletThemeTiles();
      leafletMarkersLayer = L.layerGroup().addTo(leafletMap);
    }

    leafletMarkersLayer.clearLayers();

    // User location pulse marker
    const userIcon = L.divIcon({
      className: "sms-leaflet-pin-wrapper",
      html: `<div class="w-6 h-6 -ml-3 -mt-3 rounded-full bg-blue-500/25 flex items-center justify-center"><div class="w-3 h-3 rounded-full bg-blue-600 border-2 border-white shadow"></div></div>`,
    });
    L.marker([userCoords.lat, userCoords.lng], { icon: userIcon, interactive: false }).addTo(leafletMarkersLayer);

    const boundsPts = [];
    filtered.forEach((c) => {
      const isSelected = c.id === selectedMapCenterId;
      const pinHtml = `
        <div class="sms-map-pin ${isSelected ? "is-selected" : ""}">
          <span class="w-2 h-2 rounded-full shrink-0" style="background:${c.accent_color}"></span>
          <span>${escapeHtml(c.city ? `${c.area}, ${c.city}` : c.area)}</span>
          <span class="font-mono-num opacity-85">~${c.wait_metrics.estimated_wait_mins}m</span>
        </div>`;
      const icon = L.divIcon({
        className: "sms-leaflet-pin-wrapper",
        html: pinHtml,
        iconSize: [0, 0],
      });
      const marker = L.marker([c.latitude, c.longitude], { icon, zIndexOffset: isSelected ? 500 : 100 });
      marker.on("click", () => selectCenterOnMap(c.id));
      marker.addTo(leafletMarkersLayer);
      boundsPts.push([c.latitude, c.longitude]);
    });
    if (boundsPts.length > 1 && !leafletMap._slotnowFitted) {
      leafletMap.fitBounds(boundsPts, { padding: [36, 36], maxZoom: 12 });
      leafletMap._slotnowFitted = true;
    } else if (boundsPts.length === 1) {
      leafletMap.panTo(boundsPts[0], { animate: true });
    }
    return;
  }

  // Option C: Offline Architectural Vector Map Fallback (Dynamic Bounds Across Indian Cities)
  let minLat = 28.50, maxLat = 29.10, minLng = 77.20, maxLng = 77.85;
  if (filtered.length > 0) {
    const lats = filtered.map((c) => Number(c.latitude)).filter((n) => !Number.isNaN(n));
    const lngs = filtered.map((c) => Number(c.longitude)).filter((n) => !Number.isNaN(n));
    if (lats.length && lngs.length) {
      const rawMinLat = Math.min(...lats), rawMaxLat = Math.max(...lats);
      const rawMinLng = Math.min(...lngs), rawMaxLng = Math.max(...lngs);
      const padLat = Math.max(0.06, (rawMaxLat - rawMinLat) * 0.25);
      const padLng = Math.max(0.08, (rawMaxLng - rawMinLng) * 0.25);
      minLat = rawMinLat - padLat;
      maxLat = rawMaxLat + padLat;
      minLng = rawMinLng - padLng;
      maxLng = rawMaxLng + padLng;
    }
  }

  const pinsHtml = filtered
    .map((c) => {
      const yPct = Math.max(12, Math.min(88, 100 - ((c.latitude - minLat) / (maxLat - minLat)) * 78 - 10));
      const xPct = Math.max(10, Math.min(90, ((c.longitude - minLng) / (maxLng - minLng)) * 80 + 10));
      const isSelected = c.id === selectedMapCenterId;
      return `
        <button type="button" onclick="selectCenterOnMap(${c.id})" style="top: ${yPct}%; left: ${xPct}%;"
          class="absolute z-20 focus:outline-none ${isSelected ? "z-30" : ""}">
          <div class="sms-map-pin ${isSelected ? "is-selected" : ""}">
            <span class="w-2 h-2 rounded-full" style="background:${c.accent_color}"></span>
            <span>${escapeHtml(c.city ? `${c.area}, ${c.city}` : c.area)}</span>
            <span class="font-mono-num">~${c.wait_metrics.estimated_wait_mins}m</span>
          </div>
        </button>`;
    })
    .join("");

  const userY = Math.max(12, Math.min(88, 100 - ((userCoords.lat - minLat) / (maxLat - minLat)) * 78 - 10));
  const userX = Math.max(12, Math.min(88, ((userCoords.lng - minLng) / (maxLng - minLng)) * 80 + 10));

  mapEl.innerHTML = `
    <div class="relative w-full h-full bg-slate-100 overflow-hidden select-none">
      <svg class="absolute inset-0 w-full h-full opacity-60" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <pattern id="map-grid" width="44" height="44" patternUnits="userSpaceOnUse">
            <path d="M 44 0 L 0 0 0 44" fill="none" stroke="#94a3b8" stroke-width="0.6"/>
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#map-grid)" />
        <path d="M 0 260 Q 320 210 640 245 T 1200 180" fill="none" stroke="#60a5fa" stroke-width="9" stroke-linecap="round"/>
        <path d="M 220 0 Q 290 250 380 500" fill="none" stroke="#cbd5e1" stroke-width="7" stroke-linecap="round"/>
        <circle cx="340" cy="230" r="95" fill="none" stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="6 6"/>
      </svg>
      <div class="absolute top-3 left-3 z-20 flex items-center gap-2 bg-white/90 backdrop-blur-md px-3 py-1.5 rounded-full border border-slate-200 shadow-sm text-[11px] font-semibold text-slate-900">
        <span class="live-dot"></span>
        <span>SlotNow Vector Map (${filtered.length} Providers)</span>
      </div>
      <div style="top: ${userY}%; left: ${userX}%;" class="absolute -translate-x-1/2 -translate-y-1/2 z-10 pointer-events-none">
        <div class="w-8 h-8 rounded-full bg-blue-500/20 flex items-center justify-center animate-pulse">
          <div class="w-3 h-3 rounded-full bg-blue-600 border-2 border-white shadow"></div>
        </div>
      </div>
      ${pinsHtml}
    </div>`;
}

window.selectCenterOnMap = function (centerId) {
  selectedMapCenterId = centerId;
  renderInteractiveMap();
  renderNearbyRankedList();

  const c = globalCenters.find((x) => x.id === centerId);
  if (!c) return;

  if (leafletMap && typeof L !== "undefined") {
    leafletMap.panTo([c.latitude, c.longitude], { animate: true });
  }
  if (googleMapInstance && window.google && window.google.maps) {
    googleMapInstance.panTo({ lat: c.latitude, lng: c.longitude });
  }

  const panel = document.getElementById("map-selected-center-panel");
  if (!panel) return;

  const hoursHtml = (c.operating_hours || [])
    .map(
      (h) =>
        `<div class="flex justify-between text-[11px] text-slate-600"><span>${escapeHtml(h.day_range)}</span><span class="font-semibold font-mono-num">${h.is_closed ? "Closed" : `${h.open_time} – ${h.close_time}`}</span></div>`
    )
    .join("");

  const servicesHtml = (c.services || [])
    .slice(0, 3)
    .map(
      (s) =>
        `<a href="/booking?center_id=${c.id}&service_id=${s.id}" class="text-[11px] px-2.5 py-1 rounded-full bg-white border border-blue-600/15 text-slate-700 hover:border-blue-500 transition">${escapeHtml(s.name)} (${s.avg_duration_mins}m)</a>`
    )
    .join("");

  const gmapsDirectionsUrl = `https://www.google.com/maps/dir/?api=1&destination=${c.latitude},${c.longitude}`;
  const gmapsStreetViewUrl = `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${c.latitude},${c.longitude}`;

  panel.innerHTML = `
    <div class="space-y-3.5">
      <div class="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="text-[10px] font-semibold px-2.5 py-0.5 rounded-full" style="background:${c.accent_color}20; color:${c.accent_color}">
              ${escapeHtml(c.category_name)}
            </span>
            <span class="text-[10px] font-medium px-2 py-0.5 rounded-full ${c.is_open_now ? "bg-blue-600/15 text-blue-700" : "bg-slate-500/15 text-slate-500"}">
              ${c.is_open_now ? "Open" : "Closed"}
            </span>
            <span class="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-200/80 text-slate-800 font-mono-num">
              ${(c.review_count || 0) === 0 || (c.rating || 0) === 0 ? "New" : `★ ${Number(c.rating).toFixed(1)}(${c.review_count})`}
            </span>
          </div>
          <h3 class="font-display text-base font-semibold mt-2 text-slate-900">${escapeHtml(c.name)}</h3>
          <p class="text-[11px] font-light text-slate-500 mt-0.5">${escapeHtml(c.area)}, ${escapeHtml(c.city)} · <strong class="font-semibold text-blue-600">₹${Math.round(c.min_price ?? 0)}</strong><span class="font-light text-slate-400">/onwards</span></p>
        </div>
        <span class="text-[11px] font-semibold px-2.5 py-1 rounded-full bg-blue-600/12 text-blue-700 shrink-0 font-mono-num">
          ${c.distance_km || 2.4} km
        </span>
      </div>

      <div class="grid grid-cols-3 gap-2 p-2.5 rounded-2xl bg-white border border-blue-600/10 text-center">
        <div>
          <div class="text-[10px] font-light text-slate-400">Wait</div>
          <div class="text-sm font-bold text-blue-600 font-mono-num">~${c.wait_metrics.estimated_wait_mins}m</div>
        </div>
        <div>
          <div class="text-[10px] font-light text-slate-400">Ahead</div>
          <div class="text-sm font-bold font-mono-num">${c.wait_metrics.customers_ahead}</div>
        </div>
        <div>
          <div class="text-[10px] font-light text-slate-400">Staff</div>
          <div class="text-sm font-bold text-indigo-600 font-mono-num">${c.wait_metrics.available_staff}/${c.wait_metrics.total_staff}</div>
        </div>
      </div>

      <div class="flex flex-wrap gap-1.5">${servicesHtml}</div>

      <div class="flex flex-wrap gap-2 pt-1">
        <a href="/booking?center_id=${c.id}" class="btn-accent text-xs px-4 py-2 flex-1 text-center">Book</a>
        <a href="${gmapsDirectionsUrl}" target="_blank" rel="noopener noreferrer" class="btn-secondary text-xs px-3 py-2 text-center">Directions</a>
        <a href="${gmapsStreetViewUrl}" target="_blank" rel="noopener noreferrer" class="btn-secondary text-xs px-3 py-2 text-center">360°</a>
      </div>
    </div>`;
};

/* --------------------------------------------------------------------------
   6. HOMEPAGE WAIT PREDICTOR & NON-DESTRUCTIVE WHAT-IF SIMULATOR
   -------------------------------------------------------------------------- */
function initLiveCalculatorAndSimulator() {
  const centerSel = document.getElementById("live-calc-center");
  const svcSel = document.getElementById("live-calc-service");
  const dateInput = document.getElementById("live-calc-date");
  const qSlider = document.getElementById("sim-queue-slider");
  const sSlider = document.getElementById("sim-staff-slider");
  const oSlider = document.getElementById("sim-ongoing-slider");
  const resetBtn = document.getElementById("reset-simulator-btn");

  if (!centerSel) return;

  const populateServicesDropdown = (centerId) => {
    if (!svcSel) return;
    const center = globalCenters.find((x) => x.id === centerId);
    if (!center || !center.services) return;
    svcSel.innerHTML = center.services
      .map((s) => `<option value="${s.id}">${escapeHtml(s.name)} (${s.avg_duration_mins}m • ₹${Math.round(s.price)})</option>`)
      .join("");
  };

  const refreshFromDb = async () => {
    const cid = centerSel.value;
    const sid = svcSel ? svcSel.value : "";
    const dt = dateInput ? dateInput.value : "";
    const slotsLink = document.getElementById("live-view-all-slots-link");
    if (slotsLink) slotsLink.href = `/booking?center_id=${cid}&service_id=${sid}&date=${dt}`;

    try {
      const res = await fetch(`/api/waiting-time?center_id=${cid}&service_id=${sid}&date=${dt}`);
      const data = await res.json();
      if (data.status === "ok") {
        const wm = data.wait_metrics;
        updateCalculatorUI(wm, data.recommendations);
        if (qSlider) qSlider.value = wm.current_queue_length;
        if (sSlider) sSlider.value = wm.available_staff;
        if (oSlider) oSlider.value = wm.ongoing_services;
        syncSimulatorValueLabels();
      }
    } catch (e) {
      console.error(e);
    }
  };

  const syncSimulatorValueLabels = () => {
    const qVal = document.getElementById("sim-queue-val");
    const sVal = document.getElementById("sim-staff-val");
    const oVal = document.getElementById("sim-ongoing-val");
    if (qVal && qSlider) qVal.textContent = qSlider.value;
    if (sVal && sSlider) sVal.textContent = sSlider.value;
    if (oVal && oSlider) oVal.textContent = oSlider.value;
  };

  const runSimulatorPreview = async () => {
    syncSimulatorValueLabels();
    const cid = centerSel.value;
    const sid = svcSel ? svcSel.value : "";
    const dt = dateInput ? dateInput.value : "";
    const q = qSlider ? qSlider.value : 0;
    const s = sSlider ? sSlider.value : 1;
    const o = oSlider ? oSlider.value : 0;

    try {
      const res = await fetch(
        `/api/simulate-preview?center_id=${cid}&service_id=${sid}&date=${dt}&queue_length=${q}&available_staff=${s}&ongoing_services=${o}`
      );
      const data = await res.json();
      if (data.status === "ok") {
        updateCalculatorUI(data.simulated, null);
      }
    } catch (e) {
      console.error(e);
    }
  };

  centerSel.addEventListener("change", () => {
    populateServicesDropdown(parseInt(centerSel.value, 10));
    refreshFromDb();
  });
  if (svcSel) svcSel.addEventListener("change", refreshFromDb);
  if (dateInput) dateInput.addEventListener("change", refreshFromDb);

  [qSlider, sSlider, oSlider].forEach((sl) => {
    if (sl) sl.addEventListener("input", runSimulatorPreview);
  });

  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      refreshFromDb();
      showToast("Reset simulator to live center telemetry", "info");
    });
  }
}

function updateCalculatorUI(wm, recs) {
  const setTxt = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val;
  };

  setTxt("calc-wait-mins", `~${wm.estimated_wait_mins}m`);
  setTxt("calc-wait-range", wm.estimated_range || "");
  setTxt("calc-customers-ahead", wm.customers_ahead);
  setTxt("calc-start-time", wm.estimated_start_time);
  setTxt("calc-finish-time", `Ends ~${wm.estimated_completion_time}`);
  setTxt("calc-token", wm.current_token_number);

  const badge = document.getElementById("calc-status-badge");
  if (badge) {
    badge.textContent = wm.queue_status;
    badge.className = "status-badge";
    if (wm.queue_status === "Low") badge.classList.add("status-low");
    else if (wm.queue_status === "Normal") badge.classList.add("status-normal");
    else if (wm.queue_status === "Busy") badge.classList.add("status-busy");
    else badge.classList.add("status-peak");
  }

  // Update stacked breakdown bar
  if (wm.breakdown) {
    const b = wm.breakdown;
    const total = Math.max(1, b.queue_load_mins + b.ongoing_load_mins + b.slot_load_mins + b.buffer_mins);
    const setBar = (id, mins) => {
      const el = document.getElementById(id);
      if (el) el.style.width = `${Math.max(4, (mins / total) * 100)}%`;
    };
    setBar("bar-queue", b.queue_load_mins);
    setBar("bar-ongoing", b.ongoing_load_mins);
    setBar("bar-slot", b.slot_load_mins);
    setBar("bar-buffer", b.buffer_mins);

    setTxt("bd-queue", `${b.queue_load_mins}m`);
    setTxt("bd-ongoing", `${b.ongoing_load_mins}m`);
    setTxt("bd-slot", `${b.slot_load_mins}m`);
    setTxt("bd-buffer", `${b.buffer_mins}m`);
    setTxt("calc-formula-summary", `${b.mode} • ${b.available_staff} active staff • ${b.avg_duration_mins}m service`);
  }

  const recContainer = document.getElementById("live-recommended-slots");
  if (recContainer && recs && recs.recommended_slots) {
    if (recs.is_closed) {
      recContainer.innerHTML = `<div class="p-4 rounded-2xl bg-rose-500/10 text-rose-600 text-xs font-semibold">Center is closed on the selected date.</div>`;
      return;
    }
    if (recs.recommended_slots.length === 0) {
      recContainer.innerHTML = `<div class="p-4 rounded-2xl bg-white/5 text-xs text-neutral-400 text-center">No open slots left today. Try tomorrow's date.</div>`;
      return;
    }
    recContainer.innerHTML = recs.recommended_slots
      .map(
        (s) => `
      <a href="/booking?center_id=${wm.center_id}&service_id=${wm.service_id || ""}&slot=${s.time}&date=${recs.date}"
         class="block p-3.5 rounded-2xl border border-blue-500/35 bg-blue-500/10 hover:bg-blue-500/20 transition">
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-2">
            <span class="text-sm font-extrabold text-white font-mono-num">${s.time}</span>
            <span class="text-[10px] font-bold px-2 py-0.5 rounded-full bg-blue-500/25 text-sky-300">${escapeHtml(s.crowd_level)}</span>
          </div>
          <span class="text-xs font-bold text-sky-300 font-mono-num">~${s.expected_wait_mins}m wait</span>
        </div>
        <p class="text-[11px] text-slate-300 mt-1">${escapeHtml(s.recommendation_reason)}</p>
      </a>`
      )
      .join("");
  }
}

/* --------------------------------------------------------------------------
   7. REAL SUPPORT CONCIERGE FORM
   -------------------------------------------------------------------------- */
function initSupportForm() {
  const form = document.getElementById("support-ticket-form");
  const toastEl = document.getElementById("support-toast");
  if (!form) return;

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formData = new FormData(form);
    const payload = {
      name: formData.get("name"),
      email: formData.get("email"),
      topic: formData.get("topic"),
      message: formData.get("message"),
    };

    try {
      const res = await fetch("/api/support", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getMetaCsrfToken(),
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.status === "ok") {
        if (toastEl) {
          toastEl.textContent = data.message;
          toastEl.classList.remove("hidden");
        }
        showToast(data.message, "success");
        form.reset();
      } else {
        showToast(data.message || "Could not submit ticket", "error");
      }
    } catch (err) {
      showToast("Network error while submitting ticket.", "error");
    }
  });
}

/* --------------------------------------------------------------------------
   8. DIRECTORY PAGE GPS SORT & QUICK FILTER
   -------------------------------------------------------------------------- */
function initDirectoryEnhancements() {
  if (document.querySelector(".ref-explore")) return;
  const grid = document.getElementById("services-directory-grid");
  if (!grid) return;

  const lowToggle = document.getElementById("dir-low-queue-toggle");
  const gpsSortBtn = document.getElementById("dir-gps-sort-btn");
  let onlyLowNormal = false;

  if (lowToggle) {
    lowToggle.addEventListener("click", () => {
      onlyLowNormal = !onlyLowNormal;
      lowToggle.classList.toggle("bg-violet-600", onlyLowNormal);
      lowToggle.classList.toggle("text-white", onlyLowNormal);
      grid.querySelectorAll("[data-dir-card]").forEach((card) => {
        const st = card.getAttribute("data-queue-status");
        const keep = !onlyLowNormal || st === "Low" || st === "Normal";
        card.style.display = keep ? "" : "none";
      });
    });
  }

  if (gpsSortBtn) {
    gpsSortBtn.addEventListener("click", () => {
      const applySort = (lat, lng) => {
        const cards = Array.from(grid.querySelectorAll("[data-dir-card]"));
        cards.forEach((card) => {
          const d = computeDistanceKm(
            lat,
            lng,
            parseFloat(card.getAttribute("data-lat")),
            parseFloat(card.getAttribute("data-lng"))
          );
          card.setAttribute("data-dist-km", d);
          const cid = card.getAttribute("data-center-id");
          const label = card.querySelector(`[data-dir-distance="${cid}"]`);
          if (label) label.textContent = `• ${d} km away`;
        });
        cards.sort((a, b) => parseFloat(a.getAttribute("data-dist-km")) - parseFloat(b.getAttribute("data-dist-km")));
        cards.forEach((c) => grid.appendChild(c));
        showToast("Sorted centers by distance from your location", "success");
      };

      if (navigator.geolocation) {
        navigator.geolocation.getCurrentPosition(
          (pos) => applySort(pos.coords.latitude, pos.coords.longitude),
          () => applySort(userCoords.lat, userCoords.lng)
        );
      } else {
        applySort(userCoords.lat, userCoords.lng);
      }
    });
  }
}

/* --------------------------------------------------------------------------
   9. SERVICE DETAILS INTERACTIVE PACKAGE SELECTION
   -------------------------------------------------------------------------- */
function initServiceDetailSelector() {
  const container = document.querySelector("[data-detail-center-id]");
  if (!container) return;

  const centerId = container.getAttribute("data-detail-center-id");
  const serviceRows = container.querySelectorAll("[data-detail-service-id]");

  serviceRows.forEach((row) => {
    row.addEventListener("click", async (e) => {
      if (e.target.closest("a")) return; // Allow Book button click through
      const serviceId = row.getAttribute("data-detail-service-id");

      serviceRows.forEach((r) => {
        r.classList.remove("border-blue-600", "bg-blue-600/5", "ring-1", "ring-blue-500/30");
        r.classList.add("border-slate-200");
      });
      row.classList.add("border-blue-600", "bg-blue-600/5", "ring-1", "ring-blue-500/30");

      try {
        const res = await fetch(`/api/waiting-time?center_id=${centerId}&service_id=${serviceId}`);
        const data = await res.json();
        if (data.status !== "ok") return;

        const wm = data.wait_metrics;
        const recs = data.recommendations;
        const waitEl = document.getElementById("detail-wait-mins");
        const aheadEl = document.getElementById("detail-ahead");
        const startEl = document.getElementById("detail-start-time");
        const svcNameEl = document.getElementById("detail-active-svc-name");
        const bookBtn = document.getElementById("detail-primary-book-btn");
        const recEl = document.getElementById("detail-recommended-slots");

        if (waitEl) waitEl.textContent = `~${wm.estimated_wait_mins}m`;
        if (aheadEl) aheadEl.textContent = wm.customers_ahead;
        if (startEl) startEl.textContent = wm.estimated_start_time;
        if (svcNameEl) svcNameEl.textContent = wm.service_name;
        if (bookBtn) bookBtn.href = `/booking?center_id=${centerId}&service_id=${serviceId}`;

        if (recEl && recs) {
          recEl.innerHTML = recs.recommended_slots.length
            ? recs.recommended_slots
                .slice(0, 3)
                .map(
                  (r) => `
              <a href="/booking?center_id=${centerId}&service_id=${serviceId}&slot=${r.time}&date=${recs.date}"
                 class="block p-3 rounded-xl border border-blue-400/30 bg-blue-500/15 hover:bg-blue-500/25 transition text-xs">
                <div class="flex items-center justify-between">
                  <span class="font-bold text-white font-mono-num">${r.time}</span>
                  <span class="text-sky-300 font-bold font-mono-num">~${r.expected_wait_mins}m wait</span>
                </div>
                <p class="text-[11px] text-slate-300 mt-0.5">${escapeHtml(r.recommendation_reason)}</p>
              </a>`
                )
                .join("")
            : `<div class="p-4 rounded-xl bg-white/5 text-xs text-slate-400">No open slots left today.</div>`;
        }
      } catch (err) {
        console.error(err);
      }
    });
  });
}

/* --------------------------------------------------------------------------
   10. ZERO-RELOAD BOOKING & EXPRESS WALK-IN STUDIO
   -------------------------------------------------------------------------- */
function initBookingStudio() {
  const form = document.getElementById("booking-studio-form");
  if (!form || !window.BOOKING_CENTERS_CATALOG) return;

  const centerSel = document.getElementById("booking-center-select");
  const serviceSel = document.getElementById("booking-service-select");
  const dateInput = document.getElementById("booking-date-input");
  const modeInput = document.getElementById("booking-mode-input");
  const timeInput = document.getElementById("selected-appointment-time");
  const scheduledPanel = document.getElementById("booking-scheduled-panel");
  const walkinPanel = document.getElementById("booking-walkin-panel");
  const dateWrap = document.getElementById("booking-date-field-wrap");
  const submitBtn = document.getElementById("booking-submit-btn");

  const applyAdaptiveFieldLabels = (categorySlug) => {
    const label = document.getElementById("adaptive-context-label");
    const input = document.getElementById("adaptive-context-input");
    if (!label || !input) return;

    if (categorySlug === "healthcare" || categorySlug === "clinics-healthcare") {
      label.textContent = "Patient Age & Consultation Reason";
      input.placeholder = "e.g. Age 32 • General Physician / Dental / X-Ray";
    } else if (categorySlug === "salon") {
      label.textContent = "Style Preference & Hair / Grooming Notes";
      input.placeholder = "e.g. Classic fade + beard trim / Sensitive skin";
    } else if (categorySlug === "tutor") {
      label.textContent = "Student Class, Subject & Exam Goal";
      input.placeholder = "e.g. Class 12 CBSE • Physics & Calculus";
    } else if (categorySlug === "consultant") {
      label.textContent = "Consultation Topic & Document / Case Context";
      input.placeholder = "e.g. FY25-26 ITR & GST filing / Property agreement review";
    } else if (categorySlug === "coach") {
      label.textContent = "Training Goal & Experience Level";
      input.placeholder = "e.g. Marathon pacing / Beginner badminton footwork";
    } else if (categorySlug === "home-service") {
      label.textContent = "Appliance / Repair Issue & Floor Access";
      input.placeholder = "e.g. 1.5 Ton Split AC not cooling • 2nd Floor";
    } else if (categorySlug === "automobile" || categorySlug === "car-wash-detailing" || categorySlug === "vehicle-service-repair") {
      label.textContent = "Vehicle Make, Model & Reg No.";
      input.placeholder = "e.g. Maruti Brezza • UP-15-AB-2026";
    } else {
      label.textContent = "Service / Consultation Context";
      input.placeholder = "e.g. Brief requirement or special request";
    }
  };

  const syncCenterServices = (centerId) => {
    const c = window.BOOKING_CENTERS_CATALOG.find((x) => x.id === parseInt(centerId, 10));
    if (!c) return null;
    serviceSel.innerHTML = (c.services || [])
      .map(
        (s) =>
          `<option value="${s.id}">${escapeHtml(s.name)} (${s.avg_duration_mins}m • ₹${Math.round(s.price)})</option>`
      )
      .join("");
    applyAdaptiveFieldLabels(c.category_slug);
    const titleEl = document.getElementById("booking-summary-center");
    const addrEl = document.getElementById("booking-summary-address");
    const gmapsLinkEl = document.getElementById("booking-summary-gmaps-link");
    if (titleEl) titleEl.textContent = c.name;
    if (addrEl) addrEl.textContent = `${c.address}${c.city ? ` · ${c.city}` : ""}${c.state ? `, ${c.state}` : ""}`;
    if (gmapsLinkEl && c.latitude && c.longitude) {
      gmapsLinkEl.href = `https://www.google.com/maps/dir/?api=1&destination=${c.latitude},${c.longitude}`;
    }
    return c;
  };

  const updateBookingModeUI = (mode) => {
    modeInput.value = mode;
    document.querySelectorAll("[data-booking-mode]").forEach((btn) => {
      const active = btn.getAttribute("data-booking-mode") === mode;
      btn.classList.toggle("is-active", active);
    });

    if (mode === "walkin") {
      scheduledPanel.classList.add("hidden");
      walkinPanel.classList.remove("hidden");
      dateWrap.classList.add("opacity-50", "pointer-events-none");
      if (dateInput && window.TODAY_DATE_STR) dateInput.value = window.TODAY_DATE_STR;
      if (submitBtn) submitBtn.textContent = "Claim Token";
    } else {
      scheduledPanel.classList.remove("hidden");
      walkinPanel.classList.add("hidden");
      dateWrap.classList.remove("opacity-50", "pointer-events-none");
      if (submitBtn) submitBtn.textContent = "Confirm Slot";
    }
    refreshBookingPrediction();
  };

  const refreshBookingPrediction = async () => {
    const cid = centerSel.value;
    const sid = serviceSel.value;
    const dt = dateInput.value;
    const mode = modeInput.value;

    const c = window.BOOKING_CENTERS_CATALOG.find((x) => x.id === parseInt(cid, 10));
    const svc = c ? (c.services || []).find((s) => s.id === parseInt(sid, 10)) : null;

    if (svc) {
      const priceEl = document.getElementById("booking-summary-price");
      const durEl = document.getElementById("booking-summary-duration");
      if (priceEl) priceEl.textContent = `₹${Math.round(svc.price)}`;
      if (durEl) durEl.textContent = `${svc.avg_duration_mins} mins`;
    }

    try {
      const res = await fetch(`/api/waiting-time?center_id=${cid}&service_id=${sid}&date=${dt}`);
      const data = await res.json();
      if (data.status !== "ok") return;

      const wm = data.wait_metrics;
      const recs = data.recommendations;

      // Update hours pill & staff count
      const hoursPill = document.getElementById("booking-hours-pill");
      if (hoursPill && recs.operating_hours) {
        hoursPill.textContent = recs.is_closed
          ? "Closed on selected day"
          : `Hours: ${recs.operating_hours.open_time} – ${recs.operating_hours.close_time}`;
      }
      const capLabel = document.getElementById("booking-staff-capacity-label");
      if (capLabel) {
        capLabel.innerHTML = `Concurrent Bays/Staff: <strong class="font-mono-num">${recs.available_staff_capacity_per_slot}</strong>`;
      }

      // Walk-In panel telemetry
      const wq = document.getElementById("walkin-queue-len");
      const wt = document.getElementById("walkin-serving-token");
      const ww = document.getElementById("walkin-est-wait");
      if (wq) wq.textContent = `${wm.current_queue_length} waiting`;
      if (wt) wt.textContent = wm.current_token_number;
      if (ww) ww.textContent = `~${wm.walkin_wait_mins}m`;

      const sumQ = document.getElementById("booking-summary-queue");
      const sumS = document.getElementById("booking-summary-staff");
      if (sumQ) sumQ.textContent = `${wm.current_queue_length} customers`;
      if (sumS) sumS.textContent = `${wm.available_staff} / ${wm.total_staff}`;

      // Render Recommended Grid & Full Matrix
      const recGrid = document.getElementById("booking-recommended-grid");
      const allGrid = document.getElementById("booking-all-slots-grid");

      if (recs.is_closed) {
        const reasonMsg = escapeHtml(recs.closed_reason || `Center is closed on ${dt}.`);
        if (recGrid) recGrid.innerHTML = `<div class="col-span-full text-xs text-rose-500">${reasonMsg}</div>`;
        if (allGrid) allGrid.innerHTML = `<div class="col-span-full p-6 rounded-2xl bg-rose-500/10 text-center text-xs font-semibold text-rose-600">${reasonMsg} Please choose another date.</div>`;
        timeInput.value = "";
      } else {
        const openSlots = recs.all_slots.filter((s) => s.is_available);
        let chosen = openSlots.find((s) => s.time === timeInput.value);
        if (!chosen) {
          chosen = recs.recommended_slots[0] || openSlots[0] || null;
        }
        timeInput.value = chosen ? chosen.time : "";

        if (recGrid) {
          recGrid.innerHTML = recs.recommended_slots.length
            ? recs.recommended_slots
                .map(
                  (r) => `
              <button type="button" onclick="selectBookingTimeSlot('${r.time}', '${r.expected_wait_mins}', '${r.estimated_start_time}', '${r.estimated_completion_time}')"
                class="p-3 rounded-xl border border-violet-200 bg-white text-left hover:border-violet-500 transition">
                <div class="flex items-center justify-between">
                  <span class="text-sm font-extrabold font-mono-num text-slate-950">${r.time}</span>
                  <span class="text-[10px] font-bold font-mono-num" style="color:var(--sn-primary,#6C47FF);">~${r.expected_wait_mins}m</span>
                </div>
                <div class="text-[10px] text-slate-500 mt-1">${escapeHtml(r.crowd_level)} • ${r.remaining_capacity}/${r.max_capacity} open</div>
              </button>`
                )
                .join("")
            : `<div class="col-span-full text-xs text-slate-500">No open slots remain for ${dt}. Try Tomorrow above.</div>`;
        }

        if (allGrid) {
          allGrid.innerHTML = recs.all_slots
            .map((slot) => {
              if (!slot.is_available) {
                return `
                  <button type="button" disabled class="p-2.5 rounded-xl border border-slate-200/70 bg-slate-100/70 opacity-45 cursor-not-allowed text-center">
                    <div class="text-xs font-bold line-through font-mono-num">${slot.time}</div>
                    <div class="text-[10px] ${slot.is_past ? "text-slate-500" : "text-rose-500"} font-semibold">${slot.is_past ? "Elapsed" : "Full"}</div>
                  </button>`;
              }
              const isSelected = chosen && slot.time === chosen.time;
              return `
                <button type="button" data-slot-btn="${slot.time}"
                  onclick="selectBookingTimeSlot('${slot.time}', '${slot.expected_wait_mins}', '${slot.estimated_start_time}', '${slot.estimated_completion_time}')"
                  class="p-2.5 rounded-xl border text-center transition ${
                    isSelected
                      ? "ring-2 ring-blue-600 bg-blue-600 text-white border-blue-600 shadow-sm"
                      : "border-blue-600/15 bg-slate-50 text-slate-900 hover:border-blue-500"
                  }">
                  <div class="text-xs font-extrabold font-mono-num">${slot.time}</div>
                  <div class="text-[10px] opacity-85 font-mono-num">~${slot.expected_wait_mins}m</div>
                  <div class="text-[9px] mt-0.5 font-semibold ${isSelected ? "text-sky-200" : slot.is_recommended ? "text-blue-600" : "text-slate-400"}">
                    ${slot.is_recommended ? "★ Best • " : ""}${slot.remaining_capacity}/${slot.max_capacity} free
                  </div>
                </button>`;
            })
            .join("");
        }

        // Sync sticky summary card
        const slotLabel = document.getElementById("booking-summary-slot-label");
        const sumSlot = document.getElementById("booking-summary-slot");
        const sumWait = document.getElementById("booking-summary-wait");
        const sumStart = document.getElementById("booking-summary-start");

        if (mode === "walkin") {
          if (slotLabel) slotLabel.textContent = "Queue Mode";
          if (sumSlot) sumSlot.textContent = "Express Walk-In";
          if (sumWait) sumWait.textContent = `~${wm.walkin_wait_mins} mins`;
          if (sumStart) sumStart.textContent = `${wm.estimated_start_time} – ${wm.estimated_completion_time}`;
        } else if (chosen) {
          if (slotLabel) slotLabel.textContent = "Selected Slot";
          if (sumSlot) sumSlot.textContent = chosen.time;
          if (sumWait) sumWait.textContent = `~${chosen.expected_wait_mins} mins`;
          if (sumStart) sumStart.textContent = `${chosen.estimated_start_time} – ${chosen.estimated_completion_time}`;
        } else {
          if (slotLabel) slotLabel.textContent = "Selected Slot";
          if (sumSlot) sumSlot.textContent = "None Open";
          if (sumWait) sumWait.textContent = "—";
          if (sumStart) sumStart.textContent = "Select another date";
        }
      }

      const nextUrl = `/booking?center_id=${cid}&service_id=${sid}&date=${dt}&slot=${timeInput.value}&mode=${mode}`;
      window.history.replaceState({}, "", nextUrl);
    } catch (err) {
      console.error(err);
    }
  };

  // Init adaptive label for starting center
  const initialCenter = window.BOOKING_CENTERS_CATALOG.find((x) => x.id === parseInt(centerSel.value, 10));
  if (initialCenter) applyAdaptiveFieldLabels(initialCenter.category_slug);

  centerSel.addEventListener("change", () => {
    syncCenterServices(centerSel.value);
    refreshBookingPrediction();
  });
  serviceSel.addEventListener("change", refreshBookingPrediction);
  dateInput.addEventListener("change", refreshBookingPrediction);

  document.querySelectorAll("[data-booking-mode]").forEach((btn) => {
    btn.addEventListener("click", () => updateBookingModeUI(btn.getAttribute("data-booking-mode")));
  });

  document.querySelectorAll("[data-quick-date]").forEach((btn) => {
    btn.addEventListener("click", () => {
      dateInput.value = btn.getAttribute("data-quick-date");
      if (modeInput.value === "walkin") updateBookingModeUI("scheduled");
      else refreshBookingPrediction();
    });
  });

  form.addEventListener("submit", (e) => {
    if (modeInput.value === "scheduled" && !timeInput.value) {
      e.preventDefault();
      showToast("Please select an open time slot or switch to Tomorrow.", "error");
    }
  });
}

window.selectBookingTimeSlot = function (slotTime, expectedWait, estStart, estFinish) {
  const hiddenInput = document.getElementById("selected-appointment-time");
  if (hiddenInput) hiddenInput.value = slotTime;

  document.querySelectorAll("[data-slot-btn]").forEach((btn) => {
    const active = btn.getAttribute("data-slot-btn") === slotTime;
    btn.classList.toggle("ring-2", active);
    btn.classList.toggle("ring-blue-600", active);
    btn.classList.toggle("bg-blue-600", active);
    btn.classList.toggle("text-white", active);
    btn.classList.toggle("border-blue-600", active);
    btn.classList.toggle("bg-slate-50", !active);
    btn.classList.toggle("text-slate-900", !active);
    btn.classList.toggle("border-blue-600/15", !active);
  });

  const summarySlot = document.getElementById("booking-summary-slot");
  const summaryWait = document.getElementById("booking-summary-wait");
  const summaryStart = document.getElementById("booking-summary-start");
  if (summarySlot) summarySlot.textContent = slotTime;
  if (summaryWait) summaryWait.textContent = `~${expectedWait} mins`;
  if (summaryStart) summaryStart.textContent = estFinish ? `${estStart} – ${estFinish}` : estStart;
};

/* --------------------------------------------------------------------------
   11. MY APPOINTMENTS: TABS, LIVE QUEUE SYNC & SMART RESCHEDULE
   -------------------------------------------------------------------------- */
function initAppointmentsPage() {
  const listEl = document.getElementById("appointments-list");
  if (!listEl) return;

  let currentTab = "active";
  const searchInput = document.getElementById("apt-search-input");

  const applyFilter = () => {
    const q = (searchInput?.value || "").toLowerCase().trim();
    listEl.querySelectorAll("[data-apt-card]").forEach((card) => {
      const grp = card.getAttribute("data-apt-group");
      const txt = (card.getAttribute("data-apt-search") || "").toLowerCase();
      const matchTab = currentTab === "all" || grp === currentTab;
      const matchQ = !q || txt.includes(q);
      card.style.display = matchTab && matchQ ? "" : "none";
    });
  };

  document.querySelectorAll("[data-apt-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentTab = btn.getAttribute("data-apt-tab");
      document.querySelectorAll("[data-apt-tab]").forEach((b) => {
        b.classList.remove("bg-blue-600", "bg-neutral-900", "text-white", "shadow-sm", "font-bold");
        b.classList.add("text-neutral-600", "font-semibold");
      });
      btn.classList.add("bg-blue-600", "text-white", "shadow-sm", "font-bold");
      btn.classList.remove("text-neutral-600", "font-semibold");
      applyFilter();
    });
  });

  if (searchInput) searchInput.addEventListener("input", applyFilter);
  applyFilter();

  const syncLiveQueue = async (notify = false) => {
    try {
      const res = await fetch("/api/appointments/live");
      const data = await res.json();
      if (data.status !== "ok") return;
      data.appointments.forEach((a) => {
        const waitEl = document.querySelector(`[data-live-wait="${a.id}"]`);
        const startEl = document.querySelector(`[data-live-start="${a.id}"]`);
        const servEl = document.querySelector(`[data-live-serving="${a.id}"]`);
        const stBadge = document.querySelector(`[data-live-status-badge="${a.id}"]`);

        if (waitEl && a.live_wait_mins !== undefined) {
          waitEl.textContent = a.status === "In Progress" ? "In Bay" : `~${a.live_wait_mins} mins`;
        }
        if (startEl && a.live_start_time) startEl.textContent = a.live_start_time;
        if (servEl && a.current_token_number) servEl.textContent = a.current_token_number;
        if (stBadge) stBadge.textContent = a.status;
      });
      const lbl = document.getElementById("live-sync-label");
      if (lbl) lbl.textContent = `Synced ${data.updated_at}`;
      if (notify) showToast("Queue token telemetry refreshed", "success");
    } catch (e) {}
  };

  const refreshBtn = document.getElementById("refresh-live-apts-btn");
  if (refreshBtn) refreshBtn.addEventListener("click", () => syncLiveQueue(true));
  setInterval(() => syncLiveQueue(false), 20000);
}

window.openSmartReschedule = function (aptId, centerId, serviceId, currentDate, currentTime) {
  const drawer = document.getElementById(`resched-${aptId}`);
  if (!drawer) return;
  drawer.classList.toggle("hidden");
  if (!drawer.classList.contains("hidden")) {
    const dtInput = document.getElementById(`resched-date-${aptId}`);
    loadRescheduleSlots(aptId, centerId, serviceId, dtInput ? dtInput.value : currentDate, currentTime);
  }
};

window.loadRescheduleSlots = async function (aptId, centerId, serviceId, targetDate, currentSlot) {
  const sel = document.getElementById(`resched-time-${aptId}`);
  if (!sel) return;
  sel.innerHTML = `<option value="">Loading open slots...</option>`;
  try {
    const res = await fetch(`/api/waiting-time?center_id=${centerId}&service_id=${serviceId}&date=${targetDate}`);
    const data = await res.json();
    if (data.status === "ok" && data.recommendations) {
      const recs = data.recommendations;
      if (recs.is_closed) {
        sel.innerHTML = `<option value="">Center closed on this date</option>`;
        return;
      }
      const openSlots = recs.all_slots.filter((s) => s.is_available);
      if (openSlots.length === 0) {
        sel.innerHTML = `<option value="">No open slots on this date</option>`;
        return;
      }
      sel.innerHTML = openSlots
        .map(
          (s) =>
            `<option value="${s.time}" ${s.time === currentSlot ? "selected" : ""}>${s.time} (~${s.expected_wait_mins}m wait • ${s.crowd_level})</option>`
        )
        .join("");
    }
  } catch (e) {
    sel.innerHTML = `<option value="">Error loading slots</option>`;
  }
};

/* --------------------------------------------------------------------------
   12. 1-CLICK DEMO LOGIN
   -------------------------------------------------------------------------- */
window.quickDemoLogin = function (email, password) {
  const emailEl = document.getElementById("login-email");
  const passEl = document.getElementById("login-password");
  const form = document.getElementById("login-form");
  if (emailEl && passEl && form) {
    emailEl.value = email;
    passEl.value = password;
    form.submit();
  }
};

/* --------------------------------------------------------------------------
   13. ADMIN OPERATIONS CONSOLE: TABS, FILTER & CHARTS
   -------------------------------------------------------------------------- */
function initAdminConsole() {
  const tabBtns = document.querySelectorAll("[data-admin-tab]");
  if (tabBtns.length === 0) return;

  const activateTab = (tabName) => {
    tabBtns.forEach((b) => {
      const active = b.getAttribute("data-admin-tab") === tabName;
      b.classList.toggle("bg-blue-600", active);
      b.classList.toggle("text-white", active);
      b.classList.toggle("shadow-sm", active);
      b.classList.toggle("font-bold", active);
      b.classList.toggle("text-slate-600", !active && tabName !== "google");
      b.classList.toggle("font-semibold", !active);
    });

    document.querySelectorAll("[data-admin-panel]").forEach((panel) => {
      panel.classList.toggle("hidden", panel.getAttribute("data-admin-panel") !== tabName);
    });

    try {
      localStorage.setItem("sms_admin_tab", tabName);
    } catch (e) {}

    if (tabName === "analytics") {
      setTimeout(renderAdminCharts, 40);
    } else if (tabName === "finance") {
      setTimeout(renderAdminFinanceCharts, 40);
    }
  };

  let savedTab = "floor";
  try {
    savedTab = localStorage.getItem("sms_admin_tab") || "floor";
  } catch (e) {}
  if (!document.querySelector(`[data-admin-tab="${savedTab}"]`)) savedTab = "floor";
  activateTab(savedTab);

  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => activateTab(btn.getAttribute("data-admin-tab")));
  });

  // Appointments search & status filter
  const aptSearch = document.getElementById("admin-apt-search");
  const aptStatusSel = document.getElementById("admin-apt-status-filter");
  const filterAdminApts = () => {
    const q = (aptSearch?.value || "").toLowerCase().trim();
    const st = aptStatusSel?.value || "all";
    document.querySelectorAll("[data-admin-apt-row]").forEach((row) => {
      const rSt = row.getAttribute("data-apt-status");
      const rTxt = (row.getAttribute("data-apt-text") || "").toLowerCase();
      const matchSt = st === "all" || rSt === st;
      const matchQ = !q || rTxt.includes(q);
      row.style.display = matchSt && matchQ ? "" : "none";
    });
  };
  if (aptSearch) aptSearch.addEventListener("input", filterAdminApts);
  if (aptStatusSel) aptStatusSel.addEventListener("change", filterAdminApts);
}

function renderAdminCharts() {
  if (!window.Chart || !window.ADMIN_CHART_DATA) return;
  const isDark = document.documentElement.classList.contains("dark");
  const tickColor = isDark ? "#94a3b8" : "#475569";
  const gridColor = isDark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)";

  const qCtx = document.getElementById("adminQueueWaitChart");
  if (qCtx) {
    if (adminQueueChart) adminQueueChart.destroy();
    adminQueueChart = new Chart(qCtx, {
      type: "bar",
      data: {
        labels: window.ADMIN_CHART_DATA.centerLabels,
        datasets: [
          {
            label: "Est. Wait (mins)",
            data: window.ADMIN_CHART_DATA.waitMins,
            backgroundColor: "#6C47FF",
            borderRadius: 6,
          },
          {
            label: "Queue Length",
            data: window.ADMIN_CHART_DATA.queueLens,
            backgroundColor: "#DDD6FE",
            borderRadius: 6,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: tickColor } } },
        scales: {
          x: { ticks: { color: tickColor }, grid: { color: gridColor } },
          y: { ticks: { color: tickColor }, grid: { color: gridColor } },
        },
      },
    });
  }

  const cCtx = document.getElementById("adminCategoryChart");
  if (cCtx) {
    if (adminCatChart) adminCatChart.destroy();
    adminCatChart = new Chart(cCtx, {
      type: "doughnut",
      data: {
        labels: window.ADMIN_CHART_DATA.catLabels,
        datasets: [
          {
            data: window.ADMIN_CHART_DATA.catCounts,
            backgroundColor: ["#2563eb", "#db2777", "#4f46e5", "#0891b2", "#7c3aed", "#d97706", "#0284c7"],
            borderColor: "#ffffff",
            borderWidth: 3,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "bottom", labels: { color: tickColor } } },
      },
    });
  }
}

function renderAdminFinanceCharts() {
  if (!window.Chart || !window.ADMIN_FINANCE_CHART) return;
  const isDark = document.documentElement.classList.contains("dark");
  const tickColor = isDark ? "#94a3b8" : "#475569";
  const gridColor = isDark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)";

  const pCtx = document.getElementById("adminFinanceProviderChart");
  if (pCtx) {
    if (adminFinanceProvChart) adminFinanceProvChart.destroy();
    adminFinanceProvChart = new Chart(pCtx, {
      type: "bar",
      data: {
        labels: window.ADMIN_FINANCE_CHART.providerLabels,
        datasets: [
          { label: "Gross (₹)", data: window.ADMIN_FINANCE_CHART.providerGross, backgroundColor: "#DDD6FE", borderRadius: 6 },
          { label: "Commission (₹)", data: window.ADMIN_FINANCE_CHART.providerComm, backgroundColor: "#6C47FF", borderRadius: 6 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: tickColor } } },
        scales: {
          x: { ticks: { color: tickColor }, grid: { color: gridColor } },
          y: { ticks: { color: tickColor }, grid: { color: gridColor } },
        },
      },
    });
  }

  const mCtx = document.getElementById("adminFinanceMonthlyChart");
  if (mCtx) {
    if (adminFinanceMonthlyChart) adminFinanceMonthlyChart.destroy();
    adminFinanceMonthlyChart = new Chart(mCtx, {
      type: "line",
      data: {
        labels: window.ADMIN_FINANCE_CHART.monthLabels,
        datasets: [
          {
            label: "Gross Revenue (₹)",
            data: window.ADMIN_FINANCE_CHART.monthGross,
            borderColor: "#A78BFA",
            backgroundColor: "rgba(167, 139, 250, 0.16)",
            fill: true,
            tension: 0.35,
          },
          {
            label: "Platform Commission (₹)",
            data: window.ADMIN_FINANCE_CHART.monthComm,
            borderColor: "#6C47FF",
            backgroundColor: "rgba(108, 71, 255, 0.16)",
            fill: true,
            tension: 0.35,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: tickColor } } },
        scales: {
          x: { ticks: { color: tickColor }, grid: { color: gridColor } },
          y: { ticks: { color: tickColor }, grid: { color: gridColor } },
        },
      },
    });
  }
}

function initShopkeeperEarnings() {
  const canvas = document.getElementById("shopkeeperEarningsChart");
  if (!canvas || !window.SHOPKEEPER_CHART_SERIES) return;

  const loadingEl = document.getElementById("sk-chart-loading");
  const errorEl = document.getElementById("sk-chart-error");
  const emptyEl = document.getElementById("sk-chart-empty");
  const wrapEl = document.getElementById("sk-chart-wrap");

  const drawChart = (series) => {
    if (!window.Chart) return;
    const hasData = series && Array.isArray(series.labels) && series.labels.length > 0;
    if (emptyEl) emptyEl.classList.toggle("hidden", hasData);
    if (wrapEl) wrapEl.classList.toggle("hidden", !hasData);
    if (!hasData) return;

    const isDark = document.documentElement.classList.contains("dark");
    const tickColor = isDark ? "#94a3b8" : "#475569";
    const gridColor = isDark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)";

    if (shopkeeperEarningsChart) shopkeeperEarningsChart.destroy();
    shopkeeperEarningsChart = new Chart(canvas, {
      type: "bar",
      data: {
        labels: series.labels,
        datasets: [
          { label: "Gross (₹)", data: series.gross, backgroundColor: "#DDD6FE", borderRadius: 6 },
          { label: "Commission (₹)", data: series.commission, backgroundColor: "#94A3B8", borderRadius: 6 },
          { label: "Net Earnings (₹)", data: series.net, backgroundColor: "#6C47FF", borderRadius: 6 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: tickColor } } },
        scales: {
          x: { ticks: { color: tickColor }, grid: { color: gridColor } },
          y: { ticks: { color: tickColor }, grid: { color: gridColor } },
        },
      },
    });
  };

  drawChart(window.SHOPKEEPER_CHART_SERIES);
  window.addEventListener("sms:theme-changed", () => drawChart(window.SHOPKEEPER_CHART_SERIES));

  document.querySelectorAll("[data-sk-granularity]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const gran = btn.getAttribute("data-sk-granularity");
      const pid = btn.getAttribute("data-provider-id");
      document.querySelectorAll("[data-sk-granularity]").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("bg-blue-600", active);
        b.classList.toggle("text-white", active);
        b.classList.toggle("shadow-sm", active);
        b.classList.toggle("text-slate-600", !active);
      });
      if (loadingEl) loadingEl.classList.remove("hidden");
      if (errorEl) errorEl.classList.add("hidden");
      if (wrapEl) wrapEl.classList.add("hidden");
      try {
        const res = await fetch(`/api/shopkeeper/earnings?provider_id=${encodeURIComponent(pid)}&granularity=${encodeURIComponent(gran)}`);
        const data = await res.json();
        if (loadingEl) loadingEl.classList.add("hidden");
        if (data.status === "ok" && data.series) {
          window.SHOPKEEPER_CHART_SERIES = data.series;
          drawChart(data.series);
        } else if (errorEl) {
          errorEl.classList.remove("hidden");
        }
      } catch (e) {
        if (loadingEl) loadingEl.classList.add("hidden");
        if (errorEl) errorEl.classList.remove("hidden");
      }
    });
  });
}

function initAdminIncomeDashboard() {
  const trendCanvas = document.getElementById("adminIncomeTrendChart");
  const splitCanvas = document.getElementById("adminIncomeSplitChart");
  if (!trendCanvas && !splitCanvas) return;

  const loadingEl = document.getElementById("admin-income-loading");
  const errorEl = document.getElementById("admin-income-error");
  const emptyEl = document.getElementById("admin-income-empty");
  const wrapEl = document.getElementById("admin-income-wrap");

  const drawIncomeCharts = (series) => {
    if (!window.Chart) return;
    const tickColor = "#475569";
    const gridColor = "rgba(15,23,42,0.08)";

    if (trendCanvas && series) {
      const hasData = Array.isArray(series.labels) && series.labels.length > 0;
      if (emptyEl) emptyEl.classList.toggle("hidden", hasData);
      if (wrapEl) wrapEl.classList.toggle("hidden", !hasData);
      if (hasData) {
        if (adminIncomeTrendChart) adminIncomeTrendChart.destroy();
        adminIncomeTrendChart = new Chart(trendCanvas, {
          type: "bar",
          data: {
            labels: series.labels,
            datasets: [
              { label: "Gross Service Value (₹)", data: series.gross, backgroundColor: "#DDD6FE", borderColor: "#6C47FF", borderWidth: 1, borderRadius: 6 },
              { label: "Admin Commission Income (₹)", data: series.income, backgroundColor: "#6C47FF", borderRadius: 6 },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { labels: { color: tickColor } } },
            scales: {
              x: { ticks: { color: tickColor }, grid: { color: gridColor } },
              y: { ticks: { color: tickColor }, grid: { color: gridColor } },
            },
          },
        });
      }
    }

    if (splitCanvas && window.ADMIN_INCOME_SPLIT) {
      if (adminIncomeSplitChart) adminIncomeSplitChart.destroy();
      const onlineVal = Number(window.ADMIN_INCOME_SPLIT.online || 0);
      const shopVal = Number(window.ADMIN_INCOME_SPLIT.shop || 0);
      adminIncomeSplitChart = new Chart(splitCanvas, {
        type: "doughnut",
        data: {
          labels: ["Online Prepaid Comm.", "Pay at Shop Comm."],
          datasets: [{
            data: onlineVal + shopVal > 0 ? [onlineVal, shopVal] : [1, 0],
            backgroundColor: onlineVal + shopVal > 0 ? ["#6C47FF", "#F59E0B"] : ["#cbd5e1", "#e2e8f0"],
            borderColor: "#ffffff",
            borderWidth: 3,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { position: "bottom", labels: { color: tickColor } } },
        },
      });
    }
  };

  drawIncomeCharts(window.ADMIN_INCOME_SERIES);
  window.addEventListener("sms:theme-changed", () => drawIncomeCharts(window.ADMIN_INCOME_SERIES));

  document.querySelectorAll("[data-admin-income-granularity]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const gran = btn.getAttribute("data-admin-income-granularity");
      const pid = btn.getAttribute("data-provider-id") || "";
      document.querySelectorAll("[data-admin-income-granularity]").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("bg-blue-600", active);
        b.classList.toggle("text-white", active);
        b.classList.toggle("shadow-sm", active);
        b.classList.toggle("text-slate-600", !active);
      });
      if (loadingEl) loadingEl.classList.remove("hidden");
      if (errorEl) errorEl.classList.add("hidden");
      if (wrapEl) wrapEl.classList.add("hidden");
      try {
        const res = await fetch(`/api/admin/income?granularity=${encodeURIComponent(gran)}&provider_id=${encodeURIComponent(pid)}`);
        const data = await res.json();
        if (loadingEl) loadingEl.classList.add("hidden");
        if (data.status === "ok" && data.series) {
          window.ADMIN_INCOME_SERIES = data.series;
          drawIncomeCharts(data.series);
        } else if (errorEl) {
          errorEl.classList.remove("hidden");
        }
      } catch (e) {
        if (loadingEl) loadingEl.classList.add("hidden");
        if (errorEl) errorEl.classList.remove("hidden");
      }
    });
  });
}

function initAnimatedCounters() {
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  document.querySelectorAll("[data-count-up]").forEach((el) => {
    const target = parseInt(el.getAttribute("data-count-up") || "0", 10);
    if (!Number.isFinite(target) || target <= 0) return;
    let cur = 0;
    const step = Math.max(1, Math.ceil(target / 18));
    const timer = setInterval(() => {
      cur = Math.min(target, cur + step);
      el.textContent = String(cur);
      if (cur >= target) clearInterval(timer);
    }, 24);
  });
}
