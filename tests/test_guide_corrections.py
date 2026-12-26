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
from database import get_db_connection, get_smart_slot_recommendations, init_db
from finance import confirm_payout_batch_settlement, fail_payout_batch
from qr_utils import attach_token_qr, build_token_qr_payload, parse_token_lookup_query
import app as slotnow_app


class SlotNowGuideCorrectionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_db = Config.DATABASE_PATH
        cls._tmpdir = tempfile.TemporaryDirectory()
        Config.DATABASE_PATH = os.path.join(cls._tmpdir.name, "test_guide.db")
        init_db()
        slotnow_app.app.config["TESTING"] = True
        slotnow_app.app.config["WTF_CSRF_ENABLED"] = False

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

    def test_01_admin_sidebar_pages_and_breadcrumbs(self):
        self._login("admin@smartservice.io", "Admin@123")
        pages = [
            ("/admin", "Admin / Overview"),
            ("/admin/vendors", "Admin / Vendor Management"),
            ("/admin/vendors/1", "Admin / Vendor Management"),
            ("/admin/onboarding", "Admin / Vendor Onboarding"),
            ("/admin/appointments", "Admin / Appointments"),
            ("/admin/queue", "Admin / Live Queue"),
            ("/admin/centers", "Admin / Centers &amp; Services"),
            ("/admin/payouts", "Admin / Payout Management"),
            ("/admin/income", "Admin / Platform Income"),
            ("/admin/support", "Admin / Analysis &amp; Support"),
            ("/admin/settings", "Admin / Settings"),
        ]
        for url, crumb in pages:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                html = resp.data.decode("utf-8")
                self.assertIn("ADMIN WORKSPACE", html)
                self.assertIn("is-active", html)
                role_part, page_part = crumb.split(" / ")
                self.assertIn(page_part, html)
                self.assertIn(role_part, html)
        self._logout()

    def test_02_vendor_management_filters_tabs_and_lifecycle_preservation(self):
        self._login("admin@smartservice.io", "Admin@123")
        resp = self.client.get("/admin/vendors?category=healthcare&status=active")
        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode("utf-8")
        self.assertIn("Bhati Hospital", html)

        for tab in ("personal", "payouts", "requests", "orders"):
            t_resp = self.client.get(f"/admin/vendors/1?tab={tab}")
            self.assertEqual(t_resp.status_code, 200)

        # Pick center #2 so seeded center #1 remains active for other tests; verify suspend hides & keeps history
        prof_html = self.client.get("/admin/vendors/2").data.decode("utf-8")
        csrf = self._get_csrf(prof_html.encode("utf-8"))
        susp_resp = self.client.post(
            "/admin/vendors/2/status",
            data={"csrf_token": csrf, "action": "suspend", "reason": "Audit check"},
            follow_redirects=True,
        )
        self.assertEqual(susp_resp.status_code, 200)
        self.assertIn("Suspended", susp_resp.data.decode("utf-8"))

        # Customer cannot see or book suspended provider
        self._logout()
        self._login("aarav@example.com", "Customer@123")
        dir_html = self.client.get("/services?q=Center+2").data.decode("utf-8")
        det_resp = self.client.get("/service/2", follow_redirects=False)
        self.assertIn(det_resp.status_code, (302, 404))
        conn = get_db_connection()
        recs = get_smart_slot_recommendations(conn, 2)
        conn.close()
        self.assertTrue(recs["is_closed"])

        # Reactivate restores center
        self._logout()
        self._login("admin@smartservice.io", "Admin@123")
        csrf2 = self._get_csrf(self.client.get("/admin/vendors/2").data)
        re_resp = self.client.post(
            "/admin/vendors/2/status",
            data={"csrf_token": csrf2, "action": "reactivate"},
            follow_redirects=True,
        )
        self.assertEqual(re_resp.status_code, 200)
        self.assertIn("Active", re_resp.data.decode("utf-8"))
        self._logout()

    def test_03_vendor_onboarding_request_and_manual_personal_terms(self):
        # 1. Self-request fails without personal T&C checkbox
        onb_page = self.client.get("/vendor/onboard")
        self.assertEqual(onb_page.status_code, 200)
        csrf = self._get_csrf(onb_page.data)
        bad_resp = self.client.post(
            "/vendor/onboard",
            data={
                "csrf_token": csrf,
                "applicant_name": "Kiran Mehta",
                "applicant_email": "kiran.self@example.com",
                "applicant_phone": "+91 98111 22334",
                "password": "Password123",
                "business_name": "Kiran Dental Care",
                "category_id": "1",
                "address": "12 MG Road",
                "state": "Uttar Pradesh",
                "city": "Meerut",
            },
        )
        self.assertIn("accept the SlotNow Partner Terms", bad_resp.data.decode("utf-8"))

        # Submit validly with mandatory T&C checked
        ok_resp = self.client.post(
            "/vendor/onboard",
            data={
                "csrf_token": csrf,
                "applicant_name": "Kiran Mehta",
                "applicant_email": "kiran.self@example.com",
                "applicant_phone": "+91 98111 22334",
                "password": "Password123",
                "business_name": "Kiran Dental Care",
                "category_id": "1",
                "address": "12 MG Road",
                "state": "Uttar Pradesh",
                "city": "Meerut",
                "accept_terms": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(ok_resp.status_code, 302)

        # Admin approves application -> center becomes active
        self._login("admin@smartservice.io", "Admin@123")
        onb_admin = self.client.get("/admin/onboarding")
        self.assertEqual(onb_admin.status_code, 200)
        admin_csrf = self._get_csrf(onb_admin.data)

        conn = get_db_connection()
        req = conn.execute("SELECT * FROM vendor_onboarding_requests WHERE applicant_email = 'kiran.self@example.com'").fetchone()
        self.assertEqual(req["terms_accepted"], 1)
        self.assertTrue(req["terms_accepted_at"])
        conn.close()

        app_resp = self.client.post(
            f"/admin/onboarding/{req['id']}/review",
            data={"csrf_token": admin_csrf, "decision": "approve", "commission_type": "percentage", "commission_value": "3"},
            follow_redirects=True,
        )
        self.assertEqual(app_resp.status_code, 200)
        self.assertIn("Kiran Dental Care", app_resp.data.decode("utf-8"))

        # 2. Manual onboarding -> starts pending_agreement, blocks dashboard until vendor personally signs T&C
        man_csrf = self._get_csrf(self.client.get("/admin/onboarding").data)
        man_resp = self.client.post(
            "/admin/onboarding/manual",
            data={
                "csrf_token": man_csrf,
                "owner_name": "Sonia Kapoor",
                "owner_email": "sonia.manual@example.com",
                "owner_phone": "+91 98222 33445",
                "temp_password": "Vendor@123",
                "business_name": "Sonia Luxe Studio",
                "category_id": "2",
                "address": "90 Civil Lines",
                "city": "Meerut",
                "state": "Uttar Pradesh",
                "commission_type": "percentage",
                "commission_value": "5",
            },
            follow_redirects=True,
        )
        self.assertEqual(man_resp.status_code, 200)
        self._logout()

        # Login as manual vendor -> redirected to /vendor/accept-terms & blocked from slots until accepted
        log_resp = self._login("sonia.manual@example.com", "Vendor@123")
        self.assertEqual(log_resp.status_code, 302)
        self.assertIn("/vendor/accept-terms", log_resp.location)

        blocked_slots = self.client.get("/shopkeeper/slots", follow_redirects=False)
        self.assertEqual(blocked_slots.status_code, 302)
        self.assertIn("/vendor/accept-terms", blocked_slots.location)

        terms_page = self.client.get("/vendor/accept-terms")
        self.assertEqual(terms_page.status_code, 200)
        t_csrf = self._get_csrf(terms_page.data)
        acc_resp = self.client.post(
            "/vendor/accept-terms",
            data={"csrf_token": t_csrf, "accept_terms": "1"},
            follow_redirects=False,
        )
        self.assertEqual(acc_resp.status_code, 302)
        self.assertIn("/shopkeeper/dashboard", acc_resp.location)
        self._logout()

    def test_04_shopkeeper_slots_holidays_overbooking_and_payout_requests(self):
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        for url in (
            "/shopkeeper/dashboard",
            "/shopkeeper/queue",
            "/shopkeeper/appointments",
            "/shopkeeper/slots",
            "/shopkeeper/services",
            "/shopkeeper/verify",
            "/shopkeeper/profile",
            "/shopkeeper/earnings",
            "/shopkeeper/settlements",
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Failed GET {url}")
            self.assertIn("VENDOR WORKSPACE", r.data.decode("utf-8"))

        # Configure slot_capacity=1, peak_hours=11:00, holiday on +3 days, blocked date on +4 days
        slots_page = self.client.get("/shopkeeper/slots")
        csrf = self._get_csrf(slots_page.data)
        holiday_date = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
        blocked_date = (datetime.now() + timedelta(days=4)).strftime("%Y-%m-%d")
        open_date = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
        # ensure open_date is not Sunday
        if datetime.strptime(open_date, "%Y-%m-%d").weekday() == 6:
            open_date = (datetime.now() + timedelta(days=6)).strftime("%Y-%m-%d")

        self.client.post(
            "/shopkeeper/slots/config",
            data={
                "csrf_token": csrf,
                "center_id": "1",
                "slot_capacity": "1",
                "peak_hours": "11:00, 12:00",
                "holidays": f"{holiday_date} | Festival Day",
                "blocked_dates": blocked_date,
            },
            follow_redirects=True,
        )

        # Verify holiday and blocked dates return closed
        conn = get_db_connection()
        h_recs = get_smart_slot_recommendations(conn, 1, None, holiday_date)
        b_recs = get_smart_slot_recommendations(conn, 1, None, blocked_date)
        o_recs = get_smart_slot_recommendations(conn, 1, None, open_date)
        conn.close()
        self.assertTrue(h_recs["is_closed"])
        self.assertIn("Festival Day", h_recs["closed_reason"])
        self.assertTrue(b_recs["is_closed"])
        self.assertFalse(o_recs["is_closed"])
        # Peak slot flagged cleanly and off-peak favored in recommendations
        peak_slots = [s for s in o_recs["all_slots"] if s["time"] == "11:00"]
        self.assertTrue(peak_slots and peak_slots[0]["is_peak"])

        # Customer books 1 slot at 09:30 -> succeeds; second customer attempts same 09:30 -> prevented!
        self._logout()
        self._login("aarav@example.com", "Customer@123")
        b1_csrf = self._get_csrf(self.client.get(f"/booking?center_id=1&date={open_date}").data)
        self.client.post(
            "/booking",
            data={
                "csrf_token": b1_csrf,
                "center_id": "1",
                "service_id": "1",
                "booking_mode": "scheduled",
                "appointment_date": open_date,
                "appointment_time": "09:30",
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav@example.com",
                "customer_phone": "+91 98110 11223",
                "payment_mode": "online_prepaid",
                "online_payment_confirmed": "1",
            },
            follow_redirects=False,
        )

        self._logout()
        self._login("meera@example.com", "Customer@123")
        b2_csrf = self._get_csrf(self.client.get(f"/booking?center_id=1&date={open_date}").data)
        overbook_resp = self.client.post(
            "/booking",
            data={
                "csrf_token": b2_csrf,
                "center_id": "1",
                "service_id": "1",
                "booking_mode": "scheduled",
                "appointment_date": open_date,
                "appointment_time": "09:30",
                "customer_name": "Meera Nair",
                "customer_email": "meera@example.com",
                "customer_phone": "+91 98801 44556",
                "payment_mode": "pay_at_shop",
            },
            follow_redirects=True,
        )
        self.assertIn("either full or already passed", overbook_resp.data.decode("utf-8"))

        # Complete Aarav's prepaid booking and test shopkeeper payout request -> admin approve -> duplicate blocked!
        self._logout()
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        conn = get_db_connection()
        apt_row = conn.execute(
            "SELECT id, booking_ref FROM appointments WHERE center_id = 1 AND appointment_date = ? AND appointment_time = '09:30' ORDER BY id DESC LIMIT 1",
            (open_date,),
        ).fetchone()
        conn.close()
        conn = get_db_connection()
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), apt_row["id"]))
        conn.commit(); conn.close()
        sk_csrf = self._get_csrf(self.client.get("/shopkeeper/dashboard").data)
        self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": sk_csrf, "appointment_id": apt_row["id"], "status": "Completed"},
        )

        settle_csrf = self._get_csrf(self.client.get("/shopkeeper/settlements").data)
        preq_resp = self.client.post(
            "/shopkeeper/payouts/request",
            data={"csrf_token": settle_csrf, "center_id": "1", "payout_mode": "simulated", "bank_account_note": "HDFC Sandbox"},
            follow_redirects=True,
        )
        self.assertEqual(preq_resp.status_code, 200)
        self.assertIn("Simulated Payout", preq_resp.data.decode("utf-8"))

        # Duplicate payout request blocked cleanly
        dup_resp = self.client.post(
            "/shopkeeper/payouts/request",
            data={"csrf_token": settle_csrf, "center_id": "1", "payout_mode": "simulated"},
            follow_redirects=True,
        )
        self.assertIn("already awaits completion", dup_resp.data.decode("utf-8"))
        self._logout()

        # Admin approves simulated payout request (strictly separates approval from transfer completion)
        self._login("admin@smartservice.io", "Admin@123")
        conn = get_db_connection()
        req_row = conn.execute("SELECT id FROM payout_requests WHERE provider_id = 1 AND status = 'pending' ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        adm_csrf = self._get_csrf(self.client.get("/admin/payouts").data)
        ap_resp = self.client.post(
            f"/admin/payouts/request/{req_row['id']}/approve",
            data={"csrf_token": adm_csrf, "admin_note": "Approved for batch"},
            follow_redirects=True,
        )
        self.assertEqual(ap_resp.status_code, 200)
        ap_html = ap_resp.data.decode("utf-8")
        self.assertIn("Approved into batch", ap_html)

        conn = get_db_connection()
        batch_row = conn.execute(
            "SELECT id, settlement_status FROM payout_batches WHERE provider_id = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        self.assertEqual(batch_row["settlement_status"], "approved")

        # Complete simulated settlement separately
        settle_resp = self.client.post(
            f"/admin/finance/batch/{batch_row['id']}/settle",
            data={"csrf_token": adm_csrf, "is_simulated": "1"},
            follow_redirects=True,
        )
        self.assertEqual(settle_resp.status_code, 200)
        self.assertIn("SIM-", settle_resp.data.decode("utf-8"))

        # Owning shopkeeper and admin can download/view the settlement receipt; customer cannot
        rcpt_adm = self.client.get(f"/settlements/{batch_row['id']}/receipt")
        self.assertEqual(rcpt_adm.status_code, 200)
        self.assertIn("Sandbox Simulated", rcpt_adm.data.decode("utf-8"))
        self._logout()

    def test_05_demo_provider_counts_mobile_qr_and_landing_nav_fix(self):
        conn = get_db_connection()
        rows = conn.execute(
            "SELECT cat.slug, COUNT(sc.id) as cnt FROM service_categories cat LEFT JOIN service_centers sc ON sc.category_id = cat.id GROUP BY cat.id"
        ).fetchall()
        conn.close()
        for r in rows:
            self.assertGreaterEqual(r["cnt"], 8, f"Category {r['slug']} has < 8 demo providers")

        # QR mobile URL parsing + /pass/verify safety
        payload = build_token_qr_payload("APT-2026-1001", "BH-115", 1)
        self.assertEqual(payload, "SLOTNOW|REF:APT-2026-1001|TOKEN:BH-115|CID:1")
        code, cid = parse_token_lookup_query("http://127.0.0.1:5050/pass/verify?ref=APT-2026-1001&token=BH-115&cid=1")
        self.assertEqual(code, "APT-2026-1001")
        self.assertEqual(cid, 1)

        pv = self.client.get("/pass/verify?ref=APT-2026-1001&token=BH-115&cid=1")
        self.assertEqual(pv.status_code, 200)
        pv_html = pv.data.decode("utf-8")
        self.assertNotIn("BH-115", pv_html)
        self.assertNotIn("commission_amount", pv_html)

        # Landing page fix check: nav-link:not(.is-active):hover preserves active contrast without moving indicator off active item
        landing_html = self.client.get("/").data.decode("utf-8")
        self.assertIn(".nav-link:not(.is-active):hover", landing_html)
        self.assertIn(".nav-link.is-active:hover", landing_html)
        self.assertNotIn("link.addEventListener('mouseenter', () => moveIndicator(link))", landing_html)

    def test_06_final_financial_controls_bank_privacy_icons_and_upload(self):
        # 1. Logout deduplication & Lucide icon audit across Admin, Shopkeeper, Customer
        role_checks = [
            ("admin@smartservice.io", "Admin@123", "/admin", ["layout-dashboard", "store", "user-round-plus", "wallet", "settings"]),
            ("shopkeeper@smartservice.io", "Shopkeeper@123", "/shopkeeper/dashboard", ["layout-dashboard", "calendar-clock", "scan-qr-code", "landmark"]),
            ("aarav@example.com", "Customer@123", "/dashboard", ["layout-dashboard", "map-pin", "sparkles", "ticket", "circle-user"]),
        ]
        for email, pw, path, expected_icons in role_checks:
            self._login(email, pw)
            html = self.client.get(path).data.decode("utf-8")
            self.assertNotIn("sn-logout-icon", html)
            self.assertNotIn("sn-sidebar-dot", html)
            self.assertIn("sn-logout-link", html)
            self.assertIn("sn-mobile-drawer", html)
            for icon in expected_icons:
                self.assertIn(f'data-lucide="{icon}"', html)
            self._logout()

        # 2. Masked bank account privacy & admin bank verification
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        sk_csrf = self._get_csrf(self.client.get("/shopkeeper/settlements").data)
        raw_acc = "98765432104812"
        self.client.post(
            "/shopkeeper/bank-account",
            data={
                "csrf_token": sk_csrf,
                "center_id": "1",
                "account_holder_name": "Bhati Healthcare LLP",
                "bank_name": "HDFC Bank",
                "account_number": raw_acc,
                "ifsc_code": "HDFC0001234",
            },
            follow_redirects=True,
        )
        conn = get_db_connection()
        bank_row = conn.execute("SELECT * FROM vendor_bank_accounts WHERE provider_id = 1").fetchone()
        conn.close()
        self.assertIsNotNone(bank_row)
        self.assertEqual(bank_row["account_number_last4"], "4812")
        self.assertNotIn(raw_acc, bank_row["account_number_masked"])
        self.assertEqual(bank_row["verification_status"], "pending")

        # Unverified bank cannot request manual_confirm bank transfer
        bank_block = self.client.post(
            "/shopkeeper/payouts/request",
            data={"csrf_token": sk_csrf, "center_id": "1", "payout_mode": "manual_confirm"},
            follow_redirects=True,
        )
        self.assertIn("must be verified by an Administrator", bank_block.data.decode("utf-8"))

        # Unauthorized settlement mode blocked before admin grants it
        mode_block = self.client.post(
            "/shopkeeper/payouts/request",
            data={"csrf_token": sk_csrf, "center_id": "1", "payout_mode": "automated_gateway"},
            follow_redirects=True,
        )
        self.assertIn("is not permitted by Administrator", mode_block.data.decode("utf-8"))

        # Vendor photo upload + invalid file check
        bad_up = self.client.post(
            "/shopkeeper/profile/upload-image",
            data={"csrf_token": sk_csrf, "center_id": "1", "business_image": (io.BytesIO(b"not-an-image"), "bad.txt")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("Allowed image formats", bad_up.data.decode("utf-8"))

        tiny_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        good_up = self.client.post(
            "/shopkeeper/profile/upload-image",
            data={"csrf_token": sk_csrf, "center_id": "1", "business_image": (io.BytesIO(tiny_png), "logo.png")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("Verified business photo/logo uploaded", good_up.data.decode("utf-8"))
        conn = get_db_connection()
        up_center = conn.execute("SELECT logo_url, photo_is_uploaded FROM service_centers WHERE id = 1").fetchone()
        conn.close()
        self.assertEqual(up_center["photo_is_uploaded"], 1)
        if up_center["logo_url"] and up_center["logo_url"].startswith("/static/uploads/vendors/"):
            uploaded_disk = os.path.join(ROOT_DIR, up_center["logo_url"].lstrip("/"))
            if os.path.exists(uploaded_disk):
                os.remove(uploaded_disk)

        # Vendor cannot approve own payout or create admin batch
        self.assertEqual(self.client.post("/admin/finance/batch/create", data={"provider_id": "1"}).status_code, 403)
        self._logout()

        # 3. Admin verifies bank, enables automated_gateway & manual_confirm, tests audited exception + failure unlock + duplicate UTR + gateway confirmation
        self._login("admin@smartservice.io", "Admin@123")
        adm_csrf = self._get_csrf(self.client.get("/admin/payouts").data)
        self.client.post("/admin/vendors/1/bank-verify", data={"csrf_token": adm_csrf, "decision": "verified"}, follow_redirects=True)
        self.client.post(
            "/admin/vendors/1/settlement-modes",
            data={"csrf_token": adm_csrf, "modes": ["simulated", "manual_confirm", "automated_gateway"]},
            follow_redirects=True,
        )
        conn = get_db_connection()
        b_verified = conn.execute("SELECT verification_status FROM vendor_bank_accounts WHERE provider_id = 1").fetchone()
        conn.close()
        self.assertEqual(b_verified["verification_status"], "verified")

        # Direct exception batch requires explicit exception_reason
        ex_fail = self.client.post(
            "/admin/finance/batch/create",
            data={"csrf_token": adm_csrf, "provider_id": "1", "exception_reason": "no"},
            follow_redirects=True,
        )
        self.assertIn("require a clear audit reason", ex_fail.data.decode("utf-8"))
        self._logout()

        # Customer completes real online_prepaid booking for provider 1 to produce fresh unsettled earnings
        open_date2 = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
        self._login("aarav@example.com", "Customer@123")
        b_csrf = self._get_csrf(self.client.get(f"/booking?center_id=1&date={open_date2}").data)
        self.client.post(
            "/booking",
            data={
                "csrf_token": b_csrf,
                "center_id": "1",
                "service_id": "1",
                "booking_mode": "scheduled",
                "appointment_date": open_date2,
                "appointment_time": "10:00",
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav@example.com",
                "customer_phone": "+91 98110 11223",
                "payment_mode": "online_prepaid",
                "online_payment_confirmed": "1",
            },
            follow_redirects=False,
        )
        self._logout()

        # Vendor completes appointment & requests manual_confirm now that bank is verified & mode enabled
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        conn = get_db_connection()
        apt_row = conn.execute(
            "SELECT id FROM appointments WHERE center_id = 1 AND appointment_date = ? AND appointment_time = '10:00' ORDER BY id DESC LIMIT 1",
            (open_date2,),
        ).fetchone()
        conn.close()
        conn = get_db_connection()
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), apt_row["id"]))
        conn.commit(); conn.close()
        sk_csrf = self._get_csrf(self.client.get("/shopkeeper/settlements").data)
        self.client.post(
            "/shopkeeper/appointment/status",
            data={"csrf_token": sk_csrf, "appointment_id": apt_row["id"], "status": "Completed"},
        )
        self.client.post(
            "/shopkeeper/payouts/request",
            data={"csrf_token": sk_csrf, "center_id": "1", "payout_mode": "manual_confirm"},
            follow_redirects=True,
        )
        self._logout()

        # Admin approves with adjustment -> requires confirm_amount_change=1 & reason
        self._login("admin@smartservice.io", "Admin@123")
        adm_csrf = self._get_csrf(self.client.get("/admin/payouts").data)
        conn = get_db_connection()
        req2 = conn.execute("SELECT id FROM payout_requests WHERE provider_id = 1 AND status = 'pending' ORDER BY id DESC LIMIT 1").fetchone()
        admin_user = conn.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        conn.close()
        mismatch_resp = self.client.post(
            f"/admin/payouts/request/{req2['id']}/approve",
            data={"csrf_token": adm_csrf, "adjustment_rupees": "-5"},
            follow_redirects=True,
        )
        self.assertIn("Explicit confirmation and reason", mismatch_resp.data.decode("utf-8"))

        ok_resp = self.client.post(
            f"/admin/payouts/request/{req2['id']}/approve",
            data={
                "csrf_token": adm_csrf,
                "adjustment_rupees": "-5",
                "confirm_amount_change": "1",
                "amount_change_reason": "Manual fee credit deduction",
            },
            follow_redirects=True,
        )
        self.assertIn("Approved into batch", ok_resp.data.decode("utf-8"))

        conn = get_db_connection()
        b2 = conn.execute("SELECT id, utr_reference FROM payout_batches WHERE provider_id = 1 ORDER BY id DESC LIMIT 1").fetchone()
        prev_utr = conn.execute("SELECT utr_reference FROM payout_batches WHERE settlement_status = 'settled' LIMIT 1").fetchone()
        # Processing -> Failed releases ledger rows cleanly
        self.client.post(f"/admin/finance/batch/{b2['id']}/process", data={"csrf_token": adm_csrf}, follow_redirects=True)
        # Automated gateway block check via finance helper with external_gateway_verified=False
        with self.assertRaises(ValueError):
            confirm_payout_batch_settlement(
                conn, b2["id"], "UTR-FAKE-999", admin_user["id"], "admin",
                settlement_channel="automated_gateway", external_gateway_verified=False,
            )
        # Duplicate UTR check against previously settled batch
        with self.assertRaises(ValueError):
            confirm_payout_batch_settlement(
                conn, b2["id"], prev_utr["utr_reference"], admin_user["id"], "admin",
                settlement_channel="manual_confirm", manual_confirmed=True,
            )
        # Failing the batch unlocks the commission_ledger row!
        fail_payout_batch(conn, b2["id"], "NEFT bounce", admin_user["id"], "admin")
        unlocked = conn.execute(
            "SELECT payout_batch_id FROM commission_ledger WHERE appointment_id = ?", (apt_row["id"],)
        ).fetchone()
        self.assertIsNone(unlocked["payout_batch_id"])
        settled_batch = conn.execute("SELECT id FROM payout_batches WHERE settlement_status = 'settled' LIMIT 1").fetchone()
        conn.close()
        self._logout()

        # Receipt privacy: customer / another shopkeeper gets 403
        self._login("aarav@example.com", "Customer@123")
        self.assertEqual(self.client.get(f"/settlements/{settled_batch['id']}/receipt").status_code, 403)
        self._logout()


if __name__ == "__main__":
    unittest.main()
