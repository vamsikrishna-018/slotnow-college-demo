"""
SlotNow 5.0 — Integer-Paise Commission, Earnings & Settlement Engine (finance.py)
All monetary values are stored and calculated in integer paise (1 INR = 100 paise)
to avoid floating-point precision errors.
"""

from datetime import datetime, timedelta
import hashlib
import json
import re
import sqlite3


VALID_COMMISSION_TYPES = ("percentage", "fixed", "zero")
VALID_SETTLEMENT_CYCLES = ("daily", "weekly", "manual")
VALID_PAYMENT_MODES = ("online_prepaid", "pay_at_shop")
VALID_SETTLEMENT_MODES = ("simulated", "manual_confirm", "automated_gateway")


def add_notification(conn, title, message, target_role="", user_id=None, provider_id=None, level="info", link_url=""):
    """Insert an in-app operational/financial notification without failing outer transactions."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO notifications (
            user_id, target_role, provider_id, title, message, level, link_url, is_read, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            user_id,
            target_role or "",
            provider_id,
            (title or "").strip()[:120],
            (message or "").strip()[:400],
            level if level in ("info", "success", "warning", "danger") else "info",
            (link_url or "").strip()[:200],
            now_str,
        ),
    )


def get_vendor_bank_account(conn, provider_id):
    """Return masked, non-sensitive bank account metadata for a provider."""
    row = conn.execute(
        """
        SELECT id, provider_id, account_holder_name, bank_name, account_number_last4,
               account_number_masked, ifsc_code, verification_status, verification_note,
               verified_at, created_at, updated_at
        FROM vendor_bank_accounts
        WHERE provider_id = ?
        """,
        (provider_id,),
    ).fetchone()
    return dict(row) if row else None


def upsert_vendor_bank_account(
    conn, provider_id, account_holder_name, bank_name, account_number, ifsc_code, actor_user_id, actor_role
):
    """Save masked bank payout details (hash + last4 only) and queue admin verification."""
    if actor_role not in ("shopkeeper", "admin"):
        raise PermissionError("Unauthorized bank account update.")

    holder = (account_holder_name or "").strip()
    bank = (bank_name or "").strip()
    digits = re.sub(r"\s+", "", account_number or "")
    ifsc = re.sub(r"\s+", "", ifsc_code or "").upper()

    if len(holder) < 2 or len(bank) < 2:
        raise ValueError("Account holder name and bank name are required.")
    if not re.match(r"^\d{8,20}$", digits):
        raise ValueError("Bank account number must be 8 to 20 digits.")
    if not re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", ifsc):
        raise ValueError("IFSC code must follow standard format (e.g. HDFC0001234).")

    last4 = digits[-4:]
    masked = "••••" + last4
    acct_hash = hashlib.sha256(f"{provider_id}:{digits}:{ifsc}".encode("utf-8")).hexdigest()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    existing = conn.execute("SELECT id FROM vendor_bank_accounts WHERE provider_id = ?", (provider_id,)).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE vendor_bank_accounts
            SET account_holder_name = ?, bank_name = ?, account_number_last4 = ?,
                account_number_masked = ?, account_number_hash = ?, ifsc_code = ?,
                verification_status = 'pending', verification_note = '', verified_by_user_id = NULL,
                verified_at = '', updated_at = ?
            WHERE provider_id = ?
            """,
            (holder, bank, last4, masked, acct_hash, ifsc, now_str, provider_id),
        )
    else:
        conn.execute(
            """
            INSERT INTO vendor_bank_accounts (
                provider_id, account_holder_name, bank_name, account_number_last4,
                account_number_masked, account_number_hash, ifsc_code,
                verification_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (provider_id, holder, bank, last4, masked, acct_hash, ifsc, now_str, now_str),
        )

    log_financial_audit(
        conn,
        "vendor_bank_account",
        provider_id,
        provider_id,
        actor_user_id,
        actor_role,
        "submitted_bank_account",
        {"bank_name": bank, "masked": masked, "ifsc": ifsc},
    )
    add_notification(
        conn,
        "Bank Account Verification Needed",
        f"Provider #{provider_id} submitted bank account {masked} ({ifsc}) for admin verification.",
        target_role="admin",
        provider_id=provider_id,
        level="info",
        link_url=f"/admin/vendors/{provider_id}?tab=payouts",
    )
    conn.commit()
    return get_vendor_bank_account(conn, provider_id)


def verify_vendor_bank_account(conn, provider_id, decision, actor_user_id, actor_role, note=""):
    """Admin-only approval or rejection of a vendor's masked payout bank account."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can verify vendor bank accounts.")
    if decision not in ("verified", "rejected"):
        raise ValueError("Decision must be 'verified' or 'rejected'.")

    acct = conn.execute("SELECT * FROM vendor_bank_accounts WHERE provider_id = ?", (provider_id,)).fetchone()
    if not acct:
        raise ValueError("No bank account submitted for this vendor.")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        UPDATE vendor_bank_accounts
        SET verification_status = ?, verification_note = ?, verified_by_user_id = ?, verified_at = ?, updated_at = ?
        WHERE provider_id = ?
        """,
        (decision, (note or "").strip(), actor_user_id, now_str, now_str, provider_id),
    )
    log_financial_audit(
        conn,
        "vendor_bank_account",
        acct["id"],
        provider_id,
        actor_user_id,
        actor_role,
        f"bank_account_{decision}",
        {"masked": acct["account_number_masked"], "ifsc": acct["ifsc_code"], "note": note},
    )
    add_notification(
        conn,
        f"Bank Account {decision.title()}",
        f"Your registered bank account {acct['account_number_masked']} ({acct['ifsc_code']}) was {decision} by Admin.",
        target_role="shopkeeper",
        provider_id=provider_id,
        level="success" if decision == "verified" else "danger",
        link_url=f"/shopkeeper/settlements?provider_id={provider_id}",
    )
    conn.commit()
    return get_vendor_bank_account(conn, provider_id)


def get_vendor_permitted_modes(conn, provider_id):
    """Return list of Admin-permitted settlement modes for a provider."""
    row = conn.execute("SELECT permitted_settlement_modes FROM service_centers WHERE id = ?", (provider_id,)).fetchone()
    raw = (row["permitted_settlement_modes"] if row and "permitted_settlement_modes" in row.keys() else "") or "simulated,manual_confirm"
    modes = [m.strip() for m in raw.split(",") if m.strip() in VALID_SETTLEMENT_MODES]
    return modes or ["simulated", "manual_confirm"]


def update_vendor_settlement_modes(conn, provider_id, modes_list, actor_user_id, actor_role):
    """Admin-only configuration of which settlement channels a vendor may request."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can configure permitted settlement modes.")
    clean = [m for m in modes_list if m in VALID_SETTLEMENT_MODES]
    if not clean:
        raise ValueError("Select at least one permitted settlement mode.")
    joined = ",".join(dict.fromkeys(clean))
    conn.execute("UPDATE service_centers SET permitted_settlement_modes = ? WHERE id = ?", (joined, provider_id))
    log_financial_audit(
        conn,
        "settlement_modes",
        provider_id,
        provider_id,
        actor_user_id,
        actor_role,
        "updated_permitted_settlement_modes",
        {"modes": clean},
    )
    add_notification(
        conn,
        "Settlement Modes Updated",
        f"Administrator updated your permitted settlement channels: {', '.join(clean)}.",
        target_role="shopkeeper",
        provider_id=provider_id,
        level="info",
        link_url=f"/shopkeeper/settlements?provider_id={provider_id}",
    )
    conn.commit()
    return clean


def format_inr(paise):
    """Format integer paise into a clean Indian Rupee string (e.g. '₹1,250.00' or '₹500')."""
    val = int(paise or 0)
    sign = "-" if val < 0 else ""
    abs_val = abs(val)
    rupees = abs_val // 100
    rem = abs_val % 100
    if rem == 0:
        return f"{sign}₹{rupees:,}"
    return f"{sign}₹{rupees:,}.{rem:02d}"


def rupees_to_paise(amount):
    """Convert a numeric rupee value cleanly into integer paise."""
    try:
        return max(0, int(round(float(amount or 0) * 100)))
    except (ValueError, TypeError):
        return 0


def sanitize_csv_cell(value):
    """Prevent CSV formula injection in spreadsheet clients."""
    text = str(value if value is not None else "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def compute_commission_breakdown(gross_paise, commission_type, commission_value_bp):
    """
    Compute exact integer-paise platform commission and net shopkeeper earnings.

    - percentage: commission_value_bp is basis points (0..10000 where 1000 = 10.00%).
    - fixed: commission_value_bp is fixed amount in integer paise (clamped <= gross_paise).
    - zero: commission is always 0.
    """
    gross = max(0, int(gross_paise or 0))
    c_type = commission_type if commission_type in VALID_COMMISSION_TYPES else "percentage"
    c_val = max(0, int(commission_value_bp or 0))

    if c_type == "zero":
        commission_paise = 0
        label = "Zero (0%)"
    elif c_type == "fixed":
        commission_paise = min(gross, c_val)
        label = f"Fixed {format_inr(c_val)}"
    else:
        c_val = min(10000, c_val)
        commission_paise = min(gross, (gross * c_val + 5000) // 10000)
        pct = c_val / 100.0
        label = (f"{pct:.2f}".rstrip("0").rstrip(".") or "0") + "%"

    net_paise = gross - commission_paise
    snapshot = {
        "type": c_type,
        "value": c_val,
        "label": label,
        "gross_paise": gross,
        "commission_paise": commission_paise,
        "net_paise": net_paise,
    }
    return {
        "gross_paise": gross,
        "commission_type": c_type,
        "commission_value": c_val,
        "commission_paise": commission_paise,
        "net_paise": net_paise,
        "label": label,
        "snapshot_json": json.dumps(snapshot, sort_keys=True),
    }


def snapshot_booking_commission(conn, center_id, service_price):
    """Capture provider's current commission rule and agreed price at booking time."""
    row = conn.execute(
        "SELECT commission_type, commission_value_bp, settlement_cycle FROM service_centers WHERE id = ?",
        (center_id,),
    ).fetchone()
    c_type = (row["commission_type"] if row else "percentage") or "percentage"
    c_val = int(row["commission_value_bp"] if row else 1000)
    gross_paise = rupees_to_paise(service_price)
    return compute_commission_breakdown(gross_paise, c_type, c_val)


def log_financial_audit(conn, entity_type, entity_id, provider_id, actor_user_id, actor_role, action, details=None):
    """Append an immutable entry to settlement_audit_logs."""
    conn.execute(
        """
        INSERT INTO settlement_audit_logs (
            entity_type, entity_id, provider_id, actor_user_id, actor_role, action, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_type,
            int(entity_id or 0),
            provider_id,
            actor_user_id,
            actor_role or "",
            action,
            json.dumps(details or {}, sort_keys=True),
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )


def validate_and_update_commission_rule(
    conn, provider_id, commission_type, raw_value, settlement_cycle, actor_user_id, actor_role
):
    """Validate and update a provider's commission rule without altering existing booking snapshots."""
    if commission_type not in VALID_COMMISSION_TYPES:
        raise ValueError("Invalid commission type. Choose percentage, fixed, or zero.")
    if settlement_cycle not in VALID_SETTLEMENT_CYCLES:
        raise ValueError("Invalid settlement cycle. Choose daily, weekly, or manual.")

    provider = conn.execute("SELECT id, name FROM service_centers WHERE id = ?", (provider_id,)).fetchone()
    if not provider:
        raise ValueError("Provider not found.")

    if commission_type == "zero":
        stored_val = 0
    elif commission_type == "percentage":
        try:
            pct = float(raw_value)
        except (ValueError, TypeError):
            raise ValueError("Commission percentage must be a valid number.")
        if pct < 0 or pct > 100:
            raise ValueError("Percentage commission must be between 0% and 100%.")
        stored_val = int(round(pct * 100))
    else:
        try:
            rupees = float(raw_value)
        except (ValueError, TypeError):
            raise ValueError("Fixed commission amount must be a valid number.")
        if rupees < 0:
            raise ValueError("Fixed commission cannot be negative.")
        stored_val = int(round(rupees * 100))

    conn.execute(
        """
        UPDATE service_centers
        SET commission_type = ?, commission_value_bp = ?, settlement_cycle = ?
        WHERE id = ?
        """,
        (commission_type, stored_val, settlement_cycle, provider_id),
    )
    log_financial_audit(
        conn,
        "commission_rule",
        provider_id,
        provider_id,
        actor_user_id,
        actor_role,
        "updated_commission_rule",
        {
            "commission_type": commission_type,
            "stored_value": stored_val,
            "settlement_cycle": settlement_cycle,
        },
    )
    return {"provider_id": provider_id, "commission_type": commission_type, "stored_value": stored_val, "settlement_cycle": settlement_cycle}


def record_ledger_on_completion(conn, appointment_id, actor_user_id=None, actor_role="system"):
    """
    Create a CommissionLedger row exactly once when an appointment is Completed.
    Cancelled and No Show appointments never produce ledger rows.
    Uses booking-time snapshot values and unique constraints to prevent duplicates.
    """
    cur = conn.cursor()
    apt = cur.execute(
        """
        SELECT a.*, s.name as service_name, s.price as current_service_price
        FROM appointments a
        JOIN services s ON a.service_id = s.id
        WHERE a.id = ?
        """,
        (appointment_id,),
    ).fetchone()

    if not apt:
        raise ValueError("Appointment not found.")

    if apt["status"] != "Completed":
        return {"created": False, "reason": "not_completed"}

    if apt["payment_mode"] == "online_prepaid" and apt["payment_status"] != "paid_online":
        raise ValueError("Online prepaid payment must be confirmed before completing this appointment.")

    existing = cur.execute(
        "SELECT id FROM commission_ledger WHERE appointment_id = ? OR booking_ref = ?",
        (apt["id"], apt["booking_ref"]),
    ).fetchone()
    if existing:
        return {"created": False, "reason": "duplicate", "ledger_id": existing["id"]}

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    comp_at = apt["completed_at"] or now_str

    if not apt["completed_at"]:
        cur.execute("UPDATE appointments SET completed_at = ? WHERE id = ?", (comp_at, apt["id"]))

    if apt["payment_mode"] == "pay_at_shop" and apt["payment_status"] == "pending":
        cur.execute("UPDATE appointments SET payment_status = 'paid_at_shop' WHERE id = ?", (apt["id"],))

    gross_p = max(0, int(apt["gross_amount_paise"] or 0))
    comm_p = min(gross_p, max(0, int(apt["commission_amount_snapshot_paise"] or 0)))
    net_p = max(0, gross_p - comm_p)
    snap_str = apt["commission_snapshot_json"] or "{}"

    if apt["payment_mode"] == "online_prepaid":
        settlement_status = "pending" if net_p > 0 else "settled"
    else:
        settlement_status = "dues_outstanding" if comm_p > 0 else "settled"

    try:
        cur.execute(
            """
            INSERT INTO commission_ledger (
                provider_id, appointment_id, booking_ref, token_number, service_name,
                payment_mode, gross_amount_paise, commission_snapshot,
                commission_amount_paise, net_shopkeeper_earnings_paise,
                settlement_status, completed_at, created_at, is_demo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                apt["center_id"],
                apt["id"],
                apt["booking_ref"],
                apt["token_number"] or "",
                apt["service_name"],
                apt["payment_mode"],
                gross_p,
                snap_str,
                comm_p,
                net_p,
                settlement_status,
                comp_at,
                now_str,
                int(apt["is_demo"] or 0) if "is_demo" in apt.keys() else 0,
            ),
        )
    except sqlite3.IntegrityError:
        dup = cur.execute(
            "SELECT id FROM commission_ledger WHERE appointment_id = ?", (apt["id"],)
        ).fetchone()
        return {"created": False, "reason": "duplicate", "ledger_id": dup["id"] if dup else None}

    ledger_id = cur.lastrowid
    log_financial_audit(
        conn,
        "ledger_entry",
        ledger_id,
        apt["center_id"],
        actor_user_id,
        actor_role,
        "ledger_created_on_completion",
        {
            "booking_ref": apt["booking_ref"],
            "payment_mode": apt["payment_mode"],
            "gross_paise": gross_p,
            "commission_paise": comm_p,
            "net_paise": net_p,
            "settlement_status": settlement_status,
        },
    )
    return {"created": True, "ledger_id": ledger_id}


def transition_appointment_status_with_ledger(
    conn, appointment_id, new_status, actor_user_id, actor_role, confirm_pay_at_shop=True
):
    """
    Atomically update appointment status and create a ledger entry only on valid transition to Completed.
    Cancelled and No Show transitions never generate commission ledger entries.
    """
    valid_statuses = ("Pending", "Confirmed", "Checked In", "In Progress", "Completed", "Cancelled", "No Show")
    if new_status not in valid_statuses:
        raise ValueError("Invalid appointment status.")

    from database import sync_queue_on_status_change

    conn.execute("BEGIN IMMEDIATE;")
    try:
        apt = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
        if not apt:
            raise ValueError("Appointment not found.")

        old_status = apt["status"]
        # Terminal states are locked: completed/cancelled/no-show cannot be rewritten.
        if old_status in ("Completed", "Cancelled", "No Show") and new_status != old_status:
            raise ValueError(f"{old_status} appointments cannot be changed to {new_status}.")
        _allowed = {
            "Pending": ("Pending", "Confirmed", "Checked In", "In Progress", "Completed", "Cancelled", "No Show"),
            "Confirmed": ("Confirmed", "Checked In", "In Progress", "Completed", "Cancelled", "No Show"),
            "Checked In": ("Checked In", "In Progress", "Completed", "Cancelled", "No Show"),
            "In Progress": ("In Progress", "Completed", "No Show"),
        }
        if old_status in _allowed and new_status not in _allowed[old_status]:
            raise ValueError(f"Cannot change appointment from {old_status} to {new_status}.")
        if new_status == "Completed" and (apt["appointment_date"] or "") > datetime.now().strftime("%Y-%m-%d"):
            raise ValueError("Future appointments cannot be marked Completed before the appointment date.")
        if new_status == "Checked In":
            if old_status == "Checked In":
                raise ValueError("Duplicate check-in blocked: Customer is already Checked In.")
            if old_status in ("In Progress", "Completed"):
                raise ValueError(f"Cannot check in: Appointment pass is already {old_status}.")
            if old_status in ("Cancelled", "No Show"):
                raise ValueError(f"Cannot check in a {old_status} appointment.")
        if new_status == "Completed":
            if old_status in ("Cancelled", "No Show"):
                raise ValueError("Cancelled or No Show appointments cannot be marked Completed.")
            if apt["payment_mode"] == "online_prepaid" and apt["payment_status"] != "paid_online":
                raise ValueError("Cannot complete an Online Prepaid booking before payment is confirmed.")
            if apt["payment_mode"] == "pay_at_shop" and confirm_pay_at_shop and apt["payment_status"] == "pending":
                conn.execute("UPDATE appointments SET payment_status = 'paid_at_shop' WHERE id = ?", (appointment_id,))
            if not apt["completed_at"]:
                conn.execute(
                    "UPDATE appointments SET completed_at = ? WHERE id = ?",
                    (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), appointment_id),
                )

        conn.execute("UPDATE appointments SET status = ? WHERE id = ?", (new_status, appointment_id))
        sync_queue_on_status_change(conn, apt, old_status, new_status)

        ledger_res = None
        if new_status == "Completed":
            ledger_res = record_ledger_on_completion(conn, appointment_id, actor_user_id, actor_role)

        conn.commit()
        return {"old_status": old_status, "new_status": new_status, "ledger": ledger_res}
    except Exception:
        conn.rollback()
        raise


def _create_payout_batch_in_tx(
    conn,
    provider_id,
    period_label,
    actor_user_id,
    actor_role,
    notes="",
    allow_dues_only=False,
    initial_status="processing",
    settlement_channel="manual_confirm",
    is_direct_exception=False,
    exception_reason="",
    adjustment_paise=0,
    is_demo_filter=0,
):
    """Internal transactional payout batch builder (caller owns BEGIN IMMEDIATE / commit / rollback)."""
    provider = conn.execute(
        "SELECT id, name, settlement_cycle FROM service_centers WHERE id = ?", (provider_id,)
    ).fetchone()
    if not provider:
        raise ValueError("Provider not found.")

    demo_flag = 1 if int(is_demo_filter or 0) == 1 else 0
    online_rows = conn.execute(
        """
        SELECT * FROM commission_ledger
        WHERE provider_id = ? AND payment_mode = 'online_prepaid'
          AND settlement_status = 'pending' AND payout_batch_id IS NULL
          AND COALESCE(is_demo, 0) = ?
        ORDER BY id ASC
        """,
        (provider_id, demo_flag),
    ).fetchall()

    dues_rows = conn.execute(
        """
        SELECT * FROM commission_ledger
        WHERE provider_id = ? AND payment_mode = 'pay_at_shop'
          AND settlement_status = 'dues_outstanding' AND payout_batch_id IS NULL
          AND COALESCE(is_demo, 0) = ?
        ORDER BY id ASC
        """,
        (provider_id, demo_flag),
    ).fetchall()

    online_net_total = sum(int(r["net_shopkeeper_earnings_paise"]) for r in online_rows)
    selected_dues = []
    dues_adjusted_total = 0
    partial_dues_id = None
    partial_dues_amount = 0

    if online_net_total > 0:
        remaining_payout = online_net_total
        for dr in dues_rows:
            if remaining_payout <= 0:
                break
            comm_due = int(dr["commission_amount_paise"])
            if comm_due <= remaining_payout:
                selected_dues.append(dr)
                dues_adjusted_total += comm_due
                remaining_payout -= comm_due
            else:
                # Partial FIFO adjustment: take what fits, remainder stays as due.
                partial_dues_id = dr["id"]
                partial_dues_amount = remaining_payout
                dues_adjusted_total += remaining_payout
                remaining_payout = 0
    elif allow_dues_only and dues_rows:
        selected_dues = list(dues_rows)
        dues_adjusted_total = sum(int(dr["commission_amount_paise"]) for dr in selected_dues)

    included_rows = list(online_rows) + selected_dues
    if not included_rows and not partial_dues_id:
        raise ValueError("No unsettled online payouts or adjustable commission dues available for this provider.")

    # Receipt reconciliation: gross/commission are ONLINE rows only.
    # Net = gross - commission - dues_adjusted + adjustment.
    total_gross = sum(int(r["gross_amount_paise"]) for r in online_rows)
    total_comm = sum(int(r["commission_amount_paise"]) for r in online_rows)
    adj_p = int(adjustment_paise or 0)
    net_settlement = max(0, online_net_total - dues_adjusted_total + adj_p)

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    seq = conn.execute("SELECT COUNT(*) as c FROM payout_batches").fetchone()["c"] + 1
    batch_ref = f"PAY-{now.strftime('%Y%m%d')}-{provider_id:03d}-{seq:04d}"
    st_val = initial_status if initial_status in ("pending", "approved", "processing") else "processing"
    ch_val = settlement_channel if settlement_channel in VALID_SETTLEMENT_MODES else "manual_confirm"

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO payout_batches (
            batch_ref, provider_id, settlement_period, settlement_cycle,
            completed_bookings_count, total_gross_paise, total_commission_paise,
            outstanding_dues_adjusted_paise, net_settlement_paise,
            settlement_status, created_by_user_id, notes,
            settlement_channel, is_direct_exception, exception_reason, created_at, is_demo,
            adjustment_paise, partial_dues_ledger_id, partial_dues_amount_paise
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch_ref,
            provider_id,
            period_label or f"Cycle ending {now.strftime('%Y-%m-%d')}",
            provider["settlement_cycle"] or "weekly",
            len(online_rows),
            total_gross,
            total_comm,
            dues_adjusted_total,
            net_settlement,
            st_val,
            actor_user_id,
            notes.strip(),
            ch_val,
            1 if is_direct_exception else 0,
            (exception_reason or "").strip(),
            now_str,
            demo_flag,
            adj_p,
            partial_dues_id,
            partial_dues_amount,
        ),
    )
    batch_id = cur.lastrowid
    if partial_dues_id and partial_dues_amount:
        cur.execute(
            "UPDATE commission_ledger SET commission_amount_paise = commission_amount_paise - ? WHERE id = ?",
            (partial_dues_amount, partial_dues_id),
        )

    for row in included_rows:
        cur.execute(
            """
            UPDATE commission_ledger
            SET payout_batch_id = ?, settlement_status = 'processing'
            WHERE id = ? AND payout_batch_id IS NULL
            """,
            (batch_id, row["id"]),
        )
        if cur.rowcount != 1:
            raise ValueError(f"Ledger entry #{row['id']} is already included in another payout batch.")

    log_financial_audit(
        conn,
        "payout_batch",
        batch_id,
        provider_id,
        actor_user_id,
        actor_role,
        "created_direct_exception_batch" if is_direct_exception else "created_payout_batch",
        {
            "batch_ref": batch_ref,
            "entries_count": len(included_rows),
            "online_entries": len(online_rows),
            "dues_entries_adjusted": len(selected_dues),
            "dues_adjusted_paise": dues_adjusted_total,
            "adjustment_paise": adj_p,
            "net_settlement_paise": net_settlement,
            "settlement_channel": ch_val,
            "is_direct_exception": bool(is_direct_exception),
            "exception_reason": exception_reason,
        },
    )
    return {
        "id": batch_id,
        "batch_ref": batch_ref,
        "online_net_total_paise": online_net_total,
        "total_gross_paise": total_gross,
        "total_commission_paise": total_comm,
        "net_settlement_paise": net_settlement,
        "outstanding_dues_adjusted_paise": dues_adjusted_total,
        "adjustment_paise": adj_p,
        "entries_count": len(included_rows),
        "settlement_channel": ch_val,
        "settlement_status": st_val,
    }


def create_payout_batch(
    conn,
    provider_id,
    period_label,
    actor_user_id,
    actor_role,
    notes="",
    allow_dues_only=False,
    is_direct_exception=False,
    exception_reason="",
    settlement_channel="manual_confirm",
):
    """
    Create a payout batch atomically for all pending online payouts of a provider,
    adjusting eligible outstanding Pay-at-Shop commission dues and locking each ledger row.
    """
    if actor_role != "admin":
        raise PermissionError("Only administrators can create payout batches.")
    if is_direct_exception and len((exception_reason or "").strip()) < 6:
        raise ValueError("Direct administrator exception batches require a clear audit reason (6+ chars).")

    conn.execute("BEGIN IMMEDIATE;")
    try:
        out = _create_payout_batch_in_tx(
            conn,
            provider_id,
            period_label,
            actor_user_id,
            actor_role,
            notes=notes,
            allow_dues_only=allow_dues_only,
            initial_status="approved" if is_direct_exception else "processing",
            settlement_channel=settlement_channel,
            is_direct_exception=is_direct_exception,
            exception_reason=exception_reason,
        )
        if is_direct_exception:
            add_notification(
                conn,
                "Direct Exception Settlement Created",
                f"Administrator created audited exception batch {out['batch_ref']} ({format_inr(out['net_settlement_paise'])}): {exception_reason.strip()}",
                target_role="shopkeeper",
                provider_id=provider_id,
                level="info",
                link_url=f"/shopkeeper/settlements?provider_id={provider_id}",
            )
        conn.commit()
        return out
    except Exception:
        conn.rollback()
        raise


def mark_payout_batch_processing(conn, batch_id, actor_user_id, actor_role, note=""):
    """Transition an approved payout batch into active transfer processing state."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can initiate payout processing.")
    conn.execute("BEGIN IMMEDIATE;")
    try:
        batch = conn.execute("SELECT * FROM payout_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError("Payout batch not found.")
        if batch["settlement_status"] not in ("pending", "approved"):
            raise ValueError(f"Batch {batch['batch_ref']} is already {batch['settlement_status']}.")
        conn.execute(
            "UPDATE payout_batches SET settlement_status = 'processing', notes = CASE WHEN ? != '' THEN notes || ' | ' || ? ELSE notes END WHERE id = ?",
            (note.strip(), note.strip(), batch_id),
        )
        conn.execute(
            "UPDATE payout_requests SET status = 'processing' WHERE payout_batch_id = ? AND status = 'approved'",
            (batch_id,),
        )
        log_financial_audit(
            conn,
            "payout_batch",
            batch_id,
            batch["provider_id"],
            actor_user_id,
            actor_role,
            "marked_batch_processing",
            {"batch_ref": batch["batch_ref"], "note": note},
        )
        add_notification(
            conn,
            "Settlement Transfer Processing",
            f"Batch {batch['batch_ref']} ({format_inr(batch['net_settlement_paise'])}) is now being processed.",
            target_role="shopkeeper",
            provider_id=batch["provider_id"],
            level="info",
            link_url=f"/shopkeeper/settlements?provider_id={batch['provider_id']}",
        )
        conn.commit()
        return {"batch_id": batch_id, "batch_ref": batch["batch_ref"], "status": "processing"}
    except Exception:
        conn.rollback()
        raise


def fail_payout_batch(conn, batch_id, reason, actor_user_id, actor_role):
    """Mark a payout transfer failed, releasing locked ledger rows cleanly so the vendor can re-request."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can mark transfers failed.")
    clean_reason = (reason or "Transfer failed by settlement desk").strip()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        batch = conn.execute("SELECT * FROM payout_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError("Payout batch not found.")
        if batch["settlement_status"] == "settled":
            raise ValueError("Already settled payout batches cannot be marked failed.")
        if batch["settlement_status"] in ("failed", "cancelled"):
            raise ValueError(f"Batch {batch['batch_ref']} is already {batch['settlement_status']}.")

        conn.execute(
            "UPDATE payout_batches SET settlement_status = 'failed', failure_reason = ? WHERE id = ?",
            (clean_reason, batch_id),
        )
        conn.execute(
            """
            UPDATE commission_ledger
            SET payout_batch_id = NULL,
                settlement_status = CASE WHEN payment_mode = 'pay_at_shop' THEN 'dues_outstanding' ELSE 'pending' END
            WHERE payout_batch_id = ?
            """,
            (batch_id,),
        )
        _bd = dict(batch)
        if _bd.get("partial_dues_ledger_id") and int(_bd.get("partial_dues_amount_paise") or 0):
            conn.execute(
                "UPDATE commission_ledger SET commission_amount_paise = commission_amount_paise + ? WHERE id = ?",
                (int(_bd["partial_dues_amount_paise"]), _bd["partial_dues_ledger_id"]),
            )
        conn.execute(
            """
            UPDATE payout_requests
            SET status = 'failed', gateway_verification_status = 'failed', failure_reason = ?
            WHERE payout_batch_id = ?
            """,
            (clean_reason, batch_id),
        )
        log_financial_audit(
            conn,
            "payout_batch",
            batch_id,
            batch["provider_id"],
            actor_user_id,
            actor_role,
            "marked_batch_failed",
            {"batch_ref": batch["batch_ref"], "failure_reason": clean_reason},
        )
        add_notification(
            conn,
            "Settlement Transfer Failed",
            f"Batch {batch['batch_ref']} failed ({clean_reason}). Eligible earnings were unlocked cleanly for retry.",
            target_role="shopkeeper",
            provider_id=batch["provider_id"],
            level="danger",
            link_url=f"/shopkeeper/settlements?provider_id={batch['provider_id']}",
        )
        conn.commit()
        return {"batch_id": batch_id, "batch_ref": batch["batch_ref"], "status": "failed"}
    except Exception:
        conn.rollback()
        raise


def confirm_payout_batch_settlement(
    conn,
    batch_id,
    utr_reference,
    actor_user_id,
    actor_role,
    settlement_channel=None,
    external_gateway_verified=False,
    require_verified_bank=False,
    manual_confirmed=True,
):
    """Complete a payout transfer truthfully: sandbox simulation, manual external confirmation, or verified gateway."""
    if actor_role != "admin":
        raise PermissionError("Only authorized administrators can confirm settlements.")

    ref = (utr_reference or "").strip()
    if not re.match(r"^[A-Za-z0-9\-_/]{4,64}$", ref):
        raise ValueError("A valid UTR / sandbox reference (4–64 alphanumeric chars) is required.")

    conn.execute("BEGIN IMMEDIATE;")
    try:
        batch = conn.execute("SELECT * FROM payout_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValueError("Payout batch not found.")
        if batch["settlement_status"] == "settled":
            raise ValueError("This payout batch is already settled.")
        if batch["settlement_status"] in ("cancelled", "failed"):
            raise ValueError(f"{batch['settlement_status'].title()} payout batches cannot be settled.")

        dup_utr = conn.execute(
            "SELECT id, batch_ref FROM payout_batches WHERE UPPER(utr_reference) = UPPER(?) AND id != ? AND settlement_status = 'settled'",
            (ref, batch_id),
        ).fetchone()
        if dup_utr:
            raise ValueError(f"Duplicate transfer blocked: UTR/ref '{ref}' is already assigned to batch {dup_utr['batch_ref']}.")

        batch_dict = dict(batch)
        channel = settlement_channel or batch_dict.get("settlement_channel") or ("simulated" if is_simulated_payout_ref(ref) else "manual_confirm")
        if is_simulated_payout_ref(ref):
            channel = "simulated"

        if channel == "automated_gateway":
            if not external_gateway_verified:
                raise ValueError(
                    "Automated payment-provider confirmation is required before marking automated transfers complete. Arbitrary UTR text is not accepted."
                )
            gw_status = "gateway_verified"
        elif channel == "simulated":
            if not is_simulated_payout_ref(ref):
                ref = f"SIM-{ref}"
            gw_status = "sandbox_simulated"
        else:
            channel = "manual_confirm"
            if not manual_confirmed:
                raise ValueError("Explicit manual transfer confirmation checkbox is required.")
            if True:  # manual transfer always requires a currently-verified bank account
                bank = get_vendor_bank_account(conn, batch["provider_id"])
                if not bank or bank["verification_status"] != "verified":
                    raise ValueError("Cannot complete manual bank transfer until vendor bank account is verified by Admin.")
            gw_status = "manual_confirmed"

        # Re-check duplicate after SIM- prefix normalization
        dup2 = conn.execute(
            "SELECT id, batch_ref FROM payout_batches WHERE UPPER(utr_reference) = UPPER(?) AND id != ? AND settlement_status = 'settled'",
            (ref, batch_id),
        ).fetchone()
        if dup2:
            raise ValueError(f"Duplicate transfer blocked: UTR/ref '{ref}' is already assigned to batch {dup2['batch_ref']}.")
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rcpt_num = f"RCPT-{datetime.now().strftime('%Y%m%d')}-{batch_id:04d}"
        conn.execute(
            """
            UPDATE payout_batches
            SET settlement_status = 'settled', utr_reference = ?,
                settlement_channel = ?, external_gateway_verified = ?,
                receipt_number = ?, settled_at = ?, settled_by_user_id = ?
            WHERE id = ?
            """,
            (ref, channel, 1 if external_gateway_verified else 0, rcpt_num, now_str, actor_user_id, batch_id),
        )
        conn.execute(
            """
            UPDATE commission_ledger
            SET settlement_status = CASE
                WHEN payment_mode = 'pay_at_shop' THEN 'dues_adjusted'
                ELSE 'settled'
            END
            WHERE payout_batch_id = ?
            """,
            (batch_id,),
        )
        conn.execute(
            """
            UPDATE payout_requests
            SET status = 'settled', gateway_verification_status = ?
            WHERE payout_batch_id = ? AND status IN ('approved', 'processing')
            """,
            (gw_status, batch_id),
        )
        log_financial_audit(
            conn,
            "payout_batch",
            batch_id,
            batch["provider_id"],
            actor_user_id,
            actor_role,
            "confirmed_payout_settlement",
            {
                "batch_ref": batch["batch_ref"],
                "utr_reference": ref,
                "receipt_number": rcpt_num,
                "settlement_channel": channel,
                "gateway_verification_status": gw_status,
                "net_settlement_paise": batch["net_settlement_paise"],
                "dues_adjusted_paise": batch["outstanding_dues_adjusted_paise"],
            },
        )
        mode_text = "Sandbox Simulated Settlement" if channel == "simulated" else ("Automated Gateway Verified" if channel == "automated_gateway" else "Manually Confirmed External Transfer")
        add_notification(
            conn,
            "Payout Completed",
            f"Batch {batch['batch_ref']} ({format_inr(batch['net_settlement_paise'])}) marked settled ({mode_text} · Ref {ref}). Receipt {rcpt_num} ready.",
            target_role="shopkeeper",
            provider_id=batch["provider_id"],
            level="success",
            link_url=f"/settlements/{batch_id}/receipt",
        )
        conn.commit()
        return {
            "batch_id": batch_id,
            "batch_ref": batch["batch_ref"],
            "utr_reference": ref,
            "receipt_number": rcpt_num,
            "settlement_channel": channel,
            "gateway_verification_status": gw_status,
        }
    except Exception:
        conn.rollback()
        raise


def next_settlement_label(settlement_cycle):
    """Compute next scheduled settlement label for UI display."""
    now = datetime.now()
    if settlement_cycle == "daily":
        nxt = (now + timedelta(days=1)).strftime("%d %b %Y")
        return f"Daily · Next {nxt}"
    if settlement_cycle == "weekly":
        days_ahead = (7 - now.weekday()) % 7 or 7
        nxt = (now + timedelta(days=days_ahead)).strftime("%a, %d %b %Y")
        return f"Weekly · {nxt}"
    return "Manual · On Admin Release"


def get_provider_financial_summary(conn, provider_id):
    """Return integer-paise financial summary for a single provider."""
    provider = conn.execute(
        "SELECT id, name, commission_type, commission_value_bp, settlement_cycle, permitted_settlement_modes FROM service_centers WHERE id = ?",
        (provider_id,),
    ).fetchone()
    if not provider:
        return None

    agg = conn.execute(
        """
        SELECT
            COALESCE(SUM(gross_amount_paise), 0) as gross_paise,
            COALESCE(SUM(commission_amount_paise), 0) as commission_paise,
            COALESCE(SUM(net_shopkeeper_earnings_paise), 0) as net_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'online_prepaid' AND settlement_status IN ('pending', 'processing') THEN net_shopkeeper_earnings_paise ELSE 0 END), 0) as pending_online_payout_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'online_prepaid' AND settlement_status = 'pending' THEN net_shopkeeper_earnings_paise ELSE 0 END), 0) as unbatched_online_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'pay_at_shop' AND settlement_status = 'dues_outstanding' THEN commission_amount_paise ELSE 0 END), 0) as outstanding_dues_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'online_prepaid' AND settlement_status = 'settled' THEN net_shopkeeper_earnings_paise ELSE 0 END), 0) as settled_online_paise,
            COUNT(*) as total_ledger_entries
        FROM commission_ledger
        WHERE provider_id = ?
        """,
        (provider_id,),
    ).fetchone()

    batch_agg = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN settlement_status IN ('pending', 'approved', 'processing') THEN net_settlement_paise ELSE 0 END), 0) as processing_settlement_paise,
            COALESCE(SUM(CASE WHEN settlement_status = 'settled' THEN net_settlement_paise ELSE 0 END), 0) as total_settled_paise,
            COUNT(CASE WHEN settlement_status IN ('pending', 'approved', 'processing') THEN 1 END) as processing_batches_count,
            COUNT(CASE WHEN settlement_status = 'settled' THEN 1 END) as settled_batches_count,
            COUNT(CASE WHEN settlement_status = 'failed' THEN 1 END) as failed_batches_count
        FROM payout_batches
        WHERE provider_id = ?
        """,
        (provider_id,),
    ).fetchone()

    c_info = compute_commission_breakdown(10000, provider["commission_type"], provider["commission_value_bp"])
    return {
        "provider_id": provider_id,
        "provider_name": provider["name"],
        "commission_type": provider["commission_type"],
        "commission_value_bp": provider["commission_value_bp"],
        "commission_rule_label": c_info["label"],
        "settlement_cycle": provider["settlement_cycle"],
        "next_scheduled_settlement": next_settlement_label(provider["settlement_cycle"]),
        "permitted_settlement_modes": get_vendor_permitted_modes(conn, provider_id),
        "bank_account": get_vendor_bank_account(conn, provider_id),
        "gross_paise": int(agg["gross_paise"]),
        "commission_paise": int(agg["commission_paise"]),
        "net_paise": int(agg["net_paise"]),
        "pending_online_payout_paise": int(agg["pending_online_payout_paise"]),
        "unbatched_online_paise": int(agg["unbatched_online_paise"]),
        "outstanding_dues_paise": int(agg["outstanding_dues_paise"]),
        "processing_settlement_paise": int(batch_agg["processing_settlement_paise"]),
        "total_settled_paise": int(batch_agg["total_settled_paise"]),
        "processing_batches_count": int(batch_agg["processing_batches_count"]),
        "settled_batches_count": int(batch_agg["settled_batches_count"]),
        "failed_batches_count": int(batch_agg["failed_batches_count"]),
        "total_ledger_entries": int(agg["total_ledger_entries"]),
        "net_eligible_payout_paise": max(0, int(agg["unbatched_online_paise"]) - int(agg["outstanding_dues_paise"])),
    }


def is_simulated_payout_ref(utr_ref):
    """Identify whether a settlement reference marks a simulated test payout rather than a live bank UTR."""
    return str(utr_ref or "").strip().upper().startswith("SIM-")


def create_vendor_payout_request(conn, provider_id, actor_user_id, actor_role, payout_mode="simulated", bank_account_note="", allow_simulated=True):
    """Allow an authorized shopkeeper/admin to request a payout strictly from eligible earnings & admin-permitted modes."""
    if actor_role not in ("shopkeeper", "admin"):
        raise PermissionError("Unauthorized payout request.")
    mode = "manual_confirm" if payout_mode == "bank_transfer" else (payout_mode or "simulated").strip()
    if mode not in VALID_SETTLEMENT_MODES:
        raise ValueError("Unsupported settlement mode requested.")
    if mode == "simulated" and not allow_simulated:
        raise ValueError("Simulated payouts are disabled outside demo mode. Request a bank transfer instead.")

    conn.execute("BEGIN IMMEDIATE;")
    try:
        provider = conn.execute(
            "SELECT id, name, vendor_status FROM service_centers WHERE id = ?", (provider_id,)
        ).fetchone()
        if not provider:
            raise ValueError("Provider not found.")

        permitted = get_vendor_permitted_modes(conn, provider_id)
        if mode not in permitted:
            raise ValueError(f"Settlement mode '{mode}' is not permitted by Administrator for {provider['name']}.")

        bank_acct = get_vendor_bank_account(conn, provider_id)
        if mode in ("manual_confirm", "automated_gateway"):
            if not bank_acct:
                raise ValueError("Add a registered bank account before requesting a bank transfer payout.")
            if bank_acct["verification_status"] != "verified":
                raise ValueError("Your registered bank account must be verified by an Administrator before requesting a bank transfer payout.")

        existing_active = conn.execute(
            "SELECT id, request_ref, status FROM payout_requests WHERE provider_id = ? AND status IN ('pending', 'approved', 'processing')",
            (provider_id,),
        ).fetchone()
        if existing_active:
            raise ValueError(
                f"Active payout request ({existing_active['request_ref']} · {existing_active['status']}) already awaits completion."
            )

        online_rows = conn.execute(
            """
            SELECT * FROM commission_ledger
            WHERE provider_id = ? AND payment_mode = 'online_prepaid'
              AND settlement_status = 'pending' AND payout_batch_id IS NULL
            ORDER BY id ASC
            """,
            (provider_id,),
        ).fetchall()
        online_net = sum(int(r["net_shopkeeper_earnings_paise"]) for r in online_rows)
        if online_net <= 0:
            raise ValueError("No eligible unsettled online prepaid earnings available to request.")

        dues_rows = conn.execute(
            """
            SELECT * FROM commission_ledger
            WHERE provider_id = ? AND payment_mode = 'pay_at_shop'
              AND settlement_status = 'dues_outstanding' AND payout_batch_id IS NULL
            ORDER BY id ASC
            """,
            (provider_id,),
        ).fetchall()
        total_dues = sum(int(dr["commission_amount_paise"]) for dr in dues_rows)
        dues_adj = min(total_dues, online_net)
        net_req = max(0, online_net - total_dues)
        if net_req <= 0:
            raise ValueError("Net eligible online earnings after cash commission dues adjustment is ₹0.")

        gross_req = sum(int(r["gross_amount_paise"]) for r in online_rows)
        comm_req = sum(int(r["commission_amount_paise"]) for r in online_rows)
        now = datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        seq = conn.execute("SELECT COUNT(*) as c FROM payout_requests").fetchone()["c"] + 1
        req_ref = f"PREQ-{now.strftime('%Y%m%d')}-{provider_id:03d}-{seq:04d}"

        acct_label = (
            f"{bank_acct['bank_name']} {bank_acct['account_number_masked']} ({bank_acct['ifsc_code']})"
            if bank_acct
            else (bank_account_note or "Sandbox Simulated")
        )

        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO payout_requests (
                request_ref, provider_id, requested_by_user_id,
                requested_gross_paise, requested_commission_paise,
                requested_dues_adjusted_paise, requested_net_paise,
                payout_mode, bank_account_note, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                req_ref,
                provider_id,
                actor_user_id,
                gross_req,
                comm_req,
                dues_adj,
                net_req,
                mode,
                acct_label[:120],
                now_str,
            ),
        )
        req_id = cur.lastrowid
        log_financial_audit(
            conn,
            "payout_request",
            req_id,
            provider_id,
            actor_user_id,
            actor_role,
            "requested_payout",
            {"request_ref": req_ref, "net_paise": net_req, "payout_mode": mode},
        )
        add_notification(
            conn,
            "New Payout Request Submitted",
            f"{provider['name']} requested {format_inr(net_req)} ({mode.replace('_', ' ').title()} · {req_ref}).",
            target_role="admin",
            provider_id=provider_id,
            level="info",
            link_url="/admin/payouts",
        )
        conn.commit()
        return {"id": req_id, "request_ref": req_ref, "requested_net_paise": net_req, "payout_mode": mode}
    except Exception:
        conn.rollback()
        raise


def approve_payout_request_to_batch(
    conn,
    request_id,
    actor_user_id,
    actor_role,
    admin_note="",
    adjustment_paise=0,
    confirm_amount_change=False,
    amount_change_reason="",
):
    """Approve a pending vendor payout request with live reconciliation & amount-change confirmation.
    Strictly separates Admin approval (creating an 'approved' batch) from later transfer completion.
    """
    if actor_role != "admin":
        raise PermissionError("Only administrators can approve payout requests.")

    adj_p = int(adjustment_paise or 0)
    conn.execute("BEGIN IMMEDIATE;")
    try:
        req = conn.execute(
            "SELECT * FROM payout_requests WHERE id = ?", (request_id,)
        ).fetchone()
        if not req:
            raise ValueError("Payout request not found.")
        if req["status"] != "pending":
            raise ValueError(f"Payout request {req['request_ref']} is already {req['status']}.")

        if abs(adj_p) > int(req["requested_net_paise"] or 0):
            raise ValueError("Adjustment cannot exceed the requested payout amount.")
        req_mode = "manual_confirm" if req["payout_mode"] == "bank_transfer" else req["payout_mode"]
        if req_mode in ("manual_confirm", "automated_gateway"):
            _bank = get_vendor_bank_account(conn, req["provider_id"])
            if not _bank or _bank["verification_status"] != "verified":
                raise ValueError("Vendor bank account must be verified before approving a bank-transfer payout.")
            if req_mode not in get_vendor_permitted_modes(conn, req["provider_id"]):
                raise ValueError("This settlement mode is no longer permitted for this provider.")
        req_is_demo = int(req["is_demo"] or 0) if "is_demo" in req.keys() else 0
        batch_note = f"Approved {req['request_ref']} ({req_mode}). {(admin_note or '').strip()}".strip()
        batch_out = _create_payout_batch_in_tx(
            conn,
            req["provider_id"],
            f"Vendor Request {req['request_ref']}",
            actor_user_id,
            actor_role,
            notes=batch_note,
            allow_dues_only=False,
            initial_status="approved",
            settlement_channel=req_mode,
            adjustment_paise=adj_p,
            is_demo_filter=req_is_demo,
        )

        approved_net = int(batch_out["net_settlement_paise"])
        requested_net = int(req["requested_net_paise"])
        amount_changed = (approved_net != requested_net) or (adj_p != 0)
        if amount_changed and (not confirm_amount_change or len((amount_change_reason or "").strip()) < 4):
            raise ValueError(
                f"Reconciled payout ({format_inr(approved_net)}) differs from requested ({format_inr(requested_net)}). Explicit confirmation and reason (4+ chars) required."
            )

        reconciled_snapshot = {
            "requested_net_paise": requested_net,
            "approved_gross_paise": batch_out["total_gross_paise"],
            "approved_commission_paise": batch_out["total_commission_paise"],
            "approved_dues_adjusted_paise": batch_out["outstanding_dues_adjusted_paise"],
            "approved_adjustment_paise": adj_p,
            "approved_net_paise": approved_net,
            "amount_changed": amount_changed,
            "amount_change_reason": (amount_change_reason or "").strip(),
        }
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            """
            UPDATE payout_requests
            SET status = 'approved', payout_batch_id = ?, admin_note = ?,
                reviewed_by_user_id = ?, reviewed_at = ?,
                approved_gross_paise = ?, approved_commission_paise = ?,
                approved_dues_adjusted_paise = ?, approved_adjustment_paise = ?,
                approved_net_paise = ?, amount_change_reason = ?,
                amount_change_confirmed = ?, reconciled_snapshot_json = ?
            WHERE id = ? AND status = 'pending'
            """,
            (
                batch_out["id"],
                (admin_note or "").strip(),
                actor_user_id,
                now_str,
                batch_out["total_gross_paise"],
                batch_out["total_commission_paise"],
                batch_out["outstanding_dues_adjusted_paise"],
                adj_p,
                approved_net,
                (amount_change_reason or "").strip(),
                1 if (not amount_changed or confirm_amount_change) else 0,
                json.dumps(reconciled_snapshot, sort_keys=True),
                request_id,
            ),
        )
        if cur.rowcount != 1:
            raise ValueError("Concurrent update detected on payout request.")

        log_financial_audit(
            conn,
            "payout_request",
            request_id,
            req["provider_id"],
            actor_user_id,
            actor_role,
            "approved_payout_request",
            {
                "request_ref": req["request_ref"],
                "batch_ref": batch_out["batch_ref"],
                "payout_mode": req_mode,
                "approved_net_paise": approved_net,
                "amount_changed": amount_changed,
            },
        )
        add_notification(
            conn,
            "Payout Request Approved",
            f"Admin approved {req['request_ref']} into batch {batch_out['batch_ref']} ({format_inr(approved_net)}). Transfer awaits release.",
            target_role="shopkeeper",
            provider_id=req["provider_id"],
            level="success",
            link_url=f"/shopkeeper/settlements?provider_id={req['provider_id']}",
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return batch_out


def reject_payout_request(conn, request_id, actor_user_id, actor_role, admin_note=""):
    """Reject a pending vendor payout request without touching unbatched ledger balances."""
    if actor_role != "admin":
        raise PermissionError("Only administrators can reject payout requests.")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reason = (admin_note or "Rejected by administrator").strip()
    cur = conn.execute(
        """
        UPDATE payout_requests
        SET status = 'rejected', admin_note = ?, reviewed_by_user_id = ?, reviewed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (reason, actor_user_id, now_str, request_id),
    )
    if cur.rowcount != 1:
        raise ValueError("Payout request not found or no longer pending.")
    req = conn.execute("SELECT provider_id, request_ref FROM payout_requests WHERE id = ?", (request_id,)).fetchone()
    log_financial_audit(
        conn,
        "payout_request",
        request_id,
        req["provider_id"] if req else None,
        actor_user_id,
        actor_role,
        "rejected_payout_request",
        {"request_ref": req["request_ref"] if req else "", "admin_note": reason},
    )
    if req:
        add_notification(
            conn,
            "Payout Request Rejected",
            f"Your payout request {req['request_ref']} was rejected: {reason}",
            target_role="shopkeeper",
            provider_id=req["provider_id"],
            level="danger",
            link_url=f"/shopkeeper/settlements?provider_id={req['provider_id']}",
        )
    conn.commit()
    return True


def get_settlement_receipt_data(conn, batch_id):
    """Fetch complete settlement receipt record with masked bank metadata and admin audit timestamps."""
    batch = conn.execute(
        """
        SELECT pb.*, sc.name as provider_name, sc.city as provider_city, sc.state as provider_state,
               sc.address as provider_address, sc.owner_user_id,
               cu.full_name as created_by_name, su.full_name as settled_by_name
        FROM payout_batches pb
        JOIN service_centers sc ON pb.provider_id = sc.id
        LEFT JOIN users cu ON pb.created_by_user_id = cu.id
        LEFT JOIN users su ON pb.settled_by_user_id = su.id
        WHERE pb.id = ?
        """,
        (batch_id,),
    ).fetchone()
    if not batch:
        return None
    bank = get_vendor_bank_account(conn, batch["provider_id"])
    req = conn.execute("SELECT * FROM payout_requests WHERE payout_batch_id = ? LIMIT 1", (batch_id,)).fetchone()
    entries = [
        dict(r)
        for r in conn.execute("SELECT * FROM commission_ledger WHERE payout_batch_id = ? ORDER BY id ASC", (batch_id,)).fetchall()
    ]
    return {
        "batch": dict(batch),
        "bank_account": bank,
        "payout_request": dict(req) if req else None,
        "entries": entries,
    }


def _query_ledger_scope_totals(conn, where_sql="1=1"):
    agg = conn.execute(
        f"""
        SELECT
            COALESCE(SUM(gross_amount_paise), 0) as total_gross_paise,
            COALESCE(SUM(commission_amount_paise), 0) as total_commission_earned_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'online_prepaid' OR settlement_status = 'dues_adjusted' THEN commission_amount_paise ELSE 0 END), 0) as commission_collected_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'pay_at_shop' AND settlement_status = 'dues_outstanding' THEN commission_amount_paise ELSE 0 END), 0) as outstanding_dues_paise,
            COALESCE(SUM(CASE WHEN payment_mode = 'online_prepaid' AND settlement_status IN ('pending', 'processing') THEN net_shopkeeper_earnings_paise ELSE 0 END), 0) as pending_payouts_paise,
            COUNT(*) as total_entries
        FROM commission_ledger
        WHERE {where_sql}
        """
    ).fetchone()
    settled_paise = conn.execute(
        f"SELECT COALESCE(SUM(net_settlement_paise), 0) as s FROM payout_batches WHERE settlement_status = 'settled' AND {where_sql}"
    ).fetchone()["s"]
    return {
        "total_gross_paise": int(agg["total_gross_paise"]),
        "total_platform_revenue_paise": int(agg["total_commission_earned_paise"]),
        "total_commission_earned_paise": int(agg["total_commission_earned_paise"]),
        "commission_collected_paise": int(agg["commission_collected_paise"]),
        "outstanding_dues_paise": int(agg["outstanding_dues_paise"]),
        "pending_payouts_paise": int(agg["pending_payouts_paise"]),
        "completed_settlements_paise": int(settled_paise),
        "total_entries": int(agg["total_entries"]),
    }


def get_admin_finance_overview(conn, scope="all"):
    """Return platform-wide financial overview with strict Genuine vs Demo isolation."""
    scope_clean = (scope or "all").strip().lower()
    if scope_clean == "genuine":
        where_sql = "COALESCE(is_demo, 0) = 0"
        cl_where = "COALESCE(cl.is_demo, 0) = 0"
    elif scope_clean == "demo":
        where_sql = "COALESCE(is_demo, 0) = 1"
        cl_where = "COALESCE(cl.is_demo, 0) = 1"
    else:
        scope_clean = "all"
        where_sql = "1=1"
        cl_where = "1=1"

    totals = _query_ledger_scope_totals(conn, where_sql)
    genuine_totals = _query_ledger_scope_totals(conn, "COALESCE(is_demo, 0) = 0")
    demo_totals = _query_ledger_scope_totals(conn, "COALESCE(is_demo, 0) = 1")

    provider_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT sc.id, sc.name, sc.city, sc.state, sc.commission_type, sc.commission_value_bp, sc.settlement_cycle,
                   sc.is_demo_location,
                   COALESCE(SUM(CASE WHEN {cl_where} THEN cl.gross_amount_paise ELSE 0 END), 0) as gross_paise,
                   COALESCE(SUM(CASE WHEN {cl_where} THEN cl.commission_amount_paise ELSE 0 END), 0) as commission_paise,
                   COALESCE(SUM(CASE WHEN {cl_where} THEN cl.net_shopkeeper_earnings_paise ELSE 0 END), 0) as net_paise,
                   COALESCE(SUM(CASE WHEN {cl_where} AND cl.payment_mode = 'online_prepaid' AND cl.settlement_status = 'pending' THEN cl.net_shopkeeper_earnings_paise ELSE 0 END), 0) as unbatched_online_paise,
                   COALESCE(SUM(CASE WHEN {cl_where} AND cl.payment_mode = 'pay_at_shop' AND cl.settlement_status = 'dues_outstanding' THEN cl.commission_amount_paise ELSE 0 END), 0) as outstanding_dues_paise,
                   COALESCE(SUM(CASE WHEN {cl_where} THEN 1 ELSE 0 END), 0) as completed_count
            FROM service_centers sc
            LEFT JOIN commission_ledger cl ON cl.provider_id = sc.id
            GROUP BY sc.id
            HAVING completed_count > 0 OR sc.owner_user_id IS NOT NULL
            ORDER BY gross_paise DESC, sc.id ASC
            LIMIT 80
            """
        ).fetchall()
    ]
    for p in provider_rows:
        p["rule_label"] = compute_commission_breakdown(10000, p["commission_type"], p["commission_value_bp"])["label"]

    monthly_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT SUBSTR(completed_at, 1, 7) as month,
                   COALESCE(SUM(gross_amount_paise), 0) as gross_paise,
                   COALESCE(SUM(commission_amount_paise), 0) as commission_paise,
                   COUNT(*) as bookings_count
            FROM commission_ledger
            WHERE {where_sql}
            GROUP BY SUBSTR(completed_at, 1, 7)
            ORDER BY month ASC
            LIMIT 12
            """
        ).fetchall()
    ]

    return {
        **totals,
        "scope": scope_clean,
        "genuine_totals": genuine_totals,
        "demo_totals": demo_totals,
        "provider_breakdown": provider_rows,
        "monthly_growth": monthly_rows,
    }
