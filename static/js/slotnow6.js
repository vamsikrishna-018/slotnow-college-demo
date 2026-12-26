(() => {
  "use strict";

  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";

  let initialData = { previewCenters: [], categories: [] };
  try {
    const raw = document.getElementById("sn6-initial-data")?.textContent;
    if (raw) initialData = JSON.parse(raw);
  } catch (e) {}

  const esc = (val) =>
    String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const toWebp = (url) => String(url || "").replace(/\.jpg(\?.*)?$/i, ".webp$1");

  const trackEngagement = (eventName, section = "", meta = {}) => {
    try {
      fetch("/api/engagement", {
        method: "POST",
        keepalive: true,
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({ event_name: eventName, section, meta }),
      }).catch(() => {});
    } catch (e) {}
  };

  /* ------------------------------------------------------------------------
     1. FLOATING NAVIGATION BAR & SECTION SCROLL-SPY
     ------------------------------------------------------------------------ */
  const initNav = () => {
    const pill = document.getElementById("sn6-nav-pill");
    const toggle = document.getElementById("sn6-menu-toggle");
    const drawer = document.getElementById("sn6-mobile-drawer");
    const navSectionLinks = [...document.querySelectorAll("[data-landing-section]")];
    const sectionOrder = ["home", "features", "categories", "reviews"];
    let manualTarget = null;
    let manualTimer = null;

    const setActiveLandingSection = (secName) => {
      if (!navSectionLinks.length) return;
      navSectionLinks.forEach((link) => {
        const match = link.getAttribute("data-landing-section") === secName;
        link.classList.toggle("is-active", match);
      });
    };

    const detectVisibleSection = () => {
      const footer = document.querySelector(".sn6-footer-section");
      const nearBottom = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 140;
      if (nearBottom || (footer && footer.getBoundingClientRect().top <= window.innerHeight * 0.55)) {
        return "reviews";
      }
      let current = "home";
      const pivot = 180;
      for (const id of sectionOrder) {
        if (id === "home") continue;
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= pivot) {
          current = id;
        }
      }
      return current;
    };

    const onScroll = () => {
      if (pill) pill.classList.toggle("is-scrolled", window.scrollY > 20);
      if (navSectionLinks.length && !manualTarget) {
        setActiveLandingSection(detectVisibleSection());
      }
    };

    navSectionLinks.forEach((link) => {
      link.addEventListener("click", (e) => {
        const sec = link.getAttribute("data-landing-section");
        if (!sec) return;
        const targetEl = sec === "home" ? (document.getElementById("home") || document.body) : document.getElementById(sec);
        if (!targetEl) return;
        e.preventDefault();
        manualTarget = sec;
        clearTimeout(manualTimer);
        setActiveLandingSection(sec);
        if (sec === "home") {
          window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
          history.replaceState(null, "", window.location.pathname);
        } else {
          targetEl.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "start" });
          history.replaceState(null, "", "#" + sec);
        }
        manualTimer = setTimeout(() => { manualTarget = null; }, 850);
      });
    });

    const initialHash = (window.location.hash || "").replace("#", "");
    if (sectionOrder.includes(initialHash) && document.getElementById(initialHash)) {
      setActiveLandingSection(initialHash);
    }

    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();

    if (toggle && drawer) {
      const setOpen = (open) => {
        drawer.hidden = !open;
        toggle.setAttribute("aria-expanded", String(open));
      };
      toggle.addEventListener("click", () => setOpen(drawer.hidden));
      drawer.querySelectorAll("a").forEach((a) => {
        a.addEventListener("click", () => setOpen(false));
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && !drawer.hidden) {
          setOpen(false);
          toggle.focus();
        }
      });
    }
  };

  /* ------------------------------------------------------------------------
     2. BENTO INTERACTIONS
     ------------------------------------------------------------------------ */
  const initBento = () => {
    // Card 1: Wait Time Report bar toggle
    const barsWrap = document.getElementById("sn6-bento-bars");
    const periodBtn = document.getElementById("sn6-bento-period-btn");
    if (barsWrap && periodBtn) {
      let mode = "weekday";
      const sets = {
        weekday: [44, 62, 54, 72, 86, 48],
        weekend: [68, 84, 92, 76, 64, 52],
      };
      periodBtn.addEventListener("click", () => {
        mode = mode === "weekday" ? "weekend" : "weekday";
        periodBtn.textContent = mode === "weekday" ? "Weekdays" : "Weekends";
        const vals = sets[mode];
        barsWrap.querySelectorAll(".sn6-mini-bar").forEach((bar, i) => {
          const fill = bar.querySelector(".sn6-mini-bar-fill");
          if (fill && vals[i] !== undefined) {
            fill.style.height = `${vals[i]}%`;
          }
          bar.classList.toggle("is-peak", vals[i] >= 80);
        });
      });
    }

    // Card 2: Interactive Floating Insight Pill Switcher
    const insightBtn = document.getElementById("sn6-bento-insight-btn");
    const insightText = document.getElementById("sn6-bento-insight-text");
    if (insightBtn && insightText) {
      const labels = [
        "Access Live Wait Insights",
        "Pick Least-Crowded Slots",
        "Track Queue Token Live",
      ];
      let idx = 0;
      const rotate = () => {
        idx = (idx + 1) % labels.length;
        insightText.textContent = labels[idx];
      };
      insightBtn.addEventListener("click", rotate);
      if (!reducedMotion) {
        setInterval(rotate, 3800);
      }
    }

    // Card 4: Live Provider Directory Mini Filter
    const dirList = document.getElementById("sn6-bento-dir-list");
    const dirTabs = [...document.querySelectorAll("[data-bento-cat]")];
    const previewCenters = Array.isArray(initialData.previewCenters) ? initialData.previewCenters : [];

    const renderDirRows = (slug) => {
      if (!dirList) return;
      const filtered = slug
        ? previewCenters.filter((c) => c.category_slug === slug)
        : previewCenters;
      const items = filtered.slice(0, 3);
      if (!items.length) {
        dirList.innerHTML = `<div style="padding:12px;font-size:12px;color:var(--sn-muted);text-align:center;">No sample preview for this filter.</div>`;
        return;
      }
      dirList.innerHTML = items
        .map(
          (c) => `
          <a href="/login?next=${encodeURIComponent('/booking?center_id=' + c.id)}" class="sn6-dir-mini-row">
            <div style="display:flex;align-items:center;gap:8px;min-width:0;">
              <img class="sn6-dir-mini-thumb" src="${esc(toWebp(c.image_url))}" alt="${esc(c.name)}" loading="lazy" />
              <div style="min-width:0;">
                <div style="font-weight:600;color:var(--sn-ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(c.name)}</div>
                <div style="font-size:11px;color:var(--sn-muted);">${esc(c.category_name)} · ${esc(c.city)}</div>
              </div>
            </div>
            <span class="sn6-mono" style="font-size:11px;font-weight:700;color:var(--sn-cobalt);flex-shrink:0;">~${c.wait_metrics?.estimated_wait_mins ?? 10}m</span>
          </a>`
        )
        .join("");
    };

    if (dirTabs.length && dirList) {
      dirTabs.forEach((tab) => {
        tab.addEventListener("click", () => {
          dirTabs.forEach((t) => {
            const active = t === tab;
            t.setAttribute("aria-pressed", String(active));
            t.style.background = active ? "var(--sn-violet)" : "transparent";
            t.style.color = active ? "#fff" : "var(--sn-muted)";
          });
          renderDirRows(tab.dataset.bentoCat || "");
        });
      });
    }
  };

  /* ------------------------------------------------------------------------
     3. TILTED FAN CAROUSEL ("Book any service in seconds")
     ------------------------------------------------------------------------ */
  const initFanCarousel = () => {
    const stage = document.getElementById("sn6-fan-stage");
    const titleEl = document.getElementById("sn6-fan-title");
    const descEl = document.getElementById("sn6-fan-desc");
    const linkEl = document.getElementById("sn6-fan-link");
    if (!stage) return;

    const items = [...stage.querySelectorAll(".sn6-fan-item")];
    const total = items.length;
    if (!total) return;

    let activeIdx = Math.floor(total / 2);
    let paused = false;

    const updateFan = (idx) => {
      activeIdx = ((idx % total) + total) % total;
      items.forEach((el, i) => {
        let diff = i - activeIdx;
        if (diff > total / 2) diff -= total;
        if (diff < -total / 2) diff += total;
        if (Math.abs(diff) <= 2) {
          el.dataset.offset = String(diff);
          el.dataset.hidden = "false";
          el.style.order = String(diff + 3);
          el.setAttribute("aria-pressed", String(diff === 0));
        } else {
          el.dataset.hidden = "true";
          el.setAttribute("aria-pressed", "false");
        }
      });

      const active = items[activeIdx];
      if (titleEl) titleEl.textContent = active.dataset.fanTitle || "";
      if (descEl) descEl.textContent = active.dataset.fanDesc || "";
      if (linkEl) {
        linkEl.href = active.dataset.fanHref || "/services";
        linkEl.textContent = `Explore ${active.dataset.fanTitle || "Category"} →`;
      }
    };

    items.forEach((el, i) => {
      el.addEventListener("click", () => {
        paused = true;
        updateFan(i);
        trackEngagement("category_select", "fan_carousel", { category: el.dataset.fanSlug || "" });
      });
    });

    stage.addEventListener("mouseenter", () => { paused = true; });
    stage.addEventListener("mouseleave", () => { paused = false; });
    updateFan(activeIdx);

    if (!reducedMotion) {
      setInterval(() => {
        if (!paused && !document.hidden) {
          updateFan(activeIdx + 1);
        }
      }, 3600);
    }
  };

  /* ------------------------------------------------------------------------
     4. "WORDS OF APPRECIATION" ENVELOPE TESTIMONIAL CAROUSEL
     ------------------------------------------------------------------------ */
  const initTestimonials = () => {
    const deck = document.getElementById("sn6-reviews-deck");
    const prevBtn = document.getElementById("sn6-rev-prev");
    const nextBtn = document.getElementById("sn6-rev-next");
    if (!deck) return;

    const testimonials = [
      {
        name: "Aarav Sharma",
        role: "Patient · Meerut",
        avatar: "/static/images/avatar-1.jpg",
        rating: "5.0",
        quote: "Walked straight in for my OPD consultation with zero waiting room chaos. Knowing the exact serving token saved me nearly 45 minutes.",
      },
      {
        name: "Meera Nair",
        role: "Salon Customer · Ghaziabad",
        avatar: "/static/images/avatar-2.jpg",
        rating: "5.0",
        quote: "Weekend salon slots used to mean guessing wait times. With SlotNow I pick a quieter morning window and check in directly from my phone.",
      },
      {
        name: "Rohan Verma",
        role: "Clinic & Auto Partner · Bengaluru",
        avatar: "/static/images/avatar-3.jpg",
        rating: "5.0",
        quote: "Managing walk-in tokens, scheduled bookings, and our team's daily schedule from one dashboard keeps our lobby calm and predictable.",
      },
    ];

    let idx = 0;

    const cardHtml = (item, cls) => `
      <article class="sn6-review-card ${cls}">
        <img class="sn6-review-avatar" src="${esc(item.avatar)}" alt="${esc(item.name)}" decoding="async" />
        <div>
          <div style="font-size:15px;font-weight:700;color:var(--sn-ink);">${esc(item.name)}</div>
          <div style="font-size:12px;color:var(--sn-muted);">${esc(item.role)}</div>
        </div>
        <div class="sn6-review-stars" aria-label="Rated ${esc(item.rating)} out of 5">
          <span>★★★★★</span>
          <span class="sn6-mono" style="color:var(--sn-ink);">${esc(item.rating)}</span>
        </div>
        <p style="margin:0;font-size:13px;line-height:1.55;color:var(--sn-muted);">“${esc(item.quote)}”</p>
      </article>`;

    const render = () => {
      const prev = testimonials[(idx - 1 + testimonials.length) % testimonials.length];
      const curr = testimonials[idx];
      const next = testimonials[(idx + 1) % testimonials.length];

      deck.innerHTML = `
        <div class="sn6-envelope-back" aria-hidden="true"></div>
        ${cardHtml(prev, "sn6-review-card--side sn6-review-card--left")}
        ${cardHtml(curr, "sn6-review-card--center")}
        ${cardHtml(next, "sn6-review-card--side sn6-review-card--right")}
        <div class="sn6-envelope-front" aria-hidden="true"></div>
      `;
    };

    prevBtn?.addEventListener("click", () => {
      idx = (idx - 1 + testimonials.length) % testimonials.length;
      render();
    });
    nextBtn?.addEventListener("click", () => {
      idx = (idx + 1) % testimonials.length;
      render();
    });

    render();
  };

  /* ------------------------------------------------------------------------
     5. TELEMETRY & SERVICE WORKER
     ------------------------------------------------------------------------ */
  const initTelemetry = () => {
    document.querySelectorAll("[data-track-event]").forEach((el) => {
      el.addEventListener("click", () => {
        trackEngagement(el.dataset.trackEvent, el.dataset.trackSection || "", {});
      });
    });
  };

  document.addEventListener("DOMContentLoaded", () => {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
    initNav();
    initBento();
    initFanCarousel();
    initTestimonials();
    initTelemetry();

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  });
})();
