import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
"""SlotNow 6.0 — Landing Page, Auth Isolation, Assets & Engagement Telemetry Tests."""

import os
import re
import tempfile
import unittest

from app import app
from config import Config
from database import get_db_connection, init_db


class SlotNowLanding60TestSuite(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_db_path = Config.DATABASE_PATH
        Config.DATABASE_PATH = os.path.join(self.tmpdir.name, "test_slotnow_6_0.db")
        init_db()
        app.config["TESTING"] = True
        app.config["CSRF_ENABLED"] = True
        self.client = app.test_client()

    def tearDown(self):
        Config.DATABASE_PATH = self.orig_db_path
        self.tmpdir.cleanup()

    def _get_csrf(self, path="/"):
        resp = self.client.get(path)
        html = resp.get_data(as_text=True)
        m = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
        self.assertIsNotNone(m, f"CSRF meta tag missing on {path}")
        return m.group(1)

    def _login(self, email, password):
        csrf = self._get_csrf("/login")
        return self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": email, "password": password},
            follow_redirects=False,
        )

    def _logout(self):
        self.client.get("/logout", follow_redirects=False)

    def test_landing_routes_and_core_sections(self):
        for route in ("/", "/home", "/experience"):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            for expected in (
                "All-in-one service",
                "Built for everyone",
                "Book any service",
                "Wait Time Report",
                "Words of Appreciation",
                "Skip the waiting room",
                "nav-pill",
                "hero-diagram",
                "features-sec",
                "cat-tiles",
                "wait-report",
                "reviews-sec",
                "closing-banner",
                "/static/images/landing/0.jpg",
            ):
                self.assertIn(expected, html, f"Missing '{expected}' on {route}")
            self.assertNotIn("preview-card", html)
            self.assertNotIn("sn-dock", html)

    def test_landing_script_has_no_internal_route_leaks(self):
        resp = self.client.get("/static/js/slotnow6.js")
        self.assertEqual(resp.status_code, 200)
        js_body = resp.get_data(as_text=True)
        resp.close()
        self.assertNotIn("/shopkeeper/earnings", js_body)
        self.assertNotIn("/shopkeeper/settlements", js_body)

    def test_inner_nav_single_header_and_light_pass_card(self):
        # Verify inner pages share single unified top header bar without dark-box mismatches
        self._login("aarav@example.com", "Customer@123")
        for path in ("/", "/wallet", "/appointments", "/services", "/booking"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("sn-dock", html, f"Duplicate bottom dock found on {path}")
            self.assertIn("sn-unified-pill", html, f"Unified navbar missing on {path}")
            self.assertIn('href="/wallet"', html, f"Wallet link missing from top nav on {path}")
            self.assertNotIn('href="/admin"', html)
            self.assertNotIn('href="/shopkeeper/dashboard"', html)
            if path == "/booking":
                self.assertNotIn("studio-dark-panel", html)
                self.assertIn("sn-ticket-light", html)
        self._logout()

        css_resp = self.client.get("/static/css/slotnow6.css")
        css_body = css_resp.get_data(as_text=True)
        css_resp.close()
        self.assertNotIn(".sn6-pass-card {\n  border-radius: var(--sn-radius-lg);\n  border: 1px solid var(--sn-border);\n  background: var(--sn-ink);", css_body)

    def test_static_assets_resolve(self):
        for asset in (
            "/static/css/slotnow6.css",
            "/static/css/unified_theme.css",
            "/static/js/slotnow6.js",
            "/static/vendor/lucide.min.js",
            "/static/vendor/leaflet.css",
            "/static/vendor/leaflet.js",
            "/static/images/clinic.webp",
            "/static/images/landing/0.jpg",
            "/static/images/landing/17.jpg",
            "/static/images/avatar-1.jpg",
            "/static/images/avatar-2.jpg",
            "/static/images/avatar-3.jpg",
            "/static/icon.svg",
            "/static/manifest.json",
        ):
            resp = self.client.get(asset)
            self.assertEqual(resp.status_code, 200, f"Static asset failed: {asset}")
            resp.close()

    def test_role_aware_navigation_isolation(self):
        # Guest sees ONLY landing navigation + Sign In / Get Started (no inner app tabs or privileged links)
        guest_html = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="/login"', guest_html)
        self.assertIn('href="/register', guest_html)
        self.assertNotIn('href="/appointments"', guest_html)
        self.assertNotIn('href="/wallet"', guest_html)
        self.assertNotIn('href="/admin"', guest_html)
        self.assertNotIn('href="/shopkeeper/dashboard"', guest_html)

        # Customer sees Customer Dashboard on /, /home, /experience (never landing page), My Slots & Wallet
        self._login("aarav@example.com", "Customer@123")
        for path in ("/", "/home", "/experience"):
            cust_html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("All-in-one service", cust_html)
            self.assertIn("Customer Dashboard", cust_html)
            self.assertIn("Your Next Active Pass", cust_html)
            self.assertIn('href="/appointments"', cust_html)
            self.assertIn('href="/wallet"', cust_html)
            self.assertNotIn('href="/admin"', cust_html)
            self.assertNotIn('href="/shopkeeper/dashboard"', cust_html)
        self._logout()

        # Shopkeeper sees clean light Shopkeeper Dashboard directly on /, /home, /experience (no landing or dark block)
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        for path in ("/", "/home", "/experience"):
            shop_html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("All-in-one service", shop_html)
            self.assertNotIn("studio-dark-panel", shop_html)
            self.assertIn("Shopkeeper Dashboard", shop_html)
            self.assertIn('href="/shopkeeper/dashboard"', shop_html)
            self.assertIn('href="/shopkeeper/settlements"', shop_html)
            self.assertNotIn('href="/wallet"', shop_html)
            self.assertNotIn('href="/admin"', shop_html)
        settle_html = self.client.get("/shopkeeper/settlements").get_data(as_text=True)
        self.assertIn("Ready for Next Payout", settle_html)
        self._logout()

        # Admin sees clean light Admin Dashboard on /, /home, /experience (no landing or dark block)
        self._login("admin@smartservice.io", "Admin@123")
        for path in ("/", "/home", "/experience"):
            admin_html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("All-in-one service", admin_html)
            self.assertNotIn("studio-dark-panel", admin_html)
            self.assertNotIn("Live Public Homepage", admin_html)
            self.assertIn("Admin Dashboard", admin_html)
            self.assertIn('href="/admin"', admin_html)
            self.assertIn('href="/admin/income"', admin_html)
            self.assertNotIn('href="/wallet"', admin_html)
        self._logout()

    def test_engagement_telemetry_csrf_and_privacy(self):
        # Missing CSRF rejected
        bad = self.client.post("/api/engagement", json={"event_name": "hero_cta_click"})
        self.assertEqual(bad.status_code, 403)

        # Unauthenticated summary rejected
        self.assertEqual(self.client.get("/api/engagement/summary").status_code, 302)

        csrf = self._get_csrf("/")
        # Unsupported event rejected
        invalid = self.client.post(
            "/api/engagement",
            json={"event_name": "arbitrary_unknown_event"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(invalid.status_code, 400)

        # Valid event stored with PII keys stripped
        ok = self.client.post(
            "/api/engagement",
            json={
                "event_name": "playground_complete",
                "section": "playground",
                "meta": {"service": "dental", "email": "leak@example.com", "phone": "9999999999"},
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(ok.status_code, 201)

        conn = get_db_connection()
        row = conn.execute("SELECT * FROM engagement_events ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["event_name"], "playground_complete")
        self.assertNotIn("leak@example.com", row["meta_json"])
        self.assertNotIn("9999999999", row["meta_json"])

        # Admin can read aggregate summary
        self._login("admin@smartservice.io", "Admin@123")
        summary = self.client.get("/api/engagement/summary")
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.get_json()["status"], "ok")
        self._logout()


if __name__ == "__main__":
    unittest.main()
