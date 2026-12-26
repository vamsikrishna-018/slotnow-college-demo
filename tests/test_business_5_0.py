import os as _os
_os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
"""Comprehensive SlotNow 5.0 Business, Commission, Settlement, Security & Regression Tests."""

from datetime import datetime, timedelta
import os
import re
import tempfile
import unittest

from config import Config
from database import get_db_connection, init_db
from finance import (
    compute_commission_breakdown,
    confirm_payout_batch_settlement,
    create_payout_batch,
    get_provider_financial_summary,
    record_ledger_on_completion,
    transition_appointment_status_with_ledger,
    upsert_vendor_bank_account,
    validate_and_update_commission_rule,
    verify_vendor_bank_account,
)
from app import app


class SlotNowBusiness50TestSuite(unittest.TestCase):
    """Test all SlotNow 5.0 commission, settlement, RBAC, isolation, CSRF, and booking flows."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_db_path = Config.DATABASE_PATH
        Config.DATABASE_PATH = os.path.join(self.tmpdir.name, "test_slotnow_5_0.db")
        init_db()
        app.config["TESTING"] = True
        app.config["CSRF_ENABLED"] = True
        self.client = app.test_client()

    def tearDown(self):
        Config.DATABASE_PATH = self.orig_db_path
        self.tmpdir.cleanup()

    def _get_csrf(self, path="/login"):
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

    def _create_booking_via_http(
        self,
        center_id=1,
        service_id=1,
        payment_mode="pay_at_shop",
        online_confirmed="0",
        slot_time="16:30",
        days_ahead=2,
    ):
        csrf = self._get_csrf("/booking")
        target_date = (datetime.now() + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        payload = {
            "csrf_token": csrf,
            "booking_mode": "scheduled",
            "center_id": str(center_id),
            "service_id": str(service_id),
            "appointment_date": target_date,
            "appointment_time": slot_time,
            "customer_name": "Aarav Sharma",
            "customer_email": "aarav@example.com",
            "customer_phone": "+91 98110 11223",
            "device_or_vehicle_info": "Routine Visit",
            "notes": "Test booking",
            "payment_mode": payment_mode,
        }
        if online_confirmed == "1":
            payload["online_payment_confirmed"] = "1"
        return self.client.post("/booking", data=payload, follow_redirects=False)

    # 1, 2, 3: Percentage, Fixed, Zero Commission Math (Integer Paise)
    def test_commission_calculations(self):
        pct = compute_commission_breakdown(50000, "percentage", 1250)  # ₹500 @ 12.50% = ₹62.50
        self.assertEqual(pct["commission_paise"], 6250)
        self.assertEqual(pct["net_paise"], 43750)

        fixed = compute_commission_breakdown(20000, "fixed", 5000)  # ₹200 with ₹50 fixed
        self.assertEqual(fixed["commission_paise"], 5000)
        self.assertEqual(fixed["net_paise"], 15000)

        # Fixed commission cannot exceed gross service amount
        capped = compute_commission_breakdown(3000, "fixed", 5000)  # ₹30 with ₹50 fixed -> capped at ₹30
        self.assertEqual(capped["commission_paise"], 3000)
        self.assertEqual(capped["net_paise"], 0)

        zero = compute_commission_breakdown(49900, "zero", 0)
        self.assertEqual(zero["commission_paise"], 0)
        self.assertEqual(zero["net_paise"], 49900)

    # 4: Commission Snapshot Preservation
    def test_commission_snapshot_preservation(self):
        self._login("aarav@example.com", "Customer@123")
        res = self._create_booking_via_http(
            center_id=1, service_id=1, payment_mode="online_prepaid", online_confirmed="1", slot_time="11:00"
        )
        self.assertEqual(res.status_code, 302)
        self._logout()

        conn = get_db_connection()
        apt = conn.execute(
            "SELECT * FROM appointments WHERE appointment_time = '11:00' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(apt["gross_amount_paise"], 20000)
        self.assertEqual(apt["commission_amount_snapshot_paise"], 2000)  # Default 10% of ₹200

        # Admin updates provider #1 commission from 10% to 25% AFTER booking
        validate_and_update_commission_rule(conn, 1, "percentage", "25", "daily", 1, "admin")
        conn.commit()

        # Completing the older appointment must still use the 10% snapshot, NOT 25%
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), apt["id"])); conn.commit()
        transition_appointment_status_with_ledger(conn, apt["id"], "Completed", 1, "admin")
        ledger = conn.execute("SELECT * FROM commission_ledger WHERE appointment_id = ?", (apt["id"],)).fetchone()
        self.assertIsNotNone(ledger)
        self.assertEqual(ledger["commission_amount_paise"], 2000)
        self.assertEqual(ledger["net_shopkeeper_earnings_paise"], 18000)
        conn.close()

    # 5: Duplicate Booking Completion Prevention
    def test_duplicate_booking_completion_prevented(self):
        self._login("aarav@example.com", "Customer@123")
        self._create_booking_via_http(
            center_id=1, service_id=1, payment_mode="online_prepaid", online_confirmed="1", slot_time="12:00"
        )
        self._logout()

        conn = get_db_connection()
        apt = conn.execute("SELECT id FROM appointments WHERE appointment_time = '12:00' ORDER BY id DESC LIMIT 1").fetchone()
        conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), apt["id"])); conn.commit()
        r1 = transition_appointment_status_with_ledger(conn, apt["id"], "Completed", 1, "admin")
        self.assertTrue(r1["ledger"]["created"])
        r2 = transition_appointment_status_with_ledger(conn, apt["id"], "Completed", 1, "admin")
        self.assertFalse(r2["ledger"]["created"])
        self.assertEqual(r2["ledger"]["reason"], "duplicate")
        r3 = record_ledger_on_completion(conn, apt["id"], 1, "admin")
        self.assertFalse(r3["created"])
        cnt = conn.execute("SELECT COUNT(*) FROM commission_ledger WHERE appointment_id = ?", (apt["id"],)).fetchone()[0]
        self.assertEqual(cnt, 1)
        conn.close()

    # 6: Cancelled & No Show Booking Handling
    def test_cancelled_and_noshow_no_commission(self):
        self._login("aarav@example.com", "Customer@123")
        self._create_booking_via_http(center_id=1, service_id=1, payment_mode="pay_at_shop", slot_time="14:00", days_ahead=2)
        self._create_booking_via_http(center_id=1, service_id=1, payment_mode="pay_at_shop", slot_time="14:30", days_ahead=3)
        self._logout()

        conn = get_db_connection()
        a1 = conn.execute("SELECT id FROM appointments WHERE appointment_time = '14:00' ORDER BY id DESC LIMIT 1").fetchone()
        a2 = conn.execute("SELECT id FROM appointments WHERE appointment_time = '14:30' ORDER BY id DESC LIMIT 1").fetchone()
        transition_appointment_status_with_ledger(conn, a1["id"], "Cancelled", 1, "admin")
        transition_appointment_status_with_ledger(conn, a2["id"], "No Show", 1, "admin")
        cnt = conn.execute(
            "SELECT COUNT(*) FROM commission_ledger WHERE appointment_id IN (?, ?)", (a1["id"], a2["id"])
        ).fetchone()[0]
        self.assertEqual(cnt, 0)
        conn.close()

    # 7, 8, 9, 10: Online Prepaid, Pay-at-Shop Dues, Dues Adjustment & Duplicate Payout Prevention
    def test_settlement_dues_adjustment_and_duplicate_payout_prevention(self):
        conn = get_db_connection()
        # Use provider #2 (Amit X-Ray, service #3 = ₹350, default 10% = ₹35) to keep numbers clean
        validate_and_update_commission_rule(conn, 2, "percentage", "10", "weekly", 1, "admin")
        conn.commit()
        conn.close()

        self._login("aarav@example.com", "Customer@123")
        # Booking 1: Online Prepaid ₹350 -> Gross 35000, Comm 3500, Net 31500
        self._create_booking_via_http(
            center_id=2, service_id=3, payment_mode="online_prepaid", online_confirmed="1", slot_time="10:00", days_ahead=2
        )
        # Booking 2: Pay at Shop ₹350 -> Gross 35000, Comm 3500 (outstanding due)
        self._create_booking_via_http(
            center_id=2, service_id=3, payment_mode="pay_at_shop", slot_time="10:30", days_ahead=3
        )
        self._logout()

        conn = get_db_connection()
        apts = conn.execute(
            "SELECT id, payment_mode FROM appointments WHERE center_id = 2 ORDER BY id ASC"
        ).fetchall()
        for a in apts:
            conn.execute("UPDATE appointments SET appointment_date = ? WHERE id = ?", (datetime.now().strftime("%Y-%m-%d"), a["id"]))
        conn.commit()
        for a in apts:
            transition_appointment_status_with_ledger(conn, a["id"], "Completed", 1, "admin")

        summary_before = get_provider_financial_summary(conn, 2)
        self.assertEqual(summary_before["pending_online_payout_paise"], 31500)
        self.assertEqual(summary_before["outstanding_dues_paise"], 3500)

        # Admin creates payout batch -> adjusts ₹35 due against ₹315 online payout = ₹280 net settlement
        batch = create_payout_batch(conn, 2, "2026-12-01 to 2026-12-03", 1, "admin")
        self.assertEqual(batch["outstanding_dues_adjusted_paise"], 3500)
        self.assertEqual(batch["net_settlement_paise"], 28000)

        # Duplicate batch creation must fail because ledger entries are already locked to batch
        with self.assertRaises(ValueError):
            create_payout_batch(conn, 2, "Duplicate", 1, "admin")

        # Invalid/empty UTR must fail
        with self.assertRaises(ValueError):
            confirm_payout_batch_settlement(conn, batch["id"], "", 1, "admin")

        # Manual settlement requires a verified vendor bank account
        upsert_vendor_bank_account(conn, 2, "Amit X-Ray", "HDFC Bank", "50100234567890", "HDFC0001234", 1, "admin")
        verify_vendor_bank_account(conn, 2, "verified", 1, "admin")
        conn.commit()
        # Valid UTR settles batch
        confirm_payout_batch_settlement(conn, batch["id"], "UTR202612030099", 1, "admin")

        # Re-settling the same batch must fail
        with self.assertRaises(ValueError):
            confirm_payout_batch_settlement(conn, batch["id"], "UTR202612030100", 1, "admin")

        summary_after = get_provider_financial_summary(conn, 2)
        self.assertEqual(summary_after["pending_online_payout_paise"], 0)
        self.assertEqual(summary_after["outstanding_dues_paise"], 0)
        self.assertEqual(summary_after["total_settled_paise"], 28000)
        conn.close()

    # 11 & 12: Unauthorized Shopkeeper Access & Cross-Provider Data Isolation
    def test_rbac_and_cross_provider_isolation(self):
        # Customer cannot access shopkeeper or admin routes
        self._login("aarav@example.com", "Customer@123")
        for path in ("/shopkeeper/dashboard", "/shopkeeper/earnings", "/shopkeeper/settlements", "/admin", "/admin/income", "/api/admin/income", "/shopkeeper/earnings/export.csv"):
            self.assertEqual(self.client.get(path).status_code, 403, f"Customer accessed {path}")
        self._logout()

        # Shopkeeper 1 (owns centers 1 & 2) cannot access center 4 (owned by Shopkeeper 2) or admin routes
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        self.assertEqual(self.client.get("/shopkeeper/dashboard?provider_id=1").status_code, 200)
        self.assertEqual(self.client.get("/shopkeeper/dashboard?provider_id=4").status_code, 403)
        self.assertEqual(self.client.get("/shopkeeper/earnings?provider_id=4").status_code, 403)
        self.assertEqual(self.client.get("/shopkeeper/earnings/export.csv?provider_id=4").status_code, 403)
        self.assertEqual(self.client.get("/shopkeeper/settlements?provider_id=4").status_code, 403)
        self.assertEqual(self.client.get("/admin").status_code, 403)
        self.assertEqual(self.client.get("/admin/income").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/income").status_code, 403)

        # Shopkeeper cannot confirm manual settlement (admin-only)
        csrf = self._get_csrf("/shopkeeper/dashboard")
        resp = self.client.post(
            "/admin/finance/batch/1/settle",
            data={"csrf_token": csrf, "utr_reference": "UTR99999"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 403)
        self._logout()

    # 13: Customer Commission-Data Leakage Prevention
    def test_no_customer_commission_data_leakage(self):
        self._login("aarav@example.com", "Customer@123")
        self._create_booking_via_http(center_id=1, service_id=1, payment_mode="online_prepaid", online_confirmed="1", slot_time="15:00")

        forbidden_keys = (
            "commission_type",
            "commission_value_bp",
            "commission_amount_snapshot_paise",
            "net_shopkeeper_paise",
            "commission_snapshot",
            "settlement_cycle",
            "payout_batch",
        )
        api_centers = self.client.get("/api/centers").get_data(as_text=True)
        for fk in forbidden_keys:
            self.assertNotIn(fk, api_centers, f"Leaked {fk} in /api/centers")

        for path in ("/", "/experience", "/services", "/booking", "/appointments", "/wallet", "/profile"):
            body = self.client.get(path).get_data(as_text=True)
            for fk in forbidden_keys:
                self.assertNotIn(fk, body, f"Leaked {fk} in {path}")
        self._logout()

    # 14 & 15: CSV Authorization/Sanitization, CSRF Enforcement & All Public/Existing Routes
    def test_csv_security_csrf_and_existing_routes(self):
        # Unauthenticated CSV export redirects to login (302)
        self.assertEqual(self.client.get("/shopkeeper/earnings/export.csv").status_code, 302)
        self.assertEqual(self.client.get("/admin/finance/export.csv").status_code, 302)

        # CSRF check: POST without csrf_token must be rejected (403)
        self._login("aarav@example.com", "Customer@123")
        bad_post = self.client.post("/profile", data={"action": "update_profile", "full_name": "Hacker", "phone": "123"})
        self.assertEqual(bad_post.status_code, 403)
        self._logout()

        # Public routes still return 200
        for path in ("/", "/home", "/experience", "/services", "/services?near=me", "/studio", "/booking", "/login", "/register", "/service/1"):
            self.assertEqual(self.client.get(path).status_code, 200, f"Public route failed: {path}")

        # Admin routes, income dashboard & CSV export work for admin
        self._login("admin@smartservice.io", "Admin@123")
        self.assertEqual(self.client.get("/admin").status_code, 200)
        inc_resp = self.client.get("/admin/income")
        self.assertEqual(inc_resp.status_code, 200)
        self.assertIn("Income Dashboard", inc_resp.get_data(as_text=True))
        api_inc = self.client.get("/api/admin/income?granularity=monthly")
        self.assertEqual(api_inc.status_code, 200)
        self.assertEqual(api_inc.get_json()["status"], "ok")
        csv_resp = self.client.get("/admin/finance/export.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp.content_type)
        self._logout()

        # Shopkeeper routes & CSV export work for shopkeeper
        self._login("shopkeeper@smartservice.io", "Shopkeeper@123")
        for path in ("/shopkeeper/dashboard", "/shopkeeper/earnings", "/shopkeeper/settlements", "/shopkeeper/earnings/export.csv"):
            self.assertEqual(self.client.get(path).status_code, 200, f"Shopkeeper route failed: {path}")


if __name__ == "__main__":
    unittest.main()
