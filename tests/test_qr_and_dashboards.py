import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
"""Verification tests for offline QR token passes, shopkeeper verification, flashcards, and admin enhancements."""

from datetime import datetime, timedelta
import os
import re
import tempfile
import unittest

from app import app
from config import Config
from database import get_db_connection, init_db
from qr_utils import build_token_qr_payload, parse_token_lookup_query, render_qr_svg


class SlotNowQrAndDashboardTests(unittest.TestCase):
    """Covers pure-Python QR tokens, shopkeeper QR check-in, quick complete/cancel, flashcards, and admin upgrades."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_db_path = Config.DATABASE_PATH
        Config.DATABASE_PATH = os.path.join(self.tmpdir.name, "test_qr_dashboards.db")
        init_db()
        app.config["TESTING"] = True
        app.config["CSRF_ENABLED"] = True
        self.client = app.test_client()

    def tearDown(self):
        Config.DATABASE_PATH = self.orig_db_path
        self.tmpdir.cleanup()

    def _get_csrf(self, path="/login"):
        html = self.client.get(path).get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def _login(self, email, password):
        csrf = self._get_csrf("/login")
        return self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": email, "password": password},
            follow_redirects=False,
        )

    def _logout(self):
        self.client.get("/logout", follow_redirects=False)

    def _book_slot(self, slot_time="15:30", days_ahead=0):
        csrf = self._get_csrf("/booking")
        dt_str = (datetime.now() + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        return self.client.post(
            "/booking",
            data={
                "csrf_token": csrf,
                "booking_mode": "scheduled",
                "center_id": "1",
                "service_id": "1",
                "appointment_date": dt_str,
                "appointment_time": slot_time,
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav@example.com",
                "customer_phone": "+91 98110 11223",
                "payment_mode": "pay_at_shop",
            },
            follow_redirects=False,
        )

    def test_pure_python_qr_generation_and_parser(self):
        payload = build_token_qr_payload("APT-2026-1001", "BH-115", 1)
        self.assertEqual(payload, "SLOTNOW|REF:APT-2026-1001|TOKEN:BH-115|CID:1")
        svg = render_qr_svg(payload, size_px=120)
        self.assertIn("<svg ", svg)
        self.assertIn('aria-label="Token QR Code"', svg)
        self.assertIn("<path d=", svg)
        self.assertEqual(svg, render_qr_svg(payload, size_px=120))
        self.assertEqual(parse_token_lookup_query(payload), ("APT-2026-1001", 1))
        self.assertEqual(parse_token_lookup_query("bh-115"), ("BH-115", None))

    def test_customer_passes_render_qr_without_commission_leaks(self):
        self._login("aarav@example.com", "Customer@123")
        home_html = self.client.get("/").get_data(as_text=True)
        apts_html = self.client.get("/appointments").get_data(as_text=True)
        self.assertIn("Customer Dashboard", home_html)
        self.assertIn('aria-label="Token QR Code"', home_html)
        self.assertIn('aria-label="Token QR Code"', apts_html)
        self.assertIn("Scan Pass", apts_html)
        for hidden in (
            "commission_type",
            "commission_value_bp",
            "commission_amount_snapshot_paise",
            "net_shopkeeper_paise",
            "payout_batch",
        ):
            self.assertNotIn(hidden, apts_html)

    def test_shopkeeper_verify_token_qr_and_cross_provider_isolation(self):
        # Customers cannot access shopkeeper token verification endpoint
        self._login("aarav@example.com", "Customer@123")
        self.assertEqual(self.client.get("/api/shopkeeper/verify-token?code=BH-115").status_code, 403)
        self._logout()

        # Find center #1 seeded pass ref + token
        conn = get_db_connection()
        apt = conn.execute(
            "SELECT * FROM appointments WHERE center_id = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        self.assertIsNotNone(apt)

        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        # Lookup by token number
        r_tok = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={apt['token_number']}")
        self.assertEqual(r_tok.status_code, 200)
        d_tok = r_tok.get_json()
        self.assertTrue(d_tok["verified"])
        self.assertEqual(d_tok["appointment"]["booking_ref"], apt["booking_ref"])
        self.assertEqual(d_tok["appointment"]["customer_name"], apt["customer_name"])
        self.assertIn("<svg", d_tok["appointment"]["qr_svg"])

        # Lookup by full scanned QR payload string
        full_qr = build_token_qr_payload(apt["booking_ref"], apt["token_number"], 1)
        r_qr = self.client.get(f"/api/shopkeeper/verify-token?code={full_qr}")
        self.assertEqual(r_qr.status_code, 200)
        self.assertEqual(r_qr.get_json()["appointment"]["booking_ref"], apt["booking_ref"])

        # Cross-provider QR mismatch / unowned provider (center 4 belongs to salon.owner) strictly blocked (403)
        wrong_qr = build_token_qr_payload(apt["booking_ref"], apt["token_number"], 4)
        self.assertEqual(self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={wrong_qr}").status_code, 403)
        self.assertEqual(self.client.get("/api/shopkeeper/verify-token?provider_id=4&code=BH-115").status_code, 403)
        self.assertEqual(self.client.get("/api/shopkeeper/verify-token?provider_id=1&code=NO-SUCH-999").status_code, 404)

    def test_shopkeeper_quick_complete_cancel_and_settlements_flashcards(self):
        self._login("aarav@example.com", "Customer@123")
        self.assertEqual(self._book_slot(slot_time="13:00", days_ahead=1).status_code, 302)
        self.assertEqual(self._book_slot(slot_time="14:00", days_ahead=1).status_code, 302)
        self._logout()

        conn = get_db_connection()
        rows = conn.execute(
            "SELECT id, booking_ref, status FROM appointments WHERE center_id = 1 AND status != 'Completed' ORDER BY id DESC LIMIT 2"
        ).fetchall()
        conn.close()
        self.assertEqual(len(rows), 2)
        comp_id, cancel_id = rows[0]["id"], rows[1]["id"]
        conn = get_db_connection()
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id IN (?, ?)", (datetime.now().strftime("%Y-%m-%d"), comp_id, cancel_id))
        conn.commit(); conn.close()

        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        dash_html = self.client.get("/shopkeeper/dashboard?provider_id=1").get_data(as_text=True)
        self.assertIn("Verify Customer Token / Scan Pass QR", dash_html)
        self.assertIn("Pending &amp; Active Tokens", dash_html)
        self.assertIn('aria-label="Token QR Code"', dash_html)

        csrf = self._get_csrf("/shopkeeper/dashboard?provider_id=1")
        # Quick Complete Token
        r_comp = self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": csrf, "appointment_id": str(comp_id), "status": "Completed"},
            follow_redirects=False,
        )
        self.assertEqual(r_comp.status_code, 302)
        # Quick Cancel Token
        r_cancel = self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": csrf, "appointment_id": str(cancel_id), "status": "Cancelled"},
            follow_redirects=False,
        )
        self.assertEqual(r_cancel.status_code, 302)

        conn = get_db_connection()
        self.assertEqual(conn.execute("SELECT status FROM appointments WHERE id = ?", (comp_id,)).fetchone()["status"], "Completed")
        self.assertEqual(conn.execute("SELECT status FROM appointments WHERE id = ?", (cancel_id,)).fetchone()["status"], "Cancelled")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM commission_ledger WHERE appointment_id = ?", (cancel_id,)).fetchone()[0], 0)
        conn.close()

        # Verify Flashcard redesign on Settlements
        settle_html = self.client.get("/shopkeeper/settlements?provider_id=1").get_data(as_text=True)
        self.assertIn("Payout Breakdown Formula", settle_html)
        self.assertIn("Ready for Next Payout", settle_html)
        self.assertIn("Cash Fee Due", settle_html)
        self.assertIn("Flashcards", settle_html)

    def test_enhanced_admin_dashboard_and_income_views(self):
        self._login("admin@smartservice.io", "Admin@123")
        admin_html = self.client.get("/admin").get_data(as_text=True)
        income_html = self.client.get("/admin/income").get_data(as_text=True)

        self.assertIn("Admin Dashboard", admin_html)
        self.assertIn("Network Scale", admin_html)
        self.assertIn("Today's Active Passes", admin_html)
        self.assertIn('aria-label="Token QR Code"', admin_html)

        self.assertIn("Admin Income Dashboard", income_html)
        self.assertIn("Collected Fees", income_html)
        self.assertIn("Top Providers by Platform Income", income_html)
        self.assertIn("Platform Commission Ledger", income_html)

    def test_customer_wallet_reviews_and_smart_studio(self):
        self._login("aarav@example.com", "Customer@123")
        wallet_html = self.client.get("/wallet").get_data(as_text=True)
        self.assertIn("Personal Wallet", wallet_html)
        self.assertIn("Completed Spend", wallet_html)
        self.assertIn("Paid at Shop", wallet_html)

        studio_html = self.client.get("/studio").get_data(as_text=True)
        self.assertIn("SMART SLOT FINDER", studio_html)

        detail_html = self.client.get("/service/1").get_data(as_text=True)
        self.assertIn("Reviews &amp; Ratings", detail_html)
        self.assertIn("Rate This Provider", detail_html)

        # Remove seeded review so this is the customer's first review after a completed visit
        conn = get_db_connection()
        conn.execute("DELETE FROM reviews WHERE center_id = 1 AND user_id = (SELECT id FROM users WHERE email = 'aarav@example.com')")
        conn.commit(); conn.close()
        csrf = self._get_csrf("/service/1")
        r_rev = self.client.post(
            "/service/1/review",
            data={"csrf_token": csrf, "rating": "5", "comment": "Super clean QR check-in experience."},
            follow_redirects=False,
        )
        self.assertEqual(r_rev.status_code, 302)
        updated_detail = self.client.get("/service/1").get_data(as_text=True)
        self.assertIn("Super clean QR check-in experience.", updated_detail)
        self.assertIn("Verified Visit", updated_detail)

    def test_shopkeeper_walkin_creation_and_rbac(self):
        # Cross-provider walk-in creation blocked (provider 4 belongs to salon.owner)
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        csrf = self._get_csrf("/shopkeeper/dashboard?provider_id=1")
        blocked = self.client.post(
            "/shopkeeper/walkin/create",
            data={"csrf_token": csrf, "center_id": "4", "service_id": "1", "customer_name": "X", "customer_phone": "+91 90000 00000"},
            follow_redirects=False,
        )
        self.assertEqual(blocked.status_code, 403)

        ok_resp = self.client.post(
            "/shopkeeper/walkin/create",
            data={
                "csrf_token": csrf,
                "center_id": "1",
                "service_id": "1",
                "customer_name": "Karan Walkin",
                "customer_phone": "+91 99112 23344",
                "mark_paid": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(ok_resp.status_code, 302)
        self.assertIn("verify=APT-", ok_resp.headers["Location"])

        conn = get_db_connection()
        apt = conn.execute(
            "SELECT * FROM appointments WHERE customer_name = 'Karan Walkin' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        self.assertIsNotNone(apt)
        self.assertEqual(apt["booking_mode"], "walkin")
        self.assertEqual(apt["status"], "Checked In")
        self.assertEqual(apt["payment_status"], "paid_at_shop")


if __name__ == "__main__":
    unittest.main()
