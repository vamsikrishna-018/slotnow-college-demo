# SlotNow — Critical Fixes (26 Dec 2026)

Fixed version of the audited `SlotNow.zip`. The database file is **not** included.

## How to run

**Local demo (college/evaluation):** in `.env` set `FLASK_ENV=development`,
`SLOTNOW_DEMO_MODE=1`, and a `SECRET_KEY`. Demo shops/accounts, demo online payment
and simulated payouts then work, and demo login shortcuts appear on the login page.

**Production:** set `FLASK_ENV=production`, a strong random `SECRET_KEY` (app refuses
to start without one), `SLOTNOW_DEMO_MODE=0`, first-admin bootstrap
(`SLOTNOW_ADMIN_EMAIL` / `SLOTNOW_ADMIN_PASSWORD`, remove after first start), and
`SMTP_*` for password-reset emails. Online prepaid and simulated payouts stay disabled
until a real payment gateway is integrated; pay-at-shop + manual bank-transfer payout
(with verified bank account) is the production money path.

## Critical issues fixed

1. **Google demo admin login removed.** Demo sign-in only in demo mode, never Admin.
   Google OAuth now requires verified email, blocks suspended accounts, and never
   silently links to an existing password account.
2. **Demo data/accounts only in demo mode.** No demo seeding, printed credentials, or
   known-password accounts by default. First admin is bootstrapped from env vars.
3. **Password reset replaced.** Security-question (“favorite city”) reset removed.
   Single-use, 60-minute emailed reset link (hashed token in DB); login/reset rate
   limiting; vendor/Google accounts no longer get predictable recovery answers.
4. **No known default SECRET_KEY.** Production startup fails without a strong key.
   Secure cookie in production; security headers added; session revalidated against
   DB on every request (suspension/role change apply immediately); session rotated
   on login/register/Google.
5. **Database removed from the zip** + `.gitignore` for `.env`, database and uploads.
6. **Unassigned shopkeeper authorization.** Requesting any non-owned center returns
   403 (payout, completion, payment confirmation, price change, walk-in, etc.).
7. **Demo money separated from real money.** Online prepaid + simulated payout only
   in demo mode. Manual settlement always requires a currently-verified bank account
   and explicit manual confirmation; bank/mode rechecked at approval; admin payout
   adjustment capped at requested amount and shown on the settlement receipt.
8. **Appointment state machine.** Completed/Cancelled/No Show are terminal; future
   bookings cannot be completed; In Progress cannot be customer-cancelled/rescheduled;
   prepaid cancellation records `refund_pending`; duplicate UTR check after SIM-prefix
   normalization; partial cash-dues FIFO adjustment with restore on batch failure;
   batch gross/commission totals now reconcile (online rows only).
9. **Vendor approval guards.** Approve/reject only from pending states (no replay, no
   duplicate centers); approval cannot convert an existing customer/admin account;
   rejecting a provisioned vendor disables its user/center; duplicate pending
   applications blocked; accepting terms only activates pending centers/requests.
10. **QR pass privacy.** Signed key is mandatory for public pass view and `.ics`
    download (owner/admin/owning vendor session excepted). Booking refs are 6 digits.

## Also fixed

- Invalid calendar dates rejected (booking + reschedule, 30-day reschedule limit).
- Email/phone validation on register, booking, vendor onboarding, walk-in.
- Reviews only after a completed visit, one per customer/provider, no self-review.
- Walk-in tokens only while the center is open (customer; counter walk-in in production).
- Favourite invalid provider returns 404; Studio favourite CSRF header fixed.
- Shopkeeper Queue form field names fixed (values no longer reset on save).
- Wallet/receipt use booked-price snapshot, not current service price.
- Counter payment cannot be recorded for cancelled/no-show/already-paid bookings.
- Admin Queue fallback image path fixed.

## Tests

- Existing suite updated for the new secure behaviour: **37/37 passed**.
- Targeted verification: demo-off mode (no demo data/credentials, bootstrap admin,
  Google-admin blocked) **7/7**; demo-on mode (invalid date, review spam, QR leak,
  future completion, completed→cancelled, unassigned payout, reset-token flow)
  **16/16**.

## Still remaining (not critical, do before scaling)

- Real payment gateway integration for online prepaid (currently demo-only by design).
- Asia/Kolkata timezone handling on UTC servers; slot-capacity/duration edge cases.
- Admin settings that are stored but not enforced; admin list pagination/truncation;
  notification broadcast read-state; support-ticket guest-email privacy.
- See `slotnow-test-report.md` (delivered separately) for the full medium/low list.
