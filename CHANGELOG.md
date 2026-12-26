# SlotNow 7.0

- Added local WebP photographs and interactive category gallery linked to existing filters.
- Added imagery to hero, booking playground, walkthrough and business preview.
- Removed visible business route implementation detail.
- Preserved backend and existing feature demonstrations.

# Changelog

## SlotNow 6.0 — Premium Experience Edition
- **Complete Landing Page Redesign (`templates/index.html`, `static/css/slotnow6.css`, `static/js/slotnow6.js`)**: Rebuilt `/` and `/home` (and unified `/experience`) with a warm alabaster (`#FAFAF8`), cobalt (`#2457FF`), and midnight charcoal (`#101114`) editorial design system using Manrope & JetBrains Mono typography.
- **Interactive Product Hero & Service Discovery**: Added a 4-mode interactive product preview (`Discover`, `Slots`, `Pass`, `Queue`) and dynamic category/keyword/city discovery powered by SQLite categories and `/api/centers`, requesting geolocation only on explicit user action.
- **SlotNow Playground (Guest Demo)**: Added a 5-step browser-only guest walkthrough (`Discover` → `Select` → `Book` → `Digital Pass` → `Explore`) with clearly labelled sample data, zero database writes, no fake payments, and full keyboard/touch accessibility.
- **Scroll Storytelling, Before/After & Bento Showcase**: Added a sticky 5-scene product storytelling section (`IntersectionObserver`, reduced-motion safe), an interactive before-and-after comparison slider, and an 8-card asymmetrical Bento Grid with miniature interactive UIs.
- **Lazy City Map, Time-Saving Calculator & Business Showcase**: Added lazy-loaded OpenStreetMap/Leaflet discovery (`Your city, connected.`), an illustrative time-saving estimator (`What could you do with more time?`), a Midnight Charcoal Shopkeeper Workspace preview (`Run your business. Not just your queue.`), and an accessible FAQ accordion.
- **Privacy-Conscious Engagement Telemetry (`/api/engagement`)**: Added aggregate, PII-free interaction and scroll-depth tracking with admin-only summary reporting (`/api/engagement/summary`).
- **Backups & Payload Optimization**: Archived previous homepage templates/assets to `backups/v5_homepage/` and reduced initial homepage SSR payload by replacing the full 167-provider inline JSON dump with a compact preview + lazy `/api/centers` loading.

## SlotNow 5.0 — Business & Settlement Edition
- **Role-Based Access Control (RBAC)**: Added independent `customer`, `shopkeeper`, and `admin` roles with strict backend authorization and cross-provider isolation.
- **Shopkeeper Business Workspace (`/shopkeeper/dashboard`)**: Added live floor queue controls, today's appointments, completed/cancelled metrics, gross/net/pending revenue KPIs, customer activity, staff management, service management, and operating hours scoped strictly to owned providers.
- **Commission Engine (`finance.py`)**: Implemented integer-paise commission computation (`percentage`, `fixed`, `zero`), booking-time snapshot preservation, validation (`0–100%`, commission `<= gross`), atomic ledger creation on `Completed` only, and duplicate-entry prevention via SQLite transactions and unique constraints.
- **Payment Modes**: Added `Online Prepaid` (explicit demonstration payment confirmation required before funds count as collected) and `Pay at Shop` (tracks outstanding commission dues separately and supports dues adjustment against online payout batches).
- **Shopkeeper Earnings (`/shopkeeper/earnings`) & Settlement Centre (`/shopkeeper/settlements`)**: Added Chart.js daily/weekly/monthly earnings trends, date/mode/status filters, pagination, loading/empty/error states, formula-safe CSV exports, downloadable batch statements, and settlement audit logs.
- **Admin Finance Console (`/admin` Tab 07)**: Added platform revenue/commission/dues KPIs, provider-wise & monthly growth charts, per-provider commission configuration, payout batch creation with dues adjustment, manual settlement confirmation requiring valid UTR references, and CSV reports.
- **Security & Deployment Readiness**: Added session CSRF protection across POST forms & JSON endpoints, customer commission-data isolation, production WSGI/Gunicorn/Render configs, and automated unit/integration tests (`tests/test_business_5_0.py`).

## SlotNow 4.3
- Fixed `/services` OpenStreetMap tile loading, location detection, "Near Me" sorting, bottom dock z-index isolation, and seeded pan-India coordinates/providers across all 28 States & 8 Union Territories.
