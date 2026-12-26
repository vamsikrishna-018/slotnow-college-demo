# SlotNow 7.0 — Interactive Experience Edition

Upgrade: photo-led hero, clickable category gallery, illustrated booking demo and walkthrough, business photography. Existing routes and scripts retained. The supplied database is excluded from this distribution for privacy; keep your existing instance/database.db when upgrading locally. Existing images reused; licensing not independently verified.

# SlotNow 6.0 — Premium Experience Edition

**Your time. Your choice. Your SlotNow.**

SlotNow 6.0 pairs the SlotNow 5.0 Business, Commission, and Settlement backend (Python, Flask, SQLite, Jinja2, Chart.js, Lucide Icons, and Leaflet/OpenStreetMap) with a completely redesigned interactive landing experience on `/`, `/home`, and `/experience`.

---

## Key Features

- **Interactive Landing Experience (`/` / `/home` / `/experience`)**:
  - **Cinematic Hero & Live Product Preview**: Interactive 4-tab preview (`Discover`, `Slots`, `Pass`, `Queue`) alongside real directory metrics.
  - **Interactive Service Discovery**: Dynamic database-backed category pills, keyword search, manual city filtering across India, and explicit-action-only geolocation.
  - **SlotNow Playground (Guest Demo)**: 5-step browser-only booking & digital pass demonstration with clearly labelled sample data and zero database/payment side effects.
  - **Scroll Storytelling, Comparison & Bento Grid**: 5-scene sticky product walkthrough, before-and-after comparison slider, and 8 interactive feature previews.
  - **Lazy OpenStreetMap Discovery & Time-Saving Calculator**: Lazy-loaded Leaflet map (`Your city, connected.`) and illustrative time-saving estimator (`What could you do with more time?`).
  - **Business Showcase & FAQ**: Midnight charcoal Shopkeeper Workspace preview connected to role-protected auth/onboarding flows and an accessible 8-question FAQ accordion.

- **Three Independent Roles (`CUSTOMER`, `SHOPKEEPER`, `ADMIN`)**:
  - **Customer**: Service discovery (`/services`), smart studio (`/studio`), booking (`/booking`), live digital passes (`/appointments`), wallet (`/wallet`), and profile (`/profile`). Internal commission metadata is never exposed to customers.
  - **Shopkeeper**: Dedicated Business Workspace (`/shopkeeper/dashboard`), Earnings & Ledger (`/shopkeeper/earnings`), and Settlement Centre (`/shopkeeper/settlements`) strictly isolated to assigned providers.
  - **Administrator**: Full Operations Console (`/admin`) plus **Finance & Settlements** (Tab 07) for per-provider commission rules, payout batching, dues adjustments, manual UTR settlement confirmation, audit logs, and CSV exports.
- **Integer-Paise Commission & Settlement Engine (`finance.py`)**:
  - Supports **Percentage**, **Fixed (₹)**, and **Zero** commission with **Daily**, **Weekly**, or **Manual** settlement cycles.
  - Snapshots commission rules and agreed prices at booking time so later rate edits never alter historical bookings.
  - Posts `CommissionLedger` rows inside atomic `BEGIN IMMEDIATE` transactions with unique constraints **only** on valid transition to `Completed` (`Cancelled` and `No Show` never generate commission).
- **Payment Modes & Demonstration Notice**:
  - **Online Prepaid**: Clearly marked as a **demonstration payment confirmation** in this codebase (no real payment gateway or bank transfer is executed). Funds are treated as collected only after explicit confirmation.
  - **Pay at Shop**: Cash/UPI paid directly at the provider counter. Tracks platform commission owed as `dues_outstanding` separately and adjusts dues against future online payout batches.

---

## Local Setup & Database Migration

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # set SECRET_KEY; for local demo also set SLOTNOW_DEMO_MODE=1 and FLASK_ENV=development
python app.py
```

Open `http://127.0.0.1:5050/home` (or `/services`, `/login`).

### Safe Database Migration
Running `python app.py` (or importing `database.init_db()`) automatically and safely upgrades existing SlotNow 3.x/4.x SQLite databases (`instance/database.db`) in place without deleting existing customer, provider, or appointment records:
- Expands `users.role` to include `'shopkeeper'`
- Adds `owner_user_id`, `commission_type`, `commission_value_bp`, and `settlement_cycle` to `service_centers`
- Adds financial snapshot, payment mode/status, and `completed_at` fields to `appointments`
- Creates `payout_batches`, `commission_ledger`, and `settlement_audit_logs`

---

## College Demo Mode
Dummy shops, dummy accounts, demo online payment and simulated payouts exist **only** when
`SLOTNOW_DEMO_MODE=1` is set. Demo login shortcuts then appear on the login page and the
footer shows **“College demo project · Dummy data.”** This is the intended mode for the
public college-project link; see `DEPLOY.md` for Vercel/Render steps and the dummy login
accounts to share with evaluators. With demo mode off (default), no demo data is seeded,
online prepaid is disabled until a real payment gateway is integrated, and simulated
payouts are disabled. Never use demo mode for real customers or real money.

## First Admin (Production)
Set `SLOTNOW_ADMIN_EMAIL` and `SLOTNOW_ADMIN_PASSWORD` (10+ chars) in `.env` before first
start; the admin is created once, only if no admin exists. Remove both values afterwards.
Password reset uses an emailed single-use link — configure `SMTP_*` in `.env` for production.

---

## Running Automated Tests

```bash
.venv/bin/python -m unittest discover -s tests -p "*.py"
```

---

## College Demo Deployment

See **`DEPLOY.md`** for the complete checklist, environment variables and dummy accounts.

### 1. Vercel (preferred)
1. Push this folder to GitHub and import it in Vercel.
2. Keep the framework preset as **Other**; `vercel.json` rewrites all routes to
   `api/index.py`, which serves the Flask app and seeds dummy data into
   `/tmp/slotnow-college-demo.db` on cold start.
3. Set `SLOTNOW_DEMO_MODE=1`, a strong `SECRET_KEY`, `FLASK_ENV=production`, and
   `SLOTNOW_DB_PATH=/tmp/slotnow-college-demo.db`, then deploy.

### 2. Render fallback (`render.yaml`)
1. Push repository to GitHub/GitLab and create a **New Blueprint** (or Web Service) on Render using `render.yaml`.
2. Render runs `pip install -r requirements.txt` and starts Gunicorn via:
   ```bash
   gunicorn -c gunicorn.conf.py wsgi:application
   ```
3. The included blueprint enables the college demo with an ephemeral `/tmp` SQLite
   database. For a real deployment, set `SLOTNOW_DEMO_MODE=0` and use persistent storage.

### 2. PythonAnywhere
1. Upload/clone the repository to `/home/<username>/SlotNow` and create a virtualenv:
   ```bash
   mkvirtualenv --python=/usr/bin/python3.11 slotnow
   pip install -r requirements.txt
   ```
2. Create `/home/<username>/SlotNow/.env` with `FLASK_ENV=production`, `FLASK_DEBUG=0`, a strong `SECRET_KEY`, and `DATABASE_PATH=/home/<username>/SlotNow/instance/database.db`.
3. In the PythonAnywhere **Web** tab, set **Source code** to `/home/<username>/SlotNow` and edit the **WSGI configuration file** to:
   ```python
   import sys
   sys.path.insert(0, "/home/<username>/SlotNow")
   from wsgi import application
   ```
4. Reload the web app from the PythonAnywhere dashboard.
