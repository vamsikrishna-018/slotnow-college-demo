import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from werkzeug.security import generate_password_hash
from config import Config


def _safe_json_list(raw_val, default=None):
    """Safely parse a JSON array column without failing on legacy or empty text."""
    if isinstance(raw_val, list):
        return raw_val
    try:
        parsed = json.loads(raw_val or "[]")
        return parsed if isinstance(parsed, list) else (list(default) if default else [])
    except (ValueError, TypeError):
        return list(default) if default else []


def _parse_break_windows(raw_val):
    """Parse break window strings like ['13:00-14:00'] into minute pairs [(780, 840), ...]."""
    ranges = []
    for item in _safe_json_list(raw_val):
        text = str(item or "").strip()
        if "-" not in text:
            continue
        start_s, end_s = [p.strip() for p in text.split("-", 1)]
        s_m = _parse_hhmm(start_s)
        e_m = _parse_hhmm(end_s)
        if s_m is not None and e_m is not None and e_m > s_m:
            ranges.append((s_m, e_m))
    return ranges


def _is_break_slot(slot_m, break_ranges):
    """Return True if slot start minute falls inside any configured break interval."""
    return any(s_m <= slot_m < e_m for s_m, e_m in break_ranges)


def _is_peak_slot(slot_time, peak_list):
    """Return True if slot_time matches any configured peak hour/slot entry."""
    if not slot_time or not peak_list:
        return False
    slot_clean = str(slot_time).strip()
    slot_hour = slot_clean.split(":")[0].zfill(2) if ":" in slot_clean else slot_clean[:2]
    for item in peak_list:
        p = str(item or "").strip()
        if not p:
            continue
        if p == slot_clean:
            return True
        if ":" in p:
            p_h, p_m = p.split(":", 1)
            if p_m == "00" and p_h.zfill(2) == slot_hour:
                return True
        elif p.zfill(2) == slot_hour:
            return True
    return False


def get_db_connection():
    """Return a SQLite connection with row factory and foreign key enforcement."""
    os.makedirs(os.path.dirname(Config.DATABASE_PATH), exist_ok=True)
    conn = sqlite3.connect(Config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _parse_hhmm(time_str):
    """Parse HH:MM string into minutes since midnight; returns None if invalid."""
    if not time_str or ":" not in time_str:
        return None
    try:
        h, m = map(int, time_str.strip().split(":"))
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except (ValueError, TypeError):
        return None
    return None


def _format_hhmm(total_mins):
    """Format minutes since midnight to HH:MM (24h)."""
    total_mins = max(0, min(23 * 60 + 59, int(total_mins)))
    return f"{total_mins // 60:02d}:{total_mins % 60:02d}"


def _extract_token_parts(token_str):
    """Split a queue token like 'SN-108' into ('SN-', 108)."""
    if not token_str:
        return ("SN-", 100)
    m = re.match(r"^([A-Za-z-]+?)(\d+)$", token_str.strip())
    if m:
        return (m.group(1), int(m.group(2)))
    return ("SN-", 100)


def generate_next_token(conn, center_id):
    """Generate the next sequential queue token for a given service provider."""
    cur = conn.cursor()
    q = cur.execute(
        "SELECT current_token_number FROM queue_records WHERE center_id = ?",
        (center_id,),
    ).fetchone()
    base_token = q["current_token_number"] if q else "SN-100"
    prefix, max_num = _extract_token_parts(base_token)

    rows = cur.execute(
        "SELECT token_number FROM appointments WHERE center_id = ? AND token_number != ''",
        (center_id,),
    ).fetchall()
    for r in rows:
        p, n = _extract_token_parts(r["token_number"])
        if p == prefix and n > max_num:
            max_num = n
    return f"{prefix}{max_num + 1}"


def _seed_categories_only(conn):
    """Seed only the service category catalog (no demo users, shops or money)."""
    cur = conn.cursor()
    cats = [
        ("healthcare", "Healthcare & Clinics", "Doctors, clinics and diagnostics", "stethoscope", "#2563eb", "/static/images/clinic.jpg"),
        ("salon", "Salon & Grooming", "Hair, beauty and grooming", "scissors", "#7c3aed", "/static/images/salon.jpg"),
        ("tutor", "Tutors & Coaches", "Classes and coaching", "book-open", "#059669", "/static/images/tutor.jpg"),
        ("home-service", "Home Services", "Repairs and home help", "home", "#d97706", "/static/images/homeservice.jpg"),
        ("vehicle", "Vehicle Services", "Car wash and vehicle care", "car", "#0891b2", "/static/images/vehicle.jpg"),
        ("electronics", "Electronics Repair", "Device repair services", "smartphone", "#4f46e5", "/static/images/electronics.jpg"),
        ("consultant", "Consultants", "Professional consultations", "briefcase", "#db2777", "/static/images/consultant.jpg"),
        ("fitness", "Fitness & Coaching", "Gym and fitness coaching", "dumbbell", "#16a34a", "/static/images/coach.jpg"),
    ]
    for slug, name, tagline, icon, color, img in cats:
        cur.execute(
            "INSERT OR IGNORE INTO service_categories (slug, name, tagline, description, icon, accent_color, image_url) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (slug, name, tagline, tagline, icon, color, img),
        )


def _bootstrap_admin_if_configured(conn):
    """Create the first admin from env vars, only when no admin exists yet."""
    email = (getattr(Config, "BOOTSTRAP_ADMIN_EMAIL", "") or "").strip().lower()
    password = getattr(Config, "BOOTSTRAP_ADMIN_PASSWORD", "") or ""
    if not email or len(password) < 10:
        return
    cur = conn.cursor()
    if cur.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone():
        return
    if cur.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone():
        return
    cur.execute(
        """
        INSERT INTO users (full_name, email, phone, password_hash, role, account_status, city,
                           security_question, security_answer_hash, created_at)
        VALUES ('Administrator', ?, '', ?, 'admin', 'active', '', '', ?, ?)
        """,
        (email, generate_password_hash(password), generate_password_hash(secrets.token_urlsafe(24)),
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )


def init_db():
    """Create all relational tables, run SlotNow schema migrations, and seed demo records."""
    conn = get_db_connection()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'customer' CHECK(role IN ('customer', 'admin')),
            city TEXT DEFAULT 'Meerut',
            security_question TEXT DEFAULT 'What is your favorite city?',
            security_answer_hash TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS service_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            name_hi TEXT NOT NULL DEFAULT '',
            tagline TEXT NOT NULL,
            description TEXT NOT NULL,
            icon TEXT NOT NULL,
            accent_color TEXT NOT NULL,
            image_url TEXT NOT NULL,
            base_buffer_mins INTEGER NOT NULL DEFAULT 5
        );

        CREATE TABLE IF NOT EXISTS service_centers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'Uttar Pradesh',
            city TEXT NOT NULL,
            area TEXT NOT NULL,
            pincode TEXT NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            phone TEXT NOT NULL,
            email TEXT NOT NULL,
            rating REAL NOT NULL DEFAULT 0.0,
            review_count INTEGER NOT NULL DEFAULT 0,
            is_popular INTEGER NOT NULL DEFAULT 0,
            is_demo_location INTEGER NOT NULL DEFAULT 1,
            image_url TEXT NOT NULL,
            description TEXT NOT NULL,
            FOREIGN KEY (category_id) REFERENCES service_categories(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            center_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            role_title TEXT NOT NULL,
            specialization TEXT NOT NULL,
            experience_years INTEGER NOT NULL DEFAULT 5,
            is_available INTEGER NOT NULL DEFAULT 1,
            active_load INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            center_id INTEGER NOT NULL,
            category_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            device_or_vehicle_type TEXT NOT NULL DEFAULT 'All',
            avg_duration_mins INTEGER NOT NULL,
            price REAL NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (category_id) REFERENCES service_categories(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            booking_ref TEXT NOT NULL UNIQUE,
            token_number TEXT NOT NULL DEFAULT '',
            booking_mode TEXT NOT NULL DEFAULT 'scheduled' CHECK(booking_mode IN ('scheduled', 'walkin')),
            user_id INTEGER NOT NULL,
            center_id INTEGER NOT NULL,
            service_id INTEGER NOT NULL,
            staff_id INTEGER,
            customer_name TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_phone TEXT NOT NULL,
            device_or_vehicle_info TEXT DEFAULT '',
            appointment_date TEXT NOT NULL,
            appointment_time TEXT NOT NULL,
            estimated_wait_mins INTEGER NOT NULL DEFAULT 0,
            estimated_start_time TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress', 'Completed', 'Cancelled')),
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE,
            FOREIGN KEY (staff_id) REFERENCES staff(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS queue_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            center_id INTEGER NOT NULL UNIQUE,
            current_queue_length INTEGER NOT NULL DEFAULT 0,
            ongoing_services INTEGER NOT NULL DEFAULT 0,
            tokens_completed_today INTEGER NOT NULL DEFAULT 0,
            current_token_number TEXT NOT NULL DEFAULT 'SN-101',
            queue_status TEXT NOT NULL DEFAULT 'Normal' CHECK(queue_status IN ('Low', 'Normal', 'Busy', 'Peak')),
            last_updated TEXT NOT NULL,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS operating_hours (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            center_id INTEGER NOT NULL,
            day_range TEXT NOT NULL,
            open_time TEXT NOT NULL,
            close_time TEXT NOT NULL,
            is_closed INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            center_id INTEGER NOT NULL,
            rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
            comment TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS support_tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            topic TEXT NOT NULL DEFAULT 'General Inquiry',
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Open' CHECK(status IN ('Open', 'In Review', 'Resolved')),
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS engagement_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_name TEXT NOT NULL,
            section TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            user_role TEXT NOT NULL DEFAULT 'guest',
            created_at TEXT NOT NULL
        );
        """
    )

    _migrate_to_slotnow_schema(conn)
    _migrate_to_slotnow_5_0(conn)
    _migrate_to_slotnow_premium(conn)

    # Security tables/columns (password reset tokens, Google identity link)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            used_at TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    _pbcols = {r["name"] for r in cur.execute("PRAGMA table_info(payout_batches)").fetchall()}
    if _pbcols and "adjustment_paise" not in _pbcols:
        cur.execute("ALTER TABLE payout_batches ADD COLUMN adjustment_paise INTEGER NOT NULL DEFAULT 0")
    if _pbcols and "partial_dues_ledger_id" not in _pbcols:
        cur.execute("ALTER TABLE payout_batches ADD COLUMN partial_dues_ledger_id INTEGER")
    if _pbcols and "partial_dues_amount_paise" not in _pbcols:
        cur.execute("ALTER TABLE payout_batches ADD COLUMN partial_dues_amount_paise INTEGER NOT NULL DEFAULT 0")
    _ucols = {r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "google_sub" not in _ucols:
        cur.execute("ALTER TABLE users ADD COLUMN google_sub TEXT DEFAULT ''")

    existing = cur.execute("SELECT COUNT(*) as cnt FROM service_categories").fetchone()["cnt"]
    has_slotnow_cats = cur.execute(
        "SELECT COUNT(*) as cnt FROM service_categories WHERE slug = 'salon'"
    ).fetchone()["cnt"]

    if getattr(Config, "DEMO_MODE", False):
        if existing == 0 or has_slotnow_cats == 0:
            _reset_catalog_to_slotnow(conn)
        ensure_pan_india_demo_data(conn)
        ensure_business_demo_data(conn)
        ensure_premium_demo_dataset(conn)
        ensure_college_demo_data(conn)
    else:
        # Production/default: categories only, no demo users/shops/bookings/money.
        if existing == 0:
            _seed_categories_only(conn)
        _bootstrap_admin_if_configured(conn)

    conn.commit()
    conn.close()


def _migrate_to_slotnow_schema(conn):
    """Safely ensure name_hi, state, token_number, and Checked In status exist in older SQLite DBs."""
    cur = conn.cursor()

    cat_cols = {r["name"] for r in cur.execute("PRAGMA table_info(service_categories)").fetchall()}
    if "name_hi" not in cat_cols:
        cur.execute("ALTER TABLE service_categories ADD COLUMN name_hi TEXT NOT NULL DEFAULT ''")

    center_cols = {r["name"] for r in cur.execute("PRAGMA table_info(service_centers)").fetchall()}
    if "state" not in center_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN state TEXT NOT NULL DEFAULT 'Uttar Pradesh'")

    # Remove any legacy Hindi strings and update category accent palette to Cobalt/Indigo theme
    cur.execute("UPDATE service_categories SET name_hi = '' WHERE name_hi != ''")
    new_palette = {
        "healthcare": "#2563eb",
        "salon": "#db2777",
        "tutor": "#4f46e5",
        "consultant": "#0891b2",
        "coach": "#7c3aed",
        "home-service": "#d97706",
        "automobile": "#0284c7",
    }
    for c_slug, c_hex in new_palette.items():
        cur.execute("UPDATE service_categories SET accent_color = ? WHERE slug = ?", (c_hex, c_slug))

    # Tighten verbose descriptions cleanly for minimal Apple-style cards
    concise_svcs = [
        (1, "Specialist exam & vitals."),
        (2, "Orthopedic & plaster check."),
        (3, "Instant film & PDF report."),
        (4, "Automated blood & sugar lab."),
        (5, "Adult & pediatric OPD."),
        (6, "Cut, scalp wash & blow-dry."),
        (7, "Hot towel trim & charcoal detox."),
        (8, "Cut & nourishing argan spa."),
        (9, "1-on-1 Physics & Maths clinic."),
        (10, "Zero-fee baseline assessment."),
        (11, "Structured JEE/Board module."),
        (12, "Personal & business tax filing."),
        (13, "Complete GST documentation."),
        (14, "Free 20-min career intro."),
        (15, "Portfolio & 90-day roadmap."),
        (16, "Strength & mobility training."),
        (17, "High-pressure AC coil clean."),
        (18, "RO filter & TDS calibration."),
        (19, "Snow foam wash & vacuum."),
        (20, "Oil change & 40-pt inspection."),
        (21, "Exterior coat & gloss shield."),
    ]
    for s_id, short_desc in concise_svcs:
        cur.execute("UPDATE services SET description = ? WHERE id = ?", (short_desc, s_id))

    ddl_row = cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='appointments'"
    ).fetchone()
    if ddl_row:
        ddl = ddl_row["sql"] or ""
        cols = {r["name"] for r in cur.execute("PRAGMA table_info(appointments)").fetchall()}
        if "token_number" not in cols or "booking_mode" not in cols or "Checked In" not in ddl:
            cur.execute("PRAGMA foreign_keys = OFF;")
            cur.execute("DROP TABLE IF EXISTS appointments_migrated;")
            cur.execute(
                """
                CREATE TABLE appointments_migrated (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    booking_ref TEXT NOT NULL UNIQUE,
                    token_number TEXT NOT NULL DEFAULT '',
                    booking_mode TEXT NOT NULL DEFAULT 'scheduled' CHECK(booking_mode IN ('scheduled', 'walkin')),
                    user_id INTEGER NOT NULL,
                    center_id INTEGER NOT NULL,
                    service_id INTEGER NOT NULL,
                    staff_id INTEGER,
                    customer_name TEXT NOT NULL,
                    customer_email TEXT NOT NULL,
                    customer_phone TEXT NOT NULL,
                    device_or_vehicle_info TEXT DEFAULT '',
                    appointment_date TEXT NOT NULL,
                    appointment_time TEXT NOT NULL,
                    estimated_wait_mins INTEGER NOT NULL DEFAULT 0,
                    estimated_start_time TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress', 'Completed', 'Cancelled')),
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE,
                    FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE,
                    FOREIGN KEY (staff_id) REFERENCES staff(id) ON DELETE SET NULL
                );
                """
            )
            token_expr = "COALESCE(token_number, '')" if "token_number" in cols else "''"
            mode_expr = "COALESCE(booking_mode, 'scheduled')" if "booking_mode" in cols else "'scheduled'"
            cur.execute(
                f"""
                INSERT INTO appointments_migrated (
                    id, booking_ref, token_number, booking_mode, user_id, center_id, service_id, staff_id,
                    customer_name, customer_email, customer_phone, device_or_vehicle_info,
                    appointment_date, appointment_time, estimated_wait_mins, estimated_start_time,
                    status, notes, created_at
                )
                SELECT
                    id, booking_ref, {token_expr}, {mode_expr}, user_id, center_id, service_id, staff_id,
                    customer_name, customer_email, customer_phone, COALESCE(device_or_vehicle_info, ''),
                    appointment_date, appointment_time, estimated_wait_mins, estimated_start_time,
                    status, COALESCE(notes, ''), created_at
                FROM appointments;
                """
            )
            cur.execute("DROP TABLE appointments;")
            cur.execute("ALTER TABLE appointments_migrated RENAME TO appointments;")
            cur.execute("PRAGMA foreign_keys = ON;")

    user_cols = {r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "city" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN city TEXT DEFAULT 'Meerut'")
    if "security_question" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN security_question TEXT DEFAULT 'What is your favorite city?'")
    if "security_answer_hash" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN security_answer_hash TEXT DEFAULT ''")

    # Upgrade any legacy pre-Werkzeug malformed demo hashes (missing '$')
    demo_creds = [
        ("admin@smartservice.io", "Admin@123", "meerut"),
        ("aarav@example.com", "Customer@123", "meerut"),
        ("meera@example.com", "Customer@123", "ghaziabad"),
        ("rohan@example.com", "Customer@123", "bengaluru"),
    ]
    for d_email, d_pw, d_ans in demo_creds:
        row = cur.execute(
            "SELECT id, password_hash FROM users WHERE LOWER(email) = ?", (d_email,)
        ).fetchone()
        if row and "$" not in (row["password_hash"] or ""):
            cur.execute(
                "UPDATE users SET password_hash = ?, security_answer_hash = ? WHERE id = ?",
                (generate_password_hash(d_pw), generate_password_hash(d_ans), row["id"]),
            )


def _migrate_to_slotnow_5_0(conn):
    """Safely upgrade existing SlotNow DB to 5.0 (Shopkeeper RBAC, commission snapshots, ledger & payout batches)."""
    cur = conn.cursor()

    # 1. Users table: allow 'shopkeeper' role safely
    u_ddl_row = cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if u_ddl_row and "shopkeeper" not in (u_ddl_row["sql"] or ""):
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DROP TABLE IF EXISTS users_migrated;")
        cur.execute(
            """
            CREATE TABLE users_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'customer' CHECK(role IN ('customer', 'shopkeeper', 'admin')),
                city TEXT DEFAULT 'Meerut',
                security_question TEXT DEFAULT 'What is your favorite city?',
                security_answer_hash TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            INSERT INTO users_migrated (
                id, full_name, email, phone, password_hash, role, city,
                security_question, security_answer_hash, created_at
            )
            SELECT
                id, full_name, email, phone, password_hash, role,
                COALESCE(city, 'Meerut'),
                COALESCE(security_question, 'What is your favorite city?'),
                COALESCE(security_answer_hash, ''),
                created_at
            FROM users;
            """
        )
        cur.execute("DROP TABLE users;")
        cur.execute("ALTER TABLE users_migrated RENAME TO users;")
        cur.execute("PRAGMA foreign_keys = ON;")

    # 2. Users & Service Centers (Providers): owner, commission, vendor governance & schedule config
    u_cols = {r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
    if "account_status" not in u_cols:
        cur.execute("ALTER TABLE users ADD COLUMN account_status TEXT NOT NULL DEFAULT 'active'")

    sc_cols = {r["name"] for r in cur.execute("PRAGMA table_info(service_centers)").fetchall()}
    if "owner_user_id" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN owner_user_id INTEGER")
    if "commission_type" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN commission_type TEXT NOT NULL DEFAULT 'percentage'")
    if "commission_value_bp" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN commission_value_bp INTEGER NOT NULL DEFAULT 1000")
    if "settlement_cycle" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN settlement_cycle TEXT NOT NULL DEFAULT 'weekly'")
    if "vendor_status" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN vendor_status TEXT NOT NULL DEFAULT 'active'")
    if "slot_capacity" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN slot_capacity INTEGER NOT NULL DEFAULT 0")
    if "blocked_dates_json" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN blocked_dates_json TEXT NOT NULL DEFAULT '[]'")
    if "holidays_json" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN holidays_json TEXT NOT NULL DEFAULT '[]'")
    if "peak_hours_json" not in sc_cols:
        cur.execute(
            """ALTER TABLE service_centers ADD COLUMN peak_hours_json TEXT NOT NULL DEFAULT '["11:00","12:00","17:00","18:00"]'"""
        )
    if "terms_accepted" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN terms_accepted INTEGER NOT NULL DEFAULT 1")
    if "terms_version" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN terms_version TEXT NOT NULL DEFAULT 'v2.0-2026'")
    if "terms_accepted_at" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN terms_accepted_at TEXT NOT NULL DEFAULT ''")
    if "logo_url" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN logo_url TEXT NOT NULL DEFAULT ''")
    if "photo_is_uploaded" not in sc_cols:
        cur.execute("ALTER TABLE service_centers ADD COLUMN photo_is_uploaded INTEGER NOT NULL DEFAULT 0")
    if "permitted_settlement_modes" not in sc_cols:
        cur.execute(
            "ALTER TABLE service_centers ADD COLUMN permitted_settlement_modes TEXT NOT NULL DEFAULT 'simulated,manual_confirm'"
        )

    # 3. Appointments: support 'No Show', payment mode/status, completion timestamp, and commission snapshot
    apt_ddl_row = cur.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='appointments'"
    ).fetchone()
    apt_cols = {r["name"] for r in cur.execute("PRAGMA table_info(appointments)").fetchall()}
    needs_apt_rebuild = (
        apt_ddl_row and "No Show" not in (apt_ddl_row["sql"] or "")
    ) or ("gross_amount_paise" not in apt_cols)

    if needs_apt_rebuild:
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DROP TABLE IF EXISTS appointments_v5_migrated;")
        cur.execute(
            """
            CREATE TABLE appointments_v5_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                booking_ref TEXT NOT NULL UNIQUE,
                token_number TEXT NOT NULL DEFAULT '',
                booking_mode TEXT NOT NULL DEFAULT 'scheduled' CHECK(booking_mode IN ('scheduled', 'walkin')),
                user_id INTEGER NOT NULL,
                center_id INTEGER NOT NULL,
                service_id INTEGER NOT NULL,
                staff_id INTEGER,
                customer_name TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                device_or_vehicle_info TEXT DEFAULT '',
                appointment_date TEXT NOT NULL,
                appointment_time TEXT NOT NULL,
                estimated_wait_mins INTEGER NOT NULL DEFAULT 0,
                estimated_start_time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress', 'Completed', 'Cancelled', 'No Show')),
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                gross_amount_paise INTEGER NOT NULL DEFAULT 0,
                commission_type_snapshot TEXT NOT NULL DEFAULT 'percentage',
                commission_value_snapshot INTEGER NOT NULL DEFAULT 1000,
                commission_amount_snapshot_paise INTEGER NOT NULL DEFAULT 0,
                net_shopkeeper_paise INTEGER NOT NULL DEFAULT 0,
                commission_snapshot_json TEXT NOT NULL DEFAULT '{}',
                payment_mode TEXT NOT NULL DEFAULT 'pay_at_shop' CHECK(payment_mode IN ('online_prepaid', 'pay_at_shop')),
                payment_status TEXT NOT NULL DEFAULT 'pending' CHECK(payment_status IN ('pending', 'paid_online', 'paid_at_shop', 'failed', 'refunded')),
                payment_reference TEXT NOT NULL DEFAULT '',
                completed_at TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE,
                FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE,
                FOREIGN KEY (staff_id) REFERENCES staff(id) ON DELETE SET NULL
            );
            """
        )

        def col_or(name, default_sql):
            return f"COALESCE({name}, {default_sql})" if name in apt_cols else default_sql

        cur.execute(
            f"""
            INSERT INTO appointments_v5_migrated (
                id, booking_ref, token_number, booking_mode, user_id, center_id, service_id, staff_id,
                customer_name, customer_email, customer_phone, device_or_vehicle_info,
                appointment_date, appointment_time, estimated_wait_mins, estimated_start_time,
                status, notes, created_at,
                gross_amount_paise, commission_type_snapshot, commission_value_snapshot,
                commission_amount_snapshot_paise, net_shopkeeper_paise, commission_snapshot_json,
                payment_mode, payment_status, payment_reference, completed_at
            )
            SELECT
                id, booking_ref, token_number, booking_mode, user_id, center_id, service_id, staff_id,
                customer_name, customer_email, customer_phone, COALESCE(device_or_vehicle_info, ''),
                appointment_date, appointment_time, estimated_wait_mins, estimated_start_time,
                status, COALESCE(notes, ''), created_at,
                {col_or('gross_amount_paise', '0')},
                {col_or('commission_type_snapshot', "'percentage'")},
                {col_or('commission_value_snapshot', '1000')},
                {col_or('commission_amount_snapshot_paise', '0')},
                {col_or('net_shopkeeper_paise', '0')},
                {col_or('commission_snapshot_json', "'{}'")},
                {col_or('payment_mode', "'pay_at_shop'")},
                {col_or('payment_status', "'pending'")},
                {col_or('payment_reference', "''")},
                {col_or('completed_at', "''")}
            FROM appointments;
            """
        )
        cur.execute("DROP TABLE appointments;")
        cur.execute("ALTER TABLE appointments_v5_migrated RENAME TO appointments;")
        cur.execute("PRAGMA foreign_keys = ON;")

    # 4. Payout Batches, Commission Ledger & Audit Trail Tables
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS payout_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_ref TEXT NOT NULL UNIQUE,
            provider_id INTEGER NOT NULL,
            settlement_period TEXT NOT NULL,
            settlement_cycle TEXT NOT NULL DEFAULT 'weekly',
            completed_bookings_count INTEGER NOT NULL DEFAULT 0,
            total_gross_paise INTEGER NOT NULL DEFAULT 0,
            total_commission_paise INTEGER NOT NULL DEFAULT 0,
            outstanding_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
            net_settlement_paise INTEGER NOT NULL DEFAULT 0,
            utr_reference TEXT NOT NULL DEFAULT '',
            settlement_status TEXT NOT NULL DEFAULT 'pending'
                CHECK(settlement_status IN ('pending', 'processing', 'settled', 'cancelled')),
            settled_at TEXT NOT NULL DEFAULT '',
            created_by_user_id INTEGER,
            settled_by_user_id INTEGER,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY (settled_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS commission_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider_id INTEGER NOT NULL,
            appointment_id INTEGER NOT NULL UNIQUE,
            booking_ref TEXT NOT NULL UNIQUE,
            token_number TEXT NOT NULL DEFAULT '',
            service_name TEXT NOT NULL,
            payment_mode TEXT NOT NULL CHECK(payment_mode IN ('online_prepaid', 'pay_at_shop')),
            gross_amount_paise INTEGER NOT NULL CHECK(gross_amount_paise >= 0),
            commission_snapshot TEXT NOT NULL,
            commission_amount_paise INTEGER NOT NULL CHECK(commission_amount_paise >= 0),
            net_shopkeeper_earnings_paise INTEGER NOT NULL CHECK(net_shopkeeper_earnings_paise >= 0),
            settlement_status TEXT NOT NULL DEFAULT 'pending'
                CHECK(settlement_status IN ('pending', 'processing', 'settled', 'dues_outstanding', 'dues_adjusted')),
            payout_batch_id INTEGER,
            completed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (appointment_id) REFERENCES appointments(id) ON DELETE CASCADE,
            FOREIGN KEY (payout_batch_id) REFERENCES payout_batches(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS settlement_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            provider_id INTEGER,
            actor_user_id INTEGER,
            actor_role TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS vendor_onboarding_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_ref TEXT NOT NULL UNIQUE,
            request_source TEXT NOT NULL DEFAULT 'self_request' CHECK(request_source IN ('self_request', 'admin_manual')),
            applicant_name TEXT NOT NULL,
            applicant_email TEXT NOT NULL,
            applicant_phone TEXT NOT NULL,
            password_hash TEXT NOT NULL DEFAULT '',
            business_name TEXT NOT NULL,
            category_id INTEGER NOT NULL,
            address TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'Uttar Pradesh',
            city TEXT NOT NULL DEFAULT 'Meerut',
            area TEXT NOT NULL DEFAULT '',
            pincode TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            commission_type TEXT NOT NULL DEFAULT 'percentage',
            commission_value_bp INTEGER NOT NULL DEFAULT 500,
            settlement_cycle TEXT NOT NULL DEFAULT 'weekly',
            terms_accepted INTEGER NOT NULL DEFAULT 0,
            terms_version TEXT NOT NULL DEFAULT 'v2.0-2026',
            terms_accepted_at TEXT NOT NULL DEFAULT '',
            acceptance_token TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending_review'
                CHECK(status IN ('pending_agreement', 'pending_review', 'approved', 'rejected')),
            admin_notes TEXT NOT NULL DEFAULT '',
            created_user_id INTEGER,
            created_center_id INTEGER,
            reviewed_by_user_id INTEGER,
            reviewed_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (category_id) REFERENCES service_categories(id) ON DELETE CASCADE,
            FOREIGN KEY (created_user_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY (created_center_id) REFERENCES service_centers(id) ON DELETE SET NULL,
            FOREIGN KEY (reviewed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS payout_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_ref TEXT NOT NULL UNIQUE,
            provider_id INTEGER NOT NULL,
            requested_by_user_id INTEGER,
            requested_gross_paise INTEGER NOT NULL DEFAULT 0,
            requested_commission_paise INTEGER NOT NULL DEFAULT 0,
            requested_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
            requested_net_paise INTEGER NOT NULL DEFAULT 0,
            payout_mode TEXT NOT NULL DEFAULT 'simulated' CHECK(payout_mode IN ('simulated', 'bank_transfer', 'manual_confirm', 'automated_gateway')),
            bank_account_note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'processing', 'settled', 'failed', 'rejected', 'cancelled')),
            payout_batch_id INTEGER,
            admin_note TEXT NOT NULL DEFAULT '',
            reviewed_by_user_id INTEGER,
            reviewed_at TEXT NOT NULL DEFAULT '',
            approved_gross_paise INTEGER NOT NULL DEFAULT 0,
            approved_commission_paise INTEGER NOT NULL DEFAULT 0,
            approved_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
            approved_adjustment_paise INTEGER NOT NULL DEFAULT 0,
            approved_net_paise INTEGER NOT NULL DEFAULT 0,
            amount_change_reason TEXT NOT NULL DEFAULT '',
            amount_change_confirmed INTEGER NOT NULL DEFAULT 0,
            gateway_verification_status TEXT NOT NULL DEFAULT 'none',
            failure_reason TEXT NOT NULL DEFAULT '',
            reconciled_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (requested_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY (payout_batch_id) REFERENCES payout_batches(id) ON DELETE SET NULL,
            FOREIGN KEY (reviewed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS vendor_bank_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider_id INTEGER NOT NULL UNIQUE,
            account_holder_name TEXT NOT NULL,
            bank_name TEXT NOT NULL,
            account_number_last4 TEXT NOT NULL,
            account_number_masked TEXT NOT NULL,
            account_number_hash TEXT NOT NULL,
            ifsc_code TEXT NOT NULL,
            verification_status TEXT NOT NULL DEFAULT 'pending'
                CHECK(verification_status IN ('pending', 'verified', 'rejected')),
            verification_note TEXT NOT NULL DEFAULT '',
            verified_by_user_id INTEGER,
            verified_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (verified_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            target_role TEXT NOT NULL DEFAULT '',
            provider_id INTEGER,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            level TEXT NOT NULL DEFAULT 'info',
            link_url TEXT NOT NULL DEFAULT '',
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_centers_owner ON service_centers(owner_user_id);
        CREATE INDEX IF NOT EXISTS idx_centers_vendor_status ON service_centers(vendor_status);
        CREATE INDEX IF NOT EXISTS idx_ledger_provider_status ON commission_ledger(provider_id, settlement_status);
        CREATE INDEX IF NOT EXISTS idx_ledger_batch ON commission_ledger(payout_batch_id);
        CREATE INDEX IF NOT EXISTS idx_batches_provider ON payout_batches(provider_id, settlement_status);
        CREATE INDEX IF NOT EXISTS idx_audit_provider ON settlement_audit_logs(provider_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_onboard_status ON vendor_onboarding_requests(status, id DESC);
        CREATE INDEX IF NOT EXISTS idx_payout_req_provider ON payout_requests(provider_id, status);
        CREATE INDEX IF NOT EXISTS idx_notifications_role ON notifications(target_role, is_read, id DESC);
        """
    )

    # 5. Non-destructive upgrade of existing payout_batches & payout_requests schemas if created prior to final audit
    pb_ddl = (cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='payout_batches'").fetchone() or {"sql": ""})["sql"] or ""
    pb_cols = {r["name"] for r in cur.execute("PRAGMA table_info(payout_batches)").fetchall()}
    if "failed" not in pb_ddl or "settlement_channel" not in pb_cols:
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DROP TABLE IF EXISTS payout_batches_migrated;")
        cur.execute(
            """
            CREATE TABLE payout_batches_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_ref TEXT NOT NULL UNIQUE,
                provider_id INTEGER NOT NULL,
                settlement_period TEXT NOT NULL,
                settlement_cycle TEXT NOT NULL DEFAULT 'weekly',
                completed_bookings_count INTEGER NOT NULL DEFAULT 0,
                total_gross_paise INTEGER NOT NULL DEFAULT 0,
                total_commission_paise INTEGER NOT NULL DEFAULT 0,
                outstanding_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
                net_settlement_paise INTEGER NOT NULL DEFAULT 0,
                utr_reference TEXT NOT NULL DEFAULT '',
                settlement_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(settlement_status IN ('pending', 'approved', 'processing', 'settled', 'failed', 'cancelled')),
                settled_at TEXT NOT NULL DEFAULT '',
                created_by_user_id INTEGER,
                settled_by_user_id INTEGER,
                notes TEXT NOT NULL DEFAULT '',
                settlement_channel TEXT NOT NULL DEFAULT 'manual_confirm',
                external_gateway_verified INTEGER NOT NULL DEFAULT 0,
                is_direct_exception INTEGER NOT NULL DEFAULT 0,
                exception_reason TEXT NOT NULL DEFAULT '',
                receipt_number TEXT NOT NULL DEFAULT '',
                failure_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
                FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (settled_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """
        )
        cur.execute(
            f"""
            INSERT INTO payout_batches_migrated (
                id, batch_ref, provider_id, settlement_period, settlement_cycle,
                completed_bookings_count, total_gross_paise, total_commission_paise,
                outstanding_dues_adjusted_paise, net_settlement_paise, utr_reference,
                settlement_status, settled_at, created_by_user_id, settled_by_user_id, notes,
                settlement_channel, external_gateway_verified, is_direct_exception,
                exception_reason, receipt_number, failure_reason, created_at
            )
            SELECT
                id, batch_ref, provider_id, settlement_period, settlement_cycle,
                completed_bookings_count, total_gross_paise, total_commission_paise,
                outstanding_dues_adjusted_paise, net_settlement_paise, utr_reference,
                settlement_status, settled_at, created_by_user_id, settled_by_user_id, notes,
                {'settlement_channel' if 'settlement_channel' in pb_cols else "CASE WHEN UPPER(utr_reference) LIKE 'SIM-%' THEN 'simulated' ELSE 'manual_confirm' END"},
                {'external_gateway_verified' if 'external_gateway_verified' in pb_cols else '0'},
                {'is_direct_exception' if 'is_direct_exception' in pb_cols else '0'},
                {'exception_reason' if 'exception_reason' in pb_cols else "''"},
                {'receipt_number' if 'receipt_number' in pb_cols else "''"},
                {'failure_reason' if 'failure_reason' in pb_cols else "''"},
                created_at
            FROM payout_batches;
            """
        )
        cur.execute("DROP TABLE payout_batches;")
        cur.execute("ALTER TABLE payout_batches_migrated RENAME TO payout_batches;")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_batches_provider ON payout_batches(provider_id, settlement_status);")
        cur.execute("PRAGMA foreign_keys = ON;")

    pr_ddl = (cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='payout_requests'").fetchone() or {"sql": ""})["sql"] or ""
    pr_cols = {r["name"] for r in cur.execute("PRAGMA table_info(payout_requests)").fetchall()}
    if "failed" not in pr_ddl or "approved_net_paise" not in pr_cols:
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DROP TABLE IF EXISTS payout_requests_migrated;")
        cur.execute(
            """
            CREATE TABLE payout_requests_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_ref TEXT NOT NULL UNIQUE,
                provider_id INTEGER NOT NULL,
                requested_by_user_id INTEGER,
                requested_gross_paise INTEGER NOT NULL DEFAULT 0,
                requested_commission_paise INTEGER NOT NULL DEFAULT 0,
                requested_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
                requested_net_paise INTEGER NOT NULL DEFAULT 0,
                payout_mode TEXT NOT NULL DEFAULT 'simulated' CHECK(payout_mode IN ('simulated', 'bank_transfer', 'manual_confirm', 'automated_gateway')),
                bank_account_note TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'approved', 'processing', 'settled', 'failed', 'rejected', 'cancelled')),
                payout_batch_id INTEGER,
                admin_note TEXT NOT NULL DEFAULT '',
                reviewed_by_user_id INTEGER,
                reviewed_at TEXT NOT NULL DEFAULT '',
                approved_gross_paise INTEGER NOT NULL DEFAULT 0,
                approved_commission_paise INTEGER NOT NULL DEFAULT 0,
                approved_dues_adjusted_paise INTEGER NOT NULL DEFAULT 0,
                approved_adjustment_paise INTEGER NOT NULL DEFAULT 0,
                approved_net_paise INTEGER NOT NULL DEFAULT 0,
                amount_change_reason TEXT NOT NULL DEFAULT '',
                amount_change_confirmed INTEGER NOT NULL DEFAULT 0,
                gateway_verification_status TEXT NOT NULL DEFAULT 'none',
                failure_reason TEXT NOT NULL DEFAULT '',
                reconciled_snapshot_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
                FOREIGN KEY (requested_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (payout_batch_id) REFERENCES payout_batches(id) ON DELETE SET NULL,
                FOREIGN KEY (reviewed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """
        )
        cur.execute(
            f"""
            INSERT INTO payout_requests_migrated (
                id, request_ref, provider_id, requested_by_user_id,
                requested_gross_paise, requested_commission_paise, requested_dues_adjusted_paise, requested_net_paise,
                payout_mode, bank_account_note, status, payout_batch_id, admin_note, reviewed_by_user_id, reviewed_at,
                approved_gross_paise, approved_commission_paise, approved_dues_adjusted_paise,
                approved_adjustment_paise, approved_net_paise, amount_change_reason, amount_change_confirmed,
                gateway_verification_status, failure_reason, reconciled_snapshot_json, created_at
            )
            SELECT
                id, request_ref, provider_id, requested_by_user_id,
                requested_gross_paise, requested_commission_paise, requested_dues_adjusted_paise, requested_net_paise,
                payout_mode, bank_account_note, status, payout_batch_id, admin_note, reviewed_by_user_id, reviewed_at,
                {'approved_gross_paise' if 'approved_gross_paise' in pr_cols else 'requested_gross_paise'},
                {'approved_commission_paise' if 'approved_commission_paise' in pr_cols else 'requested_commission_paise'},
                {'approved_dues_adjusted_paise' if 'approved_dues_adjusted_paise' in pr_cols else 'requested_dues_adjusted_paise'},
                {'approved_adjustment_paise' if 'approved_adjustment_paise' in pr_cols else '0'},
                {'approved_net_paise' if 'approved_net_paise' in pr_cols else 'requested_net_paise'},
                {'amount_change_reason' if 'amount_change_reason' in pr_cols else "''"},
                {'amount_change_confirmed' if 'amount_change_confirmed' in pr_cols else '0'},
                {'gateway_verification_status' if 'gateway_verification_status' in pr_cols else "'none'"},
                {'failure_reason' if 'failure_reason' in pr_cols else "''"},
                {'reconciled_snapshot_json' if 'reconciled_snapshot_json' in pr_cols else "'{}'"},
                created_at
            FROM payout_requests;
            """
        )
        cur.execute("DROP TABLE payout_requests;")
        cur.execute("ALTER TABLE payout_requests_migrated RENAME TO payout_requests;")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_payout_req_provider ON payout_requests(provider_id, status);")
        cur.execute("PRAGMA foreign_keys = ON;")


CATEGORY_STOCK_IMAGES = {
    "healthcare": "/static/images/clinic.webp",
    "salon": "/static/images/salon.webp",
    "tutor": "/static/images/tutor.webp",
    "consultant": "/static/images/consultant.webp",
    "coach": "/static/images/coach.webp",
    "home-service": "/static/images/homeservice.webp",
    "automobile": "/static/images/vehicle.webp",
}

DEFAULT_PLATFORM_SETTINGS = {
    "public_app_url": (Config.PUBLIC_APP_URL or "", "qr_verification"),
    "default_commission_type": ("percentage", "commission"),
    "default_commission_bp": ("500", "commission"),
    "min_payout_rupees": ("100", "settlements"),
    "permitted_settlement_modes_default": ("simulated,manual_confirm", "settlements"),
    "allow_pay_at_shop": ("1", "booking"),
    "enforce_booking_capacity": ("1", "booking"),
    "max_advance_days": ("30", "booking"),
    "cancellation_cutoff_mins": ("30", "booking"),
    "active_terms_version": ("v2.0-2026", "agreements"),
    "strict_bank_verification": ("1", "security"),
    "notify_admin_on_payout": ("1", "notifications"),
    "notify_vendor_on_settlement": ("1", "notifications"),
    "demo_showcase_enabled": ("1", "demo"),
}


def get_platform_settings_dict(conn):
    """Return persisted functional platform settings merged safely with defaults."""
    out = {k: v for k, (v, _cat) in DEFAULT_PLATFORM_SETTINGS.items()}
    try:
        rows = conn.execute("SELECT setting_key, setting_value FROM platform_settings").fetchall()
        for r in rows:
            out[r["setting_key"]] = r["setting_value"]
    except sqlite3.OperationalError:
        pass
    return out


def update_platform_settings(conn, updates, actor_user_id=None):
    """Persist validated platform settings into platform_settings table."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.cursor()
    for key, val in updates.items():
        if key not in DEFAULT_PLATFORM_SETTINGS:
            continue
        _def_val, category = DEFAULT_PLATFORM_SETTINGS[key]
        cur.execute(
            """
            INSERT INTO platform_settings (setting_key, setting_value, category, updated_by_user_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET
                setting_value = excluded.setting_value,
                updated_by_user_id = excluded.updated_by_user_id,
                updated_at = excluded.updated_at
            """,
            (key, str(val if val is not None else ""), category, actor_user_id, now_str),
        )
    conn.commit()
    return get_platform_settings_dict(conn)


def _migrate_to_slotnow_premium(conn):
    """Additive non-destructive migrations for Premium dashboards, analytics, tickets & settings."""
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def add_col_if_missing(table, col, ddl_suffix):
        existing_cols = {r["name"] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in existing_cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl_suffix}")

    # 1. Users profile enhancements & demo flag
    add_col_if_missing("users", "avatar_url", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("users", "saved_addresses_json", "TEXT NOT NULL DEFAULT '[]'")
    add_col_if_missing("users", "notification_prefs_json", "TEXT NOT NULL DEFAULT '{\"email\":true,\"sms\":true,\"queue\":true,\"promos\":false}'")
    add_col_if_missing("users", "two_factor_hint", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("users", "is_demo", "INTEGER NOT NULL DEFAULT 0")
    cur.execute("UPDATE users SET is_demo = 1 WHERE LOWER(email) LIKE 'demo.%' AND is_demo = 0")

    # 2. Service centers break windows & slot duration default
    add_col_if_missing("service_centers", "break_windows_json", "TEXT NOT NULL DEFAULT '[]'")
    add_col_if_missing("service_centers", "default_slot_duration_mins", "INTEGER NOT NULL DEFAULT 30")

    # 3. Services visual cards & packages
    add_col_if_missing("services", "image_url", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("services", "slot_capacity_override", "INTEGER NOT NULL DEFAULT 0")
    add_col_if_missing("services", "is_package", "INTEGER NOT NULL DEFAULT 0")
    add_col_if_missing("services", "package_items_json", "TEXT NOT NULL DEFAULT '[]'")
    cur.execute(
        """
        UPDATE services
        SET image_url = COALESCE(
            NULLIF(image_url, ''),
            (
                SELECT CASE cat.slug
                    WHEN 'healthcare' THEN '/static/images/clinic.webp'
                    WHEN 'salon' THEN '/static/images/salon.webp'
                    WHEN 'tutor' THEN '/static/images/tutor.webp'
                    WHEN 'consultant' THEN '/static/images/consultant.webp'
                    WHEN 'coach' THEN '/static/images/coach.webp'
                    WHEN 'home-service' THEN '/static/images/homeservice.webp'
                    WHEN 'automobile' THEN '/static/images/vehicle.webp'
                    ELSE '/static/images/clinic.webp'
                END
                FROM service_categories cat WHERE cat.id = services.category_id
            ),
            '/static/images/clinic.webp'
        )
        WHERE COALESCE(image_url, '') = ''
        """
    )

    # 4. Demo isolation columns across bookings, financial ledger & payouts
    for tbl in ("appointments", "commission_ledger", "payout_requests", "payout_batches", "reviews"):
        add_col_if_missing(tbl, "is_demo", "INTEGER NOT NULL DEFAULT 0")

    # 4b. Unique cryptographic per-booking QR verification tokens + backfill
    add_col_if_missing("appointments", "qr_token", "TEXT NOT NULL DEFAULT ''")
    missing_qr = cur.execute("SELECT id FROM appointments WHERE COALESCE(qr_token, '') = ''").fetchall()
    if missing_qr:
        cur.executemany(
            "UPDATE appointments SET qr_token = ? WHERE id = ?",
            [(secrets.token_urlsafe(9), r["id"]) for r in missing_qr],
        )

    # 5. Support tickets enhancements (priority, category, assignment, admin response, resolution)
    add_col_if_missing("support_tickets", "user_role", "TEXT NOT NULL DEFAULT 'customer'")
    add_col_if_missing("support_tickets", "category", "TEXT NOT NULL DEFAULT 'General'")
    add_col_if_missing("support_tickets", "priority", "TEXT NOT NULL DEFAULT 'Medium'")
    add_col_if_missing("support_tickets", "assigned_to_user_id", "INTEGER")
    add_col_if_missing("support_tickets", "admin_response", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("support_tickets", "resolution_note", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("support_tickets", "updated_at", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("support_tickets", "resolved_at", "TEXT NOT NULL DEFAULT ''")
    add_col_if_missing("support_tickets", "is_demo", "INTEGER NOT NULL DEFAULT 0")

    # 6. Upgrade vendor_onboarding_requests to support under_review + document verification + rejection_reason
    vor_ddl = (cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='vendor_onboarding_requests'").fetchone() or {"sql": ""})["sql"] or ""
    vor_cols = {r["name"] for r in cur.execute("PRAGMA table_info(vendor_onboarding_requests)").fetchall()}
    if "under_review" not in vor_ddl or "rejection_reason" not in vor_cols:
        cur.execute("PRAGMA foreign_keys = OFF;")
        cur.execute("DROP TABLE IF EXISTS vendor_onboarding_requests_migrated;")
        cur.execute(
            """
            CREATE TABLE vendor_onboarding_requests_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_ref TEXT NOT NULL UNIQUE,
                request_source TEXT NOT NULL DEFAULT 'self_request' CHECK(request_source IN ('self_request', 'admin_manual')),
                applicant_name TEXT NOT NULL,
                applicant_email TEXT NOT NULL,
                applicant_phone TEXT NOT NULL,
                password_hash TEXT NOT NULL DEFAULT '',
                business_name TEXT NOT NULL,
                category_id INTEGER NOT NULL,
                address TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'Uttar Pradesh',
                city TEXT NOT NULL DEFAULT 'Meerut',
                area TEXT NOT NULL DEFAULT '',
                pincode TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                commission_type TEXT NOT NULL DEFAULT 'percentage',
                commission_value_bp INTEGER NOT NULL DEFAULT 500,
                settlement_cycle TEXT NOT NULL DEFAULT 'weekly',
                terms_accepted INTEGER NOT NULL DEFAULT 0,
                terms_version TEXT NOT NULL DEFAULT 'v2.0-2026',
                terms_accepted_at TEXT NOT NULL DEFAULT '',
                acceptance_token TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending_review'
                    CHECK(status IN ('pending_agreement', 'pending_review', 'under_review', 'approved', 'rejected')),
                admin_notes TEXT NOT NULL DEFAULT '',
                document_status TEXT NOT NULL DEFAULT 'pending',
                documents_json TEXT NOT NULL DEFAULT '[]',
                rejection_reason TEXT NOT NULL DEFAULT '',
                is_demo INTEGER NOT NULL DEFAULT 0,
                created_user_id INTEGER,
                created_center_id INTEGER,
                reviewed_by_user_id INTEGER,
                reviewed_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (category_id) REFERENCES service_categories(id) ON DELETE CASCADE,
                FOREIGN KEY (created_user_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (created_center_id) REFERENCES service_centers(id) ON DELETE SET NULL,
                FOREIGN KEY (reviewed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """
        )
        cur.execute(
            f"""
            INSERT INTO vendor_onboarding_requests_migrated (
                id, request_ref, request_source, applicant_name, applicant_email, applicant_phone,
                password_hash, business_name, category_id, address, state, city, area, pincode,
                description, commission_type, commission_value_bp, settlement_cycle,
                terms_accepted, terms_version, terms_accepted_at, acceptance_token, status, admin_notes,
                document_status, documents_json, rejection_reason, is_demo,
                created_user_id, created_center_id, reviewed_by_user_id, reviewed_at, created_at
            )
            SELECT
                id, request_ref, request_source, applicant_name, applicant_email, applicant_phone,
                password_hash, business_name, category_id, address, state, city, area, pincode,
                description, commission_type, commission_value_bp, settlement_cycle,
                terms_accepted, terms_version, terms_accepted_at, acceptance_token, status, admin_notes,
                {'document_status' if 'document_status' in vor_cols else "'pending'"},
                {'documents_json' if 'documents_json' in vor_cols else "'[]'"},
                {'rejection_reason' if 'rejection_reason' in vor_cols else "''"},
                {'is_demo' if 'is_demo' in vor_cols else '0'},
                created_user_id, created_center_id, reviewed_by_user_id, reviewed_at, created_at
            FROM vendor_onboarding_requests;
            """
        )
        cur.execute("DROP TABLE vendor_onboarding_requests;")
        cur.execute("ALTER TABLE vendor_onboarding_requests_migrated RENAME TO vendor_onboarding_requests;")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_onboard_status ON vendor_onboarding_requests(status, id DESC);")
        cur.execute("PRAGMA foreign_keys = ON;")

    # 7. Customer Favorites, Vendor Agreement History & Platform Settings tables
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS customer_favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            center_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, center_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (center_id) REFERENCES service_centers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS vendor_agreement_acceptances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider_id INTEGER NOT NULL,
            user_id INTEGER,
            owner_name TEXT NOT NULL,
            business_name TEXT NOT NULL,
            agreement_version TEXT NOT NULL,
            commission_summary TEXT NOT NULL DEFAULT '',
            accepted_at TEXT NOT NULL,
            ip_or_source TEXT NOT NULL DEFAULT 'vendor_portal',
            document_hash TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (provider_id) REFERENCES service_centers(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS platform_settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            updated_by_user_id INTEGER,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_centers_city ON service_centers(city, state);
        CREATE INDEX IF NOT EXISTS idx_apts_center_date ON appointments(center_id, appointment_date);
        CREATE INDEX IF NOT EXISTS idx_apts_demo ON appointments(is_demo, status);
        CREATE INDEX IF NOT EXISTS idx_ledger_demo ON commission_ledger(is_demo, provider_id);
        CREATE INDEX IF NOT EXISTS idx_support_status ON support_tickets(status, priority);
        CREATE INDEX IF NOT EXISTS idx_fav_user ON customer_favorites(user_id, center_id);
        CREATE INDEX IF NOT EXISTS idx_agreements_provider ON vendor_agreement_acceptances(provider_id, id DESC);
        """
    )

    for key, (val, cat) in DEFAULT_PLATFORM_SETTINGS.items():
        cur.execute(
            """
            INSERT OR IGNORE INTO platform_settings (setting_key, setting_value, category, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (key, val, cat, now_str),
        )

    # Seed initial agreement acceptance history row for active accepted centers if absent
    existing_hist = cur.execute("SELECT COUNT(*) as c FROM vendor_agreement_acceptances").fetchone()["c"]
    if existing_hist == 0:
        cur.execute(
            """
            INSERT INTO vendor_agreement_acceptances (
                provider_id, user_id, owner_name, business_name, agreement_version,
                commission_summary, accepted_at, ip_or_source, document_hash
            )
            SELECT sc.id, sc.owner_user_id, COALESCE(u.full_name, sc.name || ' Owner'),
                   sc.name, COALESCE(NULLIF(sc.terms_version, ''), 'v2.0-2026'),
                   CASE sc.commission_type
                       WHEN 'zero' THEN '0% Platform Fee'
                       WHEN 'fixed' THEN '₹' || (sc.commission_value_bp / 100) || ' Fixed Fee'
                       ELSE (sc.commission_value_bp / 100.0) || '% Commission'
                   END,
                   COALESCE(NULLIF(sc.terms_accepted_at, ''), ?),
                   'initial_migration',
                   'SN-AGMT-' || sc.id
            FROM service_centers sc
            LEFT JOIN users u ON sc.owner_user_id = u.id
            WHERE COALESCE(sc.terms_accepted, 1) = 1 AND sc.id <= 13
            """,
            (now_str,),
        )


def _reset_catalog_to_slotnow(conn):
    """Clear legacy 4-category catalog if present and populate the 7-category SlotNow India catalog."""
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = OFF;")
    for tbl in ["reviews", "operating_hours", "queue_records", "appointments", "services", "staff", "service_centers", "service_categories"]:
        cur.execute(f"DELETE FROM {tbl};")
        cur.execute("DELETE FROM sqlite_sequence WHERE name = ?;", (tbl,))
    cur.execute("PRAGMA foreign_keys = ON;")
    seed_initial_data(conn)


def seed_initial_data(conn):
    """Populate SlotNow users, 7 categories (English), 13 deduplicated Indian providers, staff, packages, queues & reviews."""
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = datetime.now().strftime("%Y-%m-%d")
    tomorrow_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")

    # Ensure demo users exist
    users_data = [
        ("System Administrator", "admin@smartservice.io", "+91 98110 00001", generate_password_hash("Admin@123"), "admin", "Ghaziabad", "What is your favorite city?", generate_password_hash("bengaluru"), now_str),
        ("Aarav Sharma", "aarav@example.com", "+91 98110 11223", generate_password_hash("Customer@123"), "customer", "Meerut", "What is your favorite city?", generate_password_hash("bengaluru"), now_str),
        ("Meera Nair", "meera@example.com", "+91 98801 44556", generate_password_hash("Customer@123"), "customer", "Ghaziabad", "What is your favorite city?", generate_password_hash("mumbai"), now_str),
        ("Rohan Verma", "rohan@example.com", "+91 97400 77889", generate_password_hash("Customer@123"), "customer", "Bengaluru", "What is your favorite city?", generate_password_hash("delhi"), now_str),
    ]
    for u in users_data:
        cur.execute(
            """
            INSERT OR IGNORE INTO users (full_name, email, phone, password_hash, role, city, security_question, security_answer_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            u,
        )

    user_aarav = cur.execute("SELECT id FROM users WHERE email = 'aarav@example.com'").fetchone()["id"]
    user_meera = cur.execute("SELECT id FROM users WHERE email = 'meera@example.com'").fetchone()["id"]
    user_rohan = cur.execute("SELECT id FROM users WHERE email = 'rohan@example.com'").fetchone()["id"]

    # 1. Seven Service Categories (Minimal Apple Copy)
    categories_data = [
        ("healthcare", "Healthcare", "", "OPD, diagnostics & dental tokens.", "Clinics, hospitals & labs.", "heart-pulse", "#2563eb", "/static/images/clinic.jpg", 5),
        ("salon", "Salon", "", "Haircuts, grooming & spa chairs.", "Stylists & grooming lounges.", "scissors", "#db2777", "/static/images/salon.jpg", 5),
        ("tutor", "Tutor", "", "1-on-1 mentoring & test prep.", "Home & batch tutoring.", "book-open", "#4f46e5", "/static/images/tutor.jpg", 5),
        ("consultant", "Consultant", "", "CA, tax, legal & career advice.", "Verified tax & advisory desks.", "briefcase", "#0891b2", "/static/images/consultant.jpg", 6),
        ("coach", "Coach", "", "Fitness, sports & yoga sessions.", "Private coaching slots.", "trophy", "#7c3aed", "/static/images/coach.jpg", 5),
        ("home-service", "Home Service", "", "AC, plumbing & appliance care.", "Vetted home technicians.", "home", "#d97706", "/static/images/homeservice.jpg", 8),
        ("automobile", "Automobile", "", "Foam wash, servicing & EV care.", "Multi-brand auto bays.", "car", "#0284c7", "/static/images/vehicle.jpg", 10),
    ]
    cur.executemany(
        """
        INSERT INTO service_categories (slug, name, name_hi, tagline, description, icon, accent_color, image_url, base_buffer_mins)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        categories_data,
    )

    # 2. Thirteen Unique Deduplicated Service Providers across UP (Meerut, Ghaziabad, Noida), Delhi, Karnataka, Maharashtra
    centers_data = [
        # 1: Healthcare - Meerut
        (1, "Bhati Hospital and Trauma Centre", "Garh Road, Near Medical College Crossing", "Uttar Pradesh", "Meerut", "Garh Road", "250004", 28.9678, 77.7412, "+91 121 402 8801", "opd@bhatihospital.in", 5.0, 1, 1, 1, "/static/images/clinic.jpg", "24x7 multi-specialty hospital and orthopedic trauma care center in Meerut offering rapid OPD appointments and digital token tracking."),
        # 2: Healthcare - Meerut (unique entry, zero duplicates)
        (1, "Amit X-Ray & Diagnostics Center", "PL Sharma Road, Begum Bridge", "Uttar Pradesh", "Meerut", "Begum Bridge", "250001", 28.9865, 77.7052, "+91 121 402 8802", "desk@amitdiagnostics.in", 4.8, 46, 1, 1, "/static/images/clinic.jpg", "Digital X-Ray, ultrasound, ECG, and blood pathology lab with express 15-minute slot reporting."),
        # 3: Healthcare - Bengaluru
        (1, "AuraCare Medical & Diagnostics", "100 Feet Road, Indiranagar", "Karnataka", "Bengaluru", "Indiranagar", "560038", 12.9784, 77.6408, "+91 80 4112 8801", "care@auracare.in", 4.9, 142, 1, 1, "/static/images/clinic.jpg", "Modern outpatient polyclinic featuring general physicians, dental studio, dermatology, and preventive health panels."),
        # 4: Salon - Ghaziabad
        (2, "Super Salon & Grooming Studio", "RDC Raj Nagar, Near Gaur Mall", "Uttar Pradesh", "Ghaziabad", "Raj Nagar", "201002", 28.6758, 77.4426, "+91 120 411 7701", "hello@supersalon.in", 4.9, 84, 1, 1, "/static/images/salon.jpg", "Contemporary unisex grooming lounge in Raj Nagar offering precision haircuts, beard styling, keratin care, and express facials."),
        # 5: Salon - Meerut (New listing with 0 reviews -> shows "New" badge!)
        (2, "Velvet Crown Unisex Salon", "Abu Lane, Sadar Bazar", "Uttar Pradesh", "Meerut", "Abu Lane", "250001", 28.9931, 77.7014, "+91 121 402 8810", "studio@velvetcrown.in", 0.0, 0, 0, 1, "/static/images/salon.jpg", "Newly launched studio salon on Abu Lane featuring Italian styling chairs, skin rituals, and bridal grooming."),
        # 6: Tutor - Ghaziabad
        (3, "MeritEdge Academic Tutors", "Sector 15, Vasundhara", "Uttar Pradesh", "Ghaziabad", "Vasundhara", "201012", 28.6619, 77.3726, "+91 120 411 7702", "learn@meritedge.in", 4.8, 31, 1, 1, "/static/images/tutor.jpg", "Personalized CBSE/ICSE Mathematics, Physics, and Coding mentorship slots for Classes 8–12 with small-batch doubt clinics."),
        # 7: Tutor - Meerut (New listing + ₹0/onwards free demo!)
        (3, "VidyaPath JEE & Board Academy", "Shastri Nagar, Sector 4", "Uttar Pradesh", "Meerut", "Shastri Nagar", "250004", 28.9571, 77.7289, "+91 121 402 8812", "counsel@vidyapath.in", 0.0, 0, 0, 1, "/static/images/tutor.jpg", "Free diagnostic academic assessment and focused JEE/NEET subject mentoring in Shastri Nagar, Meerut."),
        # 8: Consultant - Ghaziabad
        (4, "FinWise Tax & Legal Consultants", "Navyug Market, Old Bus Stand Road", "Uttar Pradesh", "Ghaziabad", "Navyug Market", "201001", 28.6678, 77.4342, "+91 120 411 7703", "advisory@finwisegzb.in", 4.9, 52, 1, 1, "/static/images/consultant.jpg", "Chartered accountants and corporate legal advisors specializing in ITR filing, GST registration, and MSME compliance."),
        # 9: Consultant - New Delhi (₹0/onwards free intro!)
        (4, "Artha Strategy & Career Advisors", "Connaught Place, Block B", "Delhi", "New Delhi", "Connaught Place", "110001", 28.6315, 77.2167, "+91 11 4050 2201", "desk@arthastrategy.in", 4.7, 19, 0, 1, "/static/images/consultant.jpg", "One-on-one startup structuring, study-abroad counseling, and career roadmap consultations."),
        # 10: Coach - Noida
        (5, "ApexPeak Fitness & Wellness Coach", "Sector 18, Main Market", "Uttar Pradesh", "Noida", "Sector 18", "201301", 28.5708, 77.3261, "+91 120 411 7704", "coach@apexpeak.in", 4.9, 64, 1, 1, "/static/images/coach.jpg", "Private strength conditioning, mobility coaching, badminton footwork clinics, and nutrition planning."),
        # 11: Home Service - Ghaziabad
        (6, "UrbanFix Home & Appliance Care", "Indirapuram, Shakti Khand 2", "Uttar Pradesh", "Ghaziabad", "Indirapuram", "201014", 28.6442, 77.3679, "+91 120 411 7705", "support@urbanfix.in", 4.8, 112, 1, 1, "/static/images/homeservice.jpg", "Verified doorstep & workshop service for split AC gas refill, RO purifier care, inverter wiring, and smart home installations."),
        # 12: Automobile - Meerut
        (7, "ApexDrive Auto & EV Workshop", "Delhi-Roorkee Bypass, Partapur", "Uttar Pradesh", "Meerut", "Partapur", "250103", 28.9182, 77.6548, "+91 121 402 8815", "service@apexdrivemeerut.in", 4.9, 135, 1, 1, "/static/images/vehicle.jpg", "Multi-brand car periodic service, computerized 3D wheel alignment, snow foam wash, and EV battery check."),
        # 13: Automobile - Bengaluru
        (7, "Lumina Auto Spa & Ceramic Studio", "27th Main Road, HSR Layout", "Karnataka", "Bengaluru", "HSR Layout", "560102", 12.9121, 77.6446, "+91 80 4112 8803", "concierge@luminaautospa.in", 4.8, 96, 0, 1, "/static/images/carwash.jpg", "Climate-controlled detailing lounge offering pH-neutral snow foam washes, interior steam sanitization, and ceramic protection."),
    ]
    cur.executemany(
        """
        INSERT INTO service_centers (
            category_id, name, address, state, city, area, pincode,
            latitude, longitude, phone, email, rating, review_count,
            is_popular, is_demo_location, image_url, description
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        centers_data,
    )

    # 3. Staff Members
    staff_data = [
        (1, "Dr. Rajeshwar Bhati", "Senior Trauma & Ortho Surgeon", "Orthopedics & Emergency OPD", 15, 1, 1),
        (1, "Dr. Sunita Chaudhary", "General Physician", "Internal Medicine & Fever OPD", 9, 1, 1),
        (1, "Dr. Manish Tomar", "Dental & Maxillofacial Care", "Dental Trauma & Root Canal", 7, 1, 0),
        (2, "Dr. Amit Tyagi", "Chief Radiologist", "Digital X-Ray & Sonography", 12, 1, 1),
        (2, "Priya Sharma", "Lead Lab Technologist", "Pathology & Rapid Panels", 6, 1, 0),
        (3, "Dr. Ananya Deshmukh", "Senior Physician", "Preventive Health", 11, 1, 1),
        (3, "Dr. Vikramaditya Rao", "Dental Surgeon", "Cosmetic Dentistry", 9, 1, 0),
        (4, "Ayaan Khan", "Creative Hair Director", "Precision Cuts & Styling", 8, 1, 1),
        (4, "Neha Verma", "Senior Skin & Bridal Expert", "Hydra Facials & Keratin", 6, 1, 1),
        (5, "Riya Malhotra", "Lead Stylist", "Unisex Hair & Spa", 5, 1, 0),
        (6, "Prof. Vivek Saxena", "Senior Physics & Maths Mentor", "CBSE / JEE Mains", 11, 1, 1),
        (6, "Ankita Tiwari", "Coding & Computer Science", "Python / Board Prep", 5, 1, 0),
        (7, "Saurabh Garg", "Academic Counselor", "Diagnostic Assessments", 7, 1, 0),
        (8, "CA Nikhil Agrawal", "Chartered Accountant", "Income Tax & GST Advisory", 10, 1, 1),
        (8, "Adv. Pooja Joshi", "Corporate Legal Advisor", "Agreements & Trademark", 8, 1, 0),
        (9, "Siddharth Kapoor", "Strategy Mentor", "Startups & Career Advisory", 9, 1, 0),
        (10, "Coach Vikram Rathore", "Certified Strength Coach", "Athletic & Fat-Loss Conditioning", 8, 1, 1),
        (10, "Kavita Negi", "Mobility & Yoga Specialist", "Posture & Rehab", 6, 1, 0),
        (11, "Deepak Chauhan", "Senior HVAC Technician", "Split/Inverter AC Repair", 8, 1, 1),
        (11, "Mohit Yadav", "Electrical & RO Specialist", "Appliances & Wiring", 6, 1, 1),
        (12, "Harshvardhan Malik", "Chief Workshop Engineer", "Periodic Service & EV Diagnostics", 12, 1, 1),
        (12, "Tarun Pal", "Alignment & Foam Bay Lead", "3D Alignment & Snow Foam", 7, 1, 1),
        (13, "Arjun Gowda", "Master Detailer", "Ceramic & Steam Spa", 8, 1, 1),
    ]
    cur.executemany(
        """
        INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        staff_data,
    )

    # 4. Services / Packages (Apple concise copy + ₹200/onwards, ₹500/onwards, ₹0/onwards)
    services_data = [
        (1, 1, "OPD Specialist Consultation", "Specialist exam & vitals.", "OPD", 20, 200.0, 1),
        (1, 1, "Fracture & Trauma Review", "Orthopedic & plaster check.", "Trauma", 30, 500.0, 1),
        (2, 1, "Digital X-Ray", "Instant film & PDF report.", "Imaging", 15, 350.0, 1),
        (2, 1, "Blood & Sugar Panel", "Automated blood & sugar lab.", "Pathology", 15, 450.0, 1),
        (3, 1, "General Physician Consult", "Adult & pediatric OPD.", "Medicine", 20, 500.0, 1),
        (4, 2, "Executive Haircut & Wash", "Cut, scalp wash & blow-dry.", "Unisex", 30, 200.0, 1),
        (4, 2, "Beard & Charcoal Detox", "Hot towel trim & charcoal detox.", "Grooming", 35, 499.0, 1),
        (5, 2, "Signature Hair & Spa", "Cut & nourishing argan spa.", "Unisex", 40, 250.0, 1),
        (6, 3, "1-on-1 Maths / Physics", "1-on-1 Physics & Maths clinic.", "JEE / Board", 45, 500.0, 1),
        (7, 3, "Free Academic Assessment", "Zero-fee baseline assessment.", "Class 8–12", 30, 0.0, 1),
        (7, 3, "Intensive Board Coaching", "Structured JEE/Board module.", "CBSE / ICSE", 60, 600.0, 1),
        (8, 4, "ITR Filing & Tax Review", "Personal & business tax filing.", "Tax / CA", 30, 500.0, 1),
        (8, 4, "GST Setup & Compliance", "Complete GST documentation.", "Compliance", 45, 1499.0, 1),
        (9, 4, "Free Discovery Call", "Free 20-min career intro.", "Advisory", 20, 0.0, 1),
        (9, 4, "Career & Startup Deep Dive", "Portfolio & 90-day roadmap.", "Executive", 45, 999.0, 1),
        (10, 5, "Strength & Mobility", "Strength & mobility training.", "Fitness", 45, 400.0, 1),
        (11, 6, "AC Jet Service", "High-pressure AC coil clean.", "AC Care", 45, 199.0, 1),
        (11, 6, "RO Purifier Check", "RO filter & TDS calibration.", "Appliance", 35, 349.0, 1),
        (12, 7, "Snow Foam Wash", "Snow foam wash & vacuum.", "All Cars", 30, 499.0, 1),
        (12, 7, "Periodic Car Service", "Oil change & 40-pt inspection.", "All Cars", 60, 2499.0, 1),
        (13, 7, "Ceramic Foam Spa", "Exterior coat & gloss shield.", "All Vehicles", 40, 599.0, 1),
    ]
    cur.executemany(
        """
        INSERT INTO services (
            center_id, category_id, name, description,
            device_or_vehicle_type, avg_duration_mins, price, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        services_data,
    )

    # 5. Live Queue Records (1 per provider)
    queue_data = [
        (1, 3, 2, 34, "BH-114", "Normal", now_str),
        (2, 2, 1, 22, "AX-209", "Low", now_str),
        (3, 4, 1, 28, "AC-108", "Busy", now_str),
        (4, 2, 2, 19, "SS-305", "Normal", now_str),
        (5, 0, 0, 4, "VC-101", "Low", now_str),
        (6, 1, 1, 9, "ME-104", "Low", now_str),
        (7, 1, 0, 3, "VP-102", "Low", now_str),
        (8, 2, 1, 12, "FW-206", "Normal", now_str),
        (9, 1, 0, 7, "AS-105", "Low", now_str),
        (10, 2, 1, 15, "AP-111", "Normal", now_str),
        (11, 3, 2, 27, "UF-408", "Normal", now_str),
        (12, 4, 2, 18, "AD-512", "Busy", now_str),
        (13, 3, 1, 16, "LA-305", "Normal", now_str),
    ]
    cur.executemany(
        """
        INSERT INTO queue_records (
            center_id, current_queue_length, ongoing_services,
            tokens_completed_today, current_token_number, queue_status, last_updated
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        queue_data,
    )

    # 6. Operating Hours
    hours_data = []
    for cid in range(1, 14):
        hours_data.append((cid, "Monday - Friday", "09:00", "20:00", 0))
        hours_data.append((cid, "Saturday", "09:00", "19:00", 0))
        hours_data.append((cid, "Sunday", "10:00", "17:00", 0))
    cur.executemany(
        """
        INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed)
        VALUES (?, ?, ?, ?, ?)
        """,
        hours_data,
    )

    # 7. Sample Appointments
    appointments_data = [
        ("APT-2026-1001", "BH-115", "scheduled", user_aarav, 1, 1, 1, "Aarav Sharma", "aarav@example.com", "+91 98110 11223", "General OPD Follow-up", today_str, "15:30", 16, "15:46", "Confirmed", "Bringing old X-ray film", now_str),
        ("APT-2026-1002", "SS-306", "scheduled", user_meera, 4, 6, 8, "Meera Nair", "meera@example.com", "+91 98801 44556", "Haircut & Styling", today_str, "16:00", 14, "16:14", "Checked In", "Prefer Ayaan", now_str),
        ("APT-2026-1003", "AD-513", "scheduled", user_rohan, 12, 19, 21, "Rohan Verma", "rohan@example.com", "+91 97400 77889", "Tata Nexon EV (UP-15-EV-2026)", tomorrow_str, "11:00", 18, "11:18", "Confirmed", "Include tire shine", now_str),
        ("APT-2026-1004", "BH-112", "scheduled", user_aarav, 1, 1, 1, "Aarav Sharma", "aarav@example.com", "+91 98110 11223", "Initial Ortho Visit", today_str, "09:30", 12, "09:42", "Completed", "Completed smoothly", now_str),
    ]
    cur.executemany(
        """
        INSERT INTO appointments (
            booking_ref, token_number, booking_mode, user_id, center_id, service_id, staff_id,
            customer_name, customer_email, customer_phone, device_or_vehicle_info,
            appointment_date, appointment_time, estimated_wait_mins,
            estimated_start_time, status, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        appointments_data,
    )

    # 8. Seed Reviews (Concise Apple quotes)
    reviews_data = [
        (user_aarav, 1, 5, "Walked straight in for OPD with zero lobby wait.", now_str),
        (user_meera, 4, 5, "Exact weekend slot wait times. Saved 45 minutes.", now_str),
        (user_rohan, 12, 5, "Live bay status and clear ₹499 pricing.", now_str),
        (user_meera, 8, 5, "Tax consultation started right on time.", now_str),
    ]
    cur.executemany(
        "INSERT INTO reviews (user_id, center_id, rating, comment, created_at) VALUES (?, ?, ?, ?, ?)",
        reviews_data,
    )


def ensure_pan_india_demo_data(conn):
    """Idempotently seed dummy providers across all 28 States & 8 UTs (all cities) and dummy state users."""
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cats_by_slug = {
        r["slug"]: dict(r)
        for r in cur.execute("SELECT id, slug FROM service_categories").fetchall()
    }
    if not cats_by_slug:
        return

    # 1. Seed 1 dummy customer user per State / UT (36 total)
    existing_emails = {
        r["email"].lower() for r in cur.execute("SELECT email FROM users").fetchall()
    }
    first_names = [
        "Ananya", "Vikram", "Priya", "Karthik", "Sneha", "Aditya",
        "Divya", "Siddharth", "Kavya", "Arjun", "Neha", "Rohan",
    ]
    last_names = [
        "Reddy", "Nair", "Patel", "Deshmukh", "Chatterjee", "Rao",
        "Singh", "Kulkarni", "Bhat", "Das", "Joshi", "Menon",
    ]
    pw_hash = None
    ans_hash = None
    for idx, (state_name, cities) in enumerate(Config.INDIA_STATES_AND_UTS.items()):
        slug = re.sub(r"[^a-z0-9]+", "", state_name.lower())[:18]
        email = f"demo.{slug}@slotnow.in"
        if email in existing_emails:
            continue
        if pw_hash is None:
            pw_hash = generate_password_hash("Customer@123")
            ans_hash = generate_password_hash("india")
        first_city = cities[0] if cities else "New Delhi"
        full_name = f"{first_names[idx % len(first_names)]} {last_names[idx % len(last_names)]}"
        phone = f"+91 98{100 + idx:03d} {21000 + idx * 17:05d}"
        cur.execute(
            """
            INSERT OR IGNORE INTO users (
                full_name, email, phone, password_hash, role, city,
                security_question, security_answer_hash, created_at
            ) VALUES (?, ?, ?, ?, 'customer', ?, 'What is your favorite city?', ?, ?)
            """,
            (full_name, email, phone, pw_hash, first_city, ans_hash, now_str),
        )
        existing_emails.add(email)

    # 2. Seed at least 1 service provider in every city of every State & UT
    existing_city_keys = {
        ((r["state"] or "").strip().lower(), (r["city"] or "").strip().lower())
        for r in cur.execute("SELECT state, city FROM service_centers").fetchall()
    }

    templates = [
        {
            "slug": "healthcare",
            "suffix": "CarePlus Polyclinic & Labs",
            "token_prefix": "CP",
            "image": "/static/images/clinic.jpg",
            "desc": "Multi-specialty outpatient clinic, digital diagnostics, and live OPD queue tracking.",
            "staff": [
                ("Dr. Priya Nair", "General Physician", "OPD & Preventive Care", 10),
                ("Dr. Arjun Mehta", "Diagnostics Specialist", "Pathology & ECG", 7),
            ],
            "services": [
                ("OPD Specialist Consult", "Doctor exam & vitals.", "OPD", 20, 250.0),
                ("Preventive Blood Panel", "Rapid sugar & CBC check.", "Pathology", 15, 450.0),
            ],
        },
        {
            "slug": "salon",
            "suffix": "Crown & Loom Unisex Salon",
            "token_prefix": "CL",
            "image": "/static/images/salon.jpg",
            "desc": "Modern unisex hair studio, beard grooming, and express skin rituals.",
            "staff": [
                ("Rohan Kapoor", "Senior Stylist", "Precision Cuts & Styling", 8),
                ("Ananya Verma", "Skin & Spa Lead", "Facials & Hair Spa", 6),
            ],
            "services": [
                ("Signature Haircut & Wash", "Cut, wash & blow-dry.", "Unisex", 30, 250.0),
                ("Grooming & Express Facial", "Beard trim & skin glow.", "Grooming", 35, 499.0),
            ],
        },
        {
            "slug": "tutor",
            "suffix": "BrightPath Academic Hub",
            "token_prefix": "BP",
            "image": "/static/images/tutor.jpg",
            "desc": "Focused 1-on-1 Board, JEE/NEET, and coding mentorship slots.",
            "staff": [
                ("Prof. Vivek Joshi", "Maths & Physics Mentor", "CBSE / JEE Prep", 11),
                ("Neha Kulkarni", "Coding & Science Coach", "Python & Board Prep", 6),
            ],
            "services": [
                ("Free Baseline Assessment", "Zero-fee level check.", "Class 8–12", 25, 0.0),
                ("1-on-1 Subject Clinic", "Focused concept clearing.", "Academic", 45, 450.0),
            ],
        },
        {
            "slug": "consultant",
            "suffix": "FinAxis Tax & Legal Desk",
            "token_prefix": "FA",
            "image": "/static/images/consultant.jpg",
            "desc": "Chartered accountants and legal advisors for ITR, GST, and business filings.",
            "staff": [
                ("CA Siddharth Rao", "Chartered Accountant", "ITR & GST Advisory", 9),
                ("Adv. Meera Iyer", "Legal Consultant", "Agreements & Compliance", 8),
            ],
            "services": [
                ("Free 20-Min Intro Call", "Initial tax/legal review.", "Advisory", 20, 0.0),
                ("ITR & GST Filing Desk", "Complete return filing.", "Tax / CA", 30, 499.0),
            ],
        },
        {
            "slug": "coach",
            "suffix": "PulseFit Strength & Wellness",
            "token_prefix": "PF",
            "image": "/static/images/coach.jpg",
            "desc": "Personal strength conditioning, mobility coaching, and sports recovery.",
            "staff": [
                ("Coach Vikram Singh", "Strength Coach", "Athletic Conditioning", 8),
                ("Kavita Reddy", "Yoga & Mobility Lead", "Posture & Rehab", 6),
            ],
            "services": [
                ("Strength & Mobility Slot", "Guided 1-on-1 workout.", "Fitness", 45, 400.0),
                ("Wellness Assessment", "BMI & mobility check.", "Wellness", 30, 299.0),
            ],
        },
        {
            "slug": "home-service",
            "suffix": "SwiftFix Home & AC Care",
            "token_prefix": "SF",
            "image": "/static/images/homeservice.jpg",
            "desc": "Vetted technicians for AC servicing, RO purifier repair, and electrical care.",
            "staff": [
                ("Deepak Sharma", "Lead HVAC Tech", "Split & Inverter AC", 8),
                ("Mohit Das", "Appliance Specialist", "RO & Smart Wiring", 6),
            ],
            "services": [
                ("AC Jet Clean Service", "High-pressure coil wash.", "AC Care", 45, 299.0),
                ("RO & Electrical Check", "TDS & safety check.", "Appliance", 35, 199.0),
            ],
        },
        {
            "slug": "automobile",
            "suffix": "AutoSpark Wash & EV Care",
            "token_prefix": "AS",
            "image": "/static/images/vehicle.jpg",
            "desc": "Multi-brand foam wash, wheel alignment, and EV battery diagnostics.",
            "staff": [
                ("Harshvardhan Patel", "Chief Auto Engineer", "EV & Periodic Care", 11),
                ("Tarun Menon", "Detailing Lead", "Snow Foam & Ceramic", 7),
            ],
            "services": [
                ("Snow Foam Wash & Vacuum", "Exterior & cabin clean.", "All Cars", 30, 399.0),
                ("40-Point Car & EV Check", "Full diagnostics & oil.", "All Vehicles", 50, 1499.0),
            ],
        },
    ]
    areas = ["City Center", "MG Road", "Civil Lines", "Station Road", "Commercial Hub"]

    for idx, meta in enumerate(Config.CITY_COORDINATES):
        state = meta["state"]
        city = meta["city"]
        key = (state.lower(), city.lower())
        if key in existing_city_keys:
            continue

        tpl = templates[idx % len(templates)]
        cat_row = cats_by_slug.get(tpl["slug"])
        if not cat_row:
            continue

        area = areas[idx % len(areas)]
        lat = round(float(meta["lat"]) + ((idx % 5) - 2) * 0.004, 4)
        lng = round(float(meta["lng"]) + ((idx % 3) - 1) * 0.004, 4)
        pin = f"{110000 + ((idx * 4721) % 740000):06d}"
        city_slug = re.sub(r"[^a-z0-9]+", "", city.lower())[:14]
        is_new = (idx % 9 == 0)
        rating = 0.0 if is_new else round(4.6 + (idx % 4) * 0.1, 1)
        reviews_cnt = 0 if is_new else 14 + (idx % 65)
        is_popular = 1 if (idx % 12 == 0) else 0

        cur.execute(
            """
            INSERT INTO service_centers (
                category_id, name, address, state, city, area, pincode,
                latitude, longitude, phone, email, rating, review_count,
                is_popular, is_demo_location, image_url, description
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                cat_row["id"],
                f"{city} {tpl['suffix']}",
                f"{area}, Main Market Road, {city}",
                state,
                city,
                area,
                pin,
                lat,
                lng,
                f"+91 {700 + (idx % 280):03d} {200 + (idx % 750):03d} {1000 + (idx % 8900):04d}",
                f"desk@{city_slug}{tpl['slug'][:4]}.slotnow.in",
                rating,
                reviews_cnt,
                is_popular,
                tpl["image"],
                f"{tpl['desc']} Serving {area}, {city} ({state}).",
            ),
        )
        center_id = cur.lastrowid

        for s_idx, (st_name, st_role, st_spec, st_exp) in enumerate(tpl["staff"]):
            cur.execute(
                """
                INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (center_id, st_name, st_role, st_spec, st_exp, 1 if s_idx == 0 and idx % 2 == 0 else 0),
            )

        for svc_name, svc_desc, svc_type, svc_dur, svc_price in tpl["services"]:
            cur.execute(
                """
                INSERT INTO services (
                    center_id, category_id, name, description,
                    device_or_vehicle_type, avg_duration_mins, price, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (center_id, cat_row["id"], svc_name, svc_desc, svc_type, svc_dur, svc_price),
            )

        q_len = idx % 4
        ongoing = 1 if q_len >= 2 else 0
        q_status = "Low" if q_len <= 1 else ("Normal" if q_len == 2 else "Busy")
        cur.execute(
            """
            INSERT INTO queue_records (
                center_id, current_queue_length, ongoing_services,
                tokens_completed_today, current_token_number, queue_status, last_updated
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (center_id, q_len, ongoing, 5 + (idx % 25), f"{tpl['token_prefix']}-{101 + (idx % 80)}", q_status, now_str),
        )

        cur.executemany(
            """
            INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed)
            VALUES (?, ?, ?, ?, 0)
            """,
            [
                (center_id, "Monday - Friday", "09:00", "20:00"),
                (center_id, "Saturday", "09:00", "19:00"),
                (center_id, "Sunday", "10:00", "17:00"),
            ],
        )
        existing_city_keys.add(key)


def ensure_business_demo_data(conn):
    """Idempotently seed demo shopkeeper accounts, assign centers, and backfill completed booking snapshots."""
    import json
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    shopkeepers = [
        ("Rajeshwar Bhati (Partner)", "shopkeeper@smartservice.io", "+91 98110 55001", "Meerut", [1, 2]),
        ("Ayaan Khan (Partner)", "salon.owner@smartservice.io", "+91 98110 55002", "Ghaziabad", [4]),
    ]
    pw_hash = None
    ans_hash = None
    for full_name, email, phone, city, center_ids in shopkeepers:
        row = cur.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
        if not row:
            if pw_hash is None:
                pw_hash = generate_password_hash("Shopkeeper@123")
                ans_hash = generate_password_hash("meerut")
            cur.execute(
                """
                INSERT INTO users (
                    full_name, email, phone, password_hash, role, city,
                    security_question, security_answer_hash, created_at
                ) VALUES (?, ?, ?, ?, 'shopkeeper', ?, 'What is your favorite city?', ?, ?)
                """,
                (full_name, email, phone, pw_hash, city, ans_hash, now_str),
            )
            uid = cur.lastrowid
        else:
            uid = row["id"]
        for cid in center_ids:
            cur.execute(
                "UPDATE service_centers SET owner_user_id = ? WHERE id = ? AND owner_user_id IS NULL",
                (uid, cid),
            )

    # Backfill existing appointments missing snapshot metadata without altering active rules
    rows = cur.execute(
        """
        SELECT a.id, a.booking_ref, a.token_number, a.center_id, a.status,
               a.payment_mode, a.payment_status, a.created_at, a.completed_at,
               a.gross_amount_paise, a.commission_snapshot_json,
               s.name as service_name, s.price as service_price,
               sc.commission_type, sc.commission_value_bp
        FROM appointments a
        JOIN services s ON a.service_id = s.id
        JOIN service_centers sc ON a.center_id = sc.id
        WHERE a.commission_snapshot_json = '{}' OR a.gross_amount_paise = 0
        """
    ).fetchall()

    for r in rows:
        gross_p = max(0, int(round(float(r["service_price"] or 0) * 100)))
        c_type = r["commission_type"] or "percentage"
        c_val = int(r["commission_value_bp"] or 0)
        if c_type == "zero":
            comm_p = 0
            label = "Zero (0%)"
        elif c_type == "fixed":
            comm_p = min(gross_p, max(0, c_val))
            label = f"Fixed ₹{c_val / 100:.2f}"
        else:
            comm_p = min(gross_p, max(0, (gross_p * c_val + 5000) // 10000))
            label = f"{c_val / 100:.2f}%"
        net_p = max(0, gross_p - comm_p)
        snap_json = json.dumps(
            {
                "type": c_type,
                "value": c_val,
                "label": label,
                "gross_paise": gross_p,
                "commission_paise": comm_p,
                "net_paise": net_p,
            }
        )
        p_mode = r["payment_mode"] if r["payment_mode"] in ("online_prepaid", "pay_at_shop") else "pay_at_shop"
        p_status = r["payment_status"]
        comp_at = r["completed_at"] or (r["created_at"] if r["status"] == "Completed" else "")
        if r["status"] == "Completed" and p_status == "pending":
            p_status = "paid_online" if p_mode == "online_prepaid" else "paid_at_shop"

        cur.execute(
            """
            UPDATE appointments
            SET gross_amount_paise = ?, commission_type_snapshot = ?,
                commission_value_snapshot = ?, commission_amount_snapshot_paise = ?,
                net_shopkeeper_paise = ?, commission_snapshot_json = ?,
                payment_mode = ?, payment_status = ?, completed_at = ?
            WHERE id = ?
            """,
            (gross_p, c_type, c_val, comm_p, net_p, snap_json, p_mode, p_status, comp_at, r["id"]),
        )

    # Backfill ledger entry for any legacy Completed appointment that lacks one
    comp_rows = cur.execute(
        """
        SELECT a.id, a.center_id, a.booking_ref, a.token_number, a.payment_mode,
               a.gross_amount_paise, a.commission_snapshot_json,
               a.commission_amount_snapshot_paise, a.net_shopkeeper_paise,
               a.completed_at, a.created_at, s.name as service_name
        FROM appointments a
        JOIN services s ON a.service_id = s.id
        LEFT JOIN commission_ledger cl ON cl.appointment_id = a.id
        WHERE a.status = 'Completed' AND cl.id IS NULL
        """
    ).fetchall()
    for cr in comp_rows:
        st = "pending" if cr["payment_mode"] == "online_prepaid" else (
            "dues_outstanding" if cr["commission_amount_snapshot_paise"] > 0 else "settled"
        )
        comp_ts = cr["completed_at"] or cr["created_at"] or now_str
        cur.execute(
            """
            INSERT OR IGNORE INTO commission_ledger (
                provider_id, appointment_id, booking_ref, token_number, service_name,
                payment_mode, gross_amount_paise, commission_snapshot,
                commission_amount_paise, net_shopkeeper_earnings_paise,
                settlement_status, completed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cr["center_id"],
                cr["id"],
                cr["booking_ref"],
                cr["token_number"] or "",
                cr["service_name"],
                cr["payment_mode"],
                cr["gross_amount_paise"],
                cr["commission_snapshot_json"],
                cr["commission_amount_snapshot_paise"],
                cr["net_shopkeeper_paise"],
                st,
                comp_ts,
                now_str,
            ),
        )


FOCUS_CITY_DATA = [
    ("Karnataka", "Bengaluru", 12.9716, 77.5946, ["Indiranagar", "Koramangala", "HSR Layout", "Whitefield", "Jayanagar", "Malleswaram", "Electronic City", "Marathahalli", "Rajajinagar", "Yelahanka"]),
    ("Telangana", "Hyderabad", 17.3850, 78.4867, ["Madhapur", "Gachibowli", "Banjara Hills", "Jubilee Hills", "Secunderabad", "Kukatpally", "Kondapur", "Ameerpet", "Begumpet", "Uppal"]),
    ("Tamil Nadu", "Chennai", 13.0827, 80.2707, ["T. Nagar", "Anna Nagar", "Adyar", "Velachery", "OMR Sholinganallur", "Mylapore", "Nungambakkam", "Guindy", "Tambaram", "Porur"]),
    ("Maharashtra", "Mumbai", 19.0760, 72.8777, ["Bandra West", "Andheri West", "Powai", "Dadar", "Lower Parel", "Malad West", "Borivali", "Juhu", "Colaba", "Worli"]),
    ("Maharashtra", "Pune", 18.5204, 73.8567, ["Kothrud", "Baner", "Koregaon Park", "Viman Nagar", "Wakad", "Hadapsar", "Hinjewadi", "Aundh", "Shivajinagar", "Kharadi"]),
    ("Delhi", "New Delhi", 28.6139, 77.2090, ["Connaught Place", "Saket", "Karol Bagh", "Lajpat Nagar", "Rohini", "Dwarka", "Pitampura", "Hauz Khas", "Janakpuri", "Vasant Kunj"]),
    ("Andhra Pradesh", "Tirupati", 13.6288, 79.4192, ["Tirumala Bypass", "Korlagunta", "MR Palli", "SV Nagar", "Balaji Colony", "Alipiri Road", "KT Road", "Air Bypass Road", "Chandragiri Road", "Renigunta Road"]),
    ("Andhra Pradesh", "Visakhapatnam", 17.6868, 83.2185, ["MVP Colony", "Dwaraka Nagar", "Beach Road", "Seethammadhara", "Gajuwaka", "Madhurawada", "NAD Junction", "Siripuram", "Akkayyapalem", "Rushikonda"]),
    ("Gujarat", "Ahmedabad", 23.0225, 72.5714, ["Navrangpura", "Satellite", "SG Highway", "Bodakdev", "Prahlad Nagar", "Maninagar", "Bopal", "Vastrapur", "CG Road", "Thaltej"]),
    ("West Bengal", "Kolkata", 22.5726, 88.3639, ["Salt Lake", "Park Street", "New Town", "Ballygunge", "Gariahat", "Howrah Hub", "Dum Dum", "Behala", "Jadavpur", "Tollygunge"]),
]


def ensure_premium_demo_dataset(conn):
    """
    Idempotently and repeatably seed a rich, isolated demonstration dataset without touching genuine
    records or flagship test providers (id <= 13):
      - 10+ demo providers in each of the 10 focus Indian cities (and 10+ per category)
      - 250 demo customers (is_demo=1)
      - 1,000 demo appointments (is_demo=1) with matching ledger snapshots (is_demo=1)
      - 20 demo payout requests, demo masked bank accounts, demo batches, 8 onboarding apps & 10 support tickets
    """
    import hashlib
    cur = conn.cursor()
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    cats = [dict(r) for r in cur.execute("SELECT id, slug, name FROM service_categories ORDER BY id ASC").fetchall()]
    if not cats:
        return

    brand_stems = {
        "healthcare": ["CarePlus Polyclinic", "MedAxis Diagnostics", "Apex Health OPD", "Vitality Clinic"],
        "salon": ["Crown & Loom Studio", "Velvet Edge Salon", "UrbanGlow Hair & Spa", "Signature Grooming"],
        "tutor": ["BrightPath Academy", "MeritEdge Mentors", "ScholarPoint Coaching", "FocusLab Tutoring"],
        "consultant": ["FinAxis Tax Advisory", "LexCore Legal Desk", "TaxBridge Consultants", "Clarity CA Studio"],
        "coach": ["PulseFit Conditioning", "Zenith Athletics", "CoreMotion Fitness", "Stride Wellness Studio"],
        "home-service": ["SwiftFix Home Care", "CoolAir HVAC & RO", "VoltSafe Electricals", "HomeSpark Technicians"],
        "automobile": ["AutoSpark Detailing", "VoltDrive EV Bay", "CleanFoam Car Spa", "Precision Auto Care"],
    }
    service_catalog = {
        "healthcare": [
            ("General OPD Consult", "Doctor vitals check and prescription.", "OPD", 20, 299.0, 0, "[]"),
            ("Rapid Lab & ECG Panel", "CBC, fasting sugar, and ECG check.", "Pathology", 30, 549.0, 0, "[]"),
            ("Annual Wellness Pack", "OPD + Blood Panel + ECG bundle.", "Package", 45, 999.0, 1, '["OPD Consult","Blood Panel","ECG Review"]'),
        ],
        "salon": [
            ("Precision Cut & Blow-Dry", "Wash, cut, and finish styling.", "Unisex", 30, 249.0, 0, "[]"),
            ("Charcoal Detox & Trim", "Express facial scrub & beard grooming.", "Grooming", 35, 499.0, 0, "[]"),
            ("Signature Grooming Combo", "Haircut + Beard Trim + Express Facial.", "Package", 50, 749.0, 1, '["Haircut & Wash","Beard Styling","Hydra Express"]'),
        ],
        "tutor": [
            ("Baseline Skill Assessment", "Diagnostic 25-min evaluation.", "Class 8-12", 25, 0.0, 0, "[]"),
            ("1-on-1 Concept Clinic", "Focused Maths/Physics doubt clearing.", "Academic", 45, 450.0, 0, "[]"),
            ("Monthly Exam Sprint (4x)", "4 guided mentor review slots.", "Package", 60, 1599.0, 1, '["Diagnostic","Concept Drill","Mock Test Review"]'),
        ],
        "consultant": [
            ("20-Min Discovery Call", "Free tax or startup consultation intro.", "Advisory", 20, 0.0, 0, "[]"),
            ("ITR & GST Filing Desk", "Verified CA document check & filing.", "Tax / CA", 30, 499.0, 0, "[]"),
            ("Business Compliance Pack", "GST + ROC annual filing bundle.", "Package", 45, 1999.0, 1, '["GST Return","ITR Review","Notice Support"]'),
        ],
        "coach": [
            ("Mobility & Posture Slot", "Guided stretching & assessment.", "Wellness", 30, 299.0, 0, "[]"),
            ("Strength & HIIT Session", "Coach-led 1-on-1 conditioning.", "Fitness", 45, 449.0, 0, "[]"),
            ("Athlete Transformation Pack", "Strength + Recovery + Nutrition guide.", "Package", 60, 1499.0, 1, '["Body Scan","Coaching Slot","Meal Plan"]'),
        ],
        "home-service": [
            ("RO & Electrical Safety", "TDS calibration and MCB check.", "Appliance", 30, 199.0, 0, "[]"),
            ("Split AC Foam Jet Clean", "High-pressure indoor/outdoor coil wash.", "AC Care", 45, 349.0, 0, "[]"),
            ("Home Monsoon Care Bundle", "2 ACs + RO filter check package.", "Package", 60, 899.0, 1, '["AC Jet Wash","Gas Pressure Check","RO TDS Test"]'),
        ],
        "automobile": [
            ("Snow Foam & Vacuum", "High-pressure wash & interior clean.", "All Cars", 30, 399.0, 0, "[]"),
            ("EV & Battery Diagnostics", "40-pt OBD scanner & brake check.", "All Vehicles", 45, 899.0, 0, "[]"),
            ("Complete Spa & Alignment", "Foam Wash + 3D Wheel Alignment.", "Package", 60, 1499.0, 1, '["Snow Foam","Interior Vacuum","Wheel Alignment"]'),
        ],
    }

    # 1. Ensure 10+ demo providers in each of the 10 Focus Cities
    city_counts = {
        (r["city_l"] or "").strip(): r["cnt"]
        for r in cur.execute("SELECT LOWER(city) as city_l, COUNT(*) as cnt FROM service_centers GROUP BY LOWER(city)").fetchall()
    }
    existing_center_names = {
        (r["name"] or "").strip().lower()
        for r in cur.execute("SELECT name FROM service_centers").fetchall()
    }
    offsets = [
        (0.012, -0.014), (-0.016, 0.011), (0.022, 0.018), (-0.024, -0.019), (0.009, 0.027),
        (-0.011, -0.029), (0.031, -0.008), (-0.032, 0.015), (0.017, -0.024), (-0.019, 0.026),
    ]
    focus_created_centers = []
    city_offset_idx = 0
    for c_idx, (state, city, base_lat, base_lng, areas) in enumerate(FOCUS_CITY_DATA):
        have = int(city_counts.get(city.lower(), 0))
        need = max(0, 10 - have)
        for slot_i in range(10):
            if need <= 0:
                break
            cat = cats[(c_idx * 3 + slot_i) % len(cats)]
            slug = cat["slug"]
            stem = brand_stems[slug][slot_i % len(brand_stems[slug])]
            area = areas[slot_i % len(areas)]
            cname = f"{stem} · {area}, {city}"
            if cname.lower() in existing_center_names:
                continue
            dlat, dlng = offsets[slot_i % len(offsets)]
            lat = round(base_lat + dlat, 4)
            lng = round(base_lng + dlng, 4)
            img = CATEGORY_STOCK_IMAGES.get(slug, "/static/images/clinic.webp")
            pin = f"{500000 + (city_offset_idx * 313 % 390000):06d}"
            rating = round(4.4 + ((slot_i + c_idx) % 6) * 0.1, 1)
            reviews_cnt = 18 + ((slot_i * 7 + c_idx * 5) % 85)
            tok_pfx = "".join(w[0] for w in slug.split("-")[:2]).upper()[:2] or "SN"
            cur.execute(
                """
                INSERT INTO service_centers (
                    category_id, name, address, state, city, area, pincode,
                    latitude, longitude, phone, email, rating, review_count,
                    is_popular, is_demo_location, image_url, logo_url, description,
                    commission_type, commission_value_bp, settlement_cycle,
                    vendor_status, terms_accepted, terms_version, terms_accepted_at,
                    slot_capacity, peak_hours_json, break_windows_json, default_slot_duration_mins
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, '', ?, 'percentage', ?, 'weekly', 'active', 1, 'v2.0-2026', ?, 3, '["11:00","12:00","17:00","18:00"]', '["13:00-14:00"]', 30)
                """,
                (
                    cat["id"], cname, f"{area} Main Road, Sector {(slot_i % 6) + 1}, {city}",
                    state, city, area, pin, lat, lng,
                    f"+91 98{200 + (city_offset_idx % 750):03d} {31000 + city_offset_idx * 19:05d}",
                    f"partner.{re.sub(r'[^a-z0-9]', '', city.lower())[:6]}{slot_i}@demo.slotnow.in",
                    rating, reviews_cnt, 1 if slot_i in (0, 3) else 0,
                    img, f"Verified demo {cat['name']} partner in {area}, {city} with live queue estimates.",
                    300 if slot_i % 3 == 0 else (500 if slot_i % 3 == 1 else 1000),
                    now_str,
                ),
            )
            cid = cur.lastrowid
            focus_created_centers.append(cid)
            existing_center_names.add(cname.lower())

            cur.executemany(
                "INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load) VALUES (?, ?, ?, ?, ?, 1, ?)",
                [
                    (cid, f"Lead Specialist ({area})", "Senior Specialist", cat["name"], 6 + (slot_i % 8), 1 if slot_i % 2 == 0 else 0),
                    (cid, f"Associate Desk ({area})", "Associate Expert", cat["name"], 3 + (slot_i % 5), 0),
                ],
            )
            for s_name, s_desc, s_type, s_dur, s_price, is_pkg, pkg_json in service_catalog[slug]:
                cur.execute(
                    """
                    INSERT INTO services (
                        center_id, category_id, name, description, device_or_vehicle_type,
                        avg_duration_mins, price, is_active, image_url, is_package, package_items_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (cid, cat["id"], s_name, s_desc, s_type, s_dur, s_price, img, is_pkg, pkg_json),
                )
            q_len = slot_i % 4
            cur.execute(
                """
                INSERT INTO queue_records (
                    center_id, current_queue_length, ongoing_services,
                    tokens_completed_today, current_token_number, queue_status, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, q_len, 1 if q_len >= 2 else 0, 8 + (slot_i * 3), f"{tok_pfx}-{201 + city_offset_idx}", "Low" if q_len <= 1 else "Normal", now_str),
            )
            cur.executemany(
                "INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed) VALUES (?, ?, ?, ?, 0)",
                [
                    (cid, "Monday - Friday", "09:00", "20:00"),
                    (cid, "Saturday", "09:00", "19:00"),
                    (cid, "Sunday", "10:00", "17:00"),
                ],
            )
            city_offset_idx += 1
            need -= 1

    # 2. Ensure ~250 Demo Customers (is_demo = 1)
    demo_cust_cnt = cur.execute("SELECT COUNT(*) as c FROM users WHERE role = 'customer' AND is_demo = 1").fetchone()["c"]
    if demo_cust_cnt < 250:
        f_names = ["Aarav", "Ananya", "Rohan", "Priya", "Karthik", "Sneha", "Vikram", "Divya", "Siddharth", "Kavya", "Arjun", "Meera", "Neha", "Aditya", "Rahul", "Pooja"]
        l_names = ["Sharma", "Nair", "Patel", "Reddy", "Iyer", "Kulkarni", "Chatterjee", "Singh", "Verma", "Rao", "Das", "Joshi", "Mehta", "Menon", "Gupta", "Bhat"]
        demo_cities = [c[1] for c in FOCUS_CITY_DATA]
        pw_demo = generate_password_hash("DemoCust@123")
        ans_demo = generate_password_hash("india")
        existing_demo_emails = {
            r["email"].lower() for r in cur.execute("SELECT email FROM users WHERE is_demo = 1").fetchall()
        }
        to_insert = []
        for idx in range(1, 260):
            if demo_cust_cnt + len(to_insert) >= 250:
                break
            em = f"demo.cust{idx:03d}@slotnow.in"
            if em in existing_demo_emails:
                continue
            fn = f"{f_names[idx % len(f_names)]} {l_names[(idx * 3) % len(l_names)]}"
            ph = f"+91 97{100 + (idx % 890):03d} {40000 + idx * 31:05d}"
            ct = demo_cities[idx % len(demo_cities)]
            to_insert.append((fn, em, ph, pw_demo, "customer", "active", ct, "What is your favorite city?", ans_demo, now_str, 1))
        if to_insert:
            cur.executemany(
                """
                INSERT OR IGNORE INTO users (
                    full_name, email, phone, password_hash, role, account_status, city,
                    security_question, security_answer_hash, created_at, is_demo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                to_insert,
            )

    demo_customers = [
        dict(r) for r in cur.execute("SELECT id, full_name, email, phone FROM users WHERE role = 'customer' AND is_demo = 1 ORDER BY id ASC LIMIT 250").fetchall()
    ]
    demo_centers = [
        dict(r)
        for r in cur.execute(
            """
            SELECT sc.id, sc.name, sc.commission_type, sc.commission_value_bp,
                   s.id as svc_id, s.name as svc_name, s.price as svc_price
            FROM service_centers sc
            JOIN services s ON s.center_id = sc.id AND s.is_active = 1 AND s.price > 0
            WHERE sc.id > 13 AND sc.is_demo_location = 1
            GROUP BY sc.id
            ORDER BY sc.id ASC
            """
        ).fetchall()
    ]

    # 3. Ensure 1,000 Demo Appointments (strictly on id > 13 & demo customers, never touching flagship 1..13 or genuine accounts)
    demo_apt_cnt = cur.execute("SELECT COUNT(*) as c FROM appointments WHERE is_demo = 1").fetchone()["c"]
    if demo_apt_cnt < 1000 and demo_customers and demo_centers:
        existing_refs = {
            r["booking_ref"] for r in cur.execute("SELECT booking_ref FROM appointments WHERE is_demo = 1").fetchall()
        }
        slot_times = ["09:30", "10:00", "10:30", "11:00", "11:30", "14:30", "15:00", "16:00", "16:30", "17:30"]
        apt_rows = []
        created_demo_refs = []
        needed = 1000 - demo_apt_cnt
        seq = demo_apt_cnt + 1
        while len(apt_rows) < needed:
            bref = f"DEMO-2026-{seq:04d}"
            if bref in existing_refs:
                seq += 1
                continue
            cust = demo_customers[(seq * 7) % len(demo_customers)]
            ctr = demo_centers[(seq * 11) % len(demo_centers)]
            day_offset = -((seq * 3) % 45) if (seq % 10 < 8) else ((seq % 7))
            apt_date = (now + timedelta(days=day_offset)).strftime("%Y-%m-%d")
            apt_time = slot_times[seq % len(slot_times)]
            if day_offset < 0:
                status = "Cancelled" if (seq % 12 == 0) else "Completed"
            elif day_offset == 0:
                status = "Checked In" if (seq % 3 == 0) else "Confirmed"
            else:
                status = "Confirmed" if (seq % 5 != 0) else "Pending"

            p_mode = "online_prepaid" if (seq % 11 < 6) else "pay_at_shop"
            p_status = ("paid_online" if p_mode == "online_prepaid" else ("paid_at_shop" if status == "Completed" else "pending"))
            gross_p = max(10000, int(round(float(ctr["svc_price"] or 300.0) * 100)))
            c_bp = int(ctr["commission_value_bp"] or 500)
            comm_p = min(gross_p, (gross_p * c_bp + 5000) // 10000)
            net_p = max(0, gross_p - comm_p)
            snap_json = json.dumps({"type": "percentage", "value": c_bp, "label": f"{c_bp/100:.2f}%", "gross_paise": gross_p, "commission_paise": comm_p, "net_paise": net_p})
            comp_ts = f"{apt_date} {apt_time}:00" if status == "Completed" else ""
            tok = f"DM-{1000 + seq}"
            apt_rows.append((
                bref, tok, "scheduled", cust["id"], ctr["id"], ctr["svc_id"], None,
                cust["full_name"], cust["email"], cust["phone"], "Demo Standard Visit",
                apt_date, apt_time, 10 + (seq % 18), apt_time, status, "Demo benchmark appointment", f"{apt_date} 09:00:00",
                gross_p, "percentage", c_bp, comm_p, net_p, snap_json, p_mode, p_status,
                f"DEMO-PAY-{bref}" if p_mode == "online_prepaid" else "", comp_ts, 1
            ))
            created_demo_refs.append((bref, ctr["id"], ctr["svc_name"], tok, p_mode, gross_p, snap_json, comm_p, net_p, status, comp_ts))
            existing_refs.add(bref)
            seq += 1

        cur.executemany(
            """
            INSERT INTO appointments (
                booking_ref, token_number, booking_mode, user_id, center_id, service_id, staff_id,
                customer_name, customer_email, customer_phone, device_or_vehicle_info,
                appointment_date, appointment_time, estimated_wait_mins, estimated_start_time, status,
                notes, created_at, gross_amount_paise, commission_type_snapshot, commission_value_snapshot,
                commission_amount_snapshot_paise, net_shopkeeper_paise, commission_snapshot_json,
                payment_mode, payment_status, payment_reference, completed_at, is_demo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            apt_rows,
        )

        ref_to_id = {
            r["booking_ref"]: r["id"]
            for r in cur.execute("SELECT id, booking_ref FROM appointments WHERE is_demo = 1").fetchall()
        }
        ledger_rows = []
        for bref, cid, sname, tok, p_mode, gross_p, snap_json, comm_p, net_p, status, comp_ts in created_demo_refs:
            if status != "Completed":
                continue
            aid = ref_to_id.get(bref)
            if not aid:
                continue
            l_st = "pending" if p_mode == "online_prepaid" else ("dues_outstanding" if comm_p > 0 else "settled")
            ledger_rows.append((cid, aid, bref, tok, sname, p_mode, gross_p, snap_json, comm_p, net_p, l_st, comp_ts or now_str, now_str, 1))
        if ledger_rows:
            cur.executemany(
                """
                INSERT OR IGNORE INTO commission_ledger (
                    provider_id, appointment_id, booking_ref, token_number, service_name,
                    payment_mode, gross_amount_paise, commission_snapshot,
                    commission_amount_paise, net_shopkeeper_earnings_paise,
                    settlement_status, completed_at, created_at, is_demo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ledger_rows,
            )

    # 4. Ensure 20 Demo Payout Requests, Masked Demo Bank Accounts & Sample Batches (strictly id > 13, is_demo = 1)
    demo_preq_cnt = cur.execute("SELECT COUNT(*) as c FROM payout_requests WHERE is_demo = 1").fetchone()["c"]
    if demo_preq_cnt < 20 and demo_centers:
        status_cycle = (
            ["pending"] * 8 + ["approved"] * 4 + ["settled"] * 4 + ["processing"] * 2 + ["rejected"] * 2
        )
        bank_names = ["HDFC Bank", "ICICI Bank", "Axis Bank", "SBI", "Kotak Mahindra Bank"]
        ifsc_codes = ["HDFC0000142", "ICIC0000811", "UTIB0000229", "SBIN0001194", "KKBK0000731"]
        demo_admin = cur.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        admin_uid = demo_admin["id"] if demo_admin else None
        for idx in range(20):
            req_ref = f"REQ-DEMO-{idx + 1:04d}"
            exists = cur.execute("SELECT id FROM payout_requests WHERE request_ref = ?", (req_ref,)).fetchone()
            if exists:
                continue
            ctr = demo_centers[idx % len(demo_centers)]
            cid = ctr["id"]
            st = status_cycle[idx]
            last4 = f"{4100 + idx}"
            acc_hash = hashlib.sha256(f"DEMO-{cid}-{last4}".encode()).hexdigest()
            b_ver = "pending" if idx >= 17 else "verified"
            cur.execute(
                """
                INSERT OR IGNORE INTO vendor_bank_accounts (
                    provider_id, account_holder_name, bank_name, account_number_last4,
                    account_number_masked, account_number_hash, ifsc_code, verification_status,
                    verification_note, verified_by_user_id, verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid, ctr["name"][:48], bank_names[idx % len(bank_names)], last4,
                    f"••••{last4}", acc_hash, ifsc_codes[idx % len(ifsc_codes)], b_ver,
                    "Demo bank verification" if b_ver == "verified" else "Awaiting admin check",
                    admin_uid if b_ver == "verified" else None, now_str if b_ver == "verified" else "", now_str, now_str,
                ),
            )

            online_rows = cur.execute(
                """
                SELECT id, gross_amount_paise, commission_amount_paise, net_shopkeeper_earnings_paise
                FROM commission_ledger
                WHERE provider_id = ? AND is_demo = 1 AND payment_mode = 'online_prepaid'
                  AND settlement_status = 'pending' AND payout_batch_id IS NULL
                LIMIT 6
                """,
                (cid,),
            ).fetchall()
            gross_p = sum(int(r["gross_amount_paise"]) for r in online_rows) or 120000
            comm_p = sum(int(r["commission_amount_paise"]) for r in online_rows) or 6000
            net_p = sum(int(r["net_shopkeeper_earnings_paise"]) for r in online_rows) or 114000
            dues_p = 0
            batch_id = None
            mode = "simulated" if idx % 3 == 0 else "manual_confirm"
            if st in ("approved", "processing", "settled"):
                bref = f"BATCH-DEMO-{idx + 1:04d}"
                utr = f"SIM-DEMO-{idx + 1:04d}" if (st == "settled" and mode == "simulated") else (f"UTR2026DEMO{idx + 1:03d}" if st == "settled" else "")
                rcpt = f"REC-DEMO-{idx + 1:04d}" if utr else ""
                cur.execute(
                    """
                    INSERT OR IGNORE INTO payout_batches (
                        batch_ref, provider_id, settlement_period, settlement_cycle,
                        completed_bookings_count, total_gross_paise, total_commission_paise,
                        outstanding_dues_adjusted_paise, net_settlement_paise, utr_reference,
                        settlement_status, settled_at, created_by_user_id, settled_by_user_id,
                        notes, settlement_channel, receipt_number, created_at, is_demo
                    ) VALUES (?, ?, 'Demo Settlement Cycle', 'weekly', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, 'Seeded isolated demo payout batch', ?, ?, ?, 1)
                    """,
                    (
                        bref, cid, max(1, len(online_rows)), gross_p, comm_p, net_p, utr, st,
                        now_str if st == "settled" else "", admin_uid, admin_uid if st == "settled" else None,
                        mode, rcpt, now_str,
                    ),
                )
                b_row = cur.execute("SELECT id FROM payout_batches WHERE batch_ref = ?", (bref,)).fetchone()
                batch_id = b_row["id"] if b_row else None
                if batch_id and online_rows:
                    l_st = "settled" if st == "settled" else "processing"
                    ids = [r["id"] for r in online_rows]
                    ph = ",".join("?" for _ in ids)
                    cur.execute(f"UPDATE commission_ledger SET payout_batch_id = ?, settlement_status = ? WHERE id IN ({ph})", [batch_id, l_st] + ids)

            cur.execute(
                """
                INSERT OR IGNORE INTO payout_requests (
                    request_ref, provider_id, requested_by_user_id,
                    requested_gross_paise, requested_commission_paise, requested_dues_adjusted_paise, requested_net_paise,
                    payout_mode, bank_account_note, status, payout_batch_id, admin_note,
                    reviewed_by_user_id, reviewed_at, approved_gross_paise, approved_commission_paise,
                    approved_net_paise, created_at, is_demo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    req_ref, cid, None, gross_p, comm_p, dues_p, net_p, mode,
                    f"Demo ••••{last4}", st, batch_id,
                    "Insufficient verified KYC docs for payout window." if st == "rejected" else ("Reviewed in demo workflow." if st != "pending" else ""),
                    admin_uid if st != "pending" else None, now_str if st != "pending" else "",
                    gross_p if st in ("approved", "processing", "settled") else 0,
                    comm_p if st in ("approved", "processing", "settled") else 0,
                    net_p if st in ("approved", "processing", "settled") else 0,
                    now_str,
                ),
            )

    # 5. Seed Demo Vendor Onboarding Applications (pending_review, under_review, approved, rejected, pending_agreement)
    demo_vor_cnt = cur.execute("SELECT COUNT(*) as c FROM vendor_onboarding_requests WHERE is_demo = 1").fetchone()["c"]
    if demo_vor_cnt < 6:
        sample_apps = [
            ("ONB-DEMO-101", "self_request", "Dr. Nandini Iyer", "nandini@apollocaredemo.in", "+91 98401 11220", "Apollo Care Hub Indiranagar", cats[0]["id"], "100ft Road, Indiranagar", "Karnataka", "Bengaluru", "Indiranagar", "560038", "Multi-specialty clinic & lab", "pending_review", "verified", "", now_str),
            ("ONB-DEMO-102", "self_request", "Raghavendra Rao", "raghav@kothrudstyledemo.in", "+91 98230 22331", "Velvet Scissors Salon Kothrud", cats[1 % len(cats)]["id"], "Paud Road, Kothrud", "Maharashtra", "Pune", "Kothrud", "411038", "Premium unisex salon", "under_review", "pending", "", now_str),
            ("ONB-DEMO-103", "self_request", "CA Deepika Shah", "deepika@navrangtaxdemo.in", "+91 98980 33442", "TaxWise CA Advisory", cats[3 % len(cats)]["id"], "CG Road, Navrangpura", "Gujarat", "Ahmedabad", "Navrangpura", "380009", "Tax & GST compliance desk", "pending_review", "verified", "", now_str),
            ("ONB-DEMO-104", "self_request", "Prakash Reddy", "prakash@tirupatiautodemo.in", "+91 98660 44553", "Balaji EV & Foam Care", cats[6 % len(cats)]["id"], "Air Bypass Road", "Andhra Pradesh", "Tirupati", "Air Bypass Road", "517501", "EV bay & ceramic car spa", "rejected", "flagged", "Uploaded shop registration document was blurry and missing GSTIN match.", now_str),
            ("ONB-DEMO-105", "admin_manual", "Sanjay Sen", "sanjay@saltlakefitdemo.in", "+91 98310 55664", "Stride Athletics Salt Lake", cats[4 % len(cats)]["id"], "Sector V, Salt Lake", "West Bengal", "Kolkata", "Salt Lake", "700091", "Personal athletic conditioning studio", "pending_agreement", "verified", "", now_str),
            ("ONB-DEMO-106", "self_request", "Lakshmi Narayanan", "lakshmi@tnagartutordemo.in", "+91 98410 66775", "MeritFirst Coaching Hub", cats[2 % len(cats)]["id"], "Usman Road, T. Nagar", "Tamil Nadu", "Chennai", "T. Nagar", "600017", "1-on-1 NEET & Board prep", "approved", "verified", "", now_str),
        ]
        docs_sample = json.dumps([
            {"doc": "Business Registration / Shop Act", "status": "Verified"},
            {"doc": "PAN & GST Certificate", "status": "Submitted"},
        ])
        for row in sample_apps:
            ref, src, aname, aem, aph, bname, cid_cat, addr, st_n, cty, area_n, pin, desc, v_stat, d_stat, rej_r, ts = row
            cur.execute(
                """
                INSERT OR IGNORE INTO vendor_onboarding_requests (
                    request_ref, request_source, applicant_name, applicant_email, applicant_phone,
                    business_name, category_id, address, state, city, area, pincode, description,
                    terms_accepted, terms_version, terms_accepted_at, status, document_status,
                    documents_json, rejection_reason, is_demo, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'v2.0-2026', ?, ?, ?, ?, ?, 1, ?)
                """,
                (ref, src, aname, aem, aph, bname, cid_cat, addr, st_n, cty, area_n, pin, desc, 0 if v_stat == "pending_agreement" else 1, "" if v_stat == "pending_agreement" else ts, v_stat, d_stat, docs_sample, rej_r, ts),
            )

    # 6. Seed Demo Support Tickets across Customers & Vendors (Open, In Review, Resolved)
    # Insert by stable email+topic key; a count gate would duplicate the set
    # on the second restart because the first pass creates fewer than 8 rows.
    if True:
        demo_tkts = [
            ("Customer Support Demo", "demo.cust001@slotnow.in", "QR check-in slow at Indiranagar clinic", "Scanned QR opened quickly but front desk asked for booking ref.", "Open", "customer", "Booking & QR", "Medium", "", ""),
            ("Partner Desk Demo", "shopkeeper@smartservice.io", "Need break window 13:00-14:00 synced", "Confirming whether lunch break slots hide immediately for customers.", "Resolved", "shopkeeper", "Schedule & Slots", "Low", "Break windows are live on /shopkeeper/slots and hide slots automatically.", "Verified with vendor dashboard schedule config."),
            ("Customer Support Demo", "demo.cust014@slotnow.in", "Refund timeline for cancelled online prepaid visit", "Cancelled 3 hours before slot; checking refund entry in Service Wallet.", "In Review", "customer", "Payments & Refunds", "High", "Refund entry verified in ledger and reflected in Service Wallet summary.", ""),
            ("Vendor Partner Demo", "partner.bengaluru0@demo.slotnow.in", "Update bank IFSC after branch merger", "Submitted updated masked bank account for admin re-verification.", "Open", "shopkeeper", "Payouts & Bank", "High", "", ""),
            ("Customer Support Demo", "demo.cust025@slotnow.in", "Rescheduled morning OPD slot confirmation", "Rescheduled from 09:30 to 11:00; received updated token number.", "Resolved", "customer", "Booking & QR", "Low", "Updated digital pass QR automatically serves the new slot.", "Customer confirmed receipt of new QR."),
            ("Vendor Partner Demo", "salon.owner@smartservice.io", "Package duration adjustment on Bridal Grooming", "Wanted to increase combo duration from 45m to 60m.", "Resolved", "shopkeeper", "Account Access", "Medium", "Updated cleanly inside Services & Pricing card editor.", "Closed after shopkeeper test."),
        ]
        for nm, em, subj, msg, tst, urole, cat_t, prio, resp, res_note in demo_tkts:
            if cur.execute(
                "SELECT id FROM support_tickets WHERE LOWER(email) = ? AND topic = ? AND COALESCE(is_demo, 0) = 1",
                (em.lower(), subj),
            ).fetchone():
                continue
            cur.execute(
                """
                INSERT INTO support_tickets (
                    name, email, topic, message, status, user_role, category, priority,
                    admin_response, resolution_note, updated_at, resolved_at, created_at, is_demo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (nm, em, subj, msg, tst, urole, cat_t, prio, resp, res_note, now_str if resp else "", now_str if tst == "Resolved" else "", now_str),
            )


def ensure_college_demo_data(conn):
    """Fill remaining college-demo modules idempotently (demo mode only).

    The broader demo seeders already create the pan-India catalogue, bookings,
    ledger rows, payouts, bank accounts, onboarding requests and support
    tickets. This final pass makes the Bengaluru story coherent for a college
    presentation: every Bengaluru dummy vendor gets a shopkeeper login and an
    agreement record, while favourites, reviews, notifications, audit entries
    and the less-common appointment statuses are populated. Every insert is
    guarded by a stable email/reference/title check, so restarting the app or
    a serverless cold start against an existing database does not duplicate
    rows. Nothing here runs unless ``init_db`` is in demo mode.
    """
    import hashlib

    cur = conn.cursor()
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    today = now.date()
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    centers = cur.execute(
        """
        SELECT * FROM service_centers
        WHERE city = 'Bengaluru'
        ORDER BY CASE WHEN id IN (3, 13) THEN 0 ELSE 1 END, id
        LIMIT 12
        """
    ).fetchall()
    if not centers:
        return

    owner_names = [
        "Ananya Deshmukh", "Vikram Rao", "Priya Menon", "Ayaan Khan",
        "Kavya Reddy", "Rahul Shetty", "Sneha Kulkarni", "Arjun Nair",
        "Divya Prasad", "Nikhil Verma", "Ishita Bose", "Manoj Kumar",
    ]
    owner_password_hash = None
    owner_ids = {}

    for idx, center in enumerate(centers):
        short_name = re.split(r"[·\-]", center["name"])[0].strip()
        words = [w for w in re.split(r"\s+", short_name) if w]
        # Short, stable evaluator-facing logins, e.g. owner.velvetedge@...
        # and owner.clarityca@...; other vendors use their first brand word.
        slug_words = words[:2] if words and words[0].lower() in {"velvet", "clarity"} else words[:1]
        slug = re.sub(r"[^a-z0-9]+", "", "".join(slug_words).lower()) or f"vendor{center['id']}"
        email = f"owner.{slug}@demo.slotnow.in"
        row = cur.execute(
            "SELECT id FROM users WHERE LOWER(email) = ?", (email,)
        ).fetchone()
        if row:
            owner_id = row["id"]
        else:
            if owner_password_hash is None:
                owner_password_hash = generate_password_hash("Shopkeeper@123")
            cur.execute(
                """
                INSERT INTO users (
                    full_name, email, phone, password_hash, role, city,
                    security_question, security_answer_hash, created_at,
                    account_status, is_demo
                ) VALUES (?, ?, ?, ?, 'shopkeeper', 'Bengaluru',
                          'What is your favorite city?', ?, ?, 'active', 1)
                """,
                (
                    owner_names[idx % len(owner_names)],
                    email,
                    f"+91 98860 {10000 + idx:05d}",
                    owner_password_hash,
                    generate_password_hash(secrets.token_urlsafe(24)),
                    now_str,
                ),
            )
            owner_id = cur.lastrowid
        owner_ids[center["id"]] = owner_id

        if not center["owner_user_id"]:
            cur.execute(
                "UPDATE service_centers SET owner_user_id = ? WHERE id = ? AND owner_user_id IS NULL",
                (owner_id, center["id"]),
            )
        cur.execute(
            """
            UPDATE service_centers
            SET terms_accepted = 1,
                terms_version = COALESCE(NULLIF(terms_version, ''), 'v2.0-2026'),
                terms_accepted_at = COALESCE(NULLIF(terms_accepted_at, ''), ?)
            WHERE id = ?
            """,
            (now_str, center["id"]),
        )

        agreement = cur.execute(
            """
            SELECT id FROM vendor_agreement_acceptances
            WHERE provider_id = ? AND user_id = ? AND agreement_version = 'college-demo-v1'
            """,
            (center["id"], owner_id),
        ).fetchone()
        if not agreement:
            if center["commission_type"] == "zero":
                commission_summary = "Zero commission (college demo)"
            elif center["commission_type"] == "fixed":
                commission_summary = f"Fixed ₹{center['commission_value_bp'] / 100:.2f} per completed booking (college demo)"
            else:
                commission_summary = f"{center['commission_value_bp'] / 100:.2f}% of completed booking value (college demo)"
            digest = hashlib.sha256(
                f"slotnow-college-demo:{center['id']}:{email}".encode("utf-8")
            ).hexdigest()
            cur.execute(
                """
                INSERT INTO vendor_agreement_acceptances (
                    provider_id, user_id, owner_name, business_name,
                    agreement_version, commission_summary, accepted_at,
                    ip_or_source, document_hash
                ) VALUES (?, ?, ?, ?, 'college-demo-v1', ?, ?, 'college_demo_seed', ?)
                """,
                (
                    center["id"], owner_id,
                    owner_names[idx % len(owner_names)], center["name"],
                    commission_summary, now_str, digest,
                ),
            )

        queue = cur.execute(
            "SELECT id FROM queue_records WHERE center_id = ?", (center["id"],)
        ).fetchone()
        if not queue:
            queue_length = idx % 5
            cur.execute(
                """
                INSERT INTO queue_records (
                    center_id, current_queue_length, ongoing_services,
                    tokens_completed_today, current_token_number,
                    queue_status, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    center["id"], queue_length, 1 if queue_length else 0,
                    8 + idx * 3, f"BLR-{101 + idx}",
                    "Busy" if queue_length >= 4 else "Normal" if queue_length >= 2 else "Low",
                    now_str,
                ),
            )

    main_customers = []
    for email in ("aarav@example.com", "meera@example.com", "rohan@example.com"):
        row = cur.execute(
            "SELECT * FROM users WHERE LOWER(email) = ?", (email,)
        ).fetchone()
        if row:
            main_customers.append(row)

    # Use the stable premium-demo customer series. Other demo.* accounts are
    # marked is_demo by a later migration pass, so a generic is_demo query
    # would return a different first page on restart and duplicate reviews.
    demo_customers = cur.execute(
        """
        SELECT * FROM users
        WHERE role = 'customer' AND LOWER(email) LIKE 'demo.cust%@slotnow.in'
        ORDER BY id LIMIT 40
        """
    ).fetchall()
    review_customers = demo_customers or main_customers

    # Favourites for the three named demo customers.
    for c_idx, customer in enumerate(main_customers):
        for offset in (0, 2, 5):
            center = centers[(c_idx + offset) % len(centers)]
            cur.execute(
                """
                INSERT OR IGNORE INTO customer_favorites (user_id, center_id, created_at)
                VALUES (?, ?, ?)
                """,
                (customer["id"], center["id"], now_str),
            )

    # Realistic dummy reviews, spread across the Bengaluru vendors.
    review_texts = [
        (5, "Booked from my phone and reached just before my token. The live queue estimate was accurate."),
        (5, "Clean place, polite staff and no confusion at the counter. The QR pass made check-in very easy."),
        (4, "Good service and fair pricing. There was a short wait, but SlotNow showed it before I left home."),
        (5, "This is exactly why I use SlotNow — I could plan my travel around the serving token."),
        (4, "The appointment started close to the promised time and the staff explained everything clearly."),
        (5, "Very smooth college-demo experience: booking, token, QR check-in and payment at the shop all worked."),
        (4, "Helpful team and a comfortable waiting area. I would book the morning slot again."),
        (5, "No standing in a long line. I arrived, showed the pass and was called within a few minutes."),
        (4, "Prices matched the app and the service quality was good for the amount paid."),
        (5, "The reminder and live wait time saved me from reaching too early. Recommended."),
        (3, "Service was fine, but the peak-hour queue moved slower than expected."),
        (5, "Friendly staff, transparent charges and a neat digital receipt after the visit."),
    ]
    if review_customers:
        for idx in range(24):
            center = centers[idx % len(centers)]
            customer = review_customers[idx % len(review_customers)]
            rating, comment = review_texts[idx % len(review_texts)]
            exists = cur.execute(
                """
                SELECT id FROM reviews
                WHERE user_id = ? AND center_id = ? AND comment = ?
                """,
                (customer["id"], center["id"], comment),
            ).fetchone()
            if not exists:
                created = (now - timedelta(days=idx % 14, hours=idx % 7)).strftime("%Y-%m-%d %H:%M:%S")
                cur.execute(
                    """
                    INSERT INTO reviews (user_id, center_id, rating, comment, created_at, is_demo)
                    VALUES (?, ?, ?, ?, ?, 1)
                    """,
                    (customer["id"], center["id"], rating, comment, created),
                )

    # Appointment statuses that the high-volume seed does not normally create.
    # Stable COL-DEMO references make this section restart-safe.
    def first_service(center_id):
        return cur.execute(
            """
            SELECT * FROM services
            WHERE center_id = ? AND COALESCE(is_active, 1) = 1
            ORDER BY CASE WHEN price > 0 THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (center_id,),
        ).fetchone()

    appointment_specs = [
        # ref, center index, customer index, date, time, status, wait, payment status
        ("COL-DEMO-001", 3, 0, today, "18:30", "Confirmed", 15, "pending"),
        ("COL-DEMO-002", 0, 1, today, "11:00", "In Progress", 0, "pending"),
        ("COL-DEMO-003", 1, 2, today, "12:00", "Checked In", 10, "pending"),
        ("COL-DEMO-004", 4, 0, tomorrow, "10:30", "Pending", 20, "pending"),
        ("COL-DEMO-005", 5, 1, tomorrow, "16:00", "Confirmed", 12, "pending"),
        ("COL-DEMO-006", 2, 2, yesterday, "10:00", "Completed", 0, "paid_at_shop"),
        ("COL-DEMO-007", 6, 0, yesterday, "13:30", "Cancelled", 0, "pending"),
        ("COL-DEMO-008", 7, 1, yesterday, "15:00", "No Show", 0, "pending"),
        ("COL-DEMO-009", 8, 2, today, "17:30", "Pending", 18, "pending"),
        ("COL-DEMO-010", 9, 0, tomorrow, "09:30", "Confirmed", 8, "pending"),
    ]
    if main_customers:
        for idx, spec in enumerate(appointment_specs):
            ref, center_idx, customer_idx, appt_date, appt_time, status, wait, pay_status = spec
            if cur.execute(
                "SELECT id FROM appointments WHERE booking_ref = ?", (ref,)
            ).fetchone():
                continue
            center = centers[center_idx % len(centers)]
            customer = main_customers[customer_idx % len(main_customers)]
            service = first_service(center["id"])
            if not service:
                continue
            gross_paise = int(round(float(service["price"] or 0) * 100))
            if center["commission_type"] == "zero":
                commission_paise = 0
                commission_label = "Zero (0%)"
            elif center["commission_type"] == "fixed":
                commission_paise = min(gross_paise, int(center["commission_value_bp"] or 0))
                commission_label = f"Fixed ₹{center['commission_value_bp'] / 100:.2f}"
            else:
                commission_paise = min(
                    gross_paise,
                    (gross_paise * int(center["commission_value_bp"] or 0) + 5000) // 10000,
                )
                commission_label = f"{center['commission_value_bp'] / 100:.2f}%"
            snapshot = json.dumps({
                "type": center["commission_type"],
                "value": int(center["commission_value_bp"] or 0),
                "label": commission_label,
                "gross_paise": gross_paise,
                "commission_paise": commission_paise,
                "net_paise": max(0, gross_paise - commission_paise),
                "college_demo": True,
            })
            start_dt = datetime.combine(appt_date, datetime.strptime(appt_time, "%H:%M").time())
            cur.execute(
                """
                INSERT INTO appointments (
                    booking_ref, token_number, qr_token, booking_mode, user_id,
                    center_id, service_id, customer_name, customer_email,
                    customer_phone, device_or_vehicle_info, appointment_date,
                    appointment_time, estimated_wait_mins, estimated_start_time,
                    status, notes, created_at, gross_amount_paise,
                    commission_type_snapshot, commission_value_snapshot,
                    commission_amount_snapshot_paise, net_shopkeeper_paise,
                    commission_snapshot_json, payment_mode, payment_status,
                    payment_reference, completed_at, is_demo
                ) VALUES (?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?, '',
                          ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pay_at_shop',
                          ?, '', ?, 1)
                """,
                (
                    ref, f"C-{101 + idx}", secrets.token_urlsafe(18),
                    customer["id"], center["id"], service["id"],
                    customer["full_name"], customer["email"], customer["phone"],
                    appt_date.isoformat(), appt_time, wait,
                    (start_dt + timedelta(minutes=wait)).strftime("%H:%M"),
                    status, "College demo booking with dummy data.", now_str,
                    gross_paise, center["commission_type"],
                    int(center["commission_value_bp"] or 0), commission_paise,
                    max(0, gross_paise - commission_paise), snapshot,
                    pay_status,
                    now_str if status == "Completed" else "",
                ),
            )

    # Completed college-demo bookings need their commission-ledger row in the
    # same seed pass; otherwise a later business-data backfill would add it on
    # restart and the first/second inventories would differ.
    completed_college = cur.execute(
        """
        SELECT a.*, s.name AS service_name
        FROM appointments a
        JOIN services s ON s.id = a.service_id
        LEFT JOIN commission_ledger cl ON cl.appointment_id = a.id
        WHERE a.booking_ref LIKE 'COL-DEMO-%'
          AND a.status = 'Completed'
          AND cl.id IS NULL
        """
    ).fetchall()
    for appt in completed_college:
        commission_paise = int(appt["commission_amount_snapshot_paise"] or 0)
        cur.execute(
            """
            INSERT OR IGNORE INTO commission_ledger (
                provider_id, appointment_id, booking_ref, token_number,
                service_name, payment_mode, gross_amount_paise,
                commission_snapshot, commission_amount_paise,
                net_shopkeeper_earnings_paise, settlement_status,
                completed_at, created_at, is_demo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                appt["center_id"], appt["id"], appt["booking_ref"],
                appt["token_number"], appt["service_name"],
                appt["payment_mode"], int(appt["gross_amount_paise"] or 0),
                appt["commission_snapshot_json"], commission_paise,
                int(appt["net_shopkeeper_paise"] or 0),
                "dues_outstanding" if appt["payment_mode"] == "pay_at_shop" and commission_paise > 0 else "pending",
                appt["completed_at"] or now_str, now_str,
            ),
        )

    # Notifications for each role. Titles are stable idempotency keys.
    admin = cur.execute(
        "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
    ).fetchone()
    first_center = centers[0]
    first_owner_id = owner_ids.get(first_center["id"])
    notification_specs = []
    if main_customers:
        notification_specs.extend([
            (main_customers[0]["id"], "customer", centers[3 % len(centers)]["id"],
             "Your SlotNow pass is ready",
             "College demo: your confirmed booking pass and QR code are ready in My Passes.",
             "success", "/appointments"),
            (main_customers[0]["id"], "customer", None,
             "Welcome to the SlotNow college demo",
             "All shops, bookings and payments shown here are dummy data for presentation.",
             "info", "/services"),
        ])
    if first_owner_id:
        notification_specs.append((
            first_owner_id, "shopkeeper", first_center["id"],
            "Today's live queue is active",
            "College demo: check the queue desk for checked-in and in-progress dummy bookings.",
            "info", "/shopkeeper/queue",
        ))
    if admin:
        notification_specs.extend([
            (admin["id"], "admin", None,
             "College demo data is loaded",
             "Dummy vendors, customers, bookings, payouts and support tickets are ready for evaluation.",
             "success", "/admin"),
            (admin["id"], "admin", None,
             "Vendor onboarding needs review",
             "College demo: pending dummy vendor applications are waiting in onboarding.",
             "warning", "/admin/onboarding"),
        ])
    for user_id, target_role, provider_id, title, message, level, link_url in notification_specs:
        exists = cur.execute(
            "SELECT id FROM notifications WHERE user_id = ? AND title = ?",
            (user_id, title),
        ).fetchone()
        if not exists:
            cur.execute(
                """
                INSERT INTO notifications (
                    user_id, target_role, provider_id, title, message,
                    level, link_url, is_read, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (user_id, target_role, provider_id, title, message, level, link_url, now_str),
            )

    # Settlement audit trail examples for the admin finance screens.
    if admin:
        audit_specs = [
            ("payout_batch", 1, first_center["id"], "college_demo_seeded",
             {"note": "Dummy settlement batch prepared for college evaluation."}),
            ("vendor", first_center["id"], first_center["id"], "college_demo_vendor_ready",
             {"note": "Dummy Bengaluru vendor, agreement and queue are ready."}),
            ("platform", 1, None, "college_demo_loaded",
             {"note": "All SlotNow modules contain clearly dummy college-demo data."}),
        ]
        for entity_type, entity_id, provider_id, action, details in audit_specs:
            exists = cur.execute(
                """
                SELECT id FROM settlement_audit_logs
                WHERE entity_type = ? AND entity_id = ? AND action = ?
                """,
                (entity_type, entity_id, action),
            ).fetchone()
            if not exists:
                cur.execute(
                    """
                    INSERT INTO settlement_audit_logs (
                        entity_type, entity_id, provider_id, actor_user_id,
                        actor_role, action, details_json, created_at
                    ) VALUES (?, ?, ?, ?, 'admin', ?, ?, ?)
                    """,
                    (
                        entity_type, entity_id, provider_id, admin["id"],
                        action, json.dumps(details), now_str,
                    ),
                )


def purge_demo_dataset(conn):
    """Safely purge synthetic demo records (is_demo=1) while preserving genuine users, bookings & ledger."""
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE;")
    try:
        cur.execute("DELETE FROM commission_ledger WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM payout_requests WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM payout_batches WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM appointments WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM support_tickets WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM vendor_onboarding_requests WHERE COALESCE(is_demo, 0) = 1")
        cur.execute("DELETE FROM reviews WHERE COALESCE(is_demo, 0) = 1")
        cur.execute(
            """
            DELETE FROM customer_favorites
            WHERE center_id IN (
                SELECT id FROM service_centers WHERE COALESCE(is_demo_location, 0) = 1
            )
            """
        )
        cur.execute(
            """
            DELETE FROM notifications
            WHERE title IN (
                'Your SlotNow pass is ready',
                'Welcome to the SlotNow college demo',
                'Today''s live queue is active',
                'College demo data is loaded',
                'Vendor onboarding needs review'
            )
            """
        )
        cur.execute(
            "DELETE FROM vendor_agreement_acceptances WHERE agreement_version = 'college-demo-v1'"
        )
        cur.execute(
            "DELETE FROM settlement_audit_logs WHERE action LIKE 'college_demo%'"
        )
        cur.execute(
            """
            UPDATE service_centers SET owner_user_id = NULL
            WHERE owner_user_id IN (
                SELECT id FROM users WHERE COALESCE(is_demo, 0) = 1
            )
            """
        )
        cur.execute("DELETE FROM users WHERE COALESCE(is_demo, 0) = 1")
        conn.commit()
        return {"purged": True}
    except Exception:
        conn.rollback()
        raise


# ==============================================================================
# OPERATING HOURS & DYNAMIC SLOT GENERATION
# ==============================================================================

def get_center_operating_hours_for_date(hours_rows, date_str, center_row=None):
    """Determine open/close window, holiday/blocked status, and operating day range for YYYY-MM-DD."""
    if center_row:
        blocked = _safe_json_list(center_row.get("blocked_dates_json") if isinstance(center_row, dict) else center_row["blocked_dates_json"] if "blocked_dates_json" in center_row.keys() else "[]")
        for b in blocked:
            b_date = b.get("date") if isinstance(b, dict) else str(b or "").strip()
            if b_date == date_str:
                return {
                    "is_closed": True,
                    "open_time": "09:00",
                    "close_time": "19:00",
                    "day_range": "Blocked Date",
                    "closed_reason": "Blocked by provider",
                }
        holidays = _safe_json_list(center_row.get("holidays_json") if isinstance(center_row, dict) else center_row["holidays_json"] if "holidays_json" in center_row.keys() else "[]")
        for h in holidays:
            if isinstance(h, dict):
                h_date = str(h.get("date") or "").strip()
                h_label = str(h.get("label") or "Holiday").strip()
            else:
                h_date = str(h or "").strip()
                h_label = "Holiday"
            if h_date == date_str:
                return {
                    "is_closed": True,
                    "open_time": "09:00",
                    "close_time": "19:00",
                    "day_range": "Holiday",
                    "closed_reason": f"Closed ({h_label})",
                }

    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        weekday = dt.weekday()
    except ValueError:
        weekday = datetime.now().weekday()

    matched = None
    for row in hours_rows:
        dr = (row["day_range"] or "").lower()
        if weekday == 6 and "sun" in dr:
            matched = row
            break
        if weekday == 5 and ("sat" in dr or "monday - saturday" in dr):
            matched = row
            break
        if weekday < 5 and ("mon" in dr or "weekday" in dr or "daily" in dr):
            matched = row
            break

    if not matched and hours_rows:
        matched = hours_rows[0]

    if not matched:
        return {"is_closed": False, "open_time": "09:00", "close_time": "19:00", "day_range": "Daily", "closed_reason": ""}

    is_closed_flag = bool(matched["is_closed"])
    return {
        "is_closed": is_closed_flag,
        "open_time": matched["open_time"] or "09:00",
        "close_time": matched["close_time"] or "19:00",
        "day_range": matched["day_range"],
        "closed_reason": f"Closed on {matched['day_range']}" if is_closed_flag else "",
    }


def generate_slots_for_hours(open_time, close_time, is_closed=False, avg_duration_mins=30):
    """Build valid 30-minute appointment slots strictly bounded by vendor operating hours & service duration."""
    if is_closed:
        return []
    open_m = _parse_hhmm(open_time)
    close_m = _parse_hhmm(close_time)
    if open_m is None or close_m is None or close_m <= open_m + 30:
        return list(Config.DEFAULT_TIME_SLOTS)

    req_tail = max(30, int(avg_duration_mins or 30))
    std_tail = 60 if (close_m - open_m) >= 120 else 30
    last_start = close_m - max(std_tail, req_tail)
    if last_start < open_m:
        last_start = close_m - min(req_tail, close_m - open_m)
    slots = []
    cur_m = open_m
    while cur_m <= last_start and len(slots) < 32:
        slots.append(_format_hhmm(cur_m))
        cur_m += 30
    return slots


def is_center_open_now(hours_rows, center_row=None):
    """Check if the provider is currently open right now."""
    now = datetime.now()
    today_info = get_center_operating_hours_for_date(hours_rows, now.strftime("%Y-%m-%d"), center_row=center_row)
    if today_info["is_closed"]:
        return False, today_info
    now_m = now.hour * 60 + now.minute
    open_m = _parse_hhmm(today_info["open_time"]) or 540
    close_m = _parse_hhmm(today_info["close_time"]) or 1140
    return (open_m <= now_m < close_m), today_info


# ==============================================================================
# DETERMINISTIC RULE-BASED WAITING TIME & SMART APPOINTMENT ENGINE
# ==============================================================================

def compute_wait_formula(
    avg_duration,
    queue_length,
    ongoing_services,
    available_staff,
    slot_bookings=0,
    overlap_bookings=0,
    category_buffer=5,
    date_to_check=None,
    target_time=None,
    today_str=None,
):
    """Pure deterministic rule-based waiting-time calculation engine."""
    avg_duration = max(5, int(avg_duration or 30))
    queue_length = max(0, int(queue_length or 0))
    ongoing_services = max(0, int(ongoing_services or 0))
    available_staff = max(1, int(available_staff or 1))
    slot_bookings = max(0, int(slot_bookings or 0))
    overlap_bookings = max(0, int(overlap_bookings or 0))
    category_buffer = max(0, int(category_buffer or 0))

    today_str = today_str or datetime.now().strftime("%Y-%m-%d")
    date_to_check = date_to_check or today_str

    if date_to_check == today_str and not target_time:
        customers_ahead = queue_length + max(0, ongoing_services - available_staff)
        queue_load_mins = round((queue_length * avg_duration) / float(available_staff), 1)
        ongoing_load_mins = round((ongoing_services * (avg_duration * 0.45)) / float(available_staff), 1)
        slot_load_mins = round((slot_bookings * 4.0) / float(available_staff), 1)
        buffer_mins = float(category_buffer)
        formula_mode = "Live Walk-In Telemetry"
    else:
        hour = int(target_time.split(":")[0]) if target_time and ":" in target_time else 11
        if hour in (9, 14, 15):
            pressure_factor = 0.30
        elif hour in (10, 16):
            pressure_factor = 0.52
        elif hour in (11, 12, 17, 18):
            pressure_factor = 0.82
        else:
            pressure_factor = 0.62

        hourly_queue_pressure = max(0, int(round(queue_length * pressure_factor)))
        if date_to_check != today_str:
            hourly_queue_pressure = max(0, hourly_queue_pressure - 1)

        effective_slot_load = slot_bookings + (overlap_bookings * 0.60)
        customers_ahead = hourly_queue_pressure + slot_bookings
        queue_load_mins = round((hourly_queue_pressure * (avg_duration * 0.60)) / float(available_staff), 1)
        slot_load_mins = round((effective_slot_load * avg_duration) / float(available_staff), 1)
        ongoing_load_mins = round(((ongoing_services * 3.0) if date_to_check == today_str else 0.0) / float(available_staff), 1)
        buffer_mins = float(category_buffer)
        formula_mode = f"Scheduled Slot ({target_time or 'Day Avg'})"

    raw_wait = queue_load_mins + ongoing_load_mins + slot_load_mins + buffer_mins
    estimated_wait_mins = max(5, int(round(raw_wait)))

    load_ratio = (customers_ahead + ongoing_services) / float(available_staff)
    if load_ratio <= 1.0 and estimated_wait_mins <= 16:
        computed_status = "Low"
    elif load_ratio <= 2.2 and estimated_wait_mins <= 32:
        computed_status = "Normal"
    elif load_ratio <= 3.5 and estimated_wait_mins <= 52:
        computed_status = "Busy"
    else:
        computed_status = "Peak"

    margin = max(2, int(round(estimated_wait_mins * 0.15)))
    wait_min_bound = max(3, estimated_wait_mins - margin)
    wait_max_bound = estimated_wait_mins + margin

    if target_time and ":" in target_time:
        try:
            base_dt = datetime.strptime(f"{date_to_check} {target_time}", "%Y-%m-%d %H:%M")
        except ValueError:
            base_dt = datetime.now()
    else:
        base_dt = datetime.now()

    est_start_dt = base_dt + timedelta(minutes=estimated_wait_mins)
    est_completion_dt = est_start_dt + timedelta(minutes=avg_duration)

    return {
        "estimated_wait_mins": estimated_wait_mins,
        "estimated_range": f"{wait_min_bound}–{wait_max_bound} min",
        "customers_ahead": customers_ahead,
        "queue_status": computed_status,
        "estimated_start_time": est_start_dt.strftime("%H:%M"),
        "estimated_completion_time": est_completion_dt.strftime("%H:%M"),
        "breakdown": {
            "mode": formula_mode,
            "queue_load_mins": queue_load_mins,
            "ongoing_load_mins": ongoing_load_mins,
            "slot_load_mins": slot_load_mins,
            "buffer_mins": buffer_mins,
            "overlap_bookings": overlap_bookings,
            "available_staff": available_staff,
            "avg_duration_mins": avg_duration,
        },
    }


def _fetch_center_context(conn, center_id, service_id=None, date_str=None):
    """Fetch center, queue, staff, target service, operating hours, and day bookings."""
    cur = conn.cursor()
    center = cur.execute(
        """
        SELECT sc.*, cat.name as category_name, cat.name_hi as category_name_hi,
               cat.slug as category_slug, cat.icon as category_icon,
               cat.accent_color, cat.base_buffer_mins
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        WHERE sc.id = ?
        """,
        (center_id,),
    ).fetchone()
    if not center:
        return None

    queue = cur.execute("SELECT * FROM queue_records WHERE center_id = ?", (center_id,)).fetchone()
    staff_row = cur.execute(
        "SELECT COUNT(*) as total_staff, SUM(CASE WHEN is_available = 1 THEN 1 ELSE 0 END) as available_staff FROM staff WHERE center_id = ?",
        (center_id,),
    ).fetchone()

    svc = None
    if service_id:
        svc = cur.execute(
            "SELECT * FROM services WHERE id = ? AND center_id = ? AND is_active = 1",
            (service_id, center_id),
        ).fetchone()

    if not svc:
        svc_avg_row = cur.execute(
            "SELECT AVG(avg_duration_mins) as avg_dur FROM services WHERE center_id = ? AND is_active = 1",
            (center_id,),
        ).fetchone()
        def_dur = int(center["default_slot_duration_mins"] or 30) if "default_slot_duration_mins" in center.keys() else 30
        avg_duration = int(round(svc_avg_row["avg_dur"] or def_dur))
        service_name = "Standard Service"
        selected_service_id = None
        service_capacity_override = 0
    else:
        avg_duration = int(svc["avg_duration_mins"])
        service_name = svc["name"]
        selected_service_id = svc["id"]
        service_capacity_override = int(svc["slot_capacity_override"] or 0) if "slot_capacity_override" in svc.keys() else 0

    hours_rows = [
        dict(r)
        for r in cur.execute(
            "SELECT * FROM operating_hours WHERE center_id = ? ORDER BY id ASC",
            (center_id,),
        ).fetchall()
    ]

    date_to_check = date_str or datetime.now().strftime("%Y-%m-%d")
    day_bookings = cur.execute(
        """
        SELECT a.appointment_time, COALESCE(s.avg_duration_mins, 30) as duration_mins
        FROM appointments a
        LEFT JOIN services s ON a.service_id = s.id
        WHERE a.center_id = ? AND a.appointment_date = ?
          AND a.status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
        """,
        (center_id, date_to_check),
    ).fetchall()

    total_staff_cnt = int(staff_row["total_staff"] or 0) if staff_row else 0
    raw_avail_cnt = int(staff_row["available_staff"] or 0) if staff_row else 0
    zero_staff_available = total_staff_cnt > 0 and raw_avail_cnt <= 0

    return {
        "center": dict(center),
        "queue": dict(queue) if queue else {},
        "available_staff": max(1, raw_avail_cnt if raw_avail_cnt > 0 else (1 if total_staff_cnt == 0 else 1)),
        "active_staff_count": raw_avail_cnt,
        "total_staff": max(1, total_staff_cnt),
        "zero_staff_available": zero_staff_available,
        "avg_duration": avg_duration,
        "service_name": service_name,
        "service_id": selected_service_id,
        "service_capacity_override": service_capacity_override,
        "hours_rows": hours_rows,
        "day_bookings": [dict(b) for b in day_bookings],
        "date_to_check": date_to_check,
    }


def _count_slot_and_overlap_bookings(day_bookings, target_time, avg_duration_mins=30):
    """Count direct bookings at target_time and overlapping active bookings across slots."""
    target_m = _parse_hhmm(target_time)
    if target_m is None:
        return len(day_bookings), 0

    req_dur = max(15, int(avg_duration_mins or 30))
    target_end = target_m + req_dur
    direct = 0
    overlap = 0
    for b in day_bookings:
        b_time = b["appointment_time"]
        if b_time == target_time:
            direct += 1
        else:
            b_m = _parse_hhmm(b_time)
            dur = max(15, int(b["duration_mins"] or 30))
            if b_m is not None and (b_m < target_end and target_m < (b_m + dur)):
                overlap += 1
    return direct, overlap


def calculate_waiting_time(conn, center_id, service_id=None, target_date=None, target_time=None):
    """Calculate transparent rule-based waiting time metrics for a provider/service/slot."""
    ctx = _fetch_center_context(conn, center_id, service_id, target_date)
    if not ctx:
        return None

    center = ctx["center"]
    queue = ctx["queue"]
    queue_length = int(queue.get("current_queue_length", 0))
    ongoing_services = int(queue.get("ongoing_services", 0))
    category_buffer = int(center.get("base_buffer_mins", 5))
    today_str = datetime.now().strftime("%Y-%m-%d")

    if target_time:
        slot_bookings, overlap_bookings = _count_slot_and_overlap_bookings(ctx["day_bookings"], target_time)
    else:
        slot_bookings = len(ctx["day_bookings"])
        overlap_bookings = 0

    formula_out = compute_wait_formula(
        avg_duration=ctx["avg_duration"],
        queue_length=queue_length,
        ongoing_services=ongoing_services,
        available_staff=ctx["available_staff"],
        slot_bookings=slot_bookings,
        overlap_bookings=overlap_bookings,
        category_buffer=category_buffer,
        date_to_check=ctx["date_to_check"],
        target_time=target_time,
        today_str=today_str,
    )

    walkin_out = compute_wait_formula(
        avg_duration=ctx["avg_duration"],
        queue_length=queue_length,
        ongoing_services=ongoing_services,
        available_staff=ctx["available_staff"],
        slot_bookings=len(ctx["day_bookings"]),
        overlap_bookings=0,
        category_buffer=category_buffer,
        date_to_check=today_str,
        target_time=None,
        today_str=today_str,
    )

    open_now, today_hours = is_center_open_now(ctx["hours_rows"], center_row=center)
    if (center.get("vendor_status") or "active") != "active" or ctx.get("zero_staff_available"):
        open_now = False

    return {
        "center_id": center_id,
        "center_name": center["name"],
        "category_name": center["category_name"],
        "category_slug": center["category_slug"],
        "service_id": ctx["service_id"],
        "service_name": ctx["service_name"],
        "avg_duration_mins": ctx["avg_duration"],
        "current_queue_length": queue_length,
        "ongoing_services": ongoing_services,
        "available_staff": ctx["available_staff"],
        "total_staff": ctx["total_staff"],
        "existing_appointments_count": slot_bookings,
        "category_buffer_mins": category_buffer,
        "customers_ahead": formula_out["customers_ahead"],
        "estimated_wait_mins": formula_out["estimated_wait_mins"],
        "estimated_range": formula_out["estimated_range"],
        "walkin_wait_mins": walkin_out["estimated_wait_mins"],
        "time_saved_vs_walkin": max(0, walkin_out["estimated_wait_mins"] - formula_out["estimated_wait_mins"]),
        "queue_status": formula_out["queue_status"],
        "current_token_number": queue.get("current_token_number", "SN-101"),
        "tokens_completed_today": int(queue.get("tokens_completed_today", 0)),
        "estimated_start_time": formula_out["estimated_start_time"],
        "estimated_completion_time": formula_out["estimated_completion_time"],
        "breakdown": formula_out["breakdown"],
        "is_open_now": open_now,
        "today_hours": today_hours,
        "is_estimate_disclaimer": "Waiting-time values are deterministic rule-based estimates computed from queue length, service duration, available staff, ongoing jobs, and slot capacity.",
    }


def get_smart_slot_recommendations(conn, center_id, service_id=None, target_date=None):
    """Evaluate all operating-hour time slots on target_date using capacity, overlaps & elapsed guards."""
    ctx = _fetch_center_context(conn, center_id, service_id, target_date)
    if not ctx:
        return {
            "center_id": center_id,
            "date": target_date or datetime.now().strftime("%Y-%m-%d"),
            "is_closed": False,
            "operating_hours": {},
            "available_staff_capacity_per_slot": 1,
            "all_slots": [],
            "recommended_slots": [],
        }

    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    date_str = ctx["date_to_check"]
    now_mins = now.hour * 60 + now.minute

    center_row = ctx["center"]
    vendor_status = (center_row.get("vendor_status") or "active").lower()
    if vendor_status != "active":
        return {
            "center_id": center_id,
            "date": date_str,
            "is_closed": True,
            "closed_reason": f"Provider status is {vendor_status}",
            "operating_hours": {"is_closed": True, "open_time": "09:00", "close_time": "19:00", "day_range": "Paused", "closed_reason": f"Provider status is {vendor_status}"},
            "walkin_wait_mins": 0,
            "available_staff_capacity_per_slot": 0,
            "peak_hours": [],
            "all_slots": [],
            "recommended_slots": [],
        }

    hours_for_day = get_center_operating_hours_for_date(ctx["hours_rows"], date_str, center_row=center_row)
    slot_times = generate_slots_for_hours(
        hours_for_day["open_time"],
        hours_for_day["close_time"],
        hours_for_day["is_closed"],
        avg_duration_mins=ctx["avg_duration"],
    )

    queue = ctx["queue"]
    queue_length = int(queue.get("current_queue_length", 0))
    ongoing_services = int(queue.get("ongoing_services", 0))
    category_buffer = int(center_row.get("base_buffer_mins", 5))
    available_staff = ctx["available_staff"]
    slot_capacity_cfg = int(ctx.get("service_capacity_override") or center_row.get("slot_capacity") or 0)
    effective_capacity = 0 if ctx.get("zero_staff_available") else (slot_capacity_cfg if slot_capacity_cfg > 0 else available_staff)
    peak_hours = _safe_json_list(center_row.get("peak_hours_json"), default=["11:00", "12:00", "17:00", "18:00"])
    break_windows_raw = _safe_json_list(center_row.get("break_windows_json"), default=[])
    break_ranges = _parse_break_windows(break_windows_raw)

    walkin_ref = compute_wait_formula(
        avg_duration=ctx["avg_duration"],
        queue_length=queue_length,
        ongoing_services=ongoing_services,
        available_staff=max(1, effective_capacity or available_staff),
        slot_bookings=len(ctx["day_bookings"]),
        overlap_bookings=0,
        category_buffer=category_buffer,
        date_to_check=today_str,
        target_time=None,
        today_str=today_str,
    )
    walkin_wait = walkin_ref["estimated_wait_mins"]

    all_slots = []
    for slot_time in slot_times:
        slot_m = _parse_hhmm(slot_time) or 0
        is_past = (date_str < today_str) or (date_str == today_str and slot_m < now_mins)

        direct_bookings, overlap_bookings = _count_slot_and_overlap_bookings(
            ctx["day_bookings"], slot_time, avg_duration_mins=ctx["avg_duration"]
        )
        occupied = direct_bookings + overlap_bookings
        remaining_capacity = max(0, effective_capacity - occupied)
        is_break = _is_break_slot(slot_m, break_ranges)
        is_available = (not is_past) and (not is_break) and (remaining_capacity > 0)
        is_peak = _is_peak_slot(slot_time, peak_hours)

        formula_out = compute_wait_formula(
            avg_duration=ctx["avg_duration"],
            queue_length=queue_length,
            ongoing_services=ongoing_services,
            available_staff=max(1, effective_capacity or available_staff),
            slot_bookings=direct_bookings,
            overlap_bookings=overlap_bookings,
            category_buffer=category_buffer + (5 if is_peak else 0),
            date_to_check=date_str,
            target_time=slot_time,
            today_str=today_str,
        )
        expected_wait = formula_out["estimated_wait_mins"]
        time_saved = max(0, walkin_wait - expected_wait)

        if is_break:
            crowd_level = "Break"
        elif is_past:
            crowd_level = "Elapsed"
        elif remaining_capacity <= 0:
            crowd_level = "Full"
        elif is_peak:
            crowd_level = "Peak Hour"
        elif expected_wait <= 15 and occupied == 0:
            crowd_level = "Least Crowded"
        elif expected_wait <= 25:
            crowd_level = "Moderate"
        else:
            crowd_level = "High Demand"

        hour_val = slot_m // 60
        period = "Morning" if hour_val < 12 else ("Afternoon" if hour_val < 16 else "Evening")

        all_slots.append(
            {
                "time": slot_time,
                "period": period,
                "is_past": is_past,
                "is_break": is_break,
                "is_available": is_available,
                "is_peak": is_peak,
                "bookings_in_slot": direct_bookings,
                "overlap_bookings": overlap_bookings,
                "max_capacity": effective_capacity,
                "remaining_capacity": remaining_capacity,
                "expected_wait_mins": expected_wait,
                "estimated_range": formula_out["estimated_range"],
                "time_saved_vs_walkin": time_saved,
                "estimated_start_time": formula_out["estimated_start_time"],
                "estimated_completion_time": formula_out["estimated_completion_time"],
                "crowd_level": crowd_level,
                "is_recommended": False,
                "recommendation_reason": "",
            }
        )

    available_candidates = [s for s in all_slots if s["is_available"]]
    available_candidates.sort(
        key=lambda x: (1 if x["is_peak"] else 0, x["expected_wait_mins"], x["bookings_in_slot"] + x["overlap_bookings"], x["time"])
    )

    recommended_times = {s["time"] for s in available_candidates[:4]}
    for s in all_slots:
        if s["time"] in recommended_times:
            s["is_recommended"] = True
            saved_txt = f" • Save ~{s['time_saved_vs_walkin']}m vs walk-in" if s["time_saved_vs_walkin"] >= 3 else ""
            peak_note = " (Peak)" if s["is_peak"] else " • Off-peak"
            if s["bookings_in_slot"] == 0 and s["overlap_bookings"] == 0:
                s["recommendation_reason"] = f"Open bays ({s['remaining_capacity']}/{s['max_capacity']}){peak_note}{saved_txt}"
            else:
                s["recommendation_reason"] = f"Low queue ({s['remaining_capacity']}/{s['max_capacity']} open){peak_note}{saved_txt}"

    recommended_slots = [s for s in all_slots if s["is_recommended"]]
    recommended_slots.sort(key=lambda x: (1 if x["is_peak"] else 0, x["expected_wait_mins"], x["time"]))

    closed_reason = hours_for_day.get("closed_reason", "")
    if not closed_reason and ctx.get("zero_staff_available"):
        closed_reason = "All staff currently marked unavailable"

    return {
        "center_id": center_id,
        "date": date_str,
        "is_closed": bool(hours_for_day["is_closed"] or ctx.get("zero_staff_available")),
        "closed_reason": closed_reason,
        "operating_hours": hours_for_day,
        "walkin_wait_mins": walkin_wait,
        "available_staff_capacity_per_slot": effective_capacity,
        "peak_hours": peak_hours,
        "break_windows": break_windows_raw,
        "all_slots": all_slots,
        "recommended_slots": recommended_slots,
    }


def _recompute_center_queue_status(conn, center_id):
    """Sync queue_records.queue_status label based on current rule-based calculation."""
    wait_metrics = calculate_waiting_time(conn, center_id)
    if not wait_metrics:
        return
    conn.execute(
        "UPDATE queue_records SET queue_status = ?, last_updated = ? WHERE center_id = ?",
        (wait_metrics["queue_status"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"), center_id),
    )


def sync_queue_on_status_change(conn, apt_row, old_status, new_status):
    """Synchronize queue_records and staff active_load when an appointment changes status."""
    if not apt_row or old_status == new_status:
        return

    cur = conn.cursor()
    center_id = apt_row["center_id"]
    staff_id = apt_row["staff_id"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    q = cur.execute("SELECT * FROM queue_records WHERE center_id = ?", (center_id,)).fetchone()
    if not q:
        return

    q_len = int(q["current_queue_length"])
    ongoing = int(q["ongoing_services"])
    completed = int(q["tokens_completed_today"])
    cur_token = q["current_token_number"]

    if old_status == "Checked In":
        q_len = max(0, q_len - 1)
    elif old_status == "In Progress":
        ongoing = max(0, ongoing - 1)
        if staff_id:
            cur.execute("UPDATE staff SET active_load = MAX(0, active_load - 1) WHERE id = ?", (staff_id,))

    if new_status == "Checked In":
        q_len += 1
    elif new_status == "In Progress":
        ongoing += 1
        if apt_row["token_number"]:
            cur_token = apt_row["token_number"]
        if staff_id:
            cur.execute("UPDATE staff SET active_load = active_load + 1 WHERE id = ?", (staff_id,))
    elif new_status == "Completed":
        completed += 1

    cur.execute(
        """
        UPDATE queue_records
        SET current_queue_length = ?, ongoing_services = ?,
            tokens_completed_today = ?, current_token_number = ?, last_updated = ?
        WHERE center_id = ?
        """,
        (q_len, ongoing, completed, cur_token, now_str, center_id),
    )
    _recompute_center_queue_status(conn, center_id)


def regenerate_appointment_qr_tokens(conn, appointment_id=None):
    """Rotate cryptographic qr_token for one appointment or all existing appointments."""
    cur = conn.cursor()
    if appointment_id is not None:
        tok = secrets.token_urlsafe(9)
        cur.execute("UPDATE appointments SET qr_token = ? WHERE id = ?", (tok, int(appointment_id)))
        return 1 if cur.rowcount else 0
    rows = cur.execute("SELECT id FROM appointments").fetchall()
    cur.executemany(
        "UPDATE appointments SET qr_token = ? WHERE id = ?",
        [(secrets.token_urlsafe(9), r["id"]) for r in rows],
    )
    return len(rows)

