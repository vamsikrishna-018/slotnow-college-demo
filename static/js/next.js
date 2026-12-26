(() => {
  "use strict";
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

  const form = document.querySelector("#sn-filter");
  if (!form) return;

  const results = document.querySelector("#sn-results");
  const compareBars = document.querySelector("#sn-compare-bars");
  const statusEl = document.querySelector("#sn-status");
  const savedBtn = document.querySelector("#sn-saved");
  const gpsBtn = document.querySelector("#sn-detect-gps");
  const gpsLabel = document.querySelector("#sn-gps-label");

  const kpiFastest = document.querySelector("#sn-kpi-fastest");
  const kpiFastestSub = document.querySelector("#sn-kpi-fastest-sub");
  const kpiPrice = document.querySelector("#sn-kpi-price");
  const kpiPriceSub = document.querySelector("#sn-kpi-price-sub");
  const kpiNearest = document.querySelector("#sn-kpi-nearest");
  const kpiNearestSub = document.querySelector("#sn-kpi-nearest-sub");

  let saved = new Set();
  try {
    saved = new Set([...(window.SN_FAV_IDS || []), ...JSON.parse(localStorage.getItem("slotnow.saved") || "[]")]);
  } catch {}
  let onlySaved = false;
  let seq = 0;

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };

  function persistSaved() {
    try { localStorage.setItem("slotnow.saved", JSON.stringify([...saved])); } catch {}
  }

  function updateSummaryKPIs(items) {
    if (!items.length) {
      kpiFastest.textContent = "—";
      kpiFastestSub.textContent = "No matching providers";
      kpiPrice.textContent = "—";
      kpiPriceSub.textContent = "Try clearing budget limit";
      kpiNearest.textContent = "—";
      kpiNearestSub.textContent = "Enable location or pick a city";
      compareBars.replaceChildren();
      return;
    }

    const fastest = [...items].sort((a, b) => (a.wait_metrics?.estimated_wait_mins ?? 99) - (b.wait_metrics?.estimated_wait_mins ?? 99))[0];
    const cheapest = [...items].sort((a, b) => (a.min_price ?? 0) - (b.min_price ?? 0))[0];
    const withDist = items.filter((c) => typeof c.distance_km === "number");
    const nearest = withDist.length ? [...withDist].sort((a, b) => a.distance_km - b.distance_km)[0] : null;

    kpiFastest.textContent = `${fastest.wait_metrics?.estimated_wait_mins ?? 10} min`;
    kpiFastestSub.textContent = `${fastest.name}${fastest.next_open_slot ? " · Next " + fastest.next_open_slot : ""}`;

    kpiPrice.textContent = `₹${Math.round(cheapest.min_price || 0)}`;
    kpiPriceSub.textContent = `${cheapest.name}`;

    if (nearest) {
      kpiNearest.textContent = `${nearest.distance_km} km`;
      kpiNearestSub.textContent = `${nearest.name} · ${nearest.city}`;
    } else {
      kpiNearest.textContent = items[0].city || "Pan-India";
      kpiNearestSub.textContent = "Click Detect Distance or enter a city";
    }

    // Visual comparison bars for top 3 matched items (Mockup-aligned)
    compareBars.replaceChildren();
    const top3 = items.slice(0, 3);
    const maxScore = Math.max(...top3.map((c) => (c.wait_metrics?.estimated_wait_mins || 10) + (c.min_price || 100) / 30), 1);
    for (const c of top3) {
      const waitM = c.wait_metrics?.estimated_wait_mins ?? 12;
      const pct = Math.min(92, Math.max(18, Math.round(((waitM + (c.min_price || 100) / 30) / maxScore) * 78)));
      const row = el("div", "space-y-1.5");
      const head = el("div", "flex items-center justify-between gap-2 text-xs");
      const left = el("div", "min-w-0");
      left.append(
        el("div", "font-bold text-slate-950 truncate", c.name),
        el("div", "text-[11px] text-slate-500 truncate", `${c.distance_km != null ? c.distance_km + " km · " : ""}${waitM} min estimated wait · ${c.recommendation_reason || ""}`)
      );
      const right = el("div", "font-mono-num font-extrabold text-sm text-slate-950 shrink-0", `₹${Math.round(c.min_price || 0)}`);
      head.append(left, right);

      const track = el("div", "w-full h-2 rounded-full bg-slate-100 overflow-hidden");
      const bar = el("div", "h-full rounded-full");
      bar.style.width = `${pct}%`;
      bar.style.background = "var(--sn-primary, #6C47FF)";
      track.append(bar);
      row.append(head, track);
      compareBars.append(row);
    }
  }

  function render(items) {
    results.replaceChildren();
    statusEl.textContent = `${items.length} matches`;
    updateSummaryKPIs(items);

    if (!items.length) {
      results.append(el("div", "col-span-full surface-panel p-8 text-center text-xs text-slate-500", "No matching providers found. Try another city or relax budget/wait limits."));
      return;
    }

    for (const c of items.slice(0, 36)) {
      const card = el("article", "surface-panel p-4 flex flex-col justify-between gap-3");
      const top = el("div", "space-y-2.5");

      const header = el("div", "flex items-start gap-3");
      const img = el("img", "w-14 h-14 rounded-2xl object-cover border border-slate-200 bg-slate-100 shrink-0");
      img.src = c.logo_url || c.image_url || "/static/images/clinic.webp";
      img.alt = c.name;
      img.loading = "eager";
      img.onerror = function () { this.onerror = null; this.src = "/static/images/clinic.webp"; };

      const titleCol = el("div", "min-w-0 flex-1");
      const badgeRow = el("div", "flex flex-wrap items-center gap-1.5");
      badgeRow.append(el("span", "text-[10px] font-bold uppercase tracking-wider", c.category_name));
      if (c.is_demo_location) badgeRow.append(el("span", "sn-demo-pill", "Demo"));
      titleCol.append(
        badgeRow,
        el("h3", "font-display font-bold text-sm text-slate-950 truncate mt-0.5", c.name),
        el("p", "text-[11px] text-slate-500 truncate", `${c.area ? c.area + ", " : ""}${c.city}${c.distance_km != null ? " · " + c.distance_km + " km" : ""}`)
      );
      header.append(img, titleCol);
      top.append(header);

      const explain = el("div", "px-3 py-1.5 rounded-xl text-[11px] font-semibold bg-violet-50 text-slate-800 border border-violet-200/70", c.recommendation_reason || "Live schedule open");
      top.append(explain);

      const metrics = el("div", "grid grid-cols-3 gap-2 text-center bg-slate-50 p-2.5 rounded-xl border border-slate-200/70 text-[11px]");
      for (const [v, l] of [
        [`₹${Math.round(c.min_price || 0)}`, "Starting"],
        [`~${c.wait_metrics?.estimated_wait_mins ?? 10}m`, "Est. Wait"],
        [c.review_count ? `★ ${c.rating}` : "New", `${c.available_slots_count || 0} slots`],
      ]) {
        const box = el("div");
        box.append(el("div", "font-mono-num font-extrabold text-slate-950", v), el("div", "text-[10px] text-slate-500", l));
        metrics.append(box);
      }
      top.append(metrics);

      // Real vendor open slots quick pills
      const recSlots = (c.recommended_slots || []).slice(0, 3);
      if (recSlots.length) {
        const slotRow = el("div", "flex flex-wrap items-center gap-1.5 text-[10px]");
        slotRow.append(el("span", "font-bold text-slate-500", "Open:"));
        for (const sl of recSlots) {
          const sa = el("a", "px-2 py-0.5 rounded-full font-mono-num font-bold bg-white border border-violet-200 text-slate-900 hover:bg-violet-50", sl.time);
          sa.href = `/booking?center_id=${c.id}&slot=${encodeURIComponent(sl.time)}`;
          slotRow.append(sa);
        }
        top.append(slotRow);
      }

      const actions = el("div", "flex items-center gap-2 pt-2 border-t border-slate-200/70");
      const bookBtn = el("a", "btn-accent flex-1 py-2 text-center text-xs", "Book Slot →");
      bookBtn.href = `/booking?center_id=${c.id}${c.next_open_slot ? "&slot=" + encodeURIComponent(c.next_open_slot) : ""}`;
      const detBtn = el("a", "btn-secondary px-3 py-2 text-xs", "Details");
      detBtn.href = `/service/${c.id}`;
      const favBtn = el("button", "btn-secondary px-3 py-2 text-xs", saved.has(c.id) ? "♥" : "♡");
      favBtn.type = "button";
      favBtn.title = "Save favourite";
      favBtn.setAttribute("aria-pressed", String(saved.has(c.id)));
      favBtn.onclick = async () => {
        saved.has(c.id) ? saved.delete(c.id) : saved.add(c.id);
        persistSaved();
        if (window.IS_AUTHENTICATED) {
          const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
          fetch(`/providers/${c.id}/favorite`, { method: "POST", headers: { "X-CSRF-Token": csrf, Accept: "application/json" } }).catch(() => {});
        }
        if (onlySaved) load();
        else {
          favBtn.textContent = saved.has(c.id) ? "♥" : "♡";
          favBtn.setAttribute("aria-pressed", String(saved.has(c.id)));
        }
      };
      actions.append(bookBtn, detBtn, favBtn);
      card.append(top, actions);
      results.append(card);
    }
  }

  async function load() {
    const ticket = ++seq;
    const d = new FormData(form);
    const params = new URLSearchParams();
    for (const k of ["q", "category", "city", "budget", "lat", "lng", "sort"]) {
      const val = (d.get(k) || "").toString().trim();
      if (val) params.set(k, val);
    }
    const maxWait = (d.get("wait") || "").toString().trim();
    if (maxWait) params.set("max_wait", maxWait);

    statusEl.textContent = "Comparing live schedules…";
    try {
      const r = await fetch("/api/centers?" + params.toString());
      if (!r.ok) throw Error();
      const data = await r.json();
      if (ticket !== seq) return;
      let items = (data.centers || []).filter((c) => c.services?.length && (!onlySaved || saved.has(c.id)));
      render(items);
    } catch {
      if (ticket === seq) {
        statusEl.textContent = "Unable to load matches";
        results.replaceChildren(el("div", "col-span-full surface-panel p-6 text-center text-xs text-slate-500", "Could not load providers. Try again."));
      }
    }
  }

  if (gpsBtn) {
    gpsBtn.onclick = () => {
      if (!navigator.geolocation) {
        gpsLabel.textContent = "GPS Unavailable";
        return;
      }
      gpsLabel.textContent = "Locating...";
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          form.elements.lat.value = String(pos.coords.latitude.toFixed(4));
          form.elements.lng.value = String(pos.coords.longitude.toFixed(4));
          gpsLabel.textContent = "Distance Active ✓";
          load();
        },
        () => { gpsLabel.textContent = "Location Blocked"; },
        { timeout: 6000 }
      );
    };
  }

  form.addEventListener("submit", (e) => { e.preventDefault(); load(); });
  form.addEventListener("reset", () => {
    form.elements.lat.value = "";
    form.elements.lng.value = "";
    setTimeout(load, 0);
  });
  savedBtn.onclick = () => {
    onlySaved = !onlySaved;
    savedBtn.setAttribute("aria-pressed", String(onlySaved));
    savedBtn.textContent = onlySaved ? "Show All Providers" : "Show Saved Providers Only";
    load();
  };

  load();
})();
