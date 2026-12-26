import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
import io
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import Config
from database import (
    ensure_premium_demo_dataset,
    get_db_connection,
    get_platform_settings_dict,
    get_smart_slot_recommendations,
    init_db,
)
import app as slotnow_app


class SlotNowPremiumEnhancementsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_db = Config.DATABASE_PATH
        cls._tmpdir = tempfile.TemporaryDirectory()
        Config.DATABASE_PATH = os.path.join(cls._tmpdir.name, "test_premium.db")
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

    def _csrf(self, url="/profile"):
        return self._get_csrf(self.client.get(url).data)

    def _login(self, email, password):
        r_get = self.client.get("/login")
        csrf = self._get_csrf(r_get.data)
        return self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": email, "password": password},
            follow_redirects=False,
        )

    def _logout(self):
        self.client.get("/logout", follow_redirects=False)

    def test_01_demo_city_and_category_coverage_and_isolation(self):
        """Req 2 & 10: >=10 providers in 10 focus cities, >=10 per category, clean genuine isolation & idempotency."""
        focus_cities = [
            "Bengaluru",
            "Hyderabad",
            "Chennai",
            "Mumbai",
            "Pune",
            "New Delhi",
            "Tirupati",
            "Visakhapatnam",
            "Ahmedabad",
            "Kolkata",
        ]
        conn = get_db_connection()
        ensure_premium_demo_dataset(conn)
        conn.commit()
        total_apts_before = conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
        ensure_premium_demo_dataset(conn)
        conn.commit()
        total_apts_after = conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
        self.assertEqual(total_apts_before, total_apts_after)

        for city in focus_cities:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM service_centers WHERE city = ? AND COALESCE(vendor_status,'active') = 'active'",
                (city,),
            ).fetchone()[0]
            self.assertGreaterEqual(cnt, 10, f"Expected >=10 providers in {city}, got {cnt}")

        for cat_row in conn.execute("SELECT id, name FROM service_categories").fetchall():
            cnt = conn.execute("SELECT COUNT(*) FROM service_centers WHERE category_id = ?", (cat_row["id"],)).fetchone()[0]
            self.assertGreaterEqual(cnt, 10, f"Expected >=10 providers in {cat_row['name']}")

        demo_customers = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'customer' AND COALESCE(is_demo,0) = 1").fetchone()[0]
        demo_apts = conn.execute("SELECT COUNT(*) FROM appointments WHERE COALESCE(is_demo,0) = 1").fetchone()[0]
        genuine_apts = conn.execute("SELECT COUNT(*) FROM appointments WHERE COALESCE(is_demo,0) = 0").fetchone()[0]
        payout_reqs = conn.execute("SELECT COUNT(*) FROM payout_requests").fetchone()[0]
        conn.close()

        self.assertGreaterEqual(demo_customers, 250)
        self.assertGreaterEqual(demo_apts, 1000)
        self.assertEqual(genuine_apts, 4)
        self.assertGreaterEqual(payout_reqs, 20)

        self._login("aarav@example.com", "Customer@123")
        resp = self.client.get("/api/centers?city=Tirupati")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertGreaterEqual(len(data["centers"]), 10)
        for c in data["centers"]:
            self.assertTrue(c["is_demo_location"])
            self.assertNotIn("commission_type", c)
            self.assertNotIn("commission_value_bp", c)
        self._logout()

    def test_02_smart_studio_filters_wallet_and_customer_profile(self):
        """Req 1, 3, 4: Smart Studio budget/wait/distance API, Service Wallet & Receipt RBAC, Profile features."""
        self._login("aarav@example.com", "Customer@123")

        studio_html = self.client.get("/studio").get_data(as_text=True)
        self.assertIn("SMART SLOT FINDER", studio_html)
        self.assertIn("Smart Studio", studio_html)

        api_res = self.client.get("/api/centers?budget=600&max_wait=45&lat=12.9716&lng=77.5946&sort=wait")
        self.assertEqual(api_res.status_code, 200)
        centers = api_res.get_json()["centers"]
        self.assertTrue(len(centers) > 0)
        self.assertIn("distance_km", centers[0])
        self.assertIn("recommendation_reason", centers[0])
        self.assertLessEqual(centers[0]["min_price"], 600)

        # Wallet + Receipt + Privacy no fake balance
        wallet_html = self.client.get("/wallet?q=Bhati&mode=pay_at_shop").get_data(as_text=True)
        self.assertIn("Personal Wallet", wallet_html)
        self.assertIn("Paid at Shop", wallet_html)
        self.assertNotIn("Withdraw Balance", wallet_html)

        rec_ok = self.client.get("/appointments/1/receipt")
        self.assertEqual(rec_ok.status_code, 200)
        self.assertIn("APT-2026-1001", rec_ok.get_data(as_text=True))

        # Favorite + Saved Address + Avatar + Export
        csrf = self._csrf("/profile")
        fav_res = self.client.post("/providers/1/favorite", data={"csrf_token": csrf, "next": "/profile"}, follow_redirects=False)
        self.assertIn(fav_res.status_code, (200, 302))

        addr_res = self.client.post(
            "/profile",
            data={
                "csrf_token": csrf,
                "action": "add_address",
                "addr_label": "Office",
                "addr_line": "MG Road Block B",
                "addr_city": "Bengaluru",
                "addr_pincode": "560001",
            },
            follow_redirects=True,
        )
        self.assertEqual(addr_res.status_code, 200)

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        av_res = self.client.post(
            "/profile",
            data={"csrf_token": csrf, "action": "upload_avatar", "avatar_file": (io.BytesIO(png_bytes), "avatar.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(av_res.status_code, 200)

        prof_html = self.client.get("/profile").get_data(as_text=True)
        self.assertIn("Office", prof_html)
        self.assertIn("MG Road Block B", prof_html)
        self.assertIn("Bhati Hospital", prof_html)

        export_res = self.client.get("/profile/export.json")
        self.assertEqual(export_res.status_code, 200)
        export_json = export_res.get_json()
        self.assertEqual(export_json["profile"]["email"], "aarav@example.com")
        self.assertIn("MG Road Block B", export_json["profile"]["saved_addresses_json"])

        # Clean up uploaded avatar artifact inside workspace static/uploads
        conn = get_db_connection()
        av_url = conn.execute("SELECT avatar_url FROM users WHERE email='aarav@example.com'").fetchone()["avatar_url"]
        conn.close()
        if av_url and av_url.startswith("/static/uploads/"):
            p = os.path.join(ROOT_DIR, av_url.lstrip("/"))
            if os.path.exists(p):
                os.remove(p)

        self._logout()

        # Unrelated customer cannot open Aarav's receipt
        self._login("meera@example.com", "Customer@123")
        rec_forbid = self.client.get("/appointments/1/receipt")
        self.assertEqual(rec_forbid.status_code, 403)
        self._logout()

    def test_03_shopkeeper_weekly_slots_breaks_services_and_agreements(self):
        """Req 5, 6, 7, 8: Weekly calendar, break window blocking, package service, guided settlements & doc center."""
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")

        slots_html = self.client.get("/shopkeeper/slots").get_data(as_text=True)
        self.assertIn("Weekly Schedule Grid", slots_html)
        csrf = self._get_csrf(slots_html.encode("utf-8"))

        # Configure lunch break 13:00-14:00 & verify slot matrix excludes 13:00
        cfg_res = self.client.post(
            "/shopkeeper/slots/config",
            data={
                "csrf_token": csrf,
                "center_id": "1",
                "default_slot_duration_mins": "30",
                "break_windows": "13:00-14:00",
                "max_concurrent_slots": "2",
                "peak_start_hour": "10",
                "peak_end_hour": "12",
            },
            follow_redirects=True,
        )
        self.assertEqual(cfg_res.status_code, 200)

        tomorrow = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
        conn = get_db_connection()
        recs = get_smart_slot_recommendations(conn, 1, 1, tomorrow)
        conn.close()
        times_avail = [s["time"] for s in recs["all_slots"] if s["is_available"]]
        self.assertNotIn("13:00", times_avail)
        self.assertNotIn("13:30", times_avail)

        # Services package addition
        svc_res = self.client.post(
            "/shopkeeper/service/add",
            data={
                "csrf_token": csrf,
                "center_id": "1",
                "name": "Executive Health Combo",
                "description": "CBC + Lipid + Consultation",
                "avg_duration_mins": "45",
                "price": "899",
                "slot_capacity_override": "2",
                "is_package": "1",
                "package_items": "CBC Blood Panel\nLipid Profile\nDoctor Review",
            },
            follow_redirects=True,
        )
        self.assertEqual(svc_res.status_code, 200)
        self.assertIn("Executive Health Combo", svc_res.get_data(as_text=True))

        # Guided settlements page
        sett_html = self.client.get("/shopkeeper/settlements").get_data(as_text=True)
        self.assertIn("Step 1", sett_html)
        self.assertIn('data-wiz-step="2"', sett_html)
        self.assertIn("Step 3", sett_html)

        # Business profile & downloadable agreement document
        prof_html = self.client.get("/shopkeeper/profile").get_data(as_text=True)
        self.assertIn("Document Centre", prof_html)
        acc_res = self.client.post(
            "/shopkeeper/agreement/accept",
            data={"csrf_token": csrf, "center_id": "1", "agree_terms": "1"},
            follow_redirects=True,
        )
        self.assertEqual(acc_res.status_code, 200)
        dl_res = self.client.get("/shopkeeper/agreement/1/download")
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn("Bhati Hospital", dl_res.get_data(as_text=True))
        self.assertIn("Partner Agreement", dl_res.get_data(as_text=True))
        self._logout()

        # Other vendor cannot download Bhati agreement
        self._login("salon.owner@smartservice.io", "Shopkeeper@123")
        other_dl = self.client.get("/shopkeeper/agreement/1/download")
        self.assertEqual(other_dl.status_code, 403)
        self._logout()

        # Booking on break window 13:00 should be blocked cleanly!
        self._login("aarav@example.com", "Customer@123")
        bk_csrf = self._csrf("/booking")
        bk_res = self.client.post(
            "/booking",
            data={
                "csrf_token": bk_csrf,
                "center_id": "1",
                "service_id": "1",
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav@example.com",
                "customer_phone": "+91 98110 11223",
                "appointment_date": tomorrow,
                "appointment_time": "13:00",
                "payment_mode": "pay_at_shop",
            },
            follow_redirects=True,
        )
        self.assertEqual(bk_res.status_code, 200)
        self.assertIn("break window", bk_res.get_data(as_text=True).lower())
        self._logout()

        # Restore clear break windows on center 1
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        sk_csrf = self._csrf("/shopkeeper/slots")
        self.client.post(
            "/shopkeeper/slots/config",
            data={"csrf_token": sk_csrf, "center_id": "1", "break_windows": ""},
            follow_redirects=False,
        )
        self._logout()

    def test_04_admin_analytics_onboarding_support_settings_search_and_qr(self):
        """Req 9, 11, 12, 13, 14, 15 + Extras: Admin suites, support flow, persisted settings, mobile QR PII masking."""
        # Customer raises support ticket
        self._login("aarav@example.com", "Customer@123")
        sup_csrf = self._csrf("/support")
        t_res = self.client.post(
            "/support",
            data={
                "csrf_token": sup_csrf,
                "subject": "Need invoice copy for OPD visit",
                "category": "Billing",
                "priority": "High",
                "message": "Please share GST invoice reference for my last consultation.",
            },
            follow_redirects=True,
        )
        self.assertEqual(t_res.status_code, 200)
        self.assertIn("Need invoice copy for OPD visit", t_res.get_data(as_text=True))

        # Customer global search only sees customer results, NOT admin/vendor payout data
        sr_cust = self.client.get("/api/search?q=Bhati").get_json()
        self.assertTrue(any(r["type"] == "Provider" for r in sr_cust["results"]))
        self.assertFalse(any(r["type"] == "Payout" for r in sr_cust["results"]))
        self._logout()

        self._login("admin@smartservice.io", "Admin@123")

        # Analytics scopes & periods
        adm_gen = self.client.get("/admin?period=monthly&scope=genuine").get_data(as_text=True)
        self.assertIn("Admin Dashboard", adm_gen)
        self.assertIn("Today's Active Passes", adm_gen)
        self.assertIn('aria-label="Token QR Code"', adm_gen)
        adm_demo = self.client.get("/admin?period=weekly&scope=demo").get_data(as_text=True)
        self.assertIn("City-Wise Analytics", adm_demo)

        # Payout scope filtering + 4 flashcards
        pay_html = self.client.get("/admin/payouts?scope=demo").get_data(as_text=True)
        self.assertIn("Pending Settlement", pay_html)
        self.assertIn("Requests Pending", pay_html)

        # Onboarding under_review + document verification
        onb_html = self.client.get("/admin/onboarding").get_data(as_text=True)
        self.assertIn("Documents", onb_html)
        adm_csrf = self._get_csrf(onb_html.encode("utf-8"))

        conn = get_db_connection()
        pending_onb = conn.execute("SELECT id FROM vendor_onboarding_requests WHERE status IN ('pending_review','under_review') ORDER BY id DESC LIMIT 1").fetchone()
        tkt_row = conn.execute("SELECT id FROM support_tickets WHERE topic = 'Need invoice copy for OPD visit' ORDER BY id DESC LIMIT 1").fetchone()
        admin_row = conn.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        conn.close()

        if pending_onb:
            ur_res = self.client.post(
                f"/admin/onboarding/{pending_onb['id']}/review",
                data={"csrf_token": adm_csrf, "decision": "under_review", "document_status": "verified", "admin_notes": "Docs checked"},
                follow_redirects=True,
            )
            self.assertEqual(ur_res.status_code, 200)
            self.assertIn("Under Review", ur_res.get_data(as_text=True))

        # Admin support resolution + notification creation
        sup_res = self.client.post(
            "/admin/support/status",
            data={
                "csrf_token": adm_csrf,
                "ticket_id": str(tkt_row["id"]),
                "status": "Resolved",
                "priority": "High",
                "assigned_to_user_id": str(admin_row["id"]),
                "admin_response": "Invoice PDF uploaded inside your Wallet Receipt tab.",
                "resolution_note": "Provided GST receipt link.",
                "next": "/admin/support",
            },
            follow_redirects=True,
        )
        self.assertEqual(sup_res.status_code, 200)
        self.assertIn("Invoice PDF uploaded inside your Wallet Receipt tab.", sup_res.get_data(as_text=True))

        # Admin settings persistence including Public QR Application URL
        set_res = self.client.post(
            "/admin/settings/save",
            data={
                "csrf_token": adm_csrf,
                "public_app_url": "https://slotnow.example.org",
                "default_commission_type": "percentage",
                "default_commission_pct": "5",
                "min_payout_rupees": "150",
                "max_advance_days": "21",
                "cancellation_cutoff_mins": "45",
                "active_terms_version": "v2.5-2026",
                "allow_pay_at_shop": "1",
                "enforce_booking_capacity": "1",
                "strict_bank_verification": "1",
                "notify_admin_on_payout": "1",
                "notify_vendor_on_settlement": "1",
                "demo_showcase_enabled": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(set_res.status_code, 200)
        self.assertIn("https://slotnow.example.org", set_res.get_data(as_text=True))

        conn = get_db_connection()
        ps = get_platform_settings_dict(conn)
        conn.close()
        self.assertEqual(ps["public_app_url"], "https://slotnow.example.org")
        self.assertEqual(ps["max_advance_days"], "21")

        # Database maintenance purge demo & reseed demo safely preserves genuine rows
        purge_res = self.client.post(
            "/admin/settings/maintenance",
            data={"csrf_token": adm_csrf, "maintenance_action": "purge_demo"},
            follow_redirects=True,
        )
        self.assertEqual(purge_res.status_code, 200)
        conn = get_db_connection()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM appointments WHERE COALESCE(is_demo,0)=1").fetchone()[0], 0)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM appointments WHERE COALESCE(is_demo,0)=0").fetchone()[0], 4)
        conn.close()

        reseed_res = self.client.post(
            "/admin/settings/maintenance",
            data={"csrf_token": adm_csrf, "maintenance_action": "reseed_demo"},
            follow_redirects=True,
        )
        self.assertEqual(reseed_res.status_code, 200)
        conn = get_db_connection()
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM appointments WHERE COALESCE(is_demo,0)=1").fetchone()[0], 1000)
        conn.close()

        self._logout()

        # Customer receives notification & QR passes use configured public_app_url
        self._login("aarav@example.com", "Customer@123")
        notif_html = self.client.get("/notifications").get_data(as_text=True)
        self.assertIn("Support Ticket #", notif_html)
        apts_html = self.client.get("/appointments").get_data(as_text=True)
        self.assertIn("https://slotnow.example.org/pass/verify", apts_html)
        self._logout()

        # Anonymous pass view without the signed key must not leak booking details
        qr_anon = self.client.get("/pass/verify?ref=APT-2026-1001")
        self.assertEqual(qr_anon.status_code, 200)
        qr_html = qr_anon.get_data(as_text=True)
        self.assertNotIn("BH-115", qr_html)
        self.assertNotIn("Aarav Sharma", qr_html)
        self.assertIn("secure verification key", qr_html)

        ics_res = self.client.get("/pass/verify.ics?ref=APT-2026-1001")
        self.assertEqual(ics_res.status_code, 403)

        # Reset public_app_url back cleanly for other tests
        self._login("admin@smartservice.io", "Admin@123")
        reset_csrf = self._csrf("/admin/settings")
        self.client.post(
            "/admin/settings/save",
            data={
                "csrf_token": reset_csrf,
                "public_app_url": "",
                "default_commission_type": "percentage",
                "default_commission_pct": "5",
                "min_payout_rupees": "100",
                "max_advance_days": "30",
                "cancellation_cutoff_mins": "30",
                "active_terms_version": "v2.0-2026",
                "allow_pay_at_shop": "1",
                "enforce_booking_capacity": "1",
                "strict_bank_verification": "1",
                "notify_admin_on_payout": "1",
                "notify_vendor_on_settlement": "1",
                "demo_showcase_enabled": "1",
            },
            follow_redirects=False,
        )
        self._logout()


if __name__ == "__main__":
    unittest.main()
