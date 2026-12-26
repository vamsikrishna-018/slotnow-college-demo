# SlotNow Premium Design Applied

Approved direction: **Design 4 map-first + Design 5 time-first**, classy premium,
with ivory `#FAF7F1`, charcoal `#111014`, deep violet `#4B2E83`, muted gold
`#C6A15B`, Georgia serif display headings, floating pill mobile navigation,
bottom-sheet cards, live queue information, price/wait map pins, when-chips,
fastest-turns timeline and a countdown-ring live pass.

## Implementation approach

- `static/css/premium.css` is loaded after the legacy stylesheets from
  `templates/base.html` and from the standalone landing/pass templates. It
  remaps the design tokens and restyles navigation, cards, buttons, chips,
  badges, forms, tables, flash messages, modals, footer and print output.
- `static/js/premium.js` only adds progressive enhancement: when-chip
  filtering, Leaflet/OpenStreetMap pins with a styled fallback, and the live
  countdown ring. Existing page scripts and hooks remain in place.
- Backend routes, form field names, CSRF fields, element IDs and JavaScript
  hooks were preserved. The only backend additions for this stage are the
  college-demo seed completion, the demo badge flag already supplied to
  templates, and deployment database-path configuration.
- Customer/guest pages use a centred app column; shopkeeper/admin pages may
  widen on desktop while keeping the same visual language. Mobile layout is
  designed around a 390 px viewport with a floating pill bottom navigation.
- Map pins and timeline rows use real seeded/database fields: centre
  coordinates, minimum service price, rating, queue length and estimated wait.
  If Leaflet/tiles or coordinates are unavailable, the styled fallback pins
  and the underlying list/cards remain usable. No Google Maps key is required.
- Online prepaid remains clearly labelled demonstration-only. Pay at shop is
  presented as the recommended real path.
- In demo mode the footer shows **“College demo project · Dummy data.”** It is
  hidden when demo mode is off.

## Prototype-to-template mapping

### Shared shell and partials

| Template | Applied design |
| --- | --- |
| `base.html` | Premium tokens/assets, role-aware app column, floating pill bottom navigation, demo badge in footer, print rules. |
| `_navbar.html` | Glass ivory top bar, charcoal/violet active states, existing search/notification/profile hooks preserved. |
| `_qr_scanner.html` | Premium card/button/form styling through the design system; scanner IDs and verify flow unchanged. |
| `error.html` | Premium card, typography, button and empty/error-state styling. |
| `Business.txt` | Non-rendered text asset; intentionally unchanged. |

### Customer and public screens

| Template | Applied design |
| --- | --- |
| `index.html` | Standalone landing remapped to ivory/charcoal/violet/gold, Georgia display type, guest pill navigation, demo badge. Existing landing structure/content retained. |
| `customer_home.html` | Map + “When do you want your turn?” hero, search, when-chips, real price/wait pins, charcoal fastest-near-you bottom sheet and timeline; existing dashboard sections remain below. |
| `services.html` | Fastest-turns timeline with when-chips above the existing search/filter/provider-card/map directory; all existing filter and map hooks preserved. |
| `service_details.html` | Premium hero/cards plus live queue/wait/rating stat strip from real centre metrics; favourite, services, slots and reviews retained. |
| `booking.html` | Premium sheet-style booking surface, reserve heading, Pay at Shop marked Recommended, online prepaid labelled demonstration-only; existing slot/payment form hooks preserved. |
| `appointments.html` | Premium pass/booking cards, QR actions, status badges and mobile navigation; existing check-in/cancel/reschedule/QR modal hooks preserved. |
| `pass_verify.html` | Dark live-pass panel with countdown ring, token/QR/details and operator controls. Ring caption is two centred lines inside the ring: `MINUTES` / `Turn HH:MM`. |
| `pass_download.html` | Standalone ivory pass card on charcoal, serif token, premium button and print styling. |
| `appointment_receipt.html` | Premium receipt card/table/button styling and print-friendly shell. |
| `wallet.html` | Premium balance/transaction cards, badges and tables; booked-price snapshot behaviour retained. |
| `studio.html` | Premium favourites/studio cards and controls; favourite CSRF hook retained. |
| `notifications.html` | Premium notification cards, unread/read states and actions. |
| `support.html` | Premium support form/ticket cards and status badges. |
| `profile.html` | Premium profile/security forms, cards and buttons. |
| `login.html` | Premium auth card/form/buttons; demo shortcuts remain demo-mode only. |
| `register.html` | Premium auth card/form/buttons and validation presentation. |
| `reset_password.html` | Premium auth card/form/buttons for the token reset flow. |
| `vendor_onboard.html` | Premium partner onboarding form/cards; existing fields and validation retained. |
| `vendor_accept_terms.html` | Premium agreement/acceptance surface; existing POST behaviour retained. |
| `vendor_agreement_doc.html` | Premium document/receipt styling and print-friendly presentation. |

### Shopkeeper screens

| Template | Applied design |
| --- | --- |
| `shopkeeper_dashboard.html` | Premium KPI/now-serving/queue/staff/services/hours panels through the design system; existing dashboard hooks retained. |
| `shopkeeper_queue.html` | “Live queue · Now serving” heading treatment, premium queue cards/forms and status badges. |
| `shopkeeper_appointments.html` | Premium appointment table/cards, filters and status actions. |
| `shopkeeper_verify.html` | Premium QR verification surface using the restyled scanner partial. |
| `shopkeeper_services.html` | Premium service/pricing cards and multipart edit/add forms. |
| `shopkeeper_slots.html` | Premium weekly slots/hours/capacity/staff surfaces; wide grid remains horizontally scrollable on mobile. |
| `shopkeeper_earnings.html` | Premium KPI, chart container, filters, ledger table, pagination and CSV action. |
| `shopkeeper_settlements.html` | Premium payout wizard, bank form, request/batch/dues cards and status badges. |
| `shopkeeper_profile.html` | Premium business profile/document-centre/agreement surfaces. |

Staff management has no separate template in this codebase; it is embedded in
the shopkeeper dashboard and slots screens and receives the same design system.

### Admin screens

| Template | Applied design |
| --- | --- |
| `admin.html` | “SlotNow admin” heading treatment, premium KPI/chart/vendor/payout/pass panels. |
| `admin_queue.html` | Premium per-centre live-queue cards and advance/manual-edit forms. |
| `admin_centers.html` | Premium centre/service/pricing cards and forms. |
| `admin_vendors.html` | Premium vendor filter/cards and status actions. |
| `admin_vendor_profile.html` | Premium commission, bank-verification, settlement-mode and orders surfaces. |
| `admin_onboarding.html` | Premium application review cards and manual onboarding form. |
| `admin_appointments.html` | Premium appointments table/filter/status presentation. |
| `admin_payouts.html` | “Payouts · Approve and settle safely” heading treatment, premium KPI/request/batch/commission/history/audit cards. |
| `admin_income.html` | Premium income KPI/chart/provider/ledger/filter/CSV surfaces. |
| `admin_support.html` | Premium support ticket cards and resolve form. |
| `admin_settings.html` | Premium platform/Google/maintenance/account settings surfaces. |
| `settlement_receipt.html` | Premium shared settlement receipt, entries table, print and CSV actions. |

## College-demo data and deployment additions

- `database.ensure_college_demo_data()` runs only in demo mode, after the
  existing demo seeders. It assigns Bengaluru dummy vendors to shopkeeper
  logins and fills agreement, favourite, review, notification, audit and
  missing appointment-status records idempotently.
- `api/index.py` and `vercel.json` prepare the Vercel serverless deployment.
- `render.yaml` and `Procfile` prepare the Render/Procfile fallback.
- `SLOTNOW_DB_PATH` configures the SQLite path; `DATABASE_PATH` remains a
  backwards-compatible fallback. Local default remains `instance/database.db`.
- `DEPLOY.md` contains deployment steps, environment variables, dummy
  accounts and known ephemeral-demo limits.

## Intentionally unchanged / limitations

- No route, form-field, CSRF or security behaviour was redesigned.
- Existing landing marketing structure and some illustrative landing content
  remain; the live directory/map/timeline data comes from the database.
- Wait estimates are only as accurate as queue/staff/service-duration data in
  the database. The design does not invent a wait when the underlying metric
  is unavailable.
- Chart.js series colours are set in existing JavaScript and are not fully
  rethemed by CSS.
- Online payment and simulated payout remain demo-only until a real gateway
  and payout provider are integrated.
- Serverless SQLite and uploads are ephemeral; see `DEPLOY.md`.
