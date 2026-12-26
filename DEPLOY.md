# SlotNow College Demo Deployment

This package is prepared for a **public college-project demo**. When demo mode
is on, SlotNow seeds dummy vendors, customers, bookings, queues, reviews,
favourites, notifications, support tickets, commission/ledger rows, payout
requests/batches, masked bank accounts, vendor onboarding applications and
agreement records. The footer displays **“College demo project · Dummy data.”**

> The businesses, people, bookings and money in demo mode are dummy data for
> evaluation. Online prepaid and simulated payouts are demonstrations only;
> no real payment gateway or bank transfer is connected.

## Recommended: Vercel

### 1. Put the project on GitHub

Create a GitHub repository and upload/push the contents of this `SlotNow`
folder. Do **not** upload a `.env` file or any `.db` database file.

### 2. Import into Vercel

1. Open Vercel and choose **Add New → Project**.
2. Import the GitHub repository.
3. Keep **Root Directory** as the folder containing `vercel.json`,
   `requirements.txt`, `app.py`, `templates/` and `static/`.
4. Framework Preset: **Other**.
5. Do not add a custom build command. `vercel.json` rewrites every route to
   `api/index.py`; that file exposes the Flask app as a WSGI serverless
   function and includes the templates/static assets.

### 3. Add environment variables

In **Project → Settings → Environment Variables**, add:

| Name | Value |
| --- | --- |
| `SLOTNOW_DEMO_MODE` | `1` |
| `SECRET_KEY` | A long random value, for example output of `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `FLASK_ENV` | `production` |
| `SLOTNOW_DB_PATH` | `/tmp/slotnow-college-demo.db` |
| `PUBLIC_APP_URL` | Your final Vercel URL, for example `https://your-project.vercel.app` (optional but recommended for QR links) |

`SLOTNOW_ADMIN_EMAIL` and `SLOTNOW_ADMIN_PASSWORD` are **not** needed for the
college demo because a dummy admin is seeded in demo mode. They are only for
the first admin in a demo-off deployment.

### 4. Deploy

Click **Deploy**. On the first request/cold start, the app creates and seeds
the SQLite database at `/tmp/slotnow-college-demo.db`. Open the generated
`*.vercel.app` URL and test the dummy accounts below.

If you change environment variables later, redeploy the project so the new
values are used.

## Fallback: Render

1. Push the same folder to GitHub/GitLab.
2. In Render, choose **New → Blueprint** and select the repository.
3. Render reads `render.yaml`, installs `requirements.txt`, generates
   `SECRET_KEY`, enables `SLOTNOW_DEMO_MODE=1`, uses
   `/tmp/slotnow-college-demo.db`, and starts:

   ```bash
   gunicorn -c gunicorn.conf.py wsgi:application
   ```

4. After deployment, optionally set `PUBLIC_APP_URL` to the Render URL and
   redeploy.

A `Procfile` with the same Gunicorn command is included for Procfile-based
hosts.

## Dummy login accounts for evaluators

These are intentionally shareable **college-demo credentials**. Do not reuse
them for any real account.

| Role | Email | Password | What to show |
| --- | --- | --- | --- |
| Admin | `admin@smartservice.io` | `Admin@123` | Vendors, onboarding, appointments, payouts, income, support, settings |
| Customer | `aarav@example.com` | `Customer@123` | Map/timeline, booking, QR pass, wallet, favourites, notifications |
| Customer | `meera@example.com` | `Customer@123` | Second customer view |
| Customer | `rohan@example.com` | `Customer@123` | Bengaluru customer view |
| Shopkeeper | `shopkeeper@smartservice.io` | `Shopkeeper@123` | Original demo partner dashboard/queue/earnings/settlements |
| Shopkeeper | `salon.owner@smartservice.io` | `Shopkeeper@123` | Salon partner view |
| Bengaluru vendor | `owner.velvetedge@demo.slotnow.in` | `Shopkeeper@123` | Velvet Edge Salon, Koramangala |
| Bengaluru vendor | `owner.auracare@demo.slotnow.in` | `Shopkeeper@123` | AuraCare Medical & Diagnostics, Indiranagar |
| Bengaluru vendor | `owner.pulsefit@demo.slotnow.in` | `Shopkeeper@123` | PulseFit Conditioning, Jayanagar |

Additional Bengaluru dummy vendor logins follow the same pattern and password:
`owner.lumina@demo.slotnow.in`, `owner.careplus@demo.slotnow.in`,
`owner.scholarpoint@demo.slotnow.in`, `owner.clarityca@demo.slotnow.in`,
`owner.coolair@demo.slotnow.in`, `owner.cleanfoam@demo.slotnow.in`, and
`owner.vitality@demo.slotnow.in`.

## What is seeded

- 10 Bengaluru dummy vendors across healthcare, salon, tutor, consultant,
  fitness/coach, home service and automobile categories, with areas,
  coordinates, services/prices, staff, operating hours, ratings and queues.
- A wider pan-India dummy catalogue for search/map exploration.
- Dummy customers and shopkeeper accounts for the Bengaluru vendors.
- Bookings in Pending, Confirmed, Checked In, In Progress, Completed,
  Cancelled and No Show states, including today/tomorrow examples.
- Reviews, favourites and role notifications.
- Wallet/commission ledger entries and payout requests/batches in multiple
  states, including settled dummy UTR references.
- Masked dummy vendor bank accounts.
- Vendor onboarding applications in pending/review/agreement/approved/rejected
  states, vendor agreement acceptances and settlement audit entries.
- Support tickets in open/review/resolved states.

Seeding is idempotent: restarting against the same database does not keep
duplicating the college-demo records.

## Known limits of the free/serverless demo

- **Ephemeral database:** `/tmp` SQLite can reset on a new Vercel cold start,
  Render restart or redeploy. The dummy data is recreated automatically, but
  changes made during a presentation may disappear later.
- **Uploads do not persist** on serverless/ephemeral filesystems.
- **Online payment is demo-only.** Pay-at-shop is the represented real-world
  path; a real launch needs a payment gateway such as Razorpay with webhook
  verification.
- **Payout settlement is simulated/manual in the demo.** Bank details are
  masked dummy values.
- For a real product, set `SLOTNOW_DEMO_MODE=0`, use a persistent database
  (preferably PostgreSQL), configure SMTP/Google OAuth as needed, and remove
  all dummy accounts/data.

## Local run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
SLOTNOW_DEMO_MODE=1 SLOTNOW_DB_PATH=/tmp/slotnow-local.db python app.py
```

Open `http://127.0.0.1:5050/`.
