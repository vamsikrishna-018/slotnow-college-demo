import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from urllib.parse import quote_plus

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import Config
from database import get_db_connection, init_db
from finance import transition_appointment_status_with_ledger
from qr_utils import (
    attach_token_qr,
    build_mobile_qr_url,
    build_signed_pass_key,
    extract_qr_url_params,
    is_local_url,
    verify_signed_pass_key,
)
import app as slotnow_app


class SlotNowQrAndLogoFinalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_db = Config.DATABASE_PATH
        cls._tmpdir = tempfile.TemporaryDirectory()
        Config.DATABASE_PATH = os.path.join(cls._tmpdir.name, "test_qr_logo_final.db")
        init_db()
        slotnow_app.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        Config.DATABASE_PATH = cls._orig_db
        cls._tmpdir.cleanup()

    def setUp(self):
        self.client = slotnow_app.app.test_client()

    def _get_csrf(self, html_bytes):
        html = html_bytes.decode("utf-8", errors="ignore")
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        if not m:
            m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
        return m.group(1) if m else ""

    def _csrf(self, url="/login"):
        return self._get_csrf(self.client.get(url).data)

    def _login(self, email, password):
        csrf = self._csrf("/login")
        return self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": email, "password": password},
            follow_redirects=False,
        )

    def _logout(self):
        self.client.get("/logout", follow_redirects=False)

    def test_01_qr_generation_regeneration_https_ngrok_and_signed_tokens(self):
        """Req 1: New bookings get unique qr_token, signed HTTPS ngrok URLs, no localhost leak, and regeneration rotates tokens."""
        secret = slotnow_app.app.config["SECRET_KEY"]

        # New booking creation generates a cryptographic qr_token
        self._login("aarav@example.com", "Customer@123")
        csrf = self._csrf("/booking")
        dt_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        res = self.client.post(
            "/booking",
            data={
                "csrf_token": csrf,
                "booking_mode": "scheduled",
                "center_id": "1",
                "service_id": "1",
                "appointment_date": dt_str,
                "appointment_time": "16:00",
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav@example.com",
                "customer_phone": "+91 98110 11223",
                "payment_mode": "pay_at_shop",
            },
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)

        conn = get_db_connection()
        apt = dict(
            conn.execute("SELECT * FROM appointments WHERE user_id = (SELECT id FROM users WHERE email='aarav@example.com') ORDER BY id DESC LIMIT 1").fetchone()
        )
        conn.close()
        self.assertTrue(len(apt["qr_token"]) >= 10)

        # Configure public ngrok HTTPS URL -> QR encodes valid HTTPS URL with signed token & NO localhost/127.0.0.1
        ngrok_url = "https://slotnow-live-demo.ngrok-free.app"
        signed_url = build_mobile_qr_url(
            apt["booking_ref"],
            apt["token_number"],
            apt["center_id"],
            base_url=ngrok_url,
            qr_token=apt["qr_token"],
            secret_key=secret,
        )
        self.assertTrue(signed_url.startswith("https://slotnow-live-demo.ngrok-free.app/pass/verify?"))
        self.assertFalse(is_local_url(signed_url))
        self.assertIn("&k=", signed_url)
        params = extract_qr_url_params(signed_url)
        self.assertEqual(params["ref"], apt["booking_ref"])
        self.assertTrue(verify_signed_pass_key(params["k"], apt["booking_ref"], apt["center_id"], apt["qr_token"], secret))
        self.assertFalse(verify_signed_pass_key("TAMPERED.1234567890ab", apt["booking_ref"], apt["center_id"], apt["qr_token"], secret))

        # Request with reverse-proxy ngrok headers automatically omits localhost
        proxy_apts = self.client.get(
            "/appointments",
            headers={"X-Forwarded-Host": "tunnel-test.ngrok-free.app", "X-Forwarded-Proto": "https"},
        ).get_data(as_text=True)
        self.assertIn("https://tunnel-test.ngrok-free.app/pass/verify?", proxy_apts)
        self.assertNotIn("http://127.0.0.1", proxy_apts)

        # Regenerating QR for existing appointment rotates qr_token and invalidates the old signature
        old_k = build_signed_pass_key(apt["booking_ref"], apt["center_id"], apt["qr_token"], secret)
        reg_res = self.client.post(
            f"/appointments/{apt['id']}/regenerate-qr",
            data={"csrf_token": self._csrf("/appointments")},
            follow_redirects=False,
        )
        self.assertEqual(reg_res.status_code, 302)
        self._logout()

        conn = get_db_connection()
        apt_new = dict(conn.execute("SELECT * FROM appointments WHERE id = ?", (apt["id"],)).fetchone())
        conn.close()
        self.assertNotEqual(apt_new["qr_token"], apt["qr_token"])
        self.assertFalse(verify_signed_pass_key(old_k, apt["booking_ref"], apt["center_id"], apt_new["qr_token"], secret))

        # Invalid/tampered k rejected on /pass/verify; valid k accepted
        bad_pv = self.client.get(f"/pass/verify?ref={apt['booking_ref']}&cid={apt['center_id']}&k={old_k}").get_data(as_text=True)
        self.assertIn("Invalid or Tampered QR", bad_pv)

        good_k = build_signed_pass_key(apt["booking_ref"], apt["center_id"], apt_new["qr_token"], secret)
        good_pv = self.client.get(f"/pass/verify?ref={apt['booking_ref']}&cid={apt['center_id']}&k={good_k}").get_data(as_text=True)
        self.assertIn("Valid appointment", good_pv)
        # Unauthenticated visitor sees masked customer & sign-in gate for full details
        self.assertIn("Aarav S.", good_pv)
        self.assertNotIn("Total service amount", good_pv)
        self.assertIn("Sign In to View Complete Ticket", good_pv)

        # Customer owner sees complete ticket & download pass
        self._login("aarav@example.com", "Customer@123")
        owner_pv = self.client.get(f"/pass/verify?ref={apt['booking_ref']}&cid={apt['center_id']}&k={good_k}").get_data(as_text=True)
        self.assertIn("Total service amount", owner_pv)
        self.assertIn("Estimated waiting time", owner_pv)
        self.assertIn("Payment status", owner_pv)
        self.assertIn("Download Pass", owner_pv)

        dl_ok = self.client.get(f"/appointments/{apt['id']}/pass/download?dl=1")
        self.assertEqual(dl_ok.status_code, 200)
        self.assertIn("SlotNow Digital Pass", dl_ok.get_data(as_text=True))
        self.assertIn("slotnow-logo.png", dl_ok.get_data(as_text=True))
        self._logout()

        # Unrelated customer gets 403 on pass download & regenerate
        self._login("meera@example.com", "Customer@123")
        self.assertEqual(self.client.get(f"/appointments/{apt['id']}/pass/download").status_code, 403)
        self.assertEqual(
            self.client.post(f"/appointments/{apt['id']}/regenerate-qr", data={"csrf_token": self._csrf("/appointments")}).status_code,
            403,
        )
        self._logout()

    def test_02_shopkeeper_scanner_duplicate_checkin_and_pass_states(self):
        """Req 1: Shopkeeper verifies signed QR URLs, handles cancelled/completed/expired passes, and blocks duplicate check-in."""
        conn = get_db_connection()
        apt = dict(conn.execute("SELECT * FROM appointments WHERE center_id = 1 AND status = 'Confirmed' ORDER BY id DESC LIMIT 1").fetchone())
        conn.close()

        secret = slotnow_app.app.config["SECRET_KEY"]
        scanned_url = build_mobile_qr_url(
            apt["booking_ref"],
            apt["token_number"],
            apt["center_id"],
            base_url="https://slotnow-desk.ngrok-free.app",
            qr_token=apt["qr_token"],
            secret_key=secret,
        )

        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        verify_html = self.client.get("/shopkeeper/verify").get_data(as_text=True)
        self.assertIn("Scan QR", verify_html)
        self.assertIn("Upload QR", verify_html)
        self.assertIn("jsQR.min.js", verify_html)

        # Valid pass lookup from full scanned HTTPS URL
        v1 = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={quote_plus(scanned_url)}")
        self.assertEqual(v1.status_code, 200)
        j1 = v1.get_json()
        self.assertEqual(j1["scan_state"], "valid")
        self.assertTrue(j1["can_check_in"])

        # Tampered signature on shopkeeper scan blocked with 400
        bad_url = scanned_url.rsplit("&k=", 1)[0] + "&k=BADTOKEN.000000000000"
        v_bad = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={quote_plus(bad_url)}")
        self.assertEqual(v_bad.status_code, 400)
        self.assertEqual(v_bad.get_json()["scan_state"], "invalid_signature")

        # First check-in succeeds
        csrf = self._csrf("/shopkeeper/verify")
        c1 = self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": csrf, "appointment_id": str(apt["id"]), "status": "Checked In"},
            follow_redirects=False,
        )
        self.assertEqual(c1.status_code, 302)

        # Verify scanner now reports checked_in & can_check_in=False
        v2 = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={scanned_url}")
        j2 = v2.get_json()
        self.assertEqual(j2["scan_state"], "checked_in")
        self.assertFalse(j2["can_check_in"])

        # Duplicate Check-In blocked at backend transaction level
        conn = get_db_connection()
        with self.assertRaises(ValueError):
            transition_appointment_status_with_ledger(conn, apt["id"], "Checked In", 2, "shopkeeper")
        conn.close()

        # Mark Completed (appointment day) -> scanner reports completed & can_check_in=False
        conn = get_db_connection()
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), apt["id"]))
        conn.commit(); conn.close()
        self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": csrf, "appointment_id": str(apt["id"]), "status": "Completed"},
            follow_redirects=False,
        )
        j3 = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={scanned_url}").get_json()
        self.assertEqual(j3["scan_state"], "completed")
        self.assertFalse(j3["can_check_in"])

        # Expired date check + Cancelled state check
        conn = get_db_connection()
        past_date = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
        conn.execute(
            "UPDATE appointments SET status = 'Confirmed', appointment_date = ? WHERE id = ?",
            (past_date, apt["id"]),
        )
        conn.commit()
        conn.close()
        j_exp = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={scanned_url}").get_json()
        self.assertEqual(j_exp["scan_state"], "expired")

        self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": csrf, "appointment_id": str(apt["id"]), "status": "Cancelled"},
            follow_redirects=False,
        )
        j_canc = self.client.get(f"/api/shopkeeper/verify-token?provider_id=1&code={scanned_url}").get_json()
        self.assertEqual(j_canc["scan_state"], "cancelled")
        self.assertFalse(j_canc["can_check_in"])
        self._logout()

    def test_03_official_logo_pwa_favicons_and_cross_dashboard_branding(self):
        """Req 2 & 3: Official blue-green SlotNow logo assets, favicons, PWA manifest/SW v3 across all views while keeping purple theme."""
        brand_assets = [
            "/static/images/brand/slotnow-logo.png",
            "/static/images/brand/slotnow-symbol.png",
            "/static/images/brand/slotnow-logo-full.png",
            "/static/images/brand/favicon-32x32.png",
            "/static/images/brand/favicon-16x16.png",
            "/static/images/brand/apple-touch-icon.png",
            "/static/images/brand/icon-192.png",
            "/static/images/brand/icon-512.png",
            "/static/icon.svg",
            "/static/vendor/jsQR.min.js",
        ]
        for path in brand_assets:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"Missing brand asset: {path}")
            r.close()

        sw_res = self.client.get("/sw.js")
        self.assertEqual(sw_res.status_code, 200)
        self.assertIn("slotnow-public-v5", sw_res.get_data(as_text=True))
        sw_res.close()

        man_res = self.client.get("/static/manifest.json")
        self.assertEqual(man_res.status_code, 200)
        man_json = man_res.get_json()
        man_res.close()
        self.assertEqual(man_json["theme_color"], "#111014")
        self.assertEqual(man_json["start_url"], "/home")
        self.assertTrue(any("icon-192.png?v=3" in ic["src"] for ic in man_json["icons"]))

        # Guest pages: Landing, Login, Register, Verify Pass
        for url in ("/", "/login", "/register", "/pass/verify?ref=APT-2026-1001"):
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn("slotnow-logo.png", html, f"Logo missing on {url}")
            self.assertIn("favicon-32x32.png?v=3", html)

        # Customer dashboard + receipt + passes modal
        self._login("aarav@example.com", "Customer@123")
        for url in ("/", "/appointments", "/appointments/1/receipt"):
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn("slotnow-logo.png", html, f"Logo missing on {url}")
            if url == "/appointments":
                self.assertIn("qr-fullscreen-modal", html)
                self.assertIn("Download Pass", html)
                self.assertIn("Refresh QR", html)
        self._logout()

        # Shopkeeper + Admin workspaces retain sidebar, logout & official logo
        for email, pw, url in (
            ("shopkeeper@smartservice.io", "Shopkeeper@123", "/shopkeeper/dashboard"),
            ("shopkeeper@smartservice.io", "Shopkeeper@123", "/shopkeeper/agreement/1/download"),
            ("admin@smartservice.io", "Admin@123", "/admin"),
            ("admin@smartservice.io", "Admin@123", "/admin/settings"),
        ):
            self._login(email, pw)
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn("slotnow-logo.png", html)
            if url == "/admin/settings":
                self.assertIn("regenerate_all_qr", html)
            self._logout()


if __name__ == "__main__":
    unittest.main()
