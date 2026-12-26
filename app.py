import csv
from datetime import datetime, timedelta
from functools import wraps
import hashlib
import hmac
import io
import json
import math
import os
import random
import re
import secrets
import socket
import smtplib
import time
from email.message import EmailMessage
import string
import urllib.parse
import urllib.request
from flask import (
    Flask,
    Response,
    abort,
    flash,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from config import Config
from database import (
    CATEGORY_STOCK_IMAGES,
    _count_slot_and_overlap_bookings,
    _extract_token_parts,
    _is_break_slot,
    _is_peak_slot,
    _parse_break_windows,
    _parse_hhmm,
    _recompute_center_queue_status,
    _safe_json_list,
    calculate_waiting_time,
    compute_wait_formula,
    ensure_premium_demo_dataset,
    generate_next_token,
    generate_slots_for_hours,
    get_center_operating_hours_for_date,
    get_db_connection,
    get_platform_settings_dict,
    get_smart_slot_recommendations,
    init_db,
    is_center_open_now,
    purge_demo_dataset,
    regenerate_appointment_qr_tokens,
    sync_queue_on_status_change,
    update_platform_settings,
)
from finance import (
    VALID_SETTLEMENT_MODES,
    add_notification,
    approve_payout_request_to_batch,
    confirm_payout_batch_settlement,
    create_payout_batch,
    create_vendor_payout_request,
    fail_payout_batch,
    format_inr,
    get_admin_finance_overview,
    get_provider_financial_summary,
    get_settlement_receipt_data,
    get_vendor_bank_account,
    get_vendor_permitted_modes,
    is_simulated_payout_ref,
    log_financial_audit,
    mark_payout_batch_processing,
    reject_payout_request,
    sanitize_csv_cell,
    snapshot_booking_commission,
    transition_appointment_status_with_ledger,
    update_vendor_settlement_modes,
    upsert_vendor_bank_account,
    validate_and_update_commission_rule,
    verify_vendor_bank_account,
)
from qr_utils import (
    attach_token_qr,
    build_mobile_qr_url,
    build_token_qr_payload,
    extract_qr_url_params,
    is_local_url,
    parse_token_lookup_query,
    render_qr_svg,
    verify_signed_pass_key,
)

app = Flask(__name__)
app.config.from_object(Config)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
app.config.setdefault("CSRF_ENABLED", True)
app.jinja_env.filters["inr"] = format_inr


def _resolve_public_base_url(conn=None):
    """Resolve external public base URL for mobile QR verification (Settings -> Env -> Proxy Forwarded -> Request Host)."""
    configured = ""
    try:
        if conn is not None:
            ps = get_platform_settings_dict(conn)
            configured = (ps.get("public_app_url") or "").strip().rstrip("/")
    except Exception:
        configured = ""
    if not configured:
        configured = (app.config.get("PUBLIC_APP_URL") or "").strip().rstrip("/")

    proxy_base = ""
    if has_request_context():
        xf_host = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
        xf_proto = (request.headers.get("X-Forwarded-Proto") or "https").split(",")[0].strip().lower()
        raw_host = xf_host or (request.host or "").strip()
        if raw_host and not is_local_url(raw_host):
            scheme = "https" if (xf_host or xf_proto == "https" or any(t in raw_host.lower() for t in ("ngrok", "trycloudflare", "onrender", "railway", "herokuapp"))) else (request.scheme or "http")
            proxy_base = f"{scheme}://{raw_host}".rstrip("/")

    # Never emit localhost / 127.0.0.1 in a QR when the app is accessed via a public host or proxy tunnel
    if configured and (configured.startswith("http://") or configured.startswith("https://")):
        if is_local_url(configured) and proxy_base:
            return proxy_base
        return configured
    if proxy_base:
        return proxy_base
    if has_request_context():
        return request.host_url.rstrip("/")
    return ""


@app.template_filter("token_qr")
def _jinja_token_qr(pass_obj, size=104):
    """Render a deterministic mobile-camera-scannable SVG QR code encoding a signed verification URL."""
    if not pass_obj:
        return ""
    is_dict = isinstance(pass_obj, dict)
    booking_ref = pass_obj.get("booking_ref") if is_dict else getattr(pass_obj, "booking_ref", "")
    token_num = pass_obj.get("token_number") if is_dict else getattr(pass_obj, "token_number", "")
    center_id = pass_obj.get("center_id") if is_dict else getattr(pass_obj, "center_id", "")
    qr_token = (pass_obj.get("qr_token") if is_dict else getattr(pass_obj, "qr_token", "")) or ""
    apt_id = pass_obj.get("id") if is_dict else getattr(pass_obj, "id", None)
    base_url = ""
    conn = None
    try:
        conn = get_db_connection()
        base_url = _resolve_public_base_url(conn)
        if not qr_token and apt_id:
            row = conn.execute("SELECT qr_token FROM appointments WHERE id = ?", (apt_id,)).fetchone()
            if row:
                qr_token = row["qr_token"] or ""
    except Exception:
        base_url = request.host_url.rstrip("/") if has_request_context() else ""
    finally:
        if conn is not None:
            conn.close()
    qr_target = build_mobile_qr_url(
        booking_ref or f"APT-{apt_id or ''}",
        token_num or booking_ref,
        center_id,
        base_url=base_url,
        qr_token=qr_token,
        secret_key=app.config.get("SECRET_KEY", ""),
    )
    return render_qr_svg(qr_target, size_px=int(size))

with app.app_context():
    init_db()


# ==============================================================================
# AUTHENTICATION, CSRF & ROLE-BASED ACCESS CONTROL (CUSTOMER / SHOPKEEPER / ADMIN)
# ==============================================================================

def get_csrf_token():
    """Return or initialize a per-session CSRF token."""
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


@app.before_request
def enforce_csrf_protection():
    """Verify CSRF token on all state-changing requests."""
    if not app.config.get("CSRF_ENABLED", True):
        return None
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        expected = session.get("csrf_token") or ""
        provided = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token")
            or ""
        )
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            if request.path.startswith("/api/"):
                return jsonify({"status": "error", "message": "Invalid or missing CSRF token."}), 403
            abort(403)
    return None


# --- Rate limiting (in-memory; per IP+identity) for auth endpoints ---
_AUTH_ATTEMPTS = {}

def _auth_rate_limited(key, limit=10, window_seconds=900):
    now = time.time()
    hits = [t for t in _AUTH_ATTEMPTS.get(key, []) if now - t < window_seconds]
    _AUTH_ATTEMPTS[key] = hits
    return len(hits) >= limit

def _auth_record_failure(key):
    _AUTH_ATTEMPTS.setdefault(key, []).append(time.time())

def _auth_clear(key):
    _AUTH_ATTEMPTS.pop(key, None)

def _valid_email(email):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", (email or "").strip()))

def _valid_phone(phone):
    digits = re.sub(r"\D", "", phone or "")
    return 10 <= len(digits) <= 15

def _parse_date_strict(value):
    try:
        return datetime.strptime((value or "").strip(), "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


@app.before_request
def revalidate_session_user():
    """Trust the DB, not the cookie: suspension/role change/deletion apply immediately."""
    if "user_id" not in session or request.path.startswith("/static/"):
        return None
    try:
        conn = get_db_connection()
        row = conn.execute(
            "SELECT id, full_name, email, role, COALESCE(account_status,'active') AS account_status FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()
        conn.close()
    except Exception:
        return None
    if not row or (row["account_status"] or "active").lower() in ("suspended", "deactivated"):
        session.clear()
        if request.path not in ("/login", "/logout", "/register"):
            flash("Your session has ended. Please sign in again.", "warning")
            return redirect(url_for("login"))
        return None
    session["user_role"] = row["role"]
    session["user_name"] = row["full_name"]
    session["user_email"] = row["email"]
    return None


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if app.config.get("FLASK_ENV") == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please sign in to access this feature.", "warning")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return f(*args, **kwargs)
    return decorated_function


def _shopkeeper_needs_terms(user_id):
    """Return True if an authenticated shopkeeper still has an unaccepted vendor T&C agreement."""
    try:
        conn = get_db_connection()
        row = conn.execute(
            """
            SELECT id FROM service_centers
            WHERE owner_user_id = ? AND COALESCE(terms_accepted, 1) = 0
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if not row:
            row = conn.execute(
                """
                SELECT id FROM vendor_onboarding_requests
                WHERE created_user_id = ? AND COALESCE(terms_accepted, 1) = 0
                  AND status = 'pending_agreement'
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        conn.close()
        return row is not None
    except Exception:
        return False


def shopkeeper_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please sign in with a shopkeeper account to access Business Workspace.", "warning")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if session.get("user_role") != "shopkeeper":
            abort(403)
        if _shopkeeper_needs_terms(session["user_id"]):
            flash("Please review and personally accept the Vendor Partner Agreement before using your dashboard.", "warning")
            return redirect(url_for("vendor_accept_terms"))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Administrator privileges are required to view the Admin Console.", "danger")
            return redirect(url_for("login"))
        if session.get("user_role") != "admin":
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def _get_shopkeeper_centers(conn, user_id):
    """Return only service_centers assigned to the authenticated shopkeeper."""
    return [
        dict(r)
        for r in conn.execute(
            """
            SELECT sc.*, cat.name as category_name, cat.slug as category_slug,
                   cat.icon as category_icon, cat.accent_color
            FROM service_centers sc
            JOIN service_categories cat ON sc.category_id = cat.id
            WHERE sc.owner_user_id = ?
            ORDER BY sc.id ASC
            """,
            (user_id,),
        ).fetchall()
    ]


def _resolve_shopkeeper_active_center(conn, user_id, requested_center_id=None):
    """Resolve and strictly authorize a shopkeeper's assigned center (403 on cross-provider access)."""
    owned = _get_shopkeeper_centers(conn, user_id)
    if requested_center_id:
        match = next((c for c in owned if c["id"] == int(requested_center_id)), None)
        if not match:
            abort(403)
        return owned, match
    if not owned:
        return [], None
    return owned, owned[0]


def _safe_next_url(next_url):
    """Allow only local relative redirects to prevent open redirect vulnerabilities."""
    if next_url and isinstance(next_url, str) and next_url.startswith("/") and not next_url.startswith("//") and "\\" not in next_url:
        return next_url
    return None


def _redirect_back_or(endpoint, **kwargs):
    """Redirect to explicit form/query `next` target when safe, otherwise fall back to `endpoint`."""
    nxt = _safe_next_url(request.form.get("next") or request.args.get("next"))
    return redirect(nxt or url_for(endpoint, **kwargs))


def _generate_unique_booking_ref(cur):
    """Generate a unique booking reference ID like APT-2026-4821."""
    year = datetime.now().strftime("%Y")
    for _ in range(25):
        ref = f"APT-{year}-" + "".join(random.choices(string.digits, k=6))
        exists = cur.execute("SELECT id FROM appointments WHERE booking_ref = ?", (ref,)).fetchone()
        if not exists:
            return ref
    return f"APT-{year}-" + "".join(random.choices(string.digits, k=6))


def _build_google_maps_links(center_dict):
    """Build genuine Google Maps Embed, Search, Directions, Street View, and Nearby URLs."""
    lat = center_dict.get("latitude", 28.9845)
    lng = center_dict.get("longitude", 77.7064)
    name = center_dict.get("name", "")
    area = center_dict.get("area", "")
    city = center_dict.get("city", "")
    state = center_dict.get("state", "")
    cat = center_dict.get("category_name", "Services")
    full_query = ", ".join(p for p in (name, area, city, state) if p)
    q_enc = urllib.parse.quote_plus(full_query or f"{lat},{lng}")
    nearby_enc = urllib.parse.quote_plus(f"{cat} near {area or city}, {city}")
    return {
        "embed_url": f"https://maps.google.com/maps?q={lat},{lng}&z=14&output=embed",
        "embed_query_url": f"https://maps.google.com/maps?q={q_enc}&z=14&output=embed",
        "search_url": f"https://www.google.com/maps/search/?api=1&query={q_enc}",
        "directions_url": f"https://www.google.com/maps/dir/?api=1&destination={lat},{lng}",
        "streetview_url": f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lng}",
        "nearby_url": f"https://www.google.com/maps/search/?api=1&query={nearby_enc}",
    }


def _build_google_calendar_url(title, date_str, time_str, duration_mins, location, details):
    """Generate an interactive Add-to-Google-Calendar deep link for any SlotNow appointment."""
    try:
        clean_time = (time_str or "09:00")[:5]
        start_dt = datetime.strptime(f"{date_str} {clean_time}", "%Y-%m-%d %H:%M")
    except ValueError:
        start_dt = datetime.now() + timedelta(hours=1)
    end_dt = start_dt + timedelta(minutes=max(15, int(duration_mins or 30)))
    dates_param = f"{start_dt.strftime('%Y%m%dT%H%M%S')}/{end_dt.strftime('%Y%m%dT%H%M%S')}"
    params = urllib.parse.urlencode(
        {
            "action": "TEMPLATE",
            "text": title,
            "dates": dates_param,
            "details": details,
            "location": location,
            "ctz": "Asia/Kolkata",
        }
    )
    return f"https://calendar.google.com/calendar/render?{params}"


def _haversine_km(lat1, lng1, lat2, lng2):
    """Great-circle distance in kilometers between two geographic coordinates."""
    try:
        r = 6371.0
        p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
        dp = math.radians(float(lat2) - float(lat1))
        dl = math.radians(float(lng2) - float(lng1))
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a))), 1)
    except (ValueError, TypeError):
        return None


def _save_uploaded_image(file_storage, item_id, subdir="vendors", file_prefix="img"):
    """Validate PNG/JPG/WEBP magic bytes (<=3MB) and save cleanly under static/uploads/<subdir>/."""
    if not file_storage or not file_storage.filename:
        return None
    ext = os.path.splitext(file_storage.filename)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise ValueError("Allowed image formats are PNG, JPG, JPEG, and WEBP.")
    raw_bytes = file_storage.read(3 * 1024 * 1024 + 1)
    if not raw_bytes or len(raw_bytes) > 3 * 1024 * 1024:
        raise ValueError("Uploaded image must be under 3 MB.")
    is_png = raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpg = raw_bytes.startswith(b"\xff\xd8\xff")
    is_webp = raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    if not (is_png or is_jpg or is_webp):
        raise ValueError("Invalid image binary file signature.")

    clean_sub = re.sub(r"[^a-z0-9_-]", "", (subdir or "vendors").lower()) or "vendors"
    upload_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "uploads", clean_sub)
    os.makedirs(upload_dir, exist_ok=True)
    safe_name = f"{file_prefix}_{item_id}_{secrets.token_hex(6)}{ext}"
    with open(os.path.join(upload_dir, safe_name), "wb") as fp:
        fp.write(raw_bytes)
    return f"/static/uploads/{clean_sub}/{safe_name}"


def _resolve_workspace_nav(role, active_count=0):
    """Return consistent left-sidebar items and breadcrumb metadata for signed-in workspaces."""
    if not role or not has_request_context():
        return {"role_title": "", "workspace_label": "", "breadcrumb_page": "", "items": []}

    ep = request.endpoint or ""
    if role == "admin":
        active_key = {
            "index": "overview",
            "experience": "overview",
            "admin_dashboard": "overview",
            "admin_vendors_page": "vendors",
            "admin_vendor_profile": "vendors",
            "admin_onboarding_page": "onboarding",
            "admin_appointments_page": "appointments",
            "admin_queue_page": "queue",
            "admin_centers_page": "centers",
            "admin_payouts_page": "payouts",
            "admin_income_dashboard": "income",
            "admin_support_page": "support",
            "admin_settings_page": "settings",
            "notifications_center": "overview",
            "profile": "settings",
        }.get(ep, "overview")
        items = [
            {"key": "overview", "label": "Overview", "url": url_for("admin_dashboard"), "icon": "layout-dashboard"},
            {"key": "vendors", "label": "Vendor Management", "url": "/admin/vendors", "icon": "store"},
            {"key": "onboarding", "label": "Vendor Onboarding", "url": "/admin/onboarding", "icon": "user-round-plus"},
            {"key": "appointments", "label": "Appointments", "url": "/admin/appointments", "icon": "calendar-days"},
            {"key": "queue", "label": "Live Queue", "url": "/admin/queue", "icon": "list-ordered"},
            {"key": "centers", "label": "Centers & Services", "url": "/admin/centers", "icon": "building-2"},
            {"key": "payouts", "label": "Payout Management", "url": "/admin/payouts", "icon": "wallet"},
            {"key": "income", "label": "Platform Income", "url": url_for("admin_income_dashboard"), "icon": "chart-no-axes-combined"},
            {"key": "support", "label": "Analysis & Support", "url": "/admin/support", "icon": "headset"},
            {"key": "settings", "label": "Settings", "url": "/admin/settings", "icon": "settings"},
        ]
        role_title, ws_label = "Admin", "ADMIN WORKSPACE"
    elif role == "shopkeeper":
        active_key = {
            "index": "overview",
            "experience": "overview",
            "shopkeeper_dashboard": "overview",
            "shopkeeper_queue_page": "queue",
            "shopkeeper_appointments_page": "appointments",
            "shopkeeper_slots_page": "slots",
            "shopkeeper_services_page": "services",
            "shopkeeper_verify_page": "verify",
            "shopkeeper_earnings": "earnings",
            "shopkeeper_settlements": "settlements",
            "shopkeeper_profile_page": "profile",
            "profile": "profile",
        }.get(ep, "overview")
        items = [
            {"key": "overview", "label": "Overview", "url": url_for("shopkeeper_dashboard"), "icon": "layout-dashboard"},
            {"key": "queue", "label": "Live Queue", "url": "/shopkeeper/queue", "icon": "list-ordered"},
            {"key": "appointments", "label": "Appointments", "url": "/shopkeeper/appointments", "icon": "calendar-days"},
            {"key": "slots", "label": "Manage Slots", "url": "/shopkeeper/slots", "icon": "calendar-clock"},
            {"key": "services", "label": "Services & Pricing", "url": "/shopkeeper/services", "icon": "tags"},
            {"key": "verify", "label": "QR Verification", "url": "/shopkeeper/verify", "icon": "scan-qr-code"},
            {"key": "earnings", "label": "Earnings", "url": url_for("shopkeeper_earnings"), "icon": "chart-no-axes-combined"},
            {"key": "settlements", "label": "Settlements", "url": url_for("shopkeeper_settlements"), "icon": "landmark"},
            {"key": "profile", "label": "Business Profile", "url": "/shopkeeper/profile", "icon": "store"},
        ]
        role_title, ws_label = "Shopkeeper", "VENDOR WORKSPACE"
    else:
        near_mode = ep == "services" and request.args.get("near") == "me"
        active_key = {
            "index": "dashboard",
            "experience": "dashboard",
            "services": "near" if near_mode else "providers",
            "service_details": "providers",
            "studio": "studio",
            "booking": "booking",
            "appointments": "appointments",
            "wallet": "wallet",
            "profile": "profile",
        }.get(ep, "dashboard")
        items = [
            {"key": "dashboard", "label": "Dashboard", "url": url_for("index"), "icon": "layout-dashboard"},
            {"key": "providers", "label": "Providers", "url": url_for("services"), "icon": "store"},
            {"key": "near", "label": "Near Me", "url": url_for("services", near="me"), "icon": "map-pin"},
            {"key": "studio", "label": "Smart Studio", "url": url_for("studio"), "icon": "sparkles"},
            {"key": "booking", "label": "Book Slot", "url": url_for("booking"), "icon": "calendar-plus"},
            {"key": "appointments", "label": "My Slots", "url": url_for("appointments"), "badge": active_count or 0, "icon": "ticket"},
            {"key": "wallet", "label": "Wallet", "url": url_for("wallet"), "icon": "wallet"},
            {"key": "profile", "label": "Profile", "url": url_for("profile"), "icon": "circle-user"},
        ]
        role_title, ws_label = "Customer", "CUSTOMER WORKSPACE"

    active_item = next((i for i in items if i["key"] == active_key), items[0])
    for item in items:
        item["active"] = item["key"] == active_key

    return {
        "role_title": role_title,
        "workspace_label": ws_label,
        "breadcrumb_page": active_item["label"],
        "items": items,
    }


@app.context_processor
def inject_globals():
    """Inject global navigation state, workspace sidebar items, notifications, Google status, and date context."""
    now = datetime.now()
    active_count = 0
    notifications_list = []
    unread_notifications_count = 0
    user_avatar_url = ""
    platform_settings = {}
    public_qr_base_url = ""
    user_role = session.get("user_role") if "user_id" in session else None

    try:
        conn = get_db_connection()
        platform_settings = get_platform_settings_dict(conn)
        public_qr_base_url = _resolve_public_base_url(conn)
        if "user_id" in session:
            u_row = conn.execute("SELECT avatar_url FROM users WHERE id = ?", (session["user_id"],)).fetchone()
            user_avatar_url = (u_row["avatar_url"] if u_row else "") or ""
            active_count = conn.execute(
                """
                SELECT COUNT(*) as c FROM appointments
                WHERE user_id = ? AND status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
                """,
                (session["user_id"],),
            ).fetchone()["c"]
            if user_role == "admin":
                notifications_list = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM notifications WHERE target_role = 'admin' ORDER BY is_read ASC, id DESC LIMIT 12"
                    ).fetchall()
                ]
            elif user_role == "shopkeeper":
                owned_ids = [
                    r["id"]
                    for r in conn.execute(
                        "SELECT id FROM service_centers WHERE owner_user_id = ?", (session["user_id"],)
                    ).fetchall()
                ]
                if owned_ids:
                    ph = ",".join("?" for _ in owned_ids)
                    notifications_list = [
                        dict(r)
                        for r in conn.execute(
                            f"""
                            SELECT * FROM notifications
                            WHERE target_role = 'shopkeeper' AND (provider_id IN ({ph}) OR user_id = ?)
                            ORDER BY is_read ASC, id DESC LIMIT 12
                            """,
                            owned_ids + [session["user_id"]],
                        ).fetchall()
                    ]
            else:
                notifications_list = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT * FROM notifications
                        WHERE user_id = ? OR (target_role = 'customer' AND user_id IS NULL)
                        ORDER BY is_read ASC, id DESC LIMIT 12
                        """,
                        (session["user_id"],),
                    ).fetchall()
                ]
            unread_notifications_count = sum(1 for n in notifications_list if not n.get("is_read"))
        conn.close()
    except Exception:
        active_count = 0
        notifications_list = []
        unread_notifications_count = 0

    return {
        "current_user": {
            "id": session.get("user_id"),
            "name": session.get("user_name"),
            "email": session.get("user_email"),
            "role": user_role,
            "avatar_url": user_avatar_url,
        }
        if "user_id" in session
        else None,
        "workspace_nav": _resolve_workspace_nav(user_role, active_count),
        "active_appointments_count": active_count,
        "notifications_list": notifications_list,
        "unread_notifications_count": unread_notifications_count,
        "platform_settings": platform_settings,
        "public_qr_base_url": public_qr_base_url,
        "is_local_qr_url": is_local_url(public_qr_base_url),
        "category_stock_images": CATEGORY_STOCK_IMAGES,
        "google_maps_api_key": app.config.get("GOOGLE_MAPS_API_KEY", ""),
        "google_maps_enabled": bool(app.config.get("GOOGLE_MAPS_API_KEY")),
        "demo_mode": bool(app.config.get("DEMO_MODE")),
        "google_oauth_enabled": bool(
            app.config.get("GOOGLE_OAUTH_CLIENT_ID") and app.config.get("GOOGLE_OAUTH_CLIENT_SECRET")
        ),
        "today_date": now.strftime("%Y-%m-%d"),
        "tomorrow_date": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
        "now_time": now.strftime("%H:%M"),
        "current_year": now.year,
        "india_states": Config.INDIA_STATES_AND_UTS,
        "city_coords": Config.CITY_COORDINATES,
        "csrf_token": get_csrf_token,
        "is_simulated_payout_ref": is_simulated_payout_ref,
    }


def _enrich_centers_with_metrics(conn, centers_rows, include_internal=False):
    """Attach live wait telemetry, services, staff, operating hours, Google links, and smart slots via fast batch queries."""
    deduped = []
    seen_ids = set()
    for row in centers_rows:
        c = dict(row)
        if not include_internal:
            for hidden_col in ("owner_user_id", "commission_type", "commission_value_bp", "settlement_cycle", "permitted_settlement_modes"):
                c.pop(hidden_col, None)
        if c["id"] in seen_ids:
            continue
        seen_ids.add(c["id"])
        deduped.append(c)

    if not deduped:
        return []

    cur = conn.cursor()
    cids = [c["id"] for c in deduped]
    ph = ",".join("?" for _ in cids)
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    now_mins = now.hour * 60 + now.minute

    cat_buffers = {
        r["id"]: int(r["base_buffer_mins"] or 5)
        for r in cur.execute("SELECT id, base_buffer_mins FROM service_categories").fetchall()
    }
    svcs_by_c = {}
    for s in cur.execute(f"SELECT * FROM services WHERE center_id IN ({ph}) AND is_active = 1 ORDER BY price ASC", cids).fetchall():
        svcs_by_c.setdefault(s["center_id"], []).append(dict(s))

    staff_by_c = {}
    for st in cur.execute(f"SELECT * FROM staff WHERE center_id IN ({ph}) ORDER BY is_available DESC, id ASC", cids).fetchall():
        staff_by_c.setdefault(st["center_id"], []).append(dict(st))

    hours_by_c = {}
    for oh in cur.execute(f"SELECT * FROM operating_hours WHERE center_id IN ({ph}) ORDER BY id ASC", cids).fetchall():
        hours_by_c.setdefault(oh["center_id"], []).append(dict(oh))

    queue_by_c = {
        q["center_id"]: dict(q)
        for q in cur.execute(f"SELECT * FROM queue_records WHERE center_id IN ({ph})", cids).fetchall()
    }

    day_bookings_by_c = {}
    for b in cur.execute(
        f"""
        SELECT a.center_id, a.appointment_time, COALESCE(s.avg_duration_mins, 30) as duration_mins
        FROM appointments a
        LEFT JOIN services s ON a.service_id = s.id
        WHERE a.center_id IN ({ph}) AND a.appointment_date = ?
          AND a.status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
        """,
        cids + [today_str],
    ).fetchall():
        day_bookings_by_c.setdefault(b["center_id"], []).append(dict(b))

    enriched = []
    for c in deduped:
        cid = c["id"]
        c["services"] = svcs_by_c.get(cid, [])
        c["staff"] = staff_by_c.get(cid, [])
        c["operating_hours"] = hours_by_c.get(cid, [])
        queue = queue_by_c.get(cid, {})
        day_bookings = day_bookings_by_c.get(cid, [])

        total_staff_cnt = len(c["staff"])
        raw_avail_cnt = sum(1 for st in c["staff"] if int(st.get("is_available") or 0) == 1)
        zero_staff = total_staff_cnt > 0 and raw_avail_cnt <= 0
        avail_staff = max(1, raw_avail_cnt if raw_avail_cnt > 0 else 1)

        avg_dur = (
            int(round(sum(s["avg_duration_mins"] for s in c["services"]) / len(c["services"])))
            if c["services"]
            else int(c.get("default_slot_duration_mins") or 30)
        )
        queue_length = int(queue.get("current_queue_length", 0))
        ongoing_services = int(queue.get("ongoing_services", 0))
        cat_buffer = int(c.get("base_buffer_mins") or cat_buffers.get(c.get("category_id"), 5))

        formula_out = compute_wait_formula(
            avg_duration=avg_dur,
            queue_length=queue_length,
            ongoing_services=ongoing_services,
            available_staff=avail_staff,
            slot_bookings=len(day_bookings),
            overlap_bookings=0,
            category_buffer=cat_buffer,
            date_to_check=today_str,
            target_time=None,
            today_str=today_str,
        )
        walkin_out = compute_wait_formula(
            avg_duration=avg_dur,
            queue_length=queue_length,
            ongoing_services=ongoing_services,
            available_staff=avail_staff,
            slot_bookings=len(day_bookings),
            overlap_bookings=0,
            category_buffer=cat_buffer,
            date_to_check=today_str,
            target_time=None,
            today_str=today_str,
        )

        open_now, today_hours = is_center_open_now(c["operating_hours"], center_row=c)
        vendor_active = (c.get("vendor_status") or "active").lower() == "active"
        if not vendor_active or zero_staff:
            open_now = False

        c["wait_metrics"] = {
            "center_id": cid,
            "center_name": c["name"],
            "category_name": c.get("category_name", ""),
            "category_slug": c.get("category_slug", ""),
            "service_id": None,
            "service_name": "Standard Service",
            "avg_duration_mins": avg_dur,
            "current_queue_length": queue_length,
            "ongoing_services": ongoing_services,
            "available_staff": avail_staff,
            "total_staff": max(1, total_staff_cnt),
            "existing_appointments_count": len(day_bookings),
            "category_buffer_mins": cat_buffer,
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
        }

        c["is_open_now"] = open_now
        c["today_hours"] = today_hours
        c["min_price"] = min((s["price"] for s in c["services"]), default=0)
        c["google_links"] = _build_google_maps_links(c)

        # Evaluate today's open & recommended slots cleanly in memory
        slot_cap_cfg = int(c.get("slot_capacity") or 0)
        eff_cap = 0 if (zero_staff or not vendor_active) else (slot_cap_cfg if slot_cap_cfg > 0 else avail_staff)
        hours_day = get_center_operating_hours_for_date(c["operating_hours"], today_str, center_row=c)
        slot_times = generate_slots_for_hours(hours_day["open_time"], hours_day["close_time"], hours_day["is_closed"], avg_duration_mins=avg_dur)
        peak_hours = _safe_json_list(c.get("peak_hours_json"), default=["11:00", "12:00", "17:00", "18:00"])
        break_ranges = _parse_break_windows(c.get("break_windows_json"))

        avail_slots = []
        for slot_time in slot_times:
            slot_m = _parse_hhmm(slot_time) or 0
            is_past = slot_m < now_mins
            is_brk = _is_break_slot(slot_m, break_ranges)
            if is_past or is_brk or eff_cap <= 0:
                continue
            direct_b, overlap_b = _count_slot_and_overlap_bookings(day_bookings, slot_time, avg_duration_mins=avg_dur)
            rem_cap = max(0, eff_cap - (direct_b + overlap_b))
            if rem_cap <= 0:
                continue
            is_pk = _is_peak_slot(slot_time, peak_hours)
            f_out = compute_wait_formula(
                avg_duration=avg_dur,
                queue_length=queue_length,
                ongoing_services=ongoing_services,
                available_staff=max(1, eff_cap),
                slot_bookings=direct_b,
                overlap_bookings=overlap_b,
                category_buffer=cat_buffer + (5 if is_pk else 0),
                date_to_check=today_str,
                target_time=slot_time,
                today_str=today_str,
            )
            avail_slots.append({
                "time": slot_time,
                "is_available": True,
                "is_peak": is_pk,
                "remaining_capacity": rem_cap,
                "max_capacity": eff_cap,
                "expected_wait_mins": f_out["estimated_wait_mins"],
                "estimated_start_time": f_out["estimated_start_time"],
            })

        avail_slots.sort(key=lambda x: (1 if x["is_peak"] else 0, x["expected_wait_mins"], x["time"]))
        c["recommended_slots"] = avail_slots[:3]
        c["available_slots_count"] = len(avail_slots)
        enriched.append(c)
    return enriched


# ==============================================================================
# PUBLIC & DASHBOARD HOMEPAGE ROUTES (/ & /home)
# ==============================================================================

def _query_filtered_centers(conn, category_slug="", search_query="", state_filter="", city_filter="", include_inactive=False):
    """Query unique deduplicated active service providers matching multi-faceted category, location & keyword filters."""
    cur = conn.cursor()
    sql = """
        SELECT DISTINCT sc.*, cat.name as category_name,
               cat.slug as category_slug, cat.icon as category_icon, cat.accent_color
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        LEFT JOIN services s ON s.center_id = sc.id AND s.is_active = 1
        WHERE 1=1
    """
    params = []
    if not include_inactive:
        sql += " AND COALESCE(sc.vendor_status, 'active') = 'active'"
    cat_q = (category_slug or "").strip()
    if cat_q and cat_q.lower() != "all":
        sql += " AND (LOWER(cat.slug) = ? OR LOWER(cat.name) = ? OR CAST(cat.id AS TEXT) = ?)"
        params.extend([cat_q.lower(), cat_q.lower(), cat_q])
    if state_filter and state_filter.lower() != "all":
        sql += " AND LOWER(sc.state) LIKE ?"
        params.append(f"%{state_filter.strip().lower()}%")
    if city_filter and city_filter.lower() != "all":
        sql += " AND LOWER(sc.city) LIKE ?"
        params.append(f"%{city_filter.strip().lower()}%")
    if search_query:
        sql += """
            AND (
                sc.name LIKE ? OR sc.area LIKE ? OR sc.city LIKE ? OR sc.state LIKE ?
                OR sc.pincode LIKE ? OR sc.address LIKE ? OR sc.description LIKE ?
                OR cat.name LIKE ? OR s.name LIKE ? OR s.device_or_vehicle_type LIKE ?
            )
        """
        like_q = f"%{search_query.strip()}%"
        params.extend([like_q] * 10)

    sql += " ORDER BY sc.is_popular DESC, sc.rating DESC, sc.id ASC"
    return _enrich_centers_with_metrics(conn, cur.execute(sql, params).fetchall(), include_internal=include_inactive)


def _build_home_context():
    """Build shared SSR discovery, category, provider, review, and queue-radar context."""
    category_slug = request.args.get("category", "").strip()
    search_query = request.args.get("q", "").strip()
    selected_state = request.args.get("state", "").strip()
    selected_city = request.args.get("city", "").strip()

    conn = get_db_connection()
    cur = conn.cursor()

    categories = [
        dict(r)
        for r in cur.execute("SELECT * FROM service_categories ORDER BY id ASC").fetchall()
    ]

    all_centers = _query_filtered_centers(conn)
    filtered_centers = _query_filtered_centers(
        conn, category_slug, search_query, selected_state, selected_city
    )

    for cat in categories:
        cat_centers = [c for c in all_centers if c["category_id"] == cat["id"]]
        cat["center_count"] = len(cat_centers)
        cat["min_wait_mins"] = min(
            (c["wait_metrics"]["estimated_wait_mins"] for c in cat_centers), default=10
        )
        cat["starting_price"] = min(
            (c["min_price"] for c in cat_centers), default=0
        )

    top_rated_centers = [
        c for c in filtered_centers if c["is_popular"] == 1 or (c["review_count"] > 0 and c["rating"] >= 4.7)
    ][:6]

    reviews = [
        dict(r)
        for r in cur.execute(
            """
            SELECT rv.*, u.full_name as user_name, sc.name as center_name,
                   cat.name as category_name
            FROM reviews rv
            JOIN users u ON rv.user_id = u.id
            JOIN service_centers sc ON rv.center_id = sc.id
            JOIN service_categories cat ON sc.category_id = cat.id
            ORDER BY rv.id DESC LIMIT 6
            """
        ).fetchall()
    ]

    featured_center = filtered_centers[0] if filtered_centers else (all_centers[0] if all_centers else None)
    featured_recommendations = (
        get_smart_slot_recommendations(conn, featured_center["id"])
        if featured_center
        else {"recommended_slots": [], "all_slots": []}
    )

    avg_wait = (
        round(sum(c["wait_metrics"]["estimated_wait_mins"] for c in all_centers) / len(all_centers))
        if all_centers
        else 0
    )
    total_avail_staff = sum(c["wait_metrics"]["available_staff"] for c in all_centers)
    total_queue_people = sum(c["wait_metrics"]["current_queue_length"] for c in all_centers)
    fastest_center = min(
        all_centers, key=lambda c: c["wait_metrics"]["estimated_wait_mins"], default=None
    )

    network_stats = {
        "total_centers": len(all_centers),
        "avg_wait_mins": avg_wait,
        "total_avail_staff": total_avail_staff,
        "total_queue_people": total_queue_people,
        "fastest_center": fastest_center,
    }

    city_counts = {}
    city_popular = {}
    city_flagship = {}
    for c in all_centers:
        key = (c.get("city", ""), c.get("state", ""))
        if key[0]:
            city_counts[key] = city_counts.get(key, 0) + 1
            if c.get("is_popular"):
                city_popular[key] = city_popular.get(key, 0) + 1
            if int(c.get("id", 999)) <= 13:
                city_flagship[key] = 1
    landing_cities = [
        {"city": city, "state": state, "count": count}
        for (city, state), count in sorted(
            city_counts.items(),
            key=lambda x: (-x[1], -city_flagship.get(x[0], 0), -city_popular.get(x[0], 0), x[0][0]),
        )
    ]

    # Compact preview subset: pick 1 provider per category first (round-robin) so initial cards showcase variety
    landing_preview_centers = []
    seen_preview_ids = set()
    by_cat = {}
    for c in all_centers:
        by_cat.setdefault(c.get("category_slug", ""), []).append(c)
    for round_idx in range(2):
        for slug, cat_list in by_cat.items():
            if round_idx < len(cat_list):
                c = cat_list[round_idx]
                if c["id"] in seen_preview_ids:
                    continue
                seen_preview_ids.add(c["id"])
                landing_preview_centers.append({
                    "id": c["id"],
                    "name": c["name"],
                    "category_slug": c["category_slug"],
                    "category_name": c["category_name"],
                    "accent_color": c.get("accent_color", "#2457FF"),
                    "city": c["city"],
                    "state": c["state"],
                    "area": c["area"],
                    "address": c["address"],
                    "latitude": c["latitude"],
                    "longitude": c["longitude"],
                    "rating": c["rating"],
                    "review_count": c["review_count"],
                    "min_price": c["min_price"],
                    "image_url": c["image_url"],
                    "is_open_now": c.get("is_open_now", True),
                    "wait_metrics": {
                        "estimated_wait_mins": c["wait_metrics"]["estimated_wait_mins"],
                        "queue_status": c["wait_metrics"]["queue_status"],
                        "current_token_number": c["wait_metrics"]["current_token_number"],
                        "current_queue_length": c["wait_metrics"]["current_queue_length"],
                        "available_staff": c["wait_metrics"]["available_staff"],
                    },
                    "services": [
                        {
                            "id": s["id"],
                            "name": s["name"],
                            "price": s["price"],
                            "avg_duration_mins": s["avg_duration_mins"],
                        }
                        for s in c.get("services", [])[:3]
                    ],
                    "recommended_slots": c.get("recommended_slots", [])[:3],
                    "directions_url": c.get("google_links", {}).get("directions_url", ""),
                })

    conn.close()
    return {
        "categories": categories,
        "centers": filtered_centers,
        "all_centers": all_centers,
        "popular_centers": top_rated_centers,
        "reviews": reviews,
        "featured_center": featured_center,
        "featured_recommendations": featured_recommendations,
        "network_stats": network_stats,
        "landing_cities": landing_cities,
        "landing_preview_centers": landing_preview_centers,
        "selected_category": category_slug if category_slug != "all" else "",
        "search_query": search_query,
        "selected_state": selected_state,
        "selected_city": selected_city,
    }


def _build_customer_home_context():
    """Build lightweight logged-in customer workspace context without landing page marketing blocks."""
    conn = get_db_connection()
    cur = conn.cursor()
    categories = [dict(r) for r in cur.execute("SELECT id, slug, name, image_url FROM service_categories ORDER BY id").fetchall()]
    center_rows = cur.execute(
        """
        SELECT sc.id, sc.category_id, sc.name, sc.area, sc.city, sc.state, sc.address, sc.phone,
               sc.latitude, sc.longitude, sc.rating, sc.review_count,
               cat.base_buffer_mins, sc.default_slot_duration_mins, sc.image_url as center_image_url, sc.is_demo_location,
               cat.name as category_name, cat.slug as category_slug, cat.accent_color, cat.image_url
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        ORDER BY sc.id ASC
        LIMIT 8
        """
    ).fetchall()
    featured_centers = _enrich_centers_with_metrics(conn, center_rows, include_internal=False)[:4]

    uid = session.get("user_id")
    active_rows = cur.execute(
        """
        SELECT a.id, a.booking_ref, a.token_number, a.qr_token, a.appointment_date, a.appointment_time, a.status,
               sc.id as center_id, sc.name as center_name,
               s.id as service_id, s.name as service_name
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        WHERE a.user_id = ? AND a.status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
        ORDER BY a.appointment_date ASC, a.appointment_time ASC
        LIMIT 3
        """,
        (uid,),
    ).fetchall()

    active_passes = []
    for r in active_rows:
        p = dict(r)
        wm = calculate_waiting_time(conn, p["center_id"], p["service_id"], p["appointment_date"], p["appointment_time"])
        p["live_wait_mins"] = wm["estimated_wait_mins"] if wm else 12
        active_passes.append(p)

    wallet_total_row = cur.execute(
        """
        SELECT COALESCE(SUM(s.price), 0)
        FROM appointments a
        JOIN services s ON a.service_id = s.id
        WHERE a.user_id = ? AND a.status = 'Completed'
        """,
        (uid,),
    ).fetchone()
    wallet_total = float(wallet_total_row[0]) if wallet_total_row else 0.0

    unreviewed_visits = [
        dict(r)
        for r in cur.execute(
            """
            SELECT a.center_id, sc.name as center_name, s.name as service_name, a.appointment_date, a.booking_ref
            FROM appointments a
            JOIN service_centers sc ON a.center_id = sc.id
            JOIN services s ON a.service_id = s.id
            WHERE a.user_id = ? AND a.status = 'Completed'
              AND NOT EXISTS (
                  SELECT 1 FROM reviews rv WHERE rv.user_id = a.user_id AND rv.center_id = a.center_id
              )
            ORDER BY a.id DESC
            LIMIT 2
            """,
            (uid,),
        ).fetchall()
    ]
    conn.close()

    return {
        "categories": categories,
        "featured_centers": featured_centers,
        "active_passes": active_passes,
        "wallet_total": wallet_total,
        "unreviewed_visits": unreviewed_visits,
    }


def _render_role_dashboard_or_landing():
    """Show marketing landing page ONLY when logged out; render user role dashboard after signing in."""
    if "user_id" in session:
        role = session.get("user_role")
        if role == "shopkeeper":
            return shopkeeper_dashboard()
        if role == "admin":
            return admin_dashboard()
        return render_template("customer_home.html", **_build_customer_home_context())
    return render_template("index.html", **_build_home_context())


@app.route("/")
@app.route("/home")
def index():
    """Public landing page for guests; dedicated role dashboard after signing in."""
    return _render_role_dashboard_or_landing()


@app.route("/experience")
def experience():
    """Experience showcase for guests; dedicated role dashboard after signing in."""
    return _render_role_dashboard_or_landing()


@app.route("/services")
def services():
    """SlotNow Provider Directory with category, keyword, state, city & sort filtering."""
    category_slug = request.args.get("category", "").strip()
    search_query = request.args.get("q", "").strip()
    selected_state = request.args.get("state", "").strip()
    selected_city = request.args.get("city", "").strip()
    sort_by = request.args.get("sort", "recommended").strip()

    conn = get_db_connection()
    cur = conn.cursor()

    categories = [
        dict(r)
        for r in cur.execute("SELECT * FROM service_categories ORDER BY id ASC").fetchall()
    ]
    centers = _query_filtered_centers(
        conn, category_slug, search_query, selected_state, selected_city
    )
    conn.close()

    if sort_by == "wait":
        centers.sort(key=lambda c: c["wait_metrics"]["estimated_wait_mins"])
    elif sort_by == "rating":
        centers.sort(key=lambda c: (-c["rating"], -c["review_count"]))
    elif sort_by == "price":
        centers.sort(key=lambda c: c["min_price"])

    return render_template(
        "services.html",
        categories=categories,
        centers=centers,
        selected_category=category_slug if category_slug != "all" else "",
        search_query=search_query,
        selected_state=selected_state,
        selected_city=selected_city,
        sort_by=sort_by,
    )


@app.route("/service/<int:center_id>")
def service_details(center_id):
    """Detailed view of a specific Service Center, its staff, queue, services, and reviews."""
    selected_service_id = request.args.get("service_id", type=int)
    conn = get_db_connection()
    cur = conn.cursor()

    center_row = cur.execute(
        """
        SELECT sc.*, cat.name as category_name,
               cat.slug as category_slug, cat.icon as category_icon, cat.accent_color
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        WHERE sc.id = ?
        """,
        (center_id,),
    ).fetchone()

    if not center_row:
        conn.close()
        flash("Service center not found.", "danger")
        return redirect(url_for("services"))

    v_status = (dict(center_row).get("vendor_status") or "active").lower()
    is_owner_or_admin = (
        session.get("user_role") == "admin"
        or (session.get("user_role") == "shopkeeper" and dict(center_row).get("owner_user_id") == session.get("user_id"))
    )
    if v_status != "active" and not is_owner_or_admin:
        conn.close()
        flash("This service provider is currently unavailable for new bookings.", "warning")
        return redirect(url_for("services"))

    center = _enrich_centers_with_metrics(conn, [center_row])[0]
    if not selected_service_id and center["services"]:
        selected_service_id = center["services"][0]["id"]

    active_wait = calculate_waiting_time(conn, center_id, selected_service_id)
    slot_data = get_smart_slot_recommendations(conn, center_id, selected_service_id)
    tomorrow_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow_slot_data = (
        get_smart_slot_recommendations(conn, center_id, selected_service_id, tomorrow_str)
        if not slot_data.get("recommended_slots")
        else None
    )

    reviews = [
        dict(r)
        for r in cur.execute(
            """
            SELECT rv.*, u.full_name as user_name,
                   EXISTS(
                       SELECT 1 FROM appointments a
                       WHERE a.user_id = rv.user_id AND a.center_id = rv.center_id AND a.status = 'Completed'
                   ) as is_verified_visit
            FROM reviews rv
            JOIN users u ON rv.user_id = u.id
            WHERE rv.center_id = ?
            ORDER BY rv.id DESC
            """,
            (center_id,),
        ).fetchall()
    ]
    conn.close()

    return render_template(
        "service_details.html",
        center=center,
        selected_service_id=selected_service_id,
        active_wait=active_wait,
        slot_data=slot_data,
        tomorrow_slot_data=tomorrow_slot_data,
        tomorrow_date=tomorrow_str,
        reviews=reviews,
    )


@app.route("/service/<int:center_id>/review", methods=["POST"])
@login_required
def add_review(center_id):
    """Allow authenticated customers to submit a review."""
    try:
        rating = int(request.form.get("rating", 5))
    except (ValueError, TypeError):
        rating = 5
    rating = max(1, min(5, rating))
    comment = request.form.get("comment", "").strip()

    conn = get_db_connection()
    cur = conn.cursor()
    center_exists = cur.execute(
        "SELECT id, owner_user_id, COALESCE(vendor_status,'active') AS vendor_status FROM service_centers WHERE id = ?", (center_id,)
    ).fetchone()
    if not center_exists:
        conn.close()
        flash("Service center not found.", "danger")
        return redirect(url_for("services"))
    if center_exists["vendor_status"].lower() != "active":
        conn.close()
        flash("This provider is not currently active.", "warning")
        return redirect(url_for("services"))
    if center_exists["owner_user_id"] == session["user_id"]:
        conn.close()
        flash("You cannot review your own business.", "warning")
        return redirect(url_for("service_details", center_id=center_id))
    visited = cur.execute(
        "SELECT id FROM appointments WHERE user_id = ? AND center_id = ? AND status = 'Completed' LIMIT 1",
        (session["user_id"], center_id),
    ).fetchone()
    if not visited:
        conn.close()
        flash("Reviews are available after a completed visit to this provider.", "warning")
        return redirect(url_for("service_details", center_id=center_id))
    existing_review = cur.execute(
        "SELECT id FROM reviews WHERE user_id = ? AND center_id = ?", (session["user_id"], center_id)
    ).fetchone()
    if existing_review:
        conn.close()
        flash("You have already reviewed this provider.", "info")
        return redirect(url_for("service_details", center_id=center_id))

    if not comment:
        conn.close()
        flash("Please write a short review comment.", "warning")
        return redirect(url_for("service_details", center_id=center_id))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur.execute(
        "INSERT INTO reviews (user_id, center_id, rating, comment, created_at) VALUES (?, ?, ?, ?, ?)",
        (session["user_id"], center_id, rating, comment, now_str),
    )
    stats = cur.execute(
        "SELECT AVG(rating) as avg_r, COUNT(*) as cnt FROM reviews WHERE center_id = ?",
        (center_id,),
    ).fetchone()
    cur.execute(
        "UPDATE service_centers SET rating = ?, review_count = ? WHERE id = ?",
        (round(stats["avg_r"], 1), stats["cnt"], center_id),
    )
    conn.commit()
    conn.close()
    flash("Thank you! Your review has been published.", "success")
    return redirect(url_for("service_details", center_id=center_id))


# ==============================================================================
# APPOINTMENT BOOKING, WALK-IN QUEUE, CHECK-IN, RESCHEDULE & CANCELLATION
# ==============================================================================

@app.route("/booking", methods=["GET", "POST"])
def booking():
    """Interactive Appointment & Express Walk-In Queue Booking with validation."""
    conn = get_db_connection()
    cur = conn.cursor()
    today_str = datetime.now().strftime("%Y-%m-%d")

    if request.method == "POST":
        center_id = request.form.get("center_id", type=int) or 0
        service_id = request.form.get("service_id", type=int) or 0
        booking_mode = request.form.get("booking_mode", "scheduled").strip()
        if booking_mode not in ("scheduled", "walkin"):
            booking_mode = "scheduled"
        appointment_date = request.form.get("appointment_date", today_str).strip()
        appointment_time = request.form.get("appointment_time", "").strip()

        if "user_id" not in session:
            conn.close()
            flash("Please sign in or create an account to confirm your booking.", "warning")
            next_target = url_for(
                "booking",
                center_id=center_id,
                service_id=service_id,
                date=appointment_date,
                slot=appointment_time,
                mode=booking_mode,
            )
            return redirect(url_for("login", next=next_target))

        customer_name = request.form.get("customer_name", "").strip()
        customer_email = request.form.get("customer_email", "").strip()
        customer_phone = request.form.get("customer_phone", "").strip()
        device_or_vehicle_info = request.form.get("device_or_vehicle_info", "").strip()
        notes = request.form.get("notes", "").strip()
        payment_mode = request.form.get("payment_mode", "pay_at_shop").strip()
        if payment_mode not in ("online_prepaid", "pay_at_shop"):
            payment_mode = "pay_at_shop"
        online_confirmed = request.form.get("online_payment_confirmed") == "1"

        ps = get_platform_settings_dict(conn)
        if payment_mode == "pay_at_shop" and ps.get("allow_pay_at_shop", "1") != "1":
            conn.close()
            flash("Pay-at-Shop is currently disabled by Platform Settings; please use Online Prepaid.", "warning")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id, mode=booking_mode))

        if not all([center_id, service_id, customer_name, customer_email, customer_phone]):
            conn.close()
            flash("Please fill in all required booking fields.", "danger")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))
        if not _valid_email(customer_email) or not _valid_phone(customer_phone):
            conn.close()
            flash("Please enter a valid email address and phone number.", "danger")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))
        if payment_mode == "online_prepaid" and not app.config.get("DEMO_MODE"):
            conn.close()
            flash("Online payment is not available yet. Please choose Pay at Shop.", "warning")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id, mode=booking_mode))

        valid_service = cur.execute(
            """
            SELECT s.*, COALESCE(sc.vendor_status, 'active') as vendor_status
            FROM services s
            JOIN service_centers sc ON s.center_id = sc.id
            WHERE s.id = ? AND s.center_id = ? AND s.is_active = 1
            """,
            (service_id, center_id),
        ).fetchone()
        if not valid_service:
            conn.close()
            flash("Selected service is not available at this center.", "danger")
            return redirect(url_for("booking", center_id=center_id))
        if (valid_service["vendor_status"] or "active").lower() != "active":
            conn.close()
            flash("This provider is currently paused or inactive and cannot accept bookings.", "warning")
            return redirect(url_for("services"))

        if payment_mode == "online_prepaid" and not online_confirmed:
            conn.close()
            flash("Please confirm the demonstration Online Prepaid payment before submitting.", "warning")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id, mode=booking_mode))

        staff_row = cur.execute(
            "SELECT id FROM staff WHERE center_id = ? AND is_available = 1 ORDER BY active_load ASC, id ASC LIMIT 1",
            (center_id,),
        ).fetchone()
        staff_id = staff_row["id"] if staff_row else None

        now = datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        booking_ref = _generate_unique_booking_ref(cur)
        token_number = generate_next_token(conn, center_id)
        qr_token = secrets.token_urlsafe(9)
        comm_snap = snapshot_booking_commission(conn, center_id, valid_service["price"])
        payment_status = "paid_online" if payment_mode == "online_prepaid" else "pending"
        payment_reference = f"DEMO-PAY-{booking_ref}" if payment_mode == "online_prepaid" else ""

        if booking_mode == "walkin":
            appointment_date = today_str
            appointment_time = now.strftime("%H:%M")

            slot_check = get_smart_slot_recommendations(conn, center_id, service_id, today_str)
            _hours = [dict(r) for r in cur.execute("SELECT * FROM operating_hours WHERE center_id = ?", (center_id,)).fetchall()]
            _center_row = cur.execute("SELECT * FROM service_centers WHERE id = ?", (center_id,)).fetchone()
            _open_now, _today_info = is_center_open_now(_hours, center_row=_center_row)
            if slot_check["is_closed"] or not _open_now:
                conn.close()
                flash("This service center is closed right now for walk-in tokens.", "danger")
                return redirect(url_for("booking", center_id=center_id, service_id=service_id, mode="scheduled"))

            duplicate_walkin = cur.execute(
                """
                SELECT id FROM appointments
                WHERE user_id = ? AND center_id = ? AND appointment_date = ?
                  AND status IN ('Checked In', 'In Progress')
                """,
                (session["user_id"], center_id, today_str),
            ).fetchone()
            if duplicate_walkin:
                conn.close()
                flash("You already have an active live queue token at this center today.", "warning")
                return redirect(url_for("appointments"))

            wait_info = calculate_waiting_time(conn, center_id, service_id, today_str, None)
            est_wait = wait_info["estimated_wait_mins"] if wait_info else 15
            est_start = wait_info["estimated_start_time"] if wait_info else appointment_time

            cur.execute(
                """
                INSERT INTO appointments (
                    booking_ref, token_number, qr_token, booking_mode, user_id, center_id, service_id, staff_id,
                    customer_name, customer_email, customer_phone, device_or_vehicle_info,
                    appointment_date, appointment_time, estimated_wait_mins,
                    estimated_start_time, status, notes, created_at,
                    gross_amount_paise, commission_type_snapshot, commission_value_snapshot,
                    commission_amount_snapshot_paise, net_shopkeeper_paise, commission_snapshot_json,
                    payment_mode, payment_status, payment_reference
                ) VALUES (?, ?, ?, 'walkin', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Checked In', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    booking_ref,
                    token_number,
                    qr_token,
                    session["user_id"],
                    center_id,
                    service_id,
                    staff_id,
                    customer_name,
                    customer_email,
                    customer_phone,
                    device_or_vehicle_info,
                    appointment_date,
                    appointment_time,
                    est_wait,
                    est_start,
                    notes,
                    now_str,
                    comm_snap["gross_paise"],
                    comm_snap["commission_type"],
                    comm_snap["commission_value"],
                    comm_snap["commission_paise"],
                    comm_snap["net_paise"],
                    comm_snap["snapshot_json"],
                    payment_mode,
                    payment_status,
                    payment_reference,
                ),
            )
            cur.execute(
                """
                UPDATE queue_records
                SET current_queue_length = current_queue_length + 1, last_updated = ?
                WHERE center_id = ?
                """,
                (now_str, center_id),
            )
            _recompute_center_queue_status(conn, center_id)
            conn.commit()
            conn.close()
            flash(f"Joined live queue! Token {token_number} • Ref: {booking_ref} (Est. wait ~{est_wait} mins).", "success")
            return redirect(url_for("appointments", highlight=booking_ref))

        # Scheduled Appointment Flow
        if not appointment_date or not appointment_time:
            conn.close()
            flash("Please select an appointment date and time slot.", "danger")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))

        if _parse_date_strict(appointment_date) is None:
            conn.close()
            flash("Please select a valid appointment date.", "danger")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))
        if appointment_date < today_str:
            conn.close()
            flash("Cannot book an appointment in the past.", "danger")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))

        try:
            max_days = max(1, min(90, int(ps.get("max_advance_days") or 30)))
        except (ValueError, TypeError):
            max_days = 30
        max_allowed_date = (datetime.now() + timedelta(days=max_days)).strftime("%Y-%m-%d")
        if appointment_date > max_allowed_date:
            conn.close()
            flash(f"Appointments can only be booked up to {max_days} days in advance.", "warning")
            return redirect(url_for("booking", center_id=center_id, service_id=service_id))

        conn.execute("BEGIN IMMEDIATE;")
        try:
            duplicate_user_slot = cur.execute(
                """
                SELECT id FROM appointments
                WHERE user_id = ? AND appointment_date = ? AND appointment_time = ?
                  AND status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
                """,
                (session["user_id"], appointment_date, appointment_time),
            ).fetchone()
            if duplicate_user_slot:
                conn.rollback()
                conn.close()
                flash("You already have an active appointment scheduled at this date and time.", "danger")
                return redirect(url_for("booking", center_id=center_id, service_id=service_id, date=appointment_date))

            slot_check = get_smart_slot_recommendations(conn, center_id, service_id, appointment_date)
            if slot_check["is_closed"]:
                conn.rollback()
                conn.close()
                flash(slot_check.get("closed_reason") or "This center is closed on the selected date. Please choose another date.", "danger")
                return redirect(url_for("booking", center_id=center_id, service_id=service_id, date=appointment_date))

            matching_slot = next(
                (s for s in slot_check["all_slots"] if s["time"] == appointment_time),
                None,
            )
            if not matching_slot or not matching_slot["is_available"]:
                conn.rollback()
                conn.close()
                if matching_slot and matching_slot.get("is_break"):
                    flash("That time falls inside a scheduled break window. Please select an open slot.", "danger")
                else:
                    flash("That time slot is either full or already passed. Please select an open slot.", "danger")
                return redirect(url_for("booking", center_id=center_id, service_id=service_id, date=appointment_date))

            wait_info = calculate_waiting_time(
                conn, center_id, service_id, appointment_date, appointment_time
            )
            est_wait = wait_info["estimated_wait_mins"] if wait_info else matching_slot["expected_wait_mins"]
            est_start = wait_info["estimated_start_time"] if wait_info else matching_slot["estimated_start_time"]

            cur.execute(
                """
                INSERT INTO appointments (
                    booking_ref, token_number, qr_token, booking_mode, user_id, center_id, service_id, staff_id,
                    customer_name, customer_email, customer_phone, device_or_vehicle_info,
                    appointment_date, appointment_time, estimated_wait_mins,
                    estimated_start_time, status, notes, created_at,
                    gross_amount_paise, commission_type_snapshot, commission_value_snapshot,
                    commission_amount_snapshot_paise, net_shopkeeper_paise, commission_snapshot_json,
                    payment_mode, payment_status, payment_reference
                ) VALUES (?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Confirmed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    booking_ref,
                    token_number,
                    qr_token,
                    session["user_id"],
                    center_id,
                    service_id,
                    staff_id,
                    customer_name,
                    customer_email,
                    customer_phone,
                    device_or_vehicle_info,
                    appointment_date,
                    appointment_time,
                    est_wait,
                    est_start,
                    notes,
                    now_str,
                    comm_snap["gross_paise"],
                    comm_snap["commission_type"],
                    comm_snap["commission_value"],
                    comm_snap["commission_paise"],
                    comm_snap["net_paise"],
                    comm_snap["snapshot_json"],
                    payment_mode,
                    payment_status,
                    payment_reference,
                ),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            raise
        conn.close()
        flash(f"Appointment confirmed! Ref: {booking_ref} • Token: {token_number}", "success")
        return redirect(url_for("appointments", highlight=booking_ref))

    # GET request
    selected_center_id = request.args.get("center_id", type=int)
    selected_service_id = request.args.get("service_id", type=int)
    selected_slot = request.args.get("slot", "").strip()
    explicit_date = request.args.get("date", "").strip()
    selected_date = explicit_date or today_str
    if selected_date < today_str:
        selected_date = today_str
    selected_mode = request.args.get("mode", "scheduled").strip()
    if selected_mode not in ("scheduled", "walkin"):
        selected_mode = "scheduled"

    categories = [
        dict(r)
        for r in cur.execute("SELECT * FROM service_categories ORDER BY id ASC").fetchall()
    ]
    centers_rows = cur.execute(
        """
        SELECT sc.*, cat.name as category_name,
               cat.slug as category_slug, cat.icon as category_icon, cat.accent_color
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        WHERE COALESCE(sc.vendor_status, 'active') = 'active'
        ORDER BY sc.id ASC
        """
    ).fetchall()
    centers = _enrich_centers_with_metrics(conn, centers_rows)

    if not selected_center_id and centers:
        selected_center_id = centers[0]["id"]

    active_center = next(
        (c for c in centers if c["id"] == selected_center_id),
        centers[0] if centers else None,
    )
    if active_center:
        selected_center_id = active_center["id"]
        valid_svc_ids = {s["id"] for s in active_center["services"]}
        if selected_service_id not in valid_svc_ids:
            selected_service_id = active_center["services"][0]["id"] if active_center["services"] else None

    slot_data = (
        get_smart_slot_recommendations(conn, selected_center_id, selected_service_id, selected_date)
        if selected_center_id
        else {"all_slots": [], "recommended_slots": [], "is_closed": False}
    )

    auto_advanced_tomorrow = False
    if (
        selected_mode == "scheduled"
        and not explicit_date
        and selected_date == today_str
        and selected_center_id
        and not any(s["is_available"] for s in slot_data["all_slots"])
    ):
        tomorrow_date_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        tomorrow_slots = get_smart_slot_recommendations(conn, selected_center_id, selected_service_id, tomorrow_date_str)
        if any(s["is_available"] for s in tomorrow_slots["all_slots"]):
            selected_date = tomorrow_date_str
            slot_data = tomorrow_slots
            auto_advanced_tomorrow = True

    # Resolve valid default slot consistently across hidden field, highlighted button, and summary panel
    available_slots = [s for s in slot_data["all_slots"] if s["is_available"]]
    valid_selected = next((s for s in available_slots if s["time"] == selected_slot), None)
    if not valid_selected:
        if slot_data["recommended_slots"]:
            valid_selected = slot_data["recommended_slots"][0]
        elif available_slots:
            valid_selected = available_slots[0]
    effective_slot = valid_selected["time"] if valid_selected else ""

    wait_preview = (
        calculate_waiting_time(
            conn,
            selected_center_id,
            selected_service_id,
            selected_date,
            None if selected_mode == "walkin" else (effective_slot or None),
        )
        if selected_center_id
        else None
    )

    user_info = None
    if "user_id" in session:
        user_row = cur.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        if user_row:
            user_info = dict(user_row)

    conn.close()
    return render_template(
        "booking.html",
        categories=categories,
        centers=centers,
        active_center=active_center,
        selected_center_id=selected_center_id,
        selected_service_id=selected_service_id,
        selected_slot=effective_slot,
        selected_date=selected_date,
        selected_mode=selected_mode,
        slot_data=slot_data,
        wait_preview=wait_preview,
        user_info=user_info,
        auto_advanced_tomorrow=auto_advanced_tomorrow,
    )


@app.route("/appointments")
@login_required
def appointments():
    """My Appointments & Live Digital Boarding Passes."""
    highlight_ref = request.args.get("highlight", "").strip()
    conn = get_db_connection()
    cur = conn.cursor()

    rows = cur.execute(
        """
        SELECT a.*, sc.name as center_name, sc.address as center_address,
               sc.area as center_area, sc.city as center_city, sc.state as center_state,
               sc.phone as center_phone, sc.latitude, sc.longitude,
               s.name as service_name, s.avg_duration_mins, s.price,
               cat.name as category_name, cat.slug as category_slug, cat.accent_color,
               st.name as staff_name, st.role_title as staff_role,
               q.current_token_number, q.current_queue_length, q.ongoing_services, q.queue_status
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        JOIN service_categories cat ON sc.category_id = cat.id
        LEFT JOIN staff st ON a.staff_id = st.id
        LEFT JOIN queue_records q ON sc.id = q.center_id
        WHERE a.user_id = ?
        ORDER BY
            CASE WHEN a.status IN ('In Progress', 'Checked In', 'Confirmed', 'Pending') THEN 0 ELSE 1 END,
            a.appointment_date DESC, a.appointment_time DESC
        """,
        (session["user_id"],),
    ).fetchall()

    user_appointments = []
    today_str = datetime.now().strftime("%Y-%m-%d")
    qr_base_url = _resolve_public_base_url(conn)
    for r in rows:
        item = dict(r)
        for internal_k in (
            "commission_type_snapshot",
            "commission_value_snapshot",
            "commission_amount_snapshot_paise",
            "net_shopkeeper_paise",
            "commission_snapshot_json",
        ):
            item.pop(internal_k, None)
        if item["appointment_date"] == today_str and item["status"] in ("Confirmed", "Checked In", "Pending"):
            live_w = calculate_waiting_time(
                conn,
                item["center_id"],
                item["service_id"],
                item["appointment_date"],
                None if item["status"] == "Checked In" else item["appointment_time"],
            )
            if live_w:
                item["live_wait_mins"] = live_w["estimated_wait_mins"]
                item["live_start_time"] = live_w["estimated_start_time"]
                item["live_queue_status"] = live_w["queue_status"]
        else:
            item["live_wait_mins"] = item["estimated_wait_mins"]
            item["live_start_time"] = item["estimated_start_time"]
            item["live_queue_status"] = item["queue_status"] or "Normal"
        cal_location = ", ".join(p for p in (item.get("center_name"), item.get("center_address"), item.get("center_city"), item.get("center_state")) if p)
        cal_details = f"SlotNow Ref: {item['booking_ref']} | Queue Token: {item.get('token_number') or 'Pending'} | Specialist: {item.get('staff_name') or 'Assigned Desk'}"
        item["google_calendar_url"] = _build_google_calendar_url(
            f"SlotNow: {item['service_name']} at {item['center_name']}",
            item["appointment_date"],
            item.get("live_start_time") or item["appointment_time"],
            item.get("avg_duration_mins", 30),
            cal_location,
            cal_details,
        )
        item["google_directions_url"] = (
            f"https://www.google.com/maps/dir/?api=1&destination={item['latitude']},{item['longitude']}"
        )
        attach_token_qr(item, size_px=108, base_url=qr_base_url, secret_key=app.config.get("SECRET_KEY", ""))
        user_appointments.append(item)

    reviewed_rows = cur.execute(
        "SELECT DISTINCT center_id FROM reviews WHERE user_id = ?", (session["user_id"],)
    ).fetchall()
    reviewed_center_ids = {r["center_id"] for r in reviewed_rows}

    conn.close()
    return render_template(
        "appointments.html",
        appointments=user_appointments,
        highlight_ref=highlight_ref,
        reviewed_center_ids=reviewed_center_ids,
        default_slots=Config.DEFAULT_TIME_SLOTS,
    )


@app.route("/appointments/<int:apt_id>/checkin", methods=["POST"])
@login_required
def checkin_appointment(apt_id):
    """Customer checks in on arrival for today's appointment, entering live queue."""
    conn = get_db_connection()
    cur = conn.cursor()
    apt = cur.execute(
        "SELECT * FROM appointments WHERE id = ? AND user_id = ?",
        (apt_id, session["user_id"]),
    ).fetchone()

    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("appointments"))

    today_str = datetime.now().strftime("%Y-%m-%d")
    if apt["appointment_date"] != today_str:
        conn.close()
        flash("Self check-in is available on the day of your appointment.", "warning")
        return redirect(url_for("appointments"))

    if apt["status"] not in ("Confirmed", "Pending"):
        conn.close()
        flash("This appointment cannot be checked in from its current status.", "warning")
        return redirect(url_for("appointments"))

    old_status = apt["status"]
    cur.execute("UPDATE appointments SET status = 'Checked In' WHERE id = ?", (apt_id,))
    sync_queue_on_status_change(conn, apt, old_status, "Checked In")
    conn.commit()
    conn.close()
    flash("Checked in successfully! You are now in the live service queue.", "success")
    return redirect(url_for("appointments", highlight=apt["booking_ref"]))


@app.route("/appointments/<int:apt_id>/regenerate-qr", methods=["POST"])
@login_required
def regenerate_appointment_qr(apt_id):
    """Rotate unique signed QR token for an existing appointment (customer owner or admin)."""
    conn = get_db_connection()
    row = conn.execute("SELECT id, user_id, booking_ref, center_id FROM appointments WHERE id = ?", (apt_id,)).fetchone()
    if not row:
        conn.close()
        abort(404)
    role = session.get("user_role")
    if role != "admin" and row["user_id"] != session.get("user_id"):
        conn.close()
        abort(403)
    regenerate_appointment_qr_tokens(conn, apt_id)
    conn.commit()
    conn.close()
    flash(f"QR verification code refreshed for {row['booking_ref']} using the active public URL.", "success")
    return _redirect_back_or("appointments", highlight=row["booking_ref"])


@app.route("/appointments/<int:apt_id>/pass/download")
@login_required
def download_booking_pass(apt_id):
    """Render standalone high-contrast printable/downloadable Digital Booking Pass."""
    conn = get_db_connection()
    row = conn.execute(
        """
        SELECT a.*, sc.name as center_name, sc.address as center_address, sc.city as center_city,
               sc.state as center_state, sc.phone as center_phone, sc.owner_user_id,
               s.name as service_name, s.avg_duration_mins, s.price
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        WHERE a.id = ?
        """,
        (apt_id,),
    ).fetchone()
    if not row:
        conn.close()
        abort(404)
    role = session.get("user_role")
    uid = session.get("user_id")
    if role != "admin" and row["user_id"] != uid and not (role == "shopkeeper" and row["owner_user_id"] == uid):
        conn.close()
        abort(403)
    item = dict(row)
    for hidden_k in ("commission_type_snapshot", "commission_value_snapshot", "commission_amount_snapshot_paise", "net_shopkeeper_paise", "commission_snapshot_json"):
        item.pop(hidden_k, None)
    attach_token_qr(item, size_px=220, base_url=_resolve_public_base_url(conn), secret_key=app.config.get("SECRET_KEY", ""))
    conn.close()
    html = render_template("pass_download.html", pass_info=item)
    if request.args.get("dl") == "1":
        safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "", item["booking_ref"] or str(apt_id))
        return Response(
            html,
            mimetype="text/html",
            headers={"Content-Disposition": f'attachment; filename="SlotNow-Pass-{safe_ref}.html"'},
        )
    return html

    live_wait = calculate_waiting_time(conn, apt["center_id"], apt["service_id"], today_str, None)
    if live_wait:
        cur.execute(
            "UPDATE appointments SET estimated_wait_mins = ?, estimated_start_time = ? WHERE id = ?",
            (live_wait["estimated_wait_mins"], live_wait["estimated_start_time"], apt_id),
        )

    conn.commit()
    conn.close()
    flash(f"Checked in! Your live token {apt['token_number']} is now active in the center queue.", "success")
    return redirect(url_for("appointments", highlight=apt["booking_ref"]))


@app.route("/appointments/<int:apt_id>/cancel", methods=["POST"])
@login_required
def cancel_appointment(apt_id):
    """Cancel an appointment and synchronize live queue state."""
    conn = get_db_connection()
    cur = conn.cursor()
    apt = cur.execute(
        "SELECT * FROM appointments WHERE id = ? AND user_id = ?",
        (apt_id, session["user_id"]),
    ).fetchone()

    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("appointments"))

    if apt["status"] in ("Completed", "Cancelled", "In Progress", "No Show"):
        conn.close()
        flash("This appointment cannot be cancelled.", "warning")
        return redirect(url_for("appointments"))

    old_status = apt["status"]
    if apt["payment_mode"] == "online_prepaid" and apt["payment_status"] == "paid_online":
        cur.execute("UPDATE appointments SET status = 'Cancelled', payment_status = 'refund_pending' WHERE id = ?", (apt_id,))
    else:
        cur.execute("UPDATE appointments SET status = 'Cancelled' WHERE id = ?", (apt_id,))
    sync_queue_on_status_change(conn, apt, old_status, "Cancelled")
    conn.commit()
    conn.close()
    flash(f"Appointment {apt['booking_ref']} has been cancelled.", "info")
    return redirect(url_for("appointments"))


@app.route("/appointments/<int:apt_id>/reschedule", methods=["POST"])
@login_required
def reschedule_appointment(apt_id):
    """Reschedule an existing appointment with conflict, date, and operating-hours validation."""
    new_date = request.form.get("new_date", "").strip()
    new_time = request.form.get("new_time", "").strip()
    today_str = datetime.now().strftime("%Y-%m-%d")

    if not new_date or not new_time:
        flash("Please select both a valid date and time slot to reschedule.", "warning")
        return redirect(url_for("appointments"))

    if _parse_date_strict(new_date) is None:
        flash("Please select a valid date.", "danger")
        return redirect(url_for("appointments"))
    if new_date < today_str:
        flash("Cannot reschedule to a past date.", "danger")
        return redirect(url_for("appointments"))
    if new_date > (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d"):
        flash("Appointments can only be rescheduled up to 30 days in advance.", "warning")
        return redirect(url_for("appointments"))

    conn = get_db_connection()
    cur = conn.cursor()
    apt = cur.execute(
        "SELECT * FROM appointments WHERE id = ? AND user_id = ?",
        (apt_id, session["user_id"]),
    ).fetchone()

    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("appointments"))

    if apt["status"] not in ("Pending", "Confirmed"):
        conn.close()
        flash("Only pending or confirmed appointments can be rescheduled.", "warning")
        return redirect(url_for("appointments"))

    conflict = cur.execute(
        """
        SELECT id FROM appointments
        WHERE user_id = ? AND id != ? AND appointment_date = ? AND appointment_time = ?
          AND status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
        """,
        (session["user_id"], apt_id, new_date, new_time),
    ).fetchone()
    if conflict:
        conn.close()
        flash("You already have another active appointment at that date and time.", "danger")
        return redirect(url_for("appointments"))

    slot_check = get_smart_slot_recommendations(
        conn, apt["center_id"], apt["service_id"], new_date
    )
    if slot_check["is_closed"]:
        conn.close()
        flash("Service center is closed on the chosen date.", "danger")
        return redirect(url_for("appointments"))

    target_slot = next(
        (s for s in slot_check["all_slots"] if s["time"] == new_time), None
    )
    if not target_slot or not target_slot["is_available"]:
        conn.close()
        flash("Selected reschedule slot is full or elapsed. Please pick another time.", "danger")
        return redirect(url_for("appointments"))

    wait_info = calculate_waiting_time(
        conn, apt["center_id"], apt["service_id"], new_date, new_time
    )
    est_wait = wait_info["estimated_wait_mins"] if wait_info else target_slot["expected_wait_mins"]
    est_start = wait_info["estimated_start_time"] if wait_info else target_slot["estimated_start_time"]

    old_status = apt["status"]
    cur.execute(
        """
        UPDATE appointments
        SET appointment_date = ?, appointment_time = ?, booking_mode = 'scheduled',
            estimated_wait_mins = ?, estimated_start_time = ?, status = 'Confirmed'
        WHERE id = ?
        """,
        (new_date, new_time, est_wait, est_start, apt_id),
    )
    sync_queue_on_status_change(conn, apt, old_status, "Confirmed")
    conn.commit()
    conn.close()
    flash(
        f"Appointment {apt['booking_ref']} rescheduled to {new_date} at {new_time} (Est. wait: ~{est_wait} mins).",
        "success",
    )
    return redirect(url_for("appointments", highlight=apt["booking_ref"]))


@app.route("/api/appointments/live")
@login_required
def api_live_appointments():
    """Return live queue token and wait-time updates for the signed-in user's appointments."""
    conn = get_db_connection()
    cur = conn.cursor()
    today_str = datetime.now().strftime("%Y-%m-%d")

    rows = cur.execute(
        """
        SELECT a.id, a.booking_ref, a.token_number, a.center_id, a.service_id,
               a.appointment_date, a.appointment_time, a.status,
               a.estimated_wait_mins, a.estimated_start_time,
               q.current_token_number, q.current_queue_length, q.ongoing_services, q.queue_status
        FROM appointments a
        LEFT JOIN queue_records q ON a.center_id = q.center_id
        WHERE a.user_id = ? AND a.status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
        """,
        (session["user_id"],),
    ).fetchall()

    updates = []
    for r in rows:
        d = dict(r)
        if d["appointment_date"] == today_str:
            w = calculate_waiting_time(
                conn,
                d["center_id"],
                d["service_id"],
                d["appointment_date"],
                None if d["status"] == "Checked In" else d["appointment_time"],
            )
            if w:
                d["live_wait_mins"] = w["estimated_wait_mins"]
                d["live_start_time"] = w["estimated_start_time"]
                d["queue_status"] = w["queue_status"]
        updates.append(d)

    conn.close()
    return jsonify(
        {
            "status": "ok",
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "appointments": updates,
        }
    )


# ==============================================================================
# USER AUTHENTICATION & PROFILE MANAGEMENT
# ==============================================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    """User and Administrator Sign-In."""
    next_url = _safe_next_url(request.args.get("next") or request.form.get("next"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        _rl_key = f"login:{request.remote_addr}:{email}"
        if _auth_rate_limited(_rl_key):
            flash("Too many sign-in attempts. Please wait 15 minutes and try again.", "danger")
            return render_template("login.html", next_url=next_url or ""), 429
        password = request.form.get("password", "")

        conn = get_db_connection()
        user = conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = ?", (email,)
        ).fetchone()
        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            acct_status = (dict(user).get("account_status") or "active").lower()
            if acct_status in ("suspended", "deactivated"):
                flash(f"This account is currently {acct_status}. Contact SlotNow Admin Support for reactivation.", "danger")
                return render_template("login.html", next_url=next_url or "")

            _auth_clear(_rl_key)
            session.clear()
            session["user_id"] = user["id"]
            session["user_name"] = user["full_name"]
            session["user_email"] = user["email"]
            session["user_role"] = user["role"]

            if user["role"] == "shopkeeper" and _shopkeeper_needs_terms(user["id"]):
                flash("Please review and personally accept the Vendor Partner Terms to activate your workspace.", "warning")
                return redirect(url_for("vendor_accept_terms"))

            flash(f"Welcome back, {user['full_name']}!", "success")
            if next_url:
                return redirect(next_url)
            if user["role"] == "admin":
                return redirect(url_for("admin_dashboard"))
            if user["role"] == "shopkeeper":
                return redirect(url_for("shopkeeper_dashboard"))
            return redirect(url_for("index"))

        _auth_record_failure(_rl_key)
        flash("Invalid email address or password. Please try again.", "danger")

    return render_template("login.html", next_url=next_url or "")


@app.route("/auth/google")
def google_auth_start():
    """Initiate Google OAuth 2.0 sign-in when configured, or sign into a Google-linked Workspace demo account."""
    client_id = app.config.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    client_secret = app.config.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    next_url = _safe_next_url(request.args.get("next"))

    if client_id and client_secret:
        state = secrets.token_urlsafe(24)
        session["google_oauth_state"] = state
        if next_url:
            session["google_oauth_next"] = next_url
        redirect_uri = url_for("google_auth_callback", _external=True)
        params = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "prompt": "select_account",
            }
        )
        return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")

    # Demo sign-in exists ONLY in explicit demo mode, and never grants Admin.
    if not app.config.get("DEMO_MODE"):
        flash("Google sign-in is not configured yet. Please sign in with email and password.", "warning")
        return redirect(url_for("login"))
    demo_role = request.args.get("account", "customer").strip().lower()
    if demo_role == "shopkeeper":
        demo_email = "shopkeeper@smartservice.io"
    else:
        demo_email = "aarav@example.com"
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE LOWER(email) = ?", (demo_email,)).fetchone()
    conn.close()
    if user and user["role"] != "admin":
        session.clear()
        session["user_id"] = user["id"]
        session["user_name"] = user["full_name"]
        session["user_email"] = user["email"]
        session["user_role"] = user["role"]
        flash(f"Signed in as {user['full_name']} (demo mode).", "success")
        if next_url:
            return redirect(next_url)
        if user["role"] == "shopkeeper":
            return redirect(url_for("shopkeeper_dashboard"))
        return redirect(url_for("index"))
    return redirect(url_for("login"))


@app.route("/auth/google/callback")
def google_auth_callback():
    """Complete Google OAuth 2.0 callback, upsert local SlotNow account, and establish session."""
    client_id = app.config.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    client_secret = app.config.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    code = request.args.get("code", "")
    state = request.args.get("state", "")
    expected_state = session.pop("google_oauth_state", None)
    next_url = _safe_next_url(session.pop("google_oauth_next", None))

    if not code or not state or state != expected_state or not client_id or not client_secret:
        flash("Google OAuth verification could not be completed. Try again or use standard login.", "warning")
        return redirect(url_for("login"))

    try:
        token_data = urllib.parse.urlencode(
            {
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": url_for("google_auth_callback", _external=True),
                "grant_type": "authorization_code",
            }
        ).encode("utf-8")
        token_req = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=token_data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(token_req, timeout=10) as resp:
            tokens = json.loads(resp.read().decode("utf-8"))

        info_req = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {tokens.get('access_token', '')}"},
        )
        with urllib.request.urlopen(info_req, timeout=10) as resp:
            profile_info = json.loads(resp.read().decode("utf-8"))
    except Exception:
        flash("Could not exchange token with Google OAuth endpoint.", "danger")
        return redirect(url_for("login"))

    if not profile_info.get("verified_email"):
        flash("Google account email is not verified. Please verify it with Google first.", "danger")
        return redirect(url_for("login"))
    google_sub = str(profile_info.get("id") or "")
    email = (profile_info.get("email") or "").strip().lower()
    full_name = (profile_info.get("name") or email.split("@")[0] or "Google User").strip()
    if not email:
        flash("Google account did not return an email address.", "danger")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
    if user:
        linked_sub = (dict(user).get("google_sub") or "")
        if not linked_sub or (google_sub and linked_sub != google_sub):
            conn.close()
            flash("An account with this email already exists. Sign in with your password instead.", "warning")
            return redirect(url_for("login"))
        if (dict(user).get("account_status") or "active").lower() in ("suspended", "deactivated"):
            conn.close()
            flash("This account is currently suspended. Contact SlotNow Admin Support.", "danger")
            return redirect(url_for("login"))
    if not user:
        cur.execute(
            """
            INSERT INTO users (full_name, email, phone, password_hash, role, city, security_question, security_answer_hash, google_sub, created_at)
            VALUES (?, ?, ?, ?, 'customer', '', '', ?, ?, ?)
            """,
            (
                full_name,
                email,
                "",
                generate_password_hash(secrets.token_urlsafe(32)),
                generate_password_hash(secrets.token_urlsafe(32)),
                google_sub,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
        user = cur.execute("SELECT * FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
    conn.close()

    session.clear()
    session["user_id"] = user["id"]
    session["user_name"] = user["full_name"]
    session["user_email"] = user["email"]
    session["user_role"] = user["role"]
    flash(f"Welcome {user['full_name']}! Signed in with Google.", "success")
    return redirect(next_url or url_for("index"))


@app.route("/register", methods=["GET", "POST"])
def register():
    """New Customer Registration with password hashing and security question."""
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        city = request.form.get("city", "Meerut").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        security_question = request.form.get(
            "security_question", "What is your favorite city?"
        ).strip()
        security_answer = request.form.get("security_answer", "").strip().lower()

        if not all([full_name, email, phone, password]):
            flash("All fields are required to create your account.", "danger")
            return render_template("register.html")

        if not _valid_email(email):
            flash("Please enter a valid email address.", "danger")
            return render_template("register.html")
        if not _valid_phone(phone):
            flash("Please enter a valid phone number (10-15 digits).", "danger")
            return render_template("register.html")
        if len(password) < 8 or len(password) > 128:
            flash("Password must be 8-128 characters long.", "warning")
            return render_template("register.html")

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html")

        conn = get_db_connection()
        cur = conn.cursor()
        existing = cur.execute(
            "SELECT id FROM users WHERE LOWER(email) = ?", (email,)
        ).fetchone()
        if existing:
            conn.close()
            flash("An account with this email already exists. Please sign in.", "warning")
            return redirect(url_for("login"))

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(
            """
            INSERT INTO users (
                full_name, email, phone, password_hash, role,
                city, security_question, security_answer_hash, created_at
            ) VALUES (?, ?, ?, ?, 'customer', ?, ?, ?, ?)
            """,
            (
                full_name,
                email,
                phone,
                generate_password_hash(password),
                city,
                security_question,
                generate_password_hash(security_answer or secrets.token_urlsafe(32)),
                now_str,
            ),
        )
        new_user_id = cur.lastrowid
        conn.commit()
        conn.close()

        session.clear()
        session["user_id"] = new_user_id
        session["user_name"] = full_name
        session["user_email"] = email
        session["user_role"] = "customer"
        flash("Account created! Welcome to SlotNow.", "success")
        return redirect(url_for("index"))

    return render_template("register.html")


def _send_reset_email(to_email, reset_url):
    """Send password-reset email via SMTP when configured. Returns True if sent."""
    host = app.config.get("SMTP_HOST") or ""
    if not host:
        return False
    msg = EmailMessage()
    msg["Subject"] = "Reset your SlotNow password"
    msg["From"] = app.config.get("SMTP_FROM") or app.config.get("SMTP_USERNAME") or "no-reply@slotnow.local"
    msg["To"] = to_email
    msg.set_content(
        "We received a request to reset your SlotNow password.\n\n"
        f"Open this link within 60 minutes to set a new password:\n{reset_url}\n\n"
        "If you did not request this, ignore this email."
    )
    with smtplib.SMTP(host, int(app.config.get("SMTP_PORT") or 587), timeout=15) as smtp:
        smtp.starttls()
        if app.config.get("SMTP_USERNAME"):
            smtp.login(app.config["SMTP_USERNAME"], app.config.get("SMTP_PASSWORD") or "")
        smtp.send_message(msg)
    return True


@app.route("/reset-password", methods=["POST"])
def reset_password():
    """Request a single-use, expiring password-reset link (no security-question reset)."""
    email = request.form.get("email", "").strip().lower()
    rl_key = f"reset:{request.remote_addr}:{email}"
    if _auth_rate_limited(rl_key, limit=5):
        flash("Too many reset requests. Please wait 15 minutes and try again.", "danger")
        return redirect(url_for("login")), 429
    _auth_record_failure(rl_key)
    generic = "If an account exists for that email, a password reset link has been sent."
    if not _valid_email(email):
        flash(generic, "info")
        return redirect(url_for("login"))
    conn = get_db_connection()
    user = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
    if user:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        now = datetime.now()
        conn.execute(
            "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (user["id"], token_hash,
             (now + timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S"),
             now.strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        reset_url = url_for("reset_password_token", token=raw_token, _external=True)
        try:
            sent = _send_reset_email(email, reset_url)
        except Exception:
            sent = False
        if not sent and app.config.get("DEMO_MODE"):
            # Local demo only: surface the link so the flow can be evaluated without SMTP.
            flash(f"Demo mode reset link: {reset_url}", "info")
    conn.close()
    flash(generic, "info")
    return redirect(url_for("login"))


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password_token(token):
    """Set a new password using a single-use reset token."""
    token_hash = hashlib.sha256((token or "").encode()).hexdigest()
    conn = get_db_connection()
    row = conn.execute(
        "SELECT * FROM password_reset_tokens WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    valid = bool(row) and not row["used_at"] and row["expires_at"] >= datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not valid:
        conn.close()
        flash("This reset link is invalid or expired. Please request a new one.", "danger")
        return redirect(url_for("login"))
    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if len(new_password) < 8 or len(new_password) > 128:
            conn.close()
            flash("Password must be 8-128 characters long.", "warning")
            return render_template("reset_password.html", token=token)
        if new_password != confirm:
            conn.close()
            flash("Passwords do not match.", "danger")
            return render_template("reset_password.html", token=token)
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                     (generate_password_hash(new_password), row["user_id"]))
        conn.execute("UPDATE password_reset_tokens SET used_at = ? WHERE id = ?",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), row["id"]))
        conn.commit()
        conn.close()
        session.clear()
        flash("Your password has been reset. You can now sign in with your new password.", "success")
        return redirect(url_for("login"))
    conn.close()
    return render_template("reset_password.html", token=token)


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("index"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    """Complete Profile: Avatar upload, personal info, saved addresses, favorites, preferences & security."""
    conn = get_db_connection()
    cur = conn.cursor()

    if request.method == "POST":
        action = request.form.get("action", "update_profile")
        if action == "update_profile":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()
            city = request.form.get("city", "").strip()
            if full_name and phone:
                cur.execute(
                    "UPDATE users SET full_name = ?, phone = ?, city = ? WHERE id = ?",
                    (full_name, phone, city, session["user_id"]),
                )
                session["user_name"] = full_name
                conn.commit()
                flash("Profile details updated.", "success")
        elif action == "upload_avatar":
            try:
                rel = _save_uploaded_image(request.files.get("avatar_image"), session["user_id"], subdir="avatars", file_prefix="user")
                if not rel:
                    raise ValueError("Choose a PNG, JPG, or WEBP profile photo.")
                cur.execute("UPDATE users SET avatar_url = ? WHERE id = ?", (rel, session["user_id"]))
                conn.commit()
                flash("Profile photograph updated.", "success")
            except ValueError as exc:
                flash(str(exc), "danger")
        elif action == "add_address":
            label = (request.form.get("addr_label", "Home").strip() or "Home")[:24]
            line = request.form.get("addr_line", "").strip()[:140]
            addr_city = request.form.get("addr_city", "").strip()[:48]
            addr_pin = request.form.get("addr_pincode", "").strip()[:12]
            if line:
                u_row = cur.execute("SELECT saved_addresses_json FROM users WHERE id = ?", (session["user_id"],)).fetchone()
                addrs = _safe_json_list(u_row["saved_addresses_json"] if u_row else "[]")
                addrs.append({"id": secrets.token_hex(4), "label": label, "line": line, "city": addr_city, "pincode": addr_pin})
                cur.execute("UPDATE users SET saved_addresses_json = ? WHERE id = ?", (json.dumps(addrs[-8:]), session["user_id"]))
                conn.commit()
                flash(f"Saved address '{label}' added.", "success")
        elif action == "delete_address":
            aid = request.form.get("address_id", "").strip()
            u_row = cur.execute("SELECT saved_addresses_json FROM users WHERE id = ?", (session["user_id"],)).fetchone()
            addrs = [a for a in _safe_json_list(u_row["saved_addresses_json"] if u_row else "[]") if a.get("id") != aid]
            cur.execute("UPDATE users SET saved_addresses_json = ? WHERE id = ?", (json.dumps(addrs), session["user_id"]))
            conn.commit()
            flash("Saved address removed.", "info")
        elif action == "update_notifications":
            prefs = {
                "email": request.form.get("pref_email") == "1",
                "sms": request.form.get("pref_sms") == "1",
                "queue": request.form.get("pref_queue") == "1",
                "promos": request.form.get("pref_promos") == "1",
            }
            cur.execute("UPDATE users SET notification_prefs_json = ? WHERE id = ?", (json.dumps(prefs), session["user_id"]))
            conn.commit()
            flash("Notification preferences saved.", "success")
        elif action == "update_security":
            hint = request.form.get("two_factor_hint", "").strip()[:80]
            sec_q = request.form.get("security_question", "").strip()[:120]
            sec_ans = request.form.get("security_answer", "").strip().lower()
            if sec_q and sec_ans:
                cur.execute(
                    "UPDATE users SET two_factor_hint = ?, security_question = ?, security_answer_hash = ? WHERE id = ?",
                    (hint, sec_q, generate_password_hash(sec_ans), session["user_id"]),
                )
            else:
                cur.execute("UPDATE users SET two_factor_hint = ? WHERE id = ?", (hint, session["user_id"]))
            conn.commit()
            flash("Security & privacy settings updated.", "success")
        elif action == "change_password":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            user_row = cur.execute(
                "SELECT password_hash FROM users WHERE id = ?", (session["user_id"],)
            ).fetchone()
            if user_row and check_password_hash(user_row["password_hash"], current_pw):
                if len(new_pw) >= 6:
                    cur.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ?",
                        (generate_password_hash(new_pw), session["user_id"]),
                    )
                    conn.commit()
                    flash("Password updated.", "success")
                else:
                    flash("New password must be at least 6 characters.", "warning")
            else:
                flash("Current password was incorrect.", "danger")

    user = dict(
        cur.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    )
    saved_addresses = _safe_json_list(user.get("saved_addresses_json"))
    try:
        notif_prefs = json.loads(user.get("notification_prefs_json") or "{}")
    except (ValueError, TypeError):
        notif_prefs = {}
    notif_prefs.setdefault("email", True)
    notif_prefs.setdefault("sms", True)
    notif_prefs.setdefault("queue", True)
    notif_prefs.setdefault("promos", False)

    favorites = [
        dict(r)
        for r in cur.execute(
            """
            SELECT sc.id, sc.name, sc.city, sc.area, sc.rating, sc.review_count, sc.image_url, sc.logo_url,
                   cat.name as category_name
            FROM customer_favorites cf
            JOIN service_centers sc ON cf.center_id = sc.id
            JOIN service_categories cat ON sc.category_id = cat.id
            WHERE cf.user_id = ?
            ORDER BY cf.id DESC
            """,
            (session["user_id"],),
        ).fetchall()
    ]

    history = [
        {
            k: v
            for k, v in dict(r).items()
            if k not in (
                "commission_type_snapshot",
                "commission_value_snapshot",
                "commission_amount_snapshot_paise",
                "net_shopkeeper_paise",
                "commission_snapshot_json",
            )
        }
        for r in cur.execute(
            """
            SELECT a.*, sc.name as center_name, sc.city as center_city, s.name as service_name, s.price, cat.name as category_name
            FROM appointments a
            JOIN service_centers sc ON a.center_id = sc.id
            JOIN services s ON a.service_id = s.id
            JOIN service_categories cat ON sc.category_id = cat.id
            WHERE a.user_id = ?
            ORDER BY a.created_at DESC
            """,
            (session["user_id"],),
        ).fetchall()
    ]

    profile_stats = {
        "total": len(history),
        "active": sum(1 for h in history if h["status"] in ("Pending", "Confirmed", "Checked In", "In Progress")),
        "completed": sum(1 for h in history if h["status"] == "Completed"),
        "cancelled": sum(1 for h in history if h["status"] == "Cancelled"),
        "total_spend": sum(h["price"] for h in history if h["status"] != "Cancelled"),
        "favorites_count": len(favorites),
    }

    conn.close()
    return render_template(
        "profile.html",
        user=user,
        history=history,
        profile_stats=profile_stats,
        saved_addresses=saved_addresses,
        notif_prefs=notif_prefs,
        favorites=favorites,
    )


@app.route("/providers/<int:center_id>/favorite", methods=["POST"])
@login_required
def toggle_favorite_provider(center_id):
    """Toggle saved favourite status for a customer's provider."""
    conn = get_db_connection()
    if not conn.execute("SELECT id FROM service_centers WHERE id = ?", (center_id,)).fetchone():
        conn.close()
        abort(404)
    existing = conn.execute(
        "SELECT id FROM customer_favorites WHERE user_id = ? AND center_id = ?",
        (session["user_id"], center_id),
    ).fetchone()
    if existing:
        conn.execute("DELETE FROM customer_favorites WHERE id = ?", (existing["id"],))
        is_fav = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO customer_favorites (user_id, center_id, created_at) VALUES (?, ?, ?)",
            (session["user_id"], center_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        is_fav = True
    conn.commit()
    conn.close()
    if request.is_json or request.headers.get("Accept", "").startswith("application/json"):
        return jsonify({"status": "ok", "center_id": center_id, "is_favorite": is_fav})
    flash("Added to favourite providers." if is_fav else "Removed from favourites.", "info")
    return _redirect_back_or("service_details", center_id=center_id)


@app.route("/profile/export.json")
@login_required
def export_customer_privacy_data():
    """Allow authenticated users to export their personal account and booking data cleanly (no internal platform data)."""
    conn = get_db_connection()
    u = dict(
        conn.execute(
            "SELECT id, full_name, email, phone, role, city, saved_addresses_json, notification_prefs_json, created_at FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()
    )
    apts = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.booking_ref, a.token_number, a.appointment_date, a.appointment_time,
                   a.status, a.payment_mode, a.payment_status, sc.name as provider_name, s.name as service_name, s.price
            FROM appointments a
            JOIN service_centers sc ON a.center_id = sc.id
            JOIN services s ON a.service_id = s.id
            WHERE a.user_id = ?
            ORDER BY a.id DESC
            """,
            (session["user_id"],),
        ).fetchall()
    ]
    conn.close()
    payload = json.dumps({"profile": u, "appointments": apts}, indent=2)
    return Response(
        payload,
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=slotnow_personal_data.json"},
    )


# ==============================================================================
# ADMINISTRATOR DASHBOARD & OPERATIONS COMMAND CENTER
# ==============================================================================

def _build_admin_context(conn, period="weekly", scope="all"):
    """Build shared Administrator workspace data with genuine-vs-demo isolation and DB analytics."""
    cur = conn.cursor()
    today_dt = datetime.now()
    today_str = today_dt.strftime("%Y-%m-%d")

    period_clean = (period or "weekly").strip().lower()
    if period_clean not in ("daily", "weekly", "monthly"):
        period_clean = "weekly"
    scope_clean = (scope or "all").strip().lower()
    if scope_clean not in ("all", "genuine", "demo"):
        scope_clean = "all"

    apt_scope_sql = "1=1"
    if scope_clean == "genuine":
        apt_scope_sql = "COALESCE(a.is_demo, 0) = 0"
    elif scope_clean == "demo":
        apt_scope_sql = "COALESCE(a.is_demo, 0) = 1"

    period_date_sql = "1=1"
    if period_clean == "daily":
        period_date_sql = "a.appointment_date >= ?"
        period_param = [(today_dt - timedelta(days=1)).strftime("%Y-%m-%d")]
    elif period_clean == "weekly":
        period_date_sql = "a.appointment_date >= ?"
        period_param = [(today_dt - timedelta(days=7)).strftime("%Y-%m-%d")]
    else:
        period_date_sql = "a.appointment_date >= ?"
        period_param = [(today_dt - timedelta(days=30)).strftime("%Y-%m-%d")]

    stats = {
        "total_customers": cur.execute("SELECT COUNT(*) as c FROM users WHERE role = 'customer'").fetchone()["c"],
        "genuine_customers": cur.execute("SELECT COUNT(*) as c FROM users WHERE role = 'customer' AND COALESCE(is_demo, 0) = 0").fetchone()["c"],
        "demo_customers": cur.execute("SELECT COUNT(*) as c FROM users WHERE role = 'customer' AND COALESCE(is_demo, 0) = 1").fetchone()["c"],
        "total_centers": cur.execute("SELECT COUNT(*) as c FROM service_centers").fetchone()["c"],
        "genuine_centers": cur.execute("SELECT COUNT(*) as c FROM service_centers WHERE COALESCE(is_demo_location, 0) = 0 OR id <= 13").fetchone()["c"],
        "demo_centers": cur.execute("SELECT COUNT(*) as c FROM service_centers WHERE COALESCE(is_demo_location, 0) = 1 AND id > 13").fetchone()["c"],
        "active_vendors": cur.execute("SELECT COUNT(*) as c FROM service_centers WHERE COALESCE(vendor_status, 'active') = 'active'").fetchone()["c"],
        "suspended_vendors": cur.execute("SELECT COUNT(*) as c FROM service_centers WHERE COALESCE(vendor_status, 'active') = 'suspended'").fetchone()["c"],
        "total_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments").fetchone()["c"],
        "genuine_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE COALESCE(is_demo, 0) = 0").fetchone()["c"],
        "demo_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE COALESCE(is_demo, 0) = 1").fetchone()["c"],
        "todays_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE appointment_date = ?", (today_str,)).fetchone()["c"],
        "pending_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')").fetchone()["c"],
        "completed_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE status = 'Completed'").fetchone()["c"],
        "cancelled_appointments": cur.execute("SELECT COUNT(*) as c FROM appointments WHERE status = 'Cancelled'").fetchone()["c"],
        "open_tickets": cur.execute("SELECT COUNT(*) as c FROM support_tickets WHERE status != 'Resolved'").fetchone()["c"],
        "pending_onboarding": cur.execute("SELECT COUNT(*) as c FROM vendor_onboarding_requests WHERE status IN ('pending_review', 'under_review', 'pending_agreement')").fetchone()["c"],
        "pending_payout_requests": cur.execute("SELECT COUNT(*) as c FROM payout_requests WHERE status = 'pending'").fetchone()["c"],
    }

    # DB-computed scoped analytics (Req 9 & 10)
    scoped_agg = cur.execute(
        f"""
        SELECT COUNT(*) as total,
               SUM(CASE WHEN a.status = 'Completed' THEN 1 ELSE 0 END) as completed,
               SUM(CASE WHEN a.status IN ('Cancelled', 'No Show') THEN 1 ELSE 0 END) as cancelled,
               SUM(CASE WHEN a.status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress') THEN 1 ELSE 0 END) as active
        FROM appointments a
        WHERE {apt_scope_sql} AND {period_date_sql}
        """,
        period_param,
    ).fetchone()
    sc_tot = int(scoped_agg["total"] or 0)
    sc_comp = int(scoped_agg["completed"] or 0)
    sc_canc = int(scoped_agg["cancelled"] or 0)
    sc_act = int(scoped_agg["active"] or 0)
    completion_rate = round((sc_comp / sc_tot) * 100.0, 1) if sc_tot else 0.0
    cancellation_rate = round((sc_canc / sc_tot) * 100.0, 1) if sc_tot else 0.0

    bucket_expr = "SUBSTR(a.appointment_date, 1, 7)" if period_clean == "monthly" else "a.appointment_date"
    trend_rows = cur.execute(
        f"""
        SELECT {bucket_expr} as bucket,
               COUNT(*) as total,
               SUM(CASE WHEN a.status = 'Completed' THEN 1 ELSE 0 END) as completed,
               SUM(CASE WHEN a.status = 'Cancelled' THEN 1 ELSE 0 END) as cancelled
        FROM appointments a
        WHERE {apt_scope_sql}
        GROUP BY {bucket_expr}
        ORDER BY bucket DESC
        LIMIT 12
        """
    ).fetchall()
    trend_rows = list(reversed(trend_rows))

    peak_hour_rows = [
        dict(r)
        for r in cur.execute(
            f"""
            SELECT SUBSTR(a.appointment_time, 1, 2) || ':00' as hour_label,
                   COUNT(*) as count
            FROM appointments a
            WHERE {apt_scope_sql} AND length(a.appointment_time) >= 2
            GROUP BY SUBSTR(a.appointment_time, 1, 2)
            ORDER BY count DESC
            LIMIT 8
            """
        ).fetchall()
    ]

    city_analytics = [
        dict(r)
        for r in cur.execute(
            f"""
            SELECT sc.city, sc.state, COUNT(DISTINCT sc.id) as centers_count,
                   COUNT(a.id) as bookings_count,
                   SUM(CASE WHEN a.status = 'Completed' THEN 1 ELSE 0 END) as completed_count
            FROM service_centers sc
            LEFT JOIN appointments a ON a.center_id = sc.id AND {apt_scope_sql}
            GROUP BY sc.city
            ORDER BY bookings_count DESC, centers_count DESC
            LIMIT 10
            """
        ).fetchall()
    ]

    categories = [dict(r) for r in cur.execute("SELECT * FROM service_categories ORDER BY id ASC").fetchall()]
    centers = _enrich_centers_with_metrics(
        conn,
        cur.execute(
            """
            SELECT sc.*, cat.name as category_name,
                   cat.slug as category_slug, cat.icon as category_icon, cat.accent_color,
                   u.full_name as owner_name, u.email as owner_email, u.phone as owner_phone,
                   COALESCE(u.account_status, 'active') as owner_account_status
            FROM service_centers sc
            JOIN service_categories cat ON sc.category_id = cat.id
            LEFT JOIN users u ON sc.owner_user_id = u.id
            ORDER BY sc.id ASC
            """
        ).fetchall(),
        include_internal=True,
    )

    appointments_list = [
        dict(r)
        for r in cur.execute(
            """
            SELECT a.*, sc.name as center_name, s.name as service_name, cat.name as category_name
            FROM appointments a
            JOIN service_centers sc ON a.center_id = sc.id
            JOIN services s ON a.service_id = s.id
            JOIN service_categories cat ON sc.category_id = cat.id
            ORDER BY COALESCE(a.is_demo, 0) ASC, a.appointment_date DESC, a.appointment_time DESC, a.id DESC
            LIMIT 250
            """
        ).fetchall()
    ]

    for c in centers:
        c_active = [
            a for a in appointments_list
            if a["center_id"] == c["id"]
            and a["status"] in ("In Progress", "Checked In", "Confirmed", "Pending")
        ]
        c_active.sort(key=lambda a: (0 if a["appointment_date"] == today_str else 1, a["appointment_date"], a["appointment_time"]))
        c["active_floor_apts"] = c_active

    customers = [dict(r) for r in cur.execute("SELECT * FROM users ORDER BY COALESCE(is_demo, 0) ASC, created_at DESC LIMIT 200").fetchall()]
    admin_users = [dict(r) for r in cur.execute("SELECT id, full_name, email FROM users WHERE role = 'admin' ORDER BY id ASC").fetchall()]
    staff_list = [
        dict(r)
        for r in cur.execute(
            """
            SELECT st.*, sc.name as center_name
            FROM staff st
            JOIN service_centers sc ON st.center_id = sc.id
            ORDER BY st.center_id ASC, st.id ASC
            LIMIT 200
            """
        ).fetchall()
    ]
    services_list = [
        dict(r)
        for r in cur.execute(
            """
            SELECT s.*, sc.name as center_name, cat.name as category_name
            FROM services s
            JOIN service_centers sc ON s.center_id = sc.id
            JOIN service_categories cat ON s.category_id = cat.id
            ORDER BY s.center_id ASC, s.id ASC
            LIMIT 250
            """
        ).fetchall()
    ]
    operating_hours_list = [
        dict(r)
        for r in cur.execute(
            """
            SELECT oh.*, sc.name as center_name
            FROM operating_hours oh
            JOIN service_centers sc ON oh.center_id = sc.id
            ORDER BY oh.center_id ASC, oh.id ASC
            LIMIT 200
            """
        ).fetchall()
    ]
    support_tickets = [
        dict(r)
        for r in cur.execute(
            """
            SELECT st.*, au.full_name as assigned_admin_name
            FROM support_tickets st
            LEFT JOIN users au ON st.assigned_to_user_id = au.id
            ORDER BY CASE WHEN st.status = 'Open' THEN 0 WHEN st.status = 'In Review' THEN 1 ELSE 2 END, st.id DESC
            """
        ).fetchall()
    ]
    cat_chart = [
        dict(r)
        for r in cur.execute(
            f"""
            SELECT cat.name, cat.slug,
                   COUNT(a.id) as count,
                   SUM(CASE WHEN a.status = 'Completed' THEN 1 ELSE 0 END) as completed_count,
                   COALESCE(SUM(CASE WHEN a.status = 'Completed' THEN a.gross_amount_paise ELSE 0 END), 0) as gross_paise
            FROM service_categories cat
            LEFT JOIN service_centers sc ON sc.category_id = cat.id
            LEFT JOIN appointments a ON a.center_id = sc.id AND {apt_scope_sql}
            GROUP BY cat.id
            ORDER BY cat.id ASC
            """
        ).fetchall()
    ]
    google_status = {
        "maps_js_api": bool(app.config.get("GOOGLE_MAPS_API_KEY")),
        "oauth_enabled": bool(app.config.get("GOOGLE_OAUTH_CLIENT_ID") and app.config.get("GOOGLE_OAUTH_CLIENT_SECRET")),
        "maps_key_masked": (app.config.get("GOOGLE_MAPS_API_KEY", "")[:8] + "...") if app.config.get("GOOGLE_MAPS_API_KEY") else "",
        "oauth_client_id": app.config.get("GOOGLE_OAUTH_CLIENT_ID", ""),
    }
    finance_overview = get_admin_finance_overview(conn, scope=scope_clean)
    payout_batches = [
        dict(r)
        for r in cur.execute(
            """
            SELECT pb.*, sc.name as provider_name, sc.city as provider_city
            FROM payout_batches pb
            JOIN service_centers sc ON pb.provider_id = sc.id
            ORDER BY pb.id DESC
            LIMIT 120
            """
        ).fetchall()
    ]
    payout_requests = [
        dict(r)
        for r in cur.execute(
            """
            SELECT pr.*, sc.name as provider_name, sc.city as provider_city,
                   sc.commission_type, sc.commission_value_bp,
                   pb.batch_ref, pb.utr_reference, pb.settlement_status as batch_settlement_status,
                   pb.settlement_channel, pb.receipt_number
            FROM payout_requests pr
            JOIN service_centers sc ON pr.provider_id = sc.id
            LEFT JOIN payout_batches pb ON pr.payout_batch_id = pb.id
            ORDER BY CASE WHEN pr.status IN ('pending', 'approved', 'processing') THEN 0 ELSE 1 END, pr.id DESC
            LIMIT 120
            """
        ).fetchall()
    ]
    bank_map = {}
    for b_row in cur.execute("SELECT provider_id, bank_name, account_number_masked, ifsc_code, verification_status FROM vendor_bank_accounts").fetchall():
        bank_map[b_row["provider_id"]] = dict(b_row)
    for c in centers:
        c["bank_account"] = bank_map.get(c["id"])
        c["permitted_modes_list"] = get_vendor_permitted_modes(conn, c["id"])
    for pr in payout_requests:
        pr["bank_account"] = bank_map.get(pr["provider_id"])
        pr["permitted_modes_list"] = get_vendor_permitted_modes(conn, pr["provider_id"])
        if pr["status"] == "pending":
            if int(pr.get("is_demo") or 0) == 1:
                pr["live_reconciled_net_paise"] = pr["requested_net_paise"]
                pr["live_reconciled_online_paise"] = pr["requested_gross_paise"] - pr["requested_commission_paise"]
                pr["live_reconciled_dues_paise"] = pr["requested_dues_adjusted_paise"]
            else:
                live_sum = get_provider_financial_summary(conn, pr["provider_id"])
                pr["live_reconciled_net_paise"] = live_sum["net_eligible_payout_paise"] if live_sum else pr["requested_net_paise"]
                pr["live_reconciled_online_paise"] = live_sum["unbatched_online_paise"] if live_sum else pr["requested_net_paise"]
                pr["live_reconciled_dues_paise"] = live_sum["outstanding_dues_paise"] if live_sum else pr["requested_dues_adjusted_paise"]
        else:
            pr["live_reconciled_net_paise"] = pr.get("approved_net_paise") or pr["requested_net_paise"]
    onboarding_requests = [
        dict(r)
        for r in cur.execute(
            """
            SELECT vor.*, cat.name as category_name
            FROM vendor_onboarding_requests vor
            LEFT JOIN service_categories cat ON vor.category_id = cat.id
            ORDER BY CASE WHEN vor.status IN ('pending_review', 'under_review', 'pending_agreement') THEN 0 ELSE 1 END, vor.id DESC
            LIMIT 100
            """
        ).fetchall()
    ]
    for onb in onboarding_requests:
        onb["documents_list"] = _safe_json_list(onb.get("documents_json"))

    audit_logs = [
        dict(r)
        for r in cur.execute(
            """
            SELECT al.*, sc.name as provider_name
            FROM settlement_audit_logs al
            LEFT JOIN service_centers sc ON al.provider_id = sc.id
            ORDER BY al.id DESC
            LIMIT 60
            """
        ).fetchall()
    ]
    shopkeeper_users = [
        dict(r)
        for r in cur.execute(
            "SELECT id, full_name, email, COALESCE(account_status, 'active') as account_status FROM users WHERE role = 'shopkeeper' ORDER BY id ASC"
        ).fetchall()
    ]

    analytics = {
        "period": period_clean,
        "scope": scope_clean,
        "scoped_total": sc_tot,
        "scoped_completed": sc_comp,
        "scoped_cancelled": sc_canc,
        "scoped_active": sc_act,
        "completion_rate": completion_rate,
        "cancellation_rate": cancellation_rate,
        "trend_labels": [r["bucket"] for r in trend_rows],
        "trend_bookings": [int(r["total"]) for r in trend_rows],
        "trend_completed": [int(r["completed"] or 0) for r in trend_rows],
        "trend_cancelled": [int(r["cancelled"] or 0) for r in trend_rows],
        "peak_hours": peak_hour_rows,
        "city_analytics": city_analytics,
        "category_performance": cat_chart,
    }

    return {
        "stats": stats,
        "analytics": analytics,
        "categories": categories,
        "centers": centers,
        "appointments": appointments_list,
        "customers": customers,
        "admin_users": admin_users,
        "staff_list": staff_list,
        "services_list": services_list,
        "operating_hours_list": operating_hours_list,
        "support_tickets": support_tickets,
        "cat_chart": cat_chart,
        "google_status": google_status,
        "finance_overview": finance_overview,
        "payout_batches": payout_batches,
        "payout_requests": payout_requests,
        "onboarding_requests": onboarding_requests,
        "audit_logs": audit_logs,
        "shopkeeper_users": shopkeeper_users,
    }


@app.route("/admin")
@admin_required
def admin_dashboard():
    """Comprehensive Administrator Console Overview with Daily/Weekly/Monthly & Scope analytics."""
    conn = get_db_connection()
    ctx = _build_admin_context(
        conn,
        period=request.args.get("period", "weekly"),
        scope=request.args.get("scope", "all"),
    )
    conn.close()
    return render_template("admin.html", **ctx)


@app.route("/admin/google-config", methods=["POST"])
@admin_required
def admin_update_google_config():
    """Save optional Google Maps Platform API key and Google OAuth 2.0 credentials to .env and live config."""
    maps_key = request.form.get("google_maps_api_key", "").strip()
    oauth_id = request.form.get("google_oauth_client_id", "").strip()
    oauth_secret = request.form.get("google_oauth_client_secret", "").strip()

    if maps_key:
        app.config["GOOGLE_MAPS_API_KEY"] = maps_key
        os.environ["GOOGLE_MAPS_API_KEY"] = maps_key
    elif "clear_maps_key" in request.form:
        app.config["GOOGLE_MAPS_API_KEY"] = ""
        os.environ["GOOGLE_MAPS_API_KEY"] = ""

    if oauth_id:
        app.config["GOOGLE_OAUTH_CLIENT_ID"] = oauth_id
        os.environ["GOOGLE_OAUTH_CLIENT_ID"] = oauth_id
    if oauth_secret:
        app.config["GOOGLE_OAUTH_CLIENT_SECRET"] = oauth_secret
        os.environ["GOOGLE_OAUTH_CLIENT_SECRET"] = oauth_secret

    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    existing_lines = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            existing_lines = f.read().splitlines()

    kv = {
        "GOOGLE_MAPS_API_KEY": app.config.get("GOOGLE_MAPS_API_KEY", ""),
        "GOOGLE_OAUTH_CLIENT_ID": app.config.get("GOOGLE_OAUTH_CLIENT_ID", ""),
        "GOOGLE_OAUTH_CLIENT_SECRET": app.config.get("GOOGLE_OAUTH_CLIENT_SECRET", ""),
    }
    updated_keys = set()
    out_lines = []
    for line in existing_lines:
        stripped = line.strip()
        matched_key = next((k for k in kv if stripped.startswith(f"{k}=")), None)
        if matched_key:
            out_lines.append(f"{matched_key}={kv[matched_key]}")
            updated_keys.add(matched_key)
        else:
            out_lines.append(line)
    for k, v in kv.items():
        if k not in updated_keys:
            out_lines.append(f"{k}={v}")

    with open(env_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")

    flash("Google integration settings updated live.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/queue/update", methods=["POST"])
@admin_required
def admin_update_queue():
    """Admin live queue control: update queue length, ongoing services, and current token."""
    center_id = int(request.form.get("center_id", 0))
    queue_length = max(0, int(request.form.get("current_queue_length", 0)))
    ongoing_services = max(0, int(request.form.get("ongoing_services", 0)))
    current_token = request.form.get("current_token_number", "A-101").strip()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE queue_records
        SET current_queue_length = ?, ongoing_services = ?,
            current_token_number = ?, last_updated = ?
        WHERE center_id = ?
        """,
        (
            queue_length,
            ongoing_services,
            current_token,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            center_id,
        ),
    )
    _recompute_center_queue_status(conn, center_id)
    conn.commit()
    conn.close()
    flash("Live queue metrics updated and waiting times recalculated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/queue/advance", methods=["POST"])
@admin_required
def admin_advance_queue():
    """One-click Call Next Token / Advance Queue for a center floor."""
    center_id = int(request.form.get("center_id", 0))
    today_str = datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db_connection()
    cur = conn.cursor()

    # 1. If there is a next Checked In (or Confirmed today) appointment, move it into service
    next_apt = cur.execute(
        """
        SELECT * FROM appointments
        WHERE center_id = ? AND appointment_date = ?
          AND status IN ('Checked In', 'Confirmed', 'Pending')
        ORDER BY CASE WHEN status = 'Checked In' THEN 0 ELSE 1 END, appointment_time ASC, id ASC
        LIMIT 1
        """,
        (center_id, today_str),
    ).fetchone()

    if next_apt:
        old_status = next_apt["status"]
        cur.execute("UPDATE appointments SET status = 'In Progress' WHERE id = ?", (next_apt["id"],))
        sync_queue_on_status_change(conn, next_apt, old_status, "In Progress")
        msg = f"Called next token {next_apt['token_number']} ({next_apt['customer_name']}) into service."
    else:
        q = cur.execute("SELECT * FROM queue_records WHERE center_id = ?", (center_id,)).fetchone()
        if q:
            prefix, num = _extract_token_parts(q["current_token_number"])
            new_token = f"{prefix}{num + 1}"
            new_q_len = max(0, int(q["current_queue_length"]) - 1)
            new_completed = int(q["tokens_completed_today"]) + 1
            cur.execute(
                """
                UPDATE queue_records
                SET current_queue_length = ?, tokens_completed_today = ?,
                    current_token_number = ?, last_updated = ?
                WHERE center_id = ?
                """,
                (new_q_len, new_completed, new_token, now_str, center_id),
            )
            _recompute_center_queue_status(conn, center_id)
            msg = f"Advanced walk-in counter to token {new_token}."
        else:
            msg = "Queue record not found."

    conn.commit()
    conn.close()
    flash(msg, "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/appointment/status", methods=["POST"])
@admin_required
def admin_update_appointment_status():
    """Update status of any appointment and atomically generate commission ledger on completion."""
    apt_id = request.form.get("appointment_id", type=int) or 0
    new_status = request.form.get("status", "Confirmed").strip()

    conn = get_db_connection()
    apt = conn.execute("SELECT booking_ref FROM appointments WHERE id = ?", (apt_id,)).fetchone()
    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("admin_dashboard"))

    try:
        res = transition_appointment_status_with_ledger(
            conn, apt_id, new_status, session.get("user_id"), session.get("user_role")
        )
        flash(
            f"Appointment {apt['booking_ref']} updated from {res['old_status']} to {res['new_status']}.",
            "success",
        )
    except ValueError as exc:
        flash(str(exc), "warning")
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/staff/toggle", methods=["POST"])
@admin_required
def admin_toggle_staff():
    """Toggle staff availability, add new specialist, or remove staff member."""
    action = request.form.get("action", "toggle")
    conn = get_db_connection()
    cur = conn.cursor()

    if action == "toggle":
        staff_id = int(request.form.get("staff_id", 0))
        row = cur.execute("SELECT center_id FROM staff WHERE id = ?", (staff_id,)).fetchone()
        cur.execute(
            "UPDATE staff SET is_available = CASE WHEN is_available = 1 THEN 0 ELSE 1 END WHERE id = ?",
            (staff_id,),
        )
        if row:
            _recompute_center_queue_status(conn, row["center_id"])
        flash("Staff availability updated; waiting time estimates adjusted.", "success")
    elif action == "add":
        center_id = int(request.form.get("center_id", 1))
        name = request.form.get("name", "").strip()
        role_title = request.form.get("role_title", "").strip()
        specialization = request.form.get("specialization", "").strip()
        experience = int(request.form.get("experience_years", 4))
        if name and role_title:
            cur.execute(
                """
                INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load)
                VALUES (?, ?, ?, ?, ?, 1, 0)
                """,
                (center_id, name, role_title, specialization or "General Specialist", experience),
            )
            _recompute_center_queue_status(conn, center_id)
            flash(f"Added specialist {name}.", "success")
    elif action == "delete":
        staff_id = int(request.form.get("staff_id", 0))
        row = cur.execute("SELECT center_id, name FROM staff WHERE id = ?", (staff_id,)).fetchone()
        if row:
            cur.execute("DELETE FROM staff WHERE id = ?", (staff_id,))
            _recompute_center_queue_status(conn, row["center_id"])
            flash(f"Removed specialist {row['name']}.", "info")

    conn.commit()
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/service/update", methods=["POST"])
@admin_required
def admin_update_service():
    """Update service duration, price, or active visibility."""
    service_id = int(request.form.get("service_id", 0))
    avg_duration_mins = max(5, int(request.form.get("avg_duration_mins", 30)))
    price = max(0.0, float(request.form.get("price", 500.0)))
    is_active = 1 if request.form.get("is_active", "1") == "1" else 0

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "UPDATE services SET avg_duration_mins = ?, price = ?, is_active = ? WHERE id = ?",
        (avg_duration_mins, price, is_active, service_id),
    )
    conn.commit()
    conn.close()
    flash("Service duration, pricing, and status updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/service/add", methods=["POST"])
@admin_required
def admin_add_service():
    """Add a new service package to an existing service center."""
    center_id = int(request.form.get("center_id", 1))
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "Certified diagnostic & service package.").strip()
    device_type = request.form.get("device_or_vehicle_type", "All").strip()
    avg_duration_mins = max(5, int(request.form.get("avg_duration_mins", 30)))
    price = max(0.0, float(request.form.get("price", 999.0)))

    if not name:
        flash("Service name is required.", "warning")
        return redirect(url_for("admin_dashboard"))

    conn = get_db_connection()
    cur = conn.cursor()
    center = cur.execute("SELECT category_id FROM service_centers WHERE id = ?", (center_id,)).fetchone()
    if center:
        cur.execute(
            """
            INSERT INTO services (center_id, category_id, name, description, device_or_vehicle_type, avg_duration_mins, price, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (center_id, center["category_id"], name, description, device_type or "All", avg_duration_mins, price),
        )
        conn.commit()
        flash(f"Added service '{name}'.", "success")
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/hours/update", methods=["POST"])
@admin_required
def admin_update_hours():
    """Update operating hours or closed status for a service center."""
    hours_id = int(request.form.get("hours_id", 0))
    open_time = request.form.get("open_time", "09:00").strip()
    close_time = request.form.get("close_time", "18:00").strip()
    is_closed = 1 if request.form.get("is_closed") == "1" else 0

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "UPDATE operating_hours SET open_time = ?, close_time = ?, is_closed = ? WHERE id = ?",
        (open_time, close_time, is_closed, hours_id),
    )
    conn.commit()
    conn.close()
    flash("Operating hours updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/center/add", methods=["POST"])
@admin_required
def admin_add_center():
    """Onboard a new service provider with initial queue, specialist, service, and hours."""
    category_id = int(request.form.get("category_id", 1))
    name = request.form.get("name", "").strip()
    address = request.form.get("address", "").strip()
    state = request.form.get("state", "Uttar Pradesh").strip()
    city = request.form.get("city", "Meerut").strip()
    area = request.form.get("area", "").strip()
    pincode = request.form.get("pincode", "250001").strip()
    latitude = float(request.form.get("latitude", 28.9845))
    longitude = float(request.form.get("longitude", 77.7064))
    phone = request.form.get("phone", "+91 121 402 8899").strip()
    email = request.form.get("email", "contact@slotnow.co.in").strip()
    description = request.form.get("description", "Verified SlotNow local service provider.").strip()

    if not name or not address:
        flash("Provider name and address are required.", "warning")
        return redirect(url_for("admin_dashboard"))

    conn = get_db_connection()
    cur = conn.cursor()
    cat = cur.execute("SELECT image_url FROM service_categories WHERE id = ?", (category_id,)).fetchone()
    img_url = cat["image_url"] if cat else "/static/images/clinic.jpg"

    cur.execute(
        """
        INSERT INTO service_centers (
            category_id, name, address, state, city, area, pincode,
            latitude, longitude, phone, email, rating, review_count,
            is_popular, is_demo_location, image_url, description
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0, 0, 1, ?, ?)
        """,
        (category_id, name, address, state, city, area, pincode, latitude, longitude, phone, email, img_url, description),
    )
    new_cid = cur.lastrowid
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prefix = "".join(ch for ch in name.upper() if ch.isalpha())[:2] or "SC"
    cur.execute(
        """
        INSERT INTO queue_records (center_id, current_queue_length, ongoing_services, tokens_completed_today, current_token_number, queue_status, last_updated)
        VALUES (?, 1, 1, 0, ?, 'Low', ?)
        """,
        (new_cid, f"{prefix}-101", now_str),
    )
    cur.execute(
        "INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load) VALUES (?, ?, 'Lead Specialist', 'General Operations', 6, 1, 0)",
        (new_cid, f"Lead Specialist ({name[:14]})"),
    )
    cur.execute(
        "INSERT INTO services (center_id, category_id, name, description, device_or_vehicle_type, avg_duration_mins, price, is_active) VALUES (?, ?, 'Standard Consultation / Service', 'Complete baseline diagnostic and service package.', 'All', 30, 899.0, 1)",
        (new_cid, category_id),
    )
    cur.executemany(
        "INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed) VALUES (?, ?, ?, ?, 0)",
        [
            (new_cid, "Monday - Friday", "09:00", "19:00"),
            (new_cid, "Saturday", "09:00", "18:00"),
            (new_cid, "Sunday", "10:00", "16:00"),
        ],
    )
    conn.commit()
    conn.close()
    flash(f"New service center '{name}' onboarded.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/center/toggle-popular", methods=["POST"])
@admin_required
def admin_toggle_popular():
    """Toggle featured/popular badge on a service center."""
    center_id = int(request.form.get("center_id", 0))
    conn = get_db_connection()
    conn.execute(
        "UPDATE service_centers SET is_popular = CASE WHEN is_popular = 1 THEN 0 ELSE 1 END WHERE id = ?",
        (center_id,),
    )
    conn.commit()
    conn.close()
    flash("Center featured status updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/support/status", methods=["POST"])
@admin_required
def admin_update_support_status():
    """Update status, priority, assignment, and resolution note for any support ticket."""
    ticket_id = int(request.form.get("ticket_id", 0))
    new_status = request.form.get("status", "Resolved").strip()
    if new_status not in ("Open", "In Review", "Resolved"):
        new_status = "Resolved"
    priority = request.form.get("priority", "").strip()
    if priority not in ("High", "Medium", "Low"):
        priority = None
    assigned_id = request.form.get("assigned_to_user_id", type=int)
    admin_response = request.form.get("admin_response", "").strip()
    resolution_note = request.form.get("resolution_note", "").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db_connection()
    tkt = conn.execute("SELECT * FROM support_tickets WHERE id = ?", (ticket_id,)).fetchone()
    if tkt:
        eff_prio = priority or tkt["priority"] or "Medium"
        eff_assign = assigned_id if assigned_id else tkt["assigned_to_user_id"]
        eff_resp = admin_response if admin_response else tkt["admin_response"]
        eff_res_note = resolution_note if resolution_note else tkt["resolution_note"]
        resolved_at = now_str if new_status == "Resolved" else (tkt["resolved_at"] or "")
        conn.execute(
            """
            UPDATE support_tickets
            SET status = ?, priority = ?, assigned_to_user_id = ?,
                admin_response = ?, resolution_note = ?, updated_at = ?, resolved_at = ?
            WHERE id = ?
            """,
            (new_status, eff_prio, eff_assign, eff_resp, eff_res_note, now_str, resolved_at, ticket_id),
        )
        if tkt["user_id"]:
            add_notification(
                conn,
                f"Support Ticket #{ticket_id} · {new_status}",
                eff_resp or f"Your support ticket '{tkt['subject']}' is now {new_status}.",
                target_role=tkt["user_role"] or "customer",
                user_id=tkt["user_id"],
                level="success" if new_status == "Resolved" else "info",
                link_url="/support",
            )
        conn.commit()
    conn.close()
    flash(f"Support ticket #{ticket_id} updated ({new_status}).", "success")
    return _redirect_back_or("admin_support_page")


# ==============================================================================
# JSON REST API ENDPOINTS (DYNAMIC WAIT-TIME, SLOTS, SIMULATOR & SUPPORT)
# ==============================================================================

@app.route("/api/centers")
def api_centers():
    """Return unique service providers with distance, live wait, slot capacity & smart recommendation explanations."""
    category_slug = request.args.get("category", "").strip()
    search_q = request.args.get("q", "").strip()
    state_filter = request.args.get("state", "").strip()
    city_filter = request.args.get("city", "").strip()
    max_budget = request.args.get("budget", type=float)
    max_wait = request.args.get("max_wait", type=int)
    user_lat = request.args.get("lat", type=float)
    user_lng = request.args.get("lng", type=float)
    sort_by = request.args.get("sort", "recommended").strip().lower()

    conn = get_db_connection()
    centers = _query_filtered_centers(conn, category_slug, search_q, state_filter, city_filter)
    conn.close()

    if user_lat is None or user_lng is None:
        # Resolve city center coords when user selects a city without GPS
        if city_filter:
            match_city = next((c for c in Config.CITY_COORDINATES if c["city"].lower() == city_filter.lower()), None)
            if match_city:
                user_lat, user_lng = match_city["lat"], match_city["lng"]

    out = []
    for c in centers:
        if max_budget is not None and (c.get("min_price") or 0) > max_budget:
            continue
        wm = c.get("wait_metrics") or {}
        est_w = int(wm.get("estimated_wait_mins") or 0)
        if max_wait is not None and est_w > max_wait:
            continue
        dist_km = _haversine_km(user_lat, user_lng, c.get("latitude"), c.get("longitude")) if (user_lat is not None and user_lng is not None) else None
        c["distance_km"] = dist_km
        rec_slots = c.get("recommended_slots") or []
        next_slot = rec_slots[0]["time"] if rec_slots else None
        c["next_open_slot"] = next_slot
        reasons = []
        if est_w <= 15:
            reasons.append(f"Fastest wait ~{est_w}m")
        if next_slot:
            reasons.append(f"Open slot at {next_slot}")
        if dist_km is not None and dist_km <= 5.0:
            reasons.append(f"Nearby ({dist_km} km)")
        if (c.get("rating") or 0) >= 4.7:
            reasons.append(f"Top rated ★ {c['rating']}")
        if not reasons:
            reasons.append(f"From ₹{int(c.get('min_price') or 0)} · {c.get('available_slots_count', 0)} slots today")
        c["recommendation_reason"] = " · ".join(reasons[:2])
        out.append(c)

    if sort_by == "price":
        out.sort(key=lambda c: (c.get("min_price") or 0, (c.get("wait_metrics") or {}).get("estimated_wait_mins", 99)))
    elif sort_by == "distance" and user_lat is not None:
        out.sort(key=lambda c: (c.get("distance_km") if c.get("distance_km") is not None else 9999.0, (c.get("wait_metrics") or {}).get("estimated_wait_mins", 99)))
    elif sort_by == "rating":
        out.sort(key=lambda c: (-(c.get("rating") or 0), -(c.get("review_count") or 0)))
    elif sort_by == "wait":
        out.sort(key=lambda c: ((c.get("wait_metrics") or {}).get("estimated_wait_mins", 99), c.get("min_price") or 0))
    else:
        out.sort(key=lambda c: (
            (c.get("wait_metrics") or {}).get("estimated_wait_mins", 30) * 1.5
            + ((c.get("min_price") or 300) / 50.0)
            + ((c.get("distance_km") or 5.0) * 1.2)
            - ((c.get("rating") or 4.0) * 2.0)
        ))

    return jsonify({"status": "ok", "count": len(out), "centers": out})


@app.route("/api/waiting-time")
def api_waiting_time():
    """Real-time rule-based waiting time & smart slot recommendation API endpoint."""
    center_id = request.args.get("center_id", default=1, type=int)
    service_id = request.args.get("service_id", default=None, type=int)
    target_date = request.args.get("date", default=datetime.now().strftime("%Y-%m-%d"))
    target_time = request.args.get("time", default=None)

    conn = get_db_connection()
    wait_metrics = calculate_waiting_time(
        conn, center_id, service_id, target_date, target_time
    )
    recommendations = get_smart_slot_recommendations(
        conn, center_id, service_id, target_date
    )
    conn.close()

    if not wait_metrics:
        return jsonify({"status": "error", "message": "Service center not found"}), 404

    return jsonify(
        {
            "status": "ok",
            "wait_metrics": wait_metrics,
            "recommendations": recommendations,
        }
    )


@app.route("/api/simulate-preview")
def api_simulate_preview():
    """
    Non-destructive What-If waiting-time calculation preview endpoint.
    Lets visitors experiment with queue length, active staff, and ongoing services
    without mutating persistent production queue telemetry.
    """
    center_id = request.args.get("center_id", default=1, type=int)
    service_id = request.args.get("service_id", default=None, type=int)
    queue_length = request.args.get("queue_length", default=None, type=int)
    available_staff = request.args.get("available_staff", default=None, type=int)
    ongoing_services = request.args.get("ongoing_services", default=None, type=int)
    target_date = request.args.get("date", default=datetime.now().strftime("%Y-%m-%d"))
    target_time = request.args.get("time", default=None)

    conn = get_db_connection()
    baseline = calculate_waiting_time(conn, center_id, service_id, target_date, target_time)
    conn.close()
    if not baseline:
        return jsonify({"status": "error", "message": "Center not found"}), 404

    q_len = max(0, min(30, queue_length if queue_length is not None else baseline["current_queue_length"]))
    staff_cnt = max(1, min(15, available_staff if available_staff is not None else baseline["available_staff"]))
    ongoing_cnt = max(0, min(15, ongoing_services if ongoing_services is not None else baseline["ongoing_services"]))

    sim_out = compute_wait_formula(
        avg_duration=baseline["avg_duration_mins"],
        queue_length=q_len,
        ongoing_services=ongoing_cnt,
        available_staff=staff_cnt,
        slot_bookings=baseline["existing_appointments_count"],
        overlap_bookings=baseline["breakdown"].get("overlap_bookings", 0),
        category_buffer=baseline["category_buffer_mins"],
        date_to_check=target_date,
        target_time=target_time or None,
    )

    return jsonify(
        {
            "status": "ok",
            "simulated": {
                **baseline,
                "current_queue_length": q_len,
                "available_staff": staff_cnt,
                "ongoing_services": ongoing_cnt,
                **sim_out,
            },
        }
    )


@app.route("/api/queue/simulate", methods=["POST"])
@admin_required
def api_simulate_queue():
    """Admin-only live queue increment/decrement endpoint."""
    data = request.get_json(silent=True) or {}
    center_id = int(data.get("center_id", 1))
    delta = int(data.get("delta", 0))

    conn = get_db_connection()
    cur = conn.cursor()
    q = cur.execute("SELECT * FROM queue_records WHERE center_id = ?", (center_id,)).fetchone()
    if not q:
        conn.close()
        return jsonify({"status": "error", "message": "Queue record not found"}), 404

    new_len = max(0, min(40, int(q["current_queue_length"]) + delta))
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur.execute(
        "UPDATE queue_records SET current_queue_length = ?, last_updated = ? WHERE center_id = ?",
        (new_len, now_str, center_id),
    )
    _recompute_center_queue_status(conn, center_id)
    conn.commit()

    wait_metrics = calculate_waiting_time(conn, center_id)
    recommendations = get_smart_slot_recommendations(conn, center_id)
    conn.close()

    return jsonify(
        {
            "status": "ok",
            "wait_metrics": wait_metrics,
            "recommendations": recommendations,
        }
    )


@app.route("/api/support", methods=["POST"])
def api_support():
    """Persist a customer concierge support ticket from the homepage."""
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    topic = (data.get("topic") or "General Inquiry").strip()
    message = (data.get("message") or "").strip()

    if not name or not email or not message:
        return jsonify({"status": "error", "message": "Please complete name, email, and message."}), 400

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO support_tickets (user_id, name, email, topic, message, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'Open', ?)
        """,
        (session.get("user_id"), name, email, topic, message, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    ticket_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify(
        {
            "status": "ok",
            "ticket_id": ticket_id,
            "message": f"Ticket #{ticket_id} received. Our concierge team will follow up shortly.",
        }
    )


ALLOWED_ENGAGEMENT_EVENTS = {
    "hero_cta_click",
    "category_select",
    "playground_start",
    "playground_step",
    "playground_complete",
    "discovery_click",
    "business_interaction",
    "scroll_depth",
    "register_cta_click",
    "location_action",
}


@app.route("/api/engagement", methods=["POST"])
def api_record_engagement():
    """Privacy-conscious aggregate product interaction telemetry (no PII stored)."""
    data = request.get_json(silent=True) or {}
    event_name = str(data.get("event_name") or "").strip()[:48]
    if event_name not in ALLOWED_ENGAGEMENT_EVENTS:
        return jsonify({"status": "error", "message": "Unsupported event type."}), 400
    section = str(data.get("section") or "").strip()[:48]
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    # Keep only safe scalar keys, max 5 keys, no email/phone/ip
    safe_meta = {}
    for k, v in list(meta.items())[:5]:
        key = str(k)[:32]
        if key.lower() in {"email", "phone", "name", "ip", "token", "password"}:
            continue
        if isinstance(v, (str, int, float, bool)):
            safe_meta[key] = str(v)[:64] if isinstance(v, str) else v
    user_role = session.get("user_role", "guest")
    if user_role not in ("guest", "customer", "shopkeeper", "admin"):
        user_role = "guest"

    conn = get_db_connection()
    conn.execute(
        """
        INSERT INTO engagement_events (event_name, section, meta_json, user_role, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (event_name, section, json.dumps(safe_meta), user_role, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"}), 201


@app.route("/api/engagement/summary")
@admin_required
def api_engagement_summary():
    """Admin-only aggregate engagement summary without personal identifiers."""
    conn = get_db_connection()
    rows = conn.execute(
        """
        SELECT event_name, section, COUNT(*) as count
        FROM engagement_events
        GROUP BY event_name, section
        ORDER BY count DESC
        """
    ).fetchall()
    conn.close()
    return jsonify({"status": "ok", "summary": [dict(r) for r in rows]})


@app.route('/wallet')
@login_required
def wallet():
    """Customer Service Wallet: spend analytics, online/shop/refund breakdown, category chart, search & receipts."""
    q_filter = request.args.get("q", "").strip().lower()
    mode_filter = request.args.get("mode", "all").strip().lower()

    conn = get_db_connection()
    all_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.id, a.booking_ref, a.token_number, a.center_id, a.service_id,
                   a.appointment_date, a.appointment_time, a.status, a.payment_mode, a.payment_status,
                   s.name AS service_name,
                   CASE WHEN COALESCE(a.gross_amount_paise,0) > 0 THEN a.gross_amount_paise / 100.0 ELSE s.price END AS price,
                   c.name AS center_name, c.city AS center_city,
                   cat.name AS category_name
            FROM appointments a
            JOIN services s ON s.id = a.service_id
            JOIN service_centers c ON c.id = a.center_id
            JOIN service_categories cat ON c.category_id = cat.id
            WHERE a.user_id = ?
            ORDER BY a.appointment_date DESC, a.id DESC
            """,
            (session['user_id'],),
        ).fetchall()
    ]
    reviewed_ids = {
        r["center_id"]
        for r in conn.execute("SELECT DISTINCT center_id FROM reviews WHERE user_id = ?", (session['user_id'],)).fetchall()
    }
    conn.close()

    completed = [r for r in all_rows if r['status'] == 'Completed']
    cancelled_prepaid = [r for r in all_rows if r['status'] == 'Cancelled' and r.get('payment_mode') == 'online_prepaid']
    refunds_total = sum(r['price'] for r in cancelled_prepaid)
    online_total = sum(r['price'] for r in completed if r.get('payment_mode') == 'online_prepaid')
    shop_total = sum(r['price'] for r in completed if r.get('payment_mode') != 'online_prepaid')
    active_count = sum(1 for r in all_rows if r['status'] in ('Pending', 'Confirmed', 'Checked In', 'In Progress'))

    this_month_str = datetime.now().strftime("%Y-%m")
    this_month_spend = sum(r['price'] for r in completed if (r.get('appointment_date') or '').startswith(this_month_str))

    months = {}
    cat_spend = {}
    for r in completed:
        month = r['appointment_date'][:7]
        months[month] = months.get(month, 0) + r['price']
        cname = r.get('category_name') or 'Other Services'
        cat_spend[cname] = cat_spend.get(cname, 0) + r['price']
    cat_breakdown = sorted(cat_spend.items(), key=lambda x: -x[1])
    total_spend = sum(r['price'] for r in completed)

    filtered_rows = []
    for r in all_rows:
        if mode_filter == "online_prepaid" and r.get("payment_mode") != "online_prepaid":
            continue
        if mode_filter == "pay_at_shop" and r.get("payment_mode") == "online_prepaid":
            continue
        if mode_filter == "cancelled" and r.get("status") != "Cancelled":
            continue
        if q_filter:
            hay = f"{r['booking_ref']} {r.get('token_number','')} {r['service_name']} {r['center_name']} {r.get('category_name','')}".lower()
            if q_filter not in hay:
                continue
        filtered_rows.append(r)

    return render_template(
        'wallet.html',
        rows=filtered_rows,
        total_all_count=len(all_rows),
        total=total_spend,
        this_month_spend=this_month_spend,
        online_total=online_total,
        shop_total=shop_total,
        refunds_total=refunds_total,
        active_count=active_count,
        completed=completed,
        reviewed_ids=reviewed_ids,
        months=sorted(months.items(), reverse=True),
        cat_breakdown=cat_breakdown,
        q_filter=q_filter,
        mode_filter=mode_filter,
    )


@app.route("/appointments/<int:apt_id>/receipt")
@login_required
def customer_appointment_receipt(apt_id):
    """Printable/downloadable appointment receipt scoped strictly to booking owner, owning shopkeeper, or admin."""
    conn = get_db_connection()
    row = conn.execute(
        """
        SELECT a.*, sc.name as center_name, sc.address as center_address, sc.city as center_city,
               sc.state as center_state, sc.phone as center_phone, sc.owner_user_id,
               s.name as service_name, s.avg_duration_mins,
               CASE WHEN COALESCE(a.gross_amount_paise,0) > 0 THEN a.gross_amount_paise / 100.0 ELSE s.price END AS price,
               cat.name as category_name
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        JOIN service_categories cat ON sc.category_id = cat.id
        WHERE a.id = ?
        """,
        (apt_id,),
    ).fetchone()
    if not row:
        conn.close()
        abort(404)
    role = session.get("user_role")
    uid = session.get("user_id")
    if role != "admin" and row["user_id"] != uid and not (role == "shopkeeper" and row["owner_user_id"] == uid):
        conn.close()
        abort(403)
    item = dict(row)
    for hidden_k in ("commission_type_snapshot", "commission_value_snapshot", "commission_amount_snapshot_paise", "net_shopkeeper_paise", "commission_snapshot_json"):
        item.pop(hidden_k, None)
    attach_token_qr(item, size_px=112, base_url=_resolve_public_base_url(conn), secret_key=app.config.get("SECRET_KEY", ""))
    conn.close()
    return render_template("appointment_receipt.html", apt=item)


@app.route('/studio')
def studio():
    conn = get_db_connection()
    categories = [dict(r) for r in conn.execute("SELECT id, slug, name FROM service_categories ORDER BY id ASC").fetchall()]
    fav_ids = []
    if "user_id" in session:
        fav_ids = [r["center_id"] for r in conn.execute("SELECT center_id FROM customer_favorites WHERE user_id = ?", (session["user_id"],)).fetchall()]
    conn.close()
    return render_template('studio.html', categories=categories, fav_ids=fav_ids)

@app.route('/sw.js')
def service_worker():
    return app.send_static_file('sw.js')


# ==============================================================================
# SLOTNOW 5.0 — SHOPKEEPER BUSINESS, EARNINGS & SETTLEMENT WORKSPACE
# ==============================================================================

def _build_earnings_filters(provider_id):
    """Parse earnings filter query parameters cleanly."""
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    payment_mode = request.args.get("payment_mode", "all").strip()
    settlement_status = request.args.get("settlement_status", "all").strip()

    where_sql = " WHERE cl.provider_id = ?"
    params = [provider_id]

    if start_date:
        where_sql += " AND SUBSTR(cl.completed_at, 1, 10) >= ?"
        params.append(start_date)
    if end_date:
        where_sql += " AND SUBSTR(cl.completed_at, 1, 10) <= ?"
        params.append(end_date)
    if payment_mode in ("online_prepaid", "pay_at_shop"):
        where_sql += " AND cl.payment_mode = ?"
        params.append(payment_mode)
    if settlement_status in ("pending", "processing", "settled", "dues_outstanding", "dues_adjusted"):
        where_sql += " AND cl.settlement_status = ?"
        params.append(settlement_status)

    return where_sql, params, {
        "start_date": start_date,
        "end_date": end_date,
        "payment_mode": payment_mode,
        "settlement_status": settlement_status,
    }


def _compute_earnings_chart_series(conn, provider_id, granularity="daily"):
    """Build daily, weekly, or monthly earnings series in integer paise for Chart.js."""
    if granularity == "monthly":
        group_expr = "SUBSTR(completed_at, 1, 7)"
        limit = 12
    elif granularity == "weekly":
        group_expr = "STRFTIME('%Y-W%W', SUBSTR(completed_at, 1, 10))"
        limit = 12
    else:
        group_expr = "SUBSTR(completed_at, 1, 10)"
        limit = 14

    rows = conn.execute(
        f"""
        SELECT {group_expr} as bucket,
               COALESCE(SUM(gross_amount_paise), 0) as gross_paise,
               COALESCE(SUM(commission_amount_paise), 0) as commission_paise,
               COALESCE(SUM(net_shopkeeper_earnings_paise), 0) as net_paise,
               COUNT(*) as bookings_count
        FROM commission_ledger
        WHERE provider_id = ?
        GROUP BY {group_expr}
        ORDER BY bucket DESC
        LIMIT ?
        """,
        (provider_id, limit),
    ).fetchall()
    rows = list(reversed(rows))
    return {
        "granularity": granularity,
        "labels": [r["bucket"] for r in rows],
        "gross": [round(r["gross_paise"] / 100.0, 2) for r in rows],
        "commission": [round(r["commission_paise"] / 100.0, 2) for r in rows],
        "net": [round(r["net_paise"] / 100.0, 2) for r in rows],
        "counts": [int(r["bookings_count"]) for r in rows],
    }


def _build_shopkeeper_context(conn, user_id, requested_pid=None):
    """Build shared Shopkeeper workspace context reused across Overview, Queue, Slots, Services & Verify."""
    owned_centers, active_center = _resolve_shopkeeper_active_center(conn, user_id, requested_pid)
    if not active_center:
        return {
            "owned_centers": [],
            "active_center": None,
            "summary": None,
            "metrics": {},
            "appointments": [],
            "staff_list": [],
            "services_list": [],
            "operating_hours": [],
            "recent_activity": [],
            "slot_schedule_meta": {},
        }

    pid = active_center["id"]
    today_str = datetime.now().strftime("%Y-%m-%d")
    enriched = _enrich_centers_with_metrics(conn, [active_center], include_internal=True)[0]
    summary = get_provider_financial_summary(conn, pid)

    appointments_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.*, s.name as service_name, s.avg_duration_mins, s.price as service_price
            FROM appointments a
            JOIN services s ON a.service_id = s.id
            WHERE a.center_id = ?
            ORDER BY a.appointment_date DESC, a.appointment_time DESC, a.id DESC
            LIMIT 100
            """,
            (pid,),
        ).fetchall()
    ]

    metrics = {
        "todays_appointments": sum(1 for a in appointments_rows if a["appointment_date"] == today_str),
        "active_queue": sum(1 for a in appointments_rows if a["status"] in ("Checked In", "In Progress", "Confirmed", "Pending")),
        "completed_services": conn.execute(
            "SELECT COUNT(*) as c FROM appointments WHERE center_id = ? AND status = 'Completed'", (pid,)
        ).fetchone()["c"],
        "cancelled_appointments": conn.execute(
            "SELECT COUNT(*) as c FROM appointments WHERE center_id = ? AND status IN ('Cancelled', 'No Show')", (pid,)
        ).fetchone()["c"],
    }

    recent_activity = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.booking_ref, a.token_number, a.customer_name, a.status,
                   a.payment_mode, a.payment_status, a.appointment_date, a.appointment_time,
                   s.name as service_name
            FROM appointments a
            JOIN services s ON a.service_id = s.id
            WHERE a.center_id = ?
            ORDER BY a.id DESC
            LIMIT 8
            """,
            (pid,),
        ).fetchall()
    ]

    all_services_list = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM services WHERE center_id = ? ORDER BY is_active DESC, price ASC, id ASC",
            (pid,),
        ).fetchall()
    ]
    agreement_history = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM vendor_agreement_acceptances WHERE provider_id = ? ORDER BY id DESC",
            (pid,),
        ).fetchall()
    ]
    slot_schedule_meta = {
        "slot_capacity": int(active_center.get("slot_capacity") or 0),
        "default_slot_duration_mins": int(active_center.get("default_slot_duration_mins") or 30),
        "break_windows": _safe_json_list(active_center.get("break_windows_json")),
        "blocked_dates": _safe_json_list(active_center.get("blocked_dates_json")),
        "holidays": _safe_json_list(active_center.get("holidays_json")),
        "peak_hours": _safe_json_list(active_center.get("peak_hours_json"), default=["11:00", "12:00", "17:00", "18:00"]),
    }

    return {
        "owned_centers": owned_centers,
        "active_center": enriched,
        "summary": summary,
        "metrics": metrics,
        "appointments": appointments_rows,
        "staff_list": enriched["staff"],
        "services_list": all_services_list,
        "active_services_list": enriched["services"],
        "operating_hours": enriched["operating_hours"],
        "recent_activity": recent_activity,
        "slot_schedule_meta": slot_schedule_meta,
        "agreement_history": agreement_history,
    }


@app.route("/shopkeeper/dashboard")
@shopkeeper_required
def shopkeeper_dashboard():
    """SlotNow Business Workspace Overview."""
    if _shopkeeper_needs_terms(session["user_id"]):
        return redirect(url_for("vendor_accept_terms"))
    requested_pid = request.args.get("provider_id", type=int)
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], requested_pid)
    conn.close()
    return render_template("shopkeeper_dashboard.html", **ctx)


@app.route("/shopkeeper/queue/advance", methods=["POST"])
@shopkeeper_required
def shopkeeper_advance_queue():
    """Advance live floor token strictly for an owned center."""
    center_id = request.form.get("center_id", type=int) or 0
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    today_str = datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    next_apt = conn.execute(
        """
        SELECT * FROM appointments
        WHERE center_id = ? AND appointment_date = ?
          AND status IN ('Checked In', 'Confirmed', 'Pending')
        ORDER BY CASE WHEN status = 'Checked In' THEN 0 ELSE 1 END, appointment_time ASC, id ASC
        LIMIT 1
        """,
        (active_center["id"], today_str),
    ).fetchone()

    if next_apt:
        old_status = next_apt["status"]
        conn.execute("UPDATE appointments SET status = 'In Progress' WHERE id = ?", (next_apt["id"],))
        sync_queue_on_status_change(conn, next_apt, old_status, "In Progress")
        msg = f"Called next token {next_apt['token_number']} ({next_apt['customer_name']}) into service."
    else:
        q = conn.execute("SELECT * FROM queue_records WHERE center_id = ?", (active_center["id"],)).fetchone()
        if q:
            prefix, num = _extract_token_parts(q["current_token_number"])
            new_token = f"{prefix}{num + 1}"
            new_q_len = max(0, int(q["current_queue_length"]) - 1)
            new_completed = int(q["tokens_completed_today"]) + 1
            conn.execute(
                """
                UPDATE queue_records
                SET current_queue_length = ?, tokens_completed_today = ?,
                    current_token_number = ?, last_updated = ?
                WHERE center_id = ?
                """,
                (new_q_len, new_completed, new_token, now_str, active_center["id"]),
            )
            _recompute_center_queue_status(conn, active_center["id"])
            msg = f"Advanced queue token to {new_token}."
        else:
            msg = "Queue record not found."

    conn.commit()
    conn.close()
    flash(msg, "success")
    return redirect(url_for("shopkeeper_dashboard", provider_id=active_center["id"]))


@app.route("/shopkeeper/queue/update", methods=["POST"])
@shopkeeper_required
def shopkeeper_update_queue():
    """Update live queue counters strictly for an owned center."""
    center_id = request.form.get("center_id", type=int) or 0
    queue_length = max(0, request.form.get("current_queue_length", type=int) or 0)
    ongoing_services = max(0, request.form.get("ongoing_services", type=int) or 0)
    current_token = request.form.get("current_token_number", "SN-101").strip()[:20]

    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    conn.execute(
        """
        UPDATE queue_records
        SET current_queue_length = ?, ongoing_services = ?, current_token_number = ?, last_updated = ?
        WHERE center_id = ?
        """,
        (queue_length, ongoing_services, current_token, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), active_center["id"]),
    )
    _recompute_center_queue_status(conn, active_center["id"])
    conn.commit()
    conn.close()
    flash("Live queue counters updated.", "success")
    return redirect(url_for("shopkeeper_dashboard", provider_id=active_center["id"]))


@app.route("/shopkeeper/appointment/status", methods=["POST"])
@shopkeeper_required
def shopkeeper_update_appointment_status():
    """Transition an owned center's appointment status and trigger ledger posting on Completed."""
    apt_id = request.form.get("appointment_id", type=int) or 0
    new_status = request.form.get("status", "Confirmed").strip()

    conn = get_db_connection()
    apt = conn.execute("SELECT * FROM appointments WHERE id = ?", (apt_id,)).fetchone()
    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("shopkeeper_dashboard"))

    _resolve_shopkeeper_active_center(conn, session["user_id"], apt["center_id"])

    try:
        res = transition_appointment_status_with_ledger(
            conn, apt_id, new_status, session["user_id"], session.get("user_role")
        )
        flash(
            f"Booking {apt['booking_ref']} marked {res['new_status']}.",
            "success",
        )
    except ValueError as exc:
        flash(str(exc), "warning")
    pid = apt["center_id"]
    conn.close()
    return _redirect_back_or("shopkeeper_dashboard", provider_id=pid)


@app.route("/shopkeeper/appointment/confirm-payment", methods=["POST"])
@shopkeeper_required
def shopkeeper_confirm_pay_at_shop():
    """Record cash/UPI collection at counter for Pay-at-Shop appointments."""
    apt_id = request.form.get("appointment_id", type=int) or 0
    conn = get_db_connection()
    apt = conn.execute("SELECT * FROM appointments WHERE id = ?", (apt_id,)).fetchone()
    if not apt:
        conn.close()
        flash("Appointment not found.", "danger")
        return redirect(url_for("shopkeeper_dashboard"))

    _resolve_shopkeeper_active_center(conn, session["user_id"], apt["center_id"])
    if apt["payment_mode"] != "pay_at_shop":
        conn.close()
        flash("Only Pay at Shop bookings can be marked as cash/UPI collected at counter.", "warning")
        return redirect(url_for("shopkeeper_dashboard", provider_id=apt["center_id"]))
    if apt["status"] in ("Cancelled", "No Show") or apt["payment_status"] == "paid_at_shop":
        conn.close()
        flash("Counter payment cannot be recorded for this booking.", "warning")
        return redirect(url_for("shopkeeper_dashboard", provider_id=apt["center_id"]))

    conn.execute(
        "UPDATE appointments SET payment_status = 'paid_at_shop', payment_reference = ? WHERE id = ?",
        (f"SHOP-CASH-{apt['booking_ref']}", apt_id),
    )
    log_financial_audit(
        conn,
        "appointment_payment",
        apt_id,
        apt["center_id"],
        session["user_id"],
        session.get("user_role"),
        "confirmed_pay_at_shop_receipt",
        {"booking_ref": apt["booking_ref"]},
    )
    conn.commit()
    pid = apt["center_id"]
    conn.close()
    flash(f"Counter payment recorded for {apt['booking_ref']}.", "success")
    return redirect(url_for("shopkeeper_dashboard", provider_id=pid))


@app.route("/api/shopkeeper/verify-token", methods=["GET", "POST"])
@shopkeeper_required
def api_shopkeeper_verify_token():
    """Verify a customer QR payload, booking ref, or queue token strictly within the shopkeeper's center."""
    payload_data = request.get_json(silent=True) or {}
    raw_code = (
        request.args.get("code")
        or request.form.get("code")
        or payload_data.get("code")
        or ""
    ).strip()
    requested_pid = (
        request.args.get("provider_id", type=int)
        or request.form.get("provider_id", type=int)
        or payload_data.get("provider_id")
    )
    if requested_pid is not None:
        try:
            requested_pid = int(requested_pid)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "Invalid provider ID."}), 400

    url_params = extract_qr_url_params(raw_code)
    lookup_code, qr_cid = parse_token_lookup_query(raw_code)
    if not lookup_code:
        return jsonify({"status": "error", "message": "Enter a Token # (e.g. BH-115), Booking Ref, or scan QR code."}), 400

    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(
        conn,
        session["user_id"],
        requested_pid if requested_pid is not None else qr_cid,
    )
    if not active_center:
        conn.close()
        return jsonify({"status": "error", "message": "No assigned business center found."}), 403

    if qr_cid is not None and qr_cid != active_center["id"]:
        conn.close()
        return jsonify({
            "status": "error",
            "scan_state": "wrong_business",
            "message": f"QR belongs to center #{qr_cid}, not {active_center['name']}.",
        }), 403

    row = conn.execute(
        """
        SELECT a.*, s.name as service_name, s.avg_duration_mins, s.price as service_price
        FROM appointments a
        JOIN services s ON a.service_id = s.id
        WHERE a.center_id = ?
          AND (UPPER(a.booking_ref) = ? OR UPPER(a.token_number) = ?)
        ORDER BY
          CASE WHEN UPPER(a.booking_ref) = ? THEN 0 ELSE 1 END,
          CASE WHEN a.status IN ('In Progress', 'Checked In', 'Confirmed', 'Pending') THEN 0 ELSE 1 END,
          a.appointment_date DESC, a.id DESC
        LIMIT 1
        """,
        (active_center["id"], lookup_code, lookup_code, lookup_code),
    ).fetchone()
    qr_base_url = _resolve_public_base_url(conn)
    conn.close()

    if not row:
        return jsonify({
            "status": "error",
            "scan_state": "not_found",
            "message": f"No token or booking matching '{lookup_code}' found at {active_center['name']}.",
        }), 404

    match = dict(row)
    secret_key = app.config.get("SECRET_KEY", "")
    if url_params.get("k") and not verify_signed_pass_key(
        url_params["k"], match["booking_ref"], match["center_id"], match.get("qr_token") or "", secret_key
    ):
        return jsonify({
            "status": "error",
            "scan_state": "invalid_signature",
            "message": "Invalid, expired, or tampered QR verification signature.",
        }), 400

    today_str = datetime.now().strftime("%Y-%m-%d")
    st = match["status"]
    apt_dt = match.get("appointment_date") or today_str
    if st in ("Cancelled", "No Show"):
        scan_state = "cancelled"
        scan_message = f"Appointment {match['booking_ref']} was {st}. Check-in is not allowed."
    elif st == "Completed":
        scan_state = "completed"
        scan_message = f"Pass {match['booking_ref']} was already Completed and finalized."
    elif st == "Checked In":
        scan_state = "checked_in"
        scan_message = "Already Checked In — duplicate check-in blocked. Ready for service."
    elif st == "In Progress":
        scan_state = "in_progress"
        scan_message = f"Appointment {match['booking_ref']} is currently In Progress."
    elif apt_dt < today_str:
        scan_state = "expired"
        scan_message = f"Expired booking pass (scheduled for {apt_dt}). Confirm manually before proceeding."
    else:
        scan_state = "valid"
        scan_message = f"Valid Pass for {match['customer_name']} ({match['token_number'] or match['booking_ref']}). Ready for Check-In."

    attach_token_qr(match, size_px=96, base_url=qr_base_url, secret_key=secret_key)
    return jsonify({
        "status": "ok",
        "verified": True,
        "scan_state": scan_state,
        "scan_message": scan_message,
        "can_check_in": scan_state == "valid",
        "can_complete": scan_state in ("valid", "checked_in", "in_progress"),
        "center_name": active_center["name"],
        "appointment": {
            "id": match["id"],
            "center_id": match["center_id"],
            "booking_ref": match["booking_ref"],
            "token_number": match["token_number"],
            "customer_name": match["customer_name"],
            "customer_phone": match["customer_phone"],
            "customer_email": match["customer_email"],
            "service_name": match["service_name"],
            "appointment_date": match["appointment_date"],
            "appointment_time": match["appointment_time"],
            "status": match["status"],
            "payment_mode": match["payment_mode"],
            "payment_status": match["payment_status"],
            "gross_display": format_inr(match["gross_amount_paise"]),
            "net_display": format_inr(match["net_shopkeeper_paise"]),
            "qr_payload": match["qr_payload"],
            "qr_verify_url": match["qr_verify_url"],
            "qr_svg": match["qr_svg"],
        },
    })


@app.route("/shopkeeper/walkin/create", methods=["POST"])
@shopkeeper_required
def shopkeeper_create_walkin():
    """Issue a counter walk-in token with QR and commission snapshot for an owned center."""
    center_id = request.form.get("center_id", type=int) or 0
    service_id = request.form.get("service_id", type=int) or 0
    customer_name = request.form.get("customer_name", "").strip()
    customer_phone = request.form.get("customer_phone", "").strip()
    mark_paid = request.form.get("mark_paid") == "1"

    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id or None)
    if not active_center:
        conn.close()
        abort(403)
    pid = active_center["id"]

    if not customer_name or not _valid_phone(customer_phone) or not service_id:
        conn.close()
        flash("Customer name, valid phone, and service are required to issue a walk-in token.", "danger")
        return redirect(url_for("shopkeeper_dashboard", provider_id=pid))
    _hours = [dict(r) for r in conn.execute("SELECT * FROM operating_hours WHERE center_id = ?", (pid,)).fetchall()]
    _open_now, _info = is_center_open_now(_hours, center_row=active_center)
    if not _open_now and not app.config.get("DEMO_MODE"):
        conn.close()
        flash("This center is closed right now; walk-in tokens cannot be issued.", "warning")
        return redirect(url_for("shopkeeper_dashboard", provider_id=pid))

    svc = conn.execute(
        "SELECT * FROM services WHERE id = ? AND center_id = ? AND is_active = 1",
        (service_id, pid),
    ).fetchone()
    if not svc:
        conn.close()
        flash("Selected service is not available for this center.", "danger")
        return redirect(url_for("shopkeeper_dashboard", provider_id=pid))

    cur = conn.cursor()
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    booking_ref = _generate_unique_booking_ref(cur)
    token_number = generate_next_token(conn, pid)
    qr_token = secrets.token_urlsafe(9)
    comm_snap = snapshot_booking_commission(conn, pid, svc["price"])
    staff_row = cur.execute(
        "SELECT id FROM staff WHERE center_id = ? AND is_available = 1 ORDER BY active_load ASC, id ASC LIMIT 1",
        (pid,),
    ).fetchone()
    staff_id = staff_row["id"] if staff_row else None
    wait_info = calculate_waiting_time(conn, pid, service_id, today_str, None)
    est_wait = wait_info["estimated_wait_mins"] if wait_info else 15
    est_start = wait_info["estimated_start_time"] if wait_info else now.strftime("%H:%M")

    payment_status = "paid_at_shop" if mark_paid else "pending"
    payment_ref = f"SHOP-WALKIN-{booking_ref}" if mark_paid else ""
    cur.execute(
        """
        INSERT INTO appointments (
            booking_ref, token_number, qr_token, booking_mode, user_id, center_id, service_id, staff_id,
            customer_name, customer_email, customer_phone, device_or_vehicle_info,
            appointment_date, appointment_time, estimated_wait_mins,
            estimated_start_time, status, notes, created_at,
            gross_amount_paise, commission_type_snapshot, commission_value_snapshot,
            commission_amount_snapshot_paise, net_shopkeeper_paise, commission_snapshot_json,
            payment_mode, payment_status, payment_reference
        ) VALUES (?, ?, ?, 'walkin', ?, ?, ?, ?, ?, ?, ?, 'Counter Walk-In', ?, ?, ?, ?, 'Checked In', 'Issued at shop desk', ?, ?, ?, ?, ?, ?, ?, 'pay_at_shop', ?, ?)
        """,
        (
            booking_ref,
            token_number,
            qr_token,
            session["user_id"],
            pid,
            service_id,
            staff_id,
            customer_name,
            f"walkin+{booking_ref.lower()}@counter.slotnow.in",
            customer_phone,
            today_str,
            now.strftime("%H:%M"),
            est_wait,
            est_start,
            now_str,
            comm_snap["gross_paise"],
            comm_snap["commission_type"],
            comm_snap["commission_value"],
            comm_snap["commission_paise"],
            comm_snap["net_paise"],
            comm_snap["snapshot_json"],
            payment_status,
            payment_ref,
        ),
    )
    cur.execute(
        "UPDATE queue_records SET current_queue_length = current_queue_length + 1, last_updated = ? WHERE center_id = ?",
        (now_str, pid),
    )
    _recompute_center_queue_status(conn, pid)
    conn.commit()
    conn.close()
    flash(f"Walk-In Token {token_number} ({booking_ref}) issued for {customer_name}!", "success")
    return redirect(url_for("shopkeeper_dashboard", provider_id=pid, verify=booking_ref))


@app.route("/shopkeeper/staff/toggle", methods=["POST"])
@shopkeeper_required
def shopkeeper_manage_staff():
    """Toggle availability or add staff strictly for an owned center."""
    center_id = request.form.get("center_id", type=int) or 0
    action = request.form.get("action", "toggle")
    conn = get_db_connection()

    if action == "toggle":
        staff_id = request.form.get("staff_id", type=int) or 0
        row = conn.execute("SELECT center_id FROM staff WHERE id = ?", (staff_id,)).fetchone()
        if not row:
            conn.close()
            abort(404)
        _resolve_shopkeeper_active_center(conn, session["user_id"], row["center_id"])
        conn.execute(
            "UPDATE staff SET is_available = CASE WHEN is_available = 1 THEN 0 ELSE 1 END WHERE id = ?",
            (staff_id,),
        )
        _recompute_center_queue_status(conn, row["center_id"])
        pid = row["center_id"]
        flash("Staff availability updated.", "success")
    elif action == "add":
        _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
        pid = active_center["id"]
        name = request.form.get("name", "").strip()
        role_title = request.form.get("role_title", "").strip()
        specialization = request.form.get("specialization", "").strip()
        if name and role_title:
            conn.execute(
                """
                INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load)
                VALUES (?, ?, ?, ?, 4, 1, 0)
                """,
                (pid, name, role_title, specialization or "Specialist"),
            )
            _recompute_center_queue_status(conn, pid)
            flash(f"Added staff member {name}.", "success")
    else:
        conn.close()
        abort(400)

    conn.commit()
    conn.close()
    return redirect(url_for("shopkeeper_dashboard", provider_id=pid))


@app.route("/shopkeeper/service/update", methods=["POST"])
@shopkeeper_required
def shopkeeper_update_service():
    """Update pricing, duration, image, package contents, per-service capacity, or visibility."""
    service_id = request.form.get("service_id", type=int) or 0
    conn = get_db_connection()
    svc = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
    if not svc:
        conn.close()
        abort(404)
    _resolve_shopkeeper_active_center(conn, session["user_id"], svc["center_id"])

    dur = max(5, min(360, request.form.get("avg_duration_mins", type=int) or 30))
    price = max(0.0, float(request.form.get("price", svc["price"]) or 0.0))
    is_active = 1 if request.form.get("is_active", "1") == "1" else 0
    cap_override = max(0, min(50, request.form.get("slot_capacity_override", type=int) or 0))
    desc = request.form.get("description", "").strip() or svc["description"]
    name_new = request.form.get("name", "").strip() or svc["name"]
    is_pkg = 1 if request.form.get("is_package") == "1" else int(svc["is_package"] or 0) if "is_package" in svc.keys() else 0
    raw_items = [x.strip() for x in request.form.get("package_items", "").split(",") if x.strip()]
    pkg_json = json.dumps(raw_items) if raw_items else (svc["package_items_json"] if "package_items_json" in svc.keys() else "[]")

    img_url = request.form.get("image_url", "").strip() or (svc["image_url"] if "image_url" in svc.keys() else "")
    if "service_image" in request.files and request.files["service_image"].filename:
        try:
            uploaded = _save_uploaded_image(request.files["service_image"], service_id, subdir="services", file_prefix="svc")
            if uploaded:
                img_url = uploaded
        except ValueError as exc:
            flash(str(exc), "danger")
            conn.close()
            return _redirect_back_or("shopkeeper_services_page", provider_id=svc["center_id"])

    conn.execute(
        """
        UPDATE services
        SET name = ?, description = ?, avg_duration_mins = ?, price = ?, is_active = ?,
            slot_capacity_override = ?, image_url = ?, is_package = ?, package_items_json = ?
        WHERE id = ?
        """,
        (name_new, desc, dur, price, is_active, cap_override, img_url, is_pkg, pkg_json, service_id),
    )
    conn.commit()
    pid = svc["center_id"]
    conn.close()
    flash(f"Updated service '{name_new}'.", "success")
    return _redirect_back_or("shopkeeper_dashboard", provider_id=pid)


@app.route("/shopkeeper/service/add", methods=["POST"])
@shopkeeper_required
def shopkeeper_add_service():
    """Add a new service or bundled package with visual image to an owned center."""
    center_id = request.form.get("center_id", type=int) or 0
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "Standard service package.").strip()
    dur = max(5, min(360, request.form.get("avg_duration_mins", type=int) or 30))
    price = max(0.0, float(request.form.get("price", 300.0) or 0.0))
    cap_override = max(0, min(50, request.form.get("slot_capacity_override", type=int) or 0))
    is_pkg = 1 if request.form.get("is_package") == "1" else 0
    raw_items = [x.strip() for x in request.form.get("package_items", "").split(",") if x.strip()]
    cat_row = conn.execute("SELECT slug FROM service_categories WHERE id = ?", (active_center["category_id"],)).fetchone()
    default_img = CATEGORY_STOCK_IMAGES.get(cat_row["slug"] if cat_row else "healthcare", "/static/images/clinic.webp")
    img_url = request.form.get("image_url", "").strip() or default_img
    if "service_image" in request.files and request.files["service_image"].filename:
        try:
            uploaded = _save_uploaded_image(request.files["service_image"], active_center["id"], subdir="services", file_prefix="svc")
            if uploaded:
                img_url = uploaded
        except ValueError as exc:
            flash(str(exc), "danger")
            conn.close()
            return _redirect_back_or("shopkeeper_services_page", provider_id=active_center["id"])

    if name:
        conn.execute(
            """
            INSERT INTO services (
                center_id, category_id, name, description, device_or_vehicle_type,
                avg_duration_mins, price, is_active, image_url, slot_capacity_override, is_package, package_items_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
            """,
            (
                active_center["id"], active_center["category_id"], name, description,
                "Package" if is_pkg else "Standard", dur, price, img_url, cap_override, is_pkg, json.dumps(raw_items),
            ),
        )
        conn.commit()
        flash(f"Added {'package' if is_pkg else 'service'} '{name}'.", "success")
    conn.close()
    return _redirect_back_or("shopkeeper_dashboard", provider_id=active_center["id"])


@app.route("/shopkeeper/hours/update", methods=["POST"])
@shopkeeper_required
def shopkeeper_update_hours():
    """Update business operating hours for an owned center."""
    hours_id = request.form.get("hours_id", type=int) or 0
    conn = get_db_connection()
    row = conn.execute("SELECT center_id FROM operating_hours WHERE id = ?", (hours_id,)).fetchone()
    if not row:
        conn.close()
        abort(404)
    _resolve_shopkeeper_active_center(conn, session["user_id"], row["center_id"])

    open_time = request.form.get("open_time", "09:00").strip()
    close_time = request.form.get("close_time", "20:00").strip()
    is_closed = 1 if request.form.get("is_closed") == "1" else 0
    conn.execute(
        "UPDATE operating_hours SET open_time = ?, close_time = ?, is_closed = ? WHERE id = ?",
        (open_time, close_time, is_closed, hours_id),
    )
    conn.commit()
    pid = row["center_id"]
    conn.close()
    flash("Operating hours updated.", "success")
    return _redirect_back_or("shopkeeper_dashboard", provider_id=pid)


@app.route("/shopkeeper/earnings")
@shopkeeper_required
def shopkeeper_earnings():
    """Shopkeeper Earnings Analytics, Filters, Pagination, Charts & Ledger."""
    requested_pid = request.args.get("provider_id", type=int)
    granularity = request.args.get("granularity", "daily").strip()
    if granularity not in ("daily", "weekly", "monthly"):
        granularity = "daily"
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 12

    conn = get_db_connection()
    owned_centers, active_center = _resolve_shopkeeper_active_center(
        conn, session["user_id"], requested_pid
    )
    if not active_center:
        conn.close()
        return render_template(
            "shopkeeper_earnings.html",
            owned_centers=[],
            active_center=None,
            summary=None,
            ledger_rows=[],
            filters={},
            pagination={"page": 1, "total_pages": 1, "total": 0},
            chart_series={"granularity": granularity, "labels": [], "gross": [], "commission": [], "net": []},
        )

    pid = active_center["id"]
    summary = get_provider_financial_summary(conn, pid)
    where_sql, params, filters = _build_earnings_filters(pid)

    total_rows = conn.execute(
        f"SELECT COUNT(*) as c FROM commission_ledger cl {where_sql}",
        params,
    ).fetchone()["c"]
    total_pages = max(1, (total_rows + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    ledger_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT cl.*, pb.batch_ref
            FROM commission_ledger cl
            LEFT JOIN payout_batches pb ON cl.payout_batch_id = pb.id
            {where_sql}
            ORDER BY cl.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [per_page, offset],
        ).fetchall()
    ]
    for lr in ledger_rows:
        try:
            lr["snapshot_obj"] = json.loads(lr["commission_snapshot"] or "{}")
        except Exception:
            lr["snapshot_obj"] = {}

    chart_series = _compute_earnings_chart_series(conn, pid, granularity)
    conn.close()
    return render_template(
        "shopkeeper_earnings.html",
        owned_centers=owned_centers,
        active_center=active_center,
        summary=summary,
        ledger_rows=ledger_rows,
        filters=filters,
        pagination={"page": page, "total_pages": total_pages, "total": total_rows},
        chart_series=chart_series,
    )


@app.route("/api/shopkeeper/earnings")
@shopkeeper_required
def api_shopkeeper_earnings():
    """JSON chart & KPI endpoint strictly scoped to owned provider."""
    requested_pid = request.args.get("provider_id", type=int)
    granularity = request.args.get("granularity", "daily").strip()
    if granularity not in ("daily", "weekly", "monthly"):
        granularity = "daily"
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], requested_pid)
    if not active_center:
        conn.close()
        return jsonify({"status": "error", "message": "No provider assigned."}), 404
    summary = get_provider_financial_summary(conn, active_center["id"])
    series = _compute_earnings_chart_series(conn, active_center["id"], granularity)
    conn.close()
    return jsonify({"status": "ok", "summary": summary, "series": series})


@app.route("/shopkeeper/earnings/export.csv")
@shopkeeper_required
def shopkeeper_export_earnings_csv():
    """Authorized CSV export of owned provider's ledger with formula injection neutralization."""
    requested_pid = request.args.get("provider_id", type=int)
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], requested_pid)
    if not active_center:
        conn.close()
        abort(404)

    where_sql, params, _ = _build_earnings_filters(active_center["id"])
    rows = conn.execute(
        f"""
        SELECT cl.*, pb.batch_ref
        FROM commission_ledger cl
        LEFT JOIN payout_batches pb ON cl.payout_batch_id = pb.id
        {where_sql}
        ORDER BY cl.id DESC
        """,
        params,
    ).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Ledger ID", "Completed At", "Booking Ref", "Token", "Service Name",
        "Payment Mode", "Gross (INR)", "Commission Rule", "Commission (INR)",
        "Net Earnings (INR)", "Settlement Status", "Payout Batch Ref",
    ])
    for r in rows:
        try:
            snap_label = json.loads(r["commission_snapshot"] or "{}").get("label", "")
        except Exception:
            snap_label = ""
        writer.writerow([
            r["id"],
            sanitize_csv_cell(r["completed_at"]),
            sanitize_csv_cell(r["booking_ref"]),
            sanitize_csv_cell(r["token_number"]),
            sanitize_csv_cell(r["service_name"]),
            sanitize_csv_cell(r["payment_mode"]),
            f"{r['gross_amount_paise'] / 100:.2f}",
            sanitize_csv_cell(snap_label),
            f"{r['commission_amount_paise'] / 100:.2f}",
            f"{r['net_shopkeeper_earnings_paise'] / 100:.2f}",
            sanitize_csv_cell(r["settlement_status"]),
            sanitize_csv_cell(r["batch_ref"] or ""),
        ])

    filename = f"slotnow-earnings-provider-{active_center['id']}.csv"
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/shopkeeper/settlements")
@shopkeeper_required
def shopkeeper_settlements():
    """Settlement Centre: pending/processing/completed payouts, dues, UTR refs & statements."""
    requested_pid = request.args.get("provider_id", type=int)
    conn = get_db_connection()
    owned_centers, active_center = _resolve_shopkeeper_active_center(
        conn, session["user_id"], requested_pid
    )
    if not active_center:
        conn.close()
        return render_template(
            "shopkeeper_settlements.html",
            owned_centers=[],
            active_center=None,
            summary=None,
            batches=[],
            pending_online_entries=[],
            outstanding_dues_entries=[],
            audit_logs=[],
        )

    pid = active_center["id"]
    summary = get_provider_financial_summary(conn, pid)
    batches = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM payout_batches WHERE provider_id = ? ORDER BY id DESC",
            (pid,),
        ).fetchall()
    ]
    pending_online_entries = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM commission_ledger
            WHERE provider_id = ? AND payment_mode = 'online_prepaid'
              AND settlement_status IN ('pending', 'processing')
            ORDER BY id DESC
            """,
            (pid,),
        ).fetchall()
    ]
    outstanding_dues_entries = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM commission_ledger
            WHERE provider_id = ? AND payment_mode = 'pay_at_shop'
              AND settlement_status = 'dues_outstanding'
            ORDER BY id DESC
            """,
            (pid,),
        ).fetchall()
    ]
    audit_logs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM settlement_audit_logs WHERE provider_id = ? ORDER BY id DESC LIMIT 25",
            (pid,),
        ).fetchall()
    ]
    payout_requests = [
        dict(r)
        for r in conn.execute(
            """
            SELECT pr.*, pb.batch_ref, pb.utr_reference, pb.settlement_status as batch_settlement_status,
                   pb.settlement_channel, pb.receipt_number
            FROM payout_requests pr
            LEFT JOIN payout_batches pb ON pr.payout_batch_id = pb.id
            WHERE pr.provider_id = ?
            ORDER BY pr.id DESC
            LIMIT 30
            """,
            (pid,),
        ).fetchall()
    ]
    conn.close()
    return render_template(
        "shopkeeper_settlements.html",
        owned_centers=owned_centers,
        active_center=active_center,
        summary=summary,
        bank_account=summary.get("bank_account") if summary else None,
        permitted_modes=summary.get("permitted_settlement_modes") if summary else ["simulated", "manual_confirm"],
        batches=batches,
        payout_requests=payout_requests,
        pending_online_entries=pending_online_entries,
        outstanding_dues_entries=outstanding_dues_entries,
        audit_logs=audit_logs,
    )


@app.route("/shopkeeper/settlements/<int:batch_id>/statement.csv")
@login_required
def download_settlement_statement_csv(batch_id):
    """Download CSV settlement statement for a payout batch (owner shopkeeper or admin only)."""
    role = session.get("user_role")
    if role not in ("shopkeeper", "admin"):
        abort(403)

    conn = get_db_connection()
    batch = conn.execute(
        """
        SELECT pb.*, sc.name as provider_name, sc.owner_user_id
        FROM payout_batches pb
        JOIN service_centers sc ON pb.provider_id = sc.id
        WHERE pb.id = ?
        """,
        (batch_id,),
    ).fetchone()
    if not batch:
        conn.close()
        abort(404)
    if role == "shopkeeper" and batch["owner_user_id"] != session["user_id"]:
        conn.close()
        abort(403)

    entries = conn.execute(
        "SELECT * FROM commission_ledger WHERE payout_batch_id = ? ORDER BY id ASC",
        (batch_id,),
    ).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["SlotNow Settlement Statement"])
    writer.writerow(["Batch Ref", sanitize_csv_cell(batch["batch_ref"])])
    writer.writerow(["Provider", sanitize_csv_cell(batch["provider_name"])])
    writer.writerow(["Period", sanitize_csv_cell(batch["settlement_period"])])
    writer.writerow(["Status", sanitize_csv_cell(batch["settlement_status"])])
    writer.writerow(["UTR / Reference", sanitize_csv_cell(batch["utr_reference"] or "Pending")])
    writer.writerow(["Gross Revenue (INR)", f"{batch['total_gross_paise'] / 100:.2f}"])
    writer.writerow(["Total Commission (INR)", f"{batch['total_commission_paise'] / 100:.2f}"])
    writer.writerow(["Dues Adjusted (INR)", f"{batch['outstanding_dues_adjusted_paise'] / 100:.2f}"])
    writer.writerow(["Net Settlement (INR)", f"{batch['net_settlement_paise'] / 100:.2f}"])
    writer.writerow([])
    writer.writerow([
        "Ledger ID", "Booking Ref", "Token", "Service Name", "Payment Mode",
        "Gross (INR)", "Commission (INR)", "Net Earnings (INR)", "Ledger Status", "Completed At",
    ])
    for e in entries:
        writer.writerow([
            e["id"],
            sanitize_csv_cell(e["booking_ref"]),
            sanitize_csv_cell(e["token_number"]),
            sanitize_csv_cell(e["service_name"]),
            sanitize_csv_cell(e["payment_mode"]),
            f"{e['gross_amount_paise'] / 100:.2f}",
            f"{e['commission_amount_paise'] / 100:.2f}",
            f"{e['net_shopkeeper_earnings_paise'] / 100:.2f}",
            sanitize_csv_cell(e["settlement_status"]),
            sanitize_csv_cell(e["completed_at"]),
        ])

    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="statement-{batch["batch_ref"]}.csv"'},
    )


# ==============================================================================
# ADMINISTRATOR FINANCE, COMMISSION & SETTLEMENT CONSOLE ENDPOINTS
# ==============================================================================

@app.route("/admin/finance/commission", methods=["POST"])
@admin_required
def admin_update_commission_rule():
    """Configure per-provider commission type, rate/amount, settlement cycle & owner."""
    provider_id = request.form.get("provider_id", type=int) or 0
    commission_type = request.form.get("commission_type", "percentage").strip()
    raw_value = request.form.get("commission_value", "0").strip()
    settlement_cycle = request.form.get("settlement_cycle", "weekly").strip()
    owner_user_id = request.form.get("owner_user_id", type=int)

    conn = get_db_connection()
    try:
        validate_and_update_commission_rule(
            conn,
            provider_id,
            commission_type,
            raw_value,
            settlement_cycle,
            session.get("user_id"),
            session.get("user_role"),
        )
        if owner_user_id is not None:
            if owner_user_id > 0:
                sk = conn.execute(
                    "SELECT id FROM users WHERE id = ? AND role = 'shopkeeper'", (owner_user_id,)
                ).fetchone()
                if sk:
                    conn.execute(
                        "UPDATE service_centers SET owner_user_id = ? WHERE id = ?",
                        (owner_user_id, provider_id),
                    )
            else:
                conn.execute(
                    "UPDATE service_centers SET owner_user_id = NULL WHERE id = ?",
                    (provider_id,),
                )
        conn.commit()
        flash("Provider commission rule updated (existing booking snapshots preserved).", "success")
    except ValueError as exc:
        conn.rollback()
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_dashboard")


@app.route("/admin/finance/batch/create", methods=["POST"])
@admin_required
def admin_create_payout_batch():
    """Restricted direct administrator exception batch creation requiring explicit audit reason."""
    provider_id = request.form.get("provider_id", type=int) or 0
    period_label = request.form.get("settlement_period", "").strip()
    notes = request.form.get("notes", "").strip()
    allow_dues_only = request.form.get("allow_dues_only") == "1"
    exception_reason = request.form.get("exception_reason", "").strip()
    settlement_channel = request.form.get("settlement_channel", "manual_confirm").strip()

    conn = get_db_connection()
    try:
        res = create_payout_batch(
            conn,
            provider_id,
            period_label,
            session.get("user_id"),
            session.get("user_role"),
            notes=notes,
            allow_dues_only=allow_dues_only,
            is_direct_exception=True,
            exception_reason=exception_reason,
            settlement_channel=settlement_channel,
        )
        flash(
            f"Audited exception batch {res['batch_ref']} created ({res['entries_count']} entries · Net {format_inr(res['net_settlement_paise'])}).",
            "success",
        )
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "warning")
    conn.close()
    return _redirect_back_or("admin_dashboard")


@app.route("/admin/finance/batch/<int:batch_id>/process", methods=["POST"])
@admin_required
def admin_mark_batch_processing(batch_id):
    """Transition an approved batch into active transfer Processing status."""
    note = request.form.get("note", "").strip()
    conn = get_db_connection()
    try:
        res = mark_payout_batch_processing(conn, batch_id, session.get("user_id"), session.get("user_role"), note=note)
        flash(f"Batch {res['batch_ref']} moved to Processing.", "info")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "warning")
    conn.close()
    return _redirect_back_or("admin_payouts_page")


@app.route("/admin/finance/batch/<int:batch_id>/fail", methods=["POST"])
@admin_required
def admin_fail_payout_batch(batch_id):
    """Mark a payout batch transfer failed cleanly, releasing locked ledger rows."""
    reason = request.form.get("failure_reason", "").strip() or "Transfer failed by bank/desk"
    conn = get_db_connection()
    try:
        res = fail_payout_batch(conn, batch_id, reason, session.get("user_id"), session.get("user_role"))
        flash(f"Batch {res['batch_ref']} marked Failed. Ledger entries unlocked cleanly.", "warning")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_payouts_page")


@app.route("/admin/finance/batch/<int:batch_id>/settle", methods=["POST"])
@admin_required
def admin_confirm_payout_settlement(batch_id):
    """Complete settlement transfer with truthful channel enforcement (sandbox vs manual confirm vs gateway)."""
    utr_ref = request.form.get("utr_reference", "").strip()
    settlement_channel = request.form.get("settlement_channel", "").strip() or None
    is_sim = request.form.get("is_simulated") == "1"
    manual_confirmed = request.form.get("manual_confirmed") == "1"
    require_verified_bank = request.form.get("require_verified_bank") == "1"
    if is_sim and not app.config.get("DEMO_MODE"):
        flash("Simulated settlement is disabled outside demo mode.", "danger")
        return _redirect_back_or("admin_payouts_page")
    if is_sim:
        settlement_channel = "simulated"
        if not utr_ref:
            utr_ref = f"SIM-BATCH-{batch_id}-{datetime.now().strftime('%H%M%S')}"
    conn = get_db_connection()
    try:
        res = confirm_payout_batch_settlement(
            conn,
            batch_id,
            utr_ref,
            session.get("user_id"),
            session.get("user_role"),
            settlement_channel=settlement_channel,
            external_gateway_verified=False,
            require_verified_bank=require_verified_bank,
            manual_confirmed=manual_confirmed,
        )
        mode_note = (
            " (Sandbox Simulated Settlement)"
            if res["settlement_channel"] == "simulated"
            else " (Manually Confirmed External Transfer)"
        )
        flash(f"Batch {res['batch_ref']} settled with ref {res['utr_reference']}{mode_note}. Receipt {res['receipt_number']} generated.", "success")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_payouts_page")


def _build_admin_income_filters():
    """Parse admin income filter query parameters cleanly."""
    provider_id = request.args.get("provider_id", type=int)
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    payment_mode = request.args.get("payment_mode", "all").strip()
    settlement_status = request.args.get("settlement_status", "all").strip()

    where_sql = " WHERE 1=1"
    params = []

    if provider_id:
        where_sql += " AND cl.provider_id = ?"
        params.append(provider_id)
    if start_date:
        where_sql += " AND SUBSTR(cl.completed_at, 1, 10) >= ?"
        params.append(start_date)
    if end_date:
        where_sql += " AND SUBSTR(cl.completed_at, 1, 10) <= ?"
        params.append(end_date)
    if payment_mode in ("online_prepaid", "pay_at_shop"):
        where_sql += " AND cl.payment_mode = ?"
        params.append(payment_mode)
    if settlement_status in ("pending", "processing", "settled", "dues_outstanding", "dues_adjusted"):
        where_sql += " AND cl.settlement_status = ?"
        params.append(settlement_status)

    return where_sql, params, {
        "provider_id": provider_id or "",
        "start_date": start_date,
        "end_date": end_date,
        "payment_mode": payment_mode,
        "settlement_status": settlement_status,
    }


def _compute_admin_income_series(conn, granularity="daily", provider_id=None):
    """Build daily, weekly, or monthly platform income series in rupees for Chart.js."""
    if granularity == "monthly":
        group_expr = "SUBSTR(completed_at, 1, 7)"
        limit = 12
    elif granularity == "weekly":
        group_expr = "STRFTIME('%Y-W%W', SUBSTR(completed_at, 1, 10))"
        limit = 12
    else:
        group_expr = "SUBSTR(completed_at, 1, 10)"
        limit = 14

    where_sql = " WHERE 1=1"
    params = []
    if provider_id:
        where_sql += " AND provider_id = ?"
        params.append(provider_id)

    rows = conn.execute(
        f"""
        SELECT {group_expr} as bucket,
               COALESCE(SUM(gross_amount_paise), 0) as gross_paise,
               COALESCE(SUM(commission_amount_paise), 0) as income_paise,
               COALESCE(SUM(net_shopkeeper_earnings_paise), 0) as shopkeeper_net_paise,
               COUNT(*) as bookings_count
        FROM commission_ledger
        {where_sql}
        GROUP BY {group_expr}
        ORDER BY bucket DESC
        LIMIT ?
        """,
        params + [limit],
    ).fetchall()
    rows = list(reversed(rows))
    return {
        "granularity": granularity,
        "labels": [r["bucket"] for r in rows],
        "gross": [round(r["gross_paise"] / 100.0, 2) for r in rows],
        "income": [round(r["income_paise"] / 100.0, 2) for r in rows],
        "shopkeeper_net": [round(r["shopkeeper_net_paise"] / 100.0, 2) for r in rows],
        "counts": [int(r["bookings_count"]) for r in rows],
    }


@app.route("/admin/income")
@admin_required
def admin_income_dashboard():
    """Dedicated Administrator Income Dashboard for platform commissions, payouts, and ledger analytics."""
    granularity = request.args.get("granularity", "daily").strip()
    if granularity not in ("daily", "weekly", "monthly"):
        granularity = "daily"
    page = max(1, request.args.get("page", 1, type=int))
    scope = request.args.get("scope", "all").strip().lower()
    per_page = 15

    conn = get_db_connection()
    overview = get_admin_finance_overview(conn, scope=scope)
    where_sql, params, filters = _build_admin_income_filters()

    filtered_agg = conn.execute(
        f"""
        SELECT
            COALESCE(SUM(cl.gross_amount_paise), 0) as gross_paise,
            COALESCE(SUM(cl.commission_amount_paise), 0) as income_paise,
            COALESCE(SUM(cl.net_shopkeeper_earnings_paise), 0) as shopkeeper_net_paise,
            COALESCE(SUM(CASE WHEN cl.payment_mode = 'online_prepaid' THEN cl.commission_amount_paise ELSE 0 END), 0) as online_income_paise,
            COALESCE(SUM(CASE WHEN cl.payment_mode = 'pay_at_shop' THEN cl.commission_amount_paise ELSE 0 END), 0) as shop_income_paise,
            COUNT(*) as total_rows
        FROM commission_ledger cl
        {where_sql}
        """,
        params,
    ).fetchone()

    total_rows = int(filtered_agg["total_rows"])
    total_pages = max(1, (total_rows + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    ledger_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT cl.*, sc.name as provider_name, sc.city as provider_city, pb.batch_ref
            FROM commission_ledger cl
            JOIN service_centers sc ON cl.provider_id = sc.id
            LEFT JOIN payout_batches pb ON cl.payout_batch_id = pb.id
            {where_sql}
            ORDER BY cl.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [per_page, offset],
        ).fetchall()
    ]
    for lr in ledger_rows:
        try:
            lr["snapshot_obj"] = json.loads(lr["commission_snapshot"] or "{}")
        except Exception:
            lr["snapshot_obj"] = {}

    providers_list = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, city FROM service_centers ORDER BY is_popular DESC, name ASC"
        ).fetchall()
    ]
    series = _compute_admin_income_series(
        conn, granularity, filters["provider_id"] if filters["provider_id"] else None
    )
    conn.close()

    return render_template(
        "admin_income.html",
        overview=overview,
        filtered_agg={k: int(filtered_agg[k]) for k in filtered_agg.keys()},
        ledger_rows=ledger_rows,
        providers_list=providers_list,
        filters=filters,
        pagination={"page": page, "total_pages": total_pages, "total": total_rows},
        income_series=series,
    )


@app.route("/api/admin/income")
@admin_required
def api_admin_income():
    """JSON income time-series endpoint for Administrator Income Dashboard."""
    granularity = request.args.get("granularity", "daily").strip()
    if granularity not in ("daily", "weekly", "monthly"):
        granularity = "daily"
    provider_id = request.args.get("provider_id", type=int)
    conn = get_db_connection()
    overview = get_admin_finance_overview(conn)
    series = _compute_admin_income_series(conn, granularity, provider_id)
    conn.close()
    return jsonify({"status": "ok", "overview": overview, "series": series})


@app.route("/admin/finance/export.csv")
@admin_required
def admin_export_finance_csv():
    """Export platform or provider-specific financial ledger CSV."""
    where_sql, params, _ = _build_admin_income_filters()
    conn = get_db_connection()
    rows = conn.execute(
        f"""
        SELECT cl.*, sc.name as provider_name, sc.city, pb.batch_ref
        FROM commission_ledger cl
        JOIN service_centers sc ON cl.provider_id = sc.id
        LEFT JOIN payout_batches pb ON cl.payout_batch_id = pb.id
        {where_sql}
        ORDER BY cl.id DESC
        """,
        params,
    ).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Ledger ID", "Provider", "City", "Completed At", "Booking Ref", "Token",
        "Service Name", "Payment Mode", "Gross (INR)", "Commission (INR)",
        "Net Earnings (INR)", "Settlement Status", "Payout Batch Ref",
    ])
    for r in rows:
        writer.writerow([
            r["id"],
            sanitize_csv_cell(r["provider_name"]),
            sanitize_csv_cell(r["city"]),
            sanitize_csv_cell(r["completed_at"]),
            sanitize_csv_cell(r["booking_ref"]),
            sanitize_csv_cell(r["token_number"]),
            sanitize_csv_cell(r["service_name"]),
            sanitize_csv_cell(r["payment_mode"]),
            f"{r['gross_amount_paise'] / 100:.2f}",
            f"{r['commission_amount_paise'] / 100:.2f}",
            f"{r['net_shopkeeper_earnings_paise'] / 100:.2f}",
            sanitize_csv_cell(r["settlement_status"]),
            sanitize_csv_cell(r["batch_ref"] or ""),
        ])

    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="slotnow-platform-finance.csv"'},
    )


@app.route("/api/admin/finance/report")
@admin_required
def api_admin_finance_report():
    """Return platform finance summary and monthly growth for Admin Finance charts."""
    conn = get_db_connection()
    overview = get_admin_finance_overview(conn)
    conn.close()
    return jsonify({"status": "ok", "overview": overview})


@app.after_request
def _apply_safe_subpage_redirect(response):
    """Respect explicit local `next` redirect targets when Admin/Shopkeeper act from sidebar subpages."""
    if request.method == "POST" and response.status_code in (301, 302):
        if request.path.startswith("/admin/") or request.path.startswith("/shopkeeper/"):
            nxt = _safe_next_url(request.form.get("next"))
            if nxt and not request.form.get("preserve_default_redirect"):
                response.headers["Location"] = nxt
    return response


def _provision_vendor_records(
    conn,
    owner_user_id,
    business_name,
    category_id,
    address,
    state,
    city,
    area,
    pincode,
    phone,
    email,
    description,
    commission_type="percentage",
    commission_value_bp=500,
    settlement_cycle="weekly",
    vendor_status="active",
    terms_accepted=1,
    terms_version="v2.0-2026",
    terms_accepted_at="",
    service_name="Standard Consultation",
    service_price=499.0,
    service_duration=30,
    staff_name="",
    is_demo_location=0,
):
    """Provision a new service center with operating hours, queue counter, staff & initial service."""
    cur = conn.cursor()
    cat = cur.execute("SELECT id, image_url FROM service_categories WHERE id = ?", (category_id,)).fetchone()
    image_url = cat["image_url"] if cat else "/static/images/clinic.jpg"
    city_match = next(
        (c for c in Config.CITY_COORDINATES if isinstance(c, dict) and c.get("city", "").lower() == (city or "").lower()),
        None,
    )
    lat = city_match["lat"] if city_match else 28.9845
    lng = city_match["lng"] if city_match else 77.7064

    cur.execute(
        """
        INSERT INTO service_centers (
            category_id, owner_user_id, name, address, state, city, area, pincode,
            latitude, longitude, phone, email, rating, review_count, is_popular,
            is_demo_location, image_url, description,
            commission_type, commission_value_bp, settlement_cycle,
            vendor_status, slot_capacity, blocked_dates_json, holidays_json,
            peak_hours_json, terms_accepted, terms_version, terms_accepted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 4.8, 0, 0, ?, ?, ?, ?, ?, ?, ?, 0, '[]', '[]', '["11:00","12:00","17:00","18:00"]', ?, ?, ?)
        """,
        (
            category_id,
            owner_user_id,
            business_name,
            address,
            state or "Uttar Pradesh",
            city or "Meerut",
            area or "Central",
            pincode or "250001",
            lat,
            lng,
            phone,
            email,
            is_demo_location,
            image_url,
            description or f"Verified SlotNow partner in {city or 'India'}.",
            commission_type,
            commission_value_bp,
            settlement_cycle,
            vendor_status,
            terms_accepted,
            terms_version,
            terms_accepted_at,
        ),
    )
    cid = cur.lastrowid

    cur.execute(
        """
        INSERT INTO queue_records (
            center_id, current_queue_length, ongoing_services,
            tokens_completed_today, queue_status, current_token_number, last_updated
        ) VALUES (?, 0, 0, 0, 'Low', ?, ?)
        """,
        (cid, f"SN-{cid}01", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    cur.execute(
        "INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed) VALUES (?, 'Monday - Saturday', '09:00', '19:00', 0)",
        (cid,),
    )
    cur.execute(
        "INSERT INTO operating_hours (center_id, day_range, open_time, close_time, is_closed) VALUES (?, 'Sunday', '10:00', '14:00', 1)",
        (cid,),
    )
    cur.execute(
        """
        INSERT INTO staff (center_id, name, role_title, specialization, experience_years, is_available, active_load)
        VALUES (?, ?, 'Lead Specialist', 'Primary Service Desk', 5, 1, 0)
        """,
        (cid, staff_name or f"{business_name} Lead"),
    )
    cur.execute(
        """
        INSERT INTO services (center_id, category_id, name, description, device_or_vehicle_type, avg_duration_mins, price, is_active)
        VALUES (?, ?, ?, ?, 'Standard', ?, ?, 1)
        """,
        (
            cid,
            category_id,
            service_name or "Standard Consultation",
            description or "Primary verified service slot",
            max(10, int(service_duration or 30)),
            max(0.0, float(service_price or 499.0)),
        ),
    )
    return cid


def _mask_customer_name(full_name):
    """Mask full personal name for unauthenticated public QR scans while preserving pass confirmation clarity."""
    parts = [p for p in str(full_name or "").strip().split() if p]
    if not parts:
        return "Verified Guest"
    if len(parts) == 1:
        return parts[0][:2] + "***"
    return f"{parts[0]} {parts[-1][0]}."


@app.route("/pass/verify")
def pass_verify():
    """Mobile-camera-scannable digital pass verification view (protects PII while enabling authenticated ticket & vendor actions)."""
    ref = request.args.get("ref", "").strip().upper()
    token = request.args.get("token", "").strip().upper()
    cid = request.args.get("cid", type=int)
    k_param = request.args.get("k", "").strip()

    conn = get_db_connection()
    row = None
    sql_base = """
        SELECT a.*, sc.name as center_name, sc.address as center_address, sc.city as center_city,
               sc.state as center_state, sc.latitude, sc.longitude, sc.phone as center_phone, sc.owner_user_id,
               s.name as service_name, s.avg_duration_mins, s.price as service_price,
               q.current_token_number, q.queue_status
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        LEFT JOIN queue_records q ON a.center_id = q.center_id
    """
    if ref:
        sql = sql_base + " WHERE UPPER(a.booking_ref) = ?"
        params = [ref]
        if cid:
            sql += " AND a.center_id = ?"
            params.append(cid)
        row = conn.execute(sql, params).fetchone()
    elif token:
        sql = sql_base + " WHERE UPPER(a.token_number) = ?"
        params = [token]
        if cid:
            sql += " AND a.center_id = ?"
            params.append(cid)
        row = conn.execute(sql + " ORDER BY a.id DESC LIMIT 1", params).fetchone()

    pass_info = None
    can_manage = False
    is_booking_owner = False
    allow_full_pii = False
    qr_error = ""
    qr_base_url = _resolve_public_base_url(conn)
    secret_key = app.config.get("SECRET_KEY", "")

    if row:
        _uid = session.get("user_id")
        _role = session.get("user_role")
        _privileged = bool(_uid and (row["user_id"] == _uid or _role == "admin"
                                     or (_role == "shopkeeper" and row["owner_user_id"] == _uid)))
        _key_ok = bool(k_param) and verify_signed_pass_key(
            k_param, row["booking_ref"], row["center_id"], row["qr_token"] or "", secret_key
        )
        if not _privileged and not _key_ok:
            qr_error = "This pass link is missing its secure verification key. Please open the QR code from your appointment pass."
            row = None

    if row:
        uid = session.get("user_id")
        role = session.get("user_role")
        is_owner_vendor = role == "shopkeeper" and row["owner_user_id"] == uid
        is_booking_owner = bool(uid and row["user_id"] == uid)
        can_manage = bool(is_owner_vendor or role == "admin")
        allow_full_pii = bool(can_manage or is_booking_owner)

        today_str = datetime.now().strftime("%Y-%m-%d")
        st = row["status"]
        is_expired = st in ("Pending", "Confirmed") and (row["appointment_date"] or today_str) < today_str

        live_w = calculate_waiting_time(
            conn,
            row["center_id"],
            row["service_id"],
            row["appointment_date"],
            None if st == "Checked In" else row["appointment_time"],
        )
        est_wait = (
            live_w["estimated_wait_mins"]
            if live_w and st in ("Pending", "Confirmed", "Checked In")
            else int(row["estimated_wait_mins"] or 0)
        )

        cal_location = ", ".join(p for p in (row["center_name"], row["center_address"], row["center_city"], row["center_state"]) if p)
        gcal_url = _build_google_calendar_url(
            f"SlotNow: {row['service_name']} at {row['center_name']}",
            row["appointment_date"],
            row["appointment_time"],
            row["avg_duration_mins"],
            cal_location,
            f"Ref: {row['booking_ref']} · Token: {row['token_number']}",
        )
        directions_url = f"https://www.google.com/maps/dir/?api=1&destination={row['latitude']},{row['longitude']}"
        pay_st_raw = (row["payment_status"] or "pending").replace("_", " ").title()
        pass_info = {
            "id": row["id"],
            "booking_ref": row["booking_ref"],
            "token_number": row["token_number"],
            "qr_token": row["qr_token"] or "",
            "booking_mode": row["booking_mode"],
            "center_id": row["center_id"],
            "center_name": row["center_name"],
            "center_address": row["center_address"],
            "center_city": row["center_city"],
            "center_phone": row["center_phone"] if allow_full_pii else "",
            "service_name": row["service_name"],
            "service_price": float(row["service_price"] or 0),
            "avg_duration_mins": row["avg_duration_mins"],
            "customer_display": row["customer_name"] if allow_full_pii else _mask_customer_name(row["customer_name"]),
            "customer_name": row["customer_name"] if allow_full_pii else _mask_customer_name(row["customer_name"]),
            "appointment_date": row["appointment_date"],
            "appointment_time": row["appointment_time"],
            "estimated_wait_mins": est_wait,
            "estimated_start_time": row["estimated_start_time"],
            "status": st,
            "is_expired": is_expired,
            "payment_status": row["payment_status"] or "pending",
            "payment_status_label": pay_st_raw,
            "current_token_number": row["current_token_number"] or "SN-101",
            "queue_status": row["queue_status"] or "Normal",
            "payment_mode_label": "Online Prepaid" if row["payment_mode"] == "online_prepaid" else "Pay at Counter",
            "directions_url": directions_url,
            "google_calendar_url": gcal_url,
            "ics_url": f"/pass/verify.ics?ref={urllib.parse.quote_plus(row['booking_ref'])}&cid={row['center_id']}&k={urllib.parse.quote_plus(k_param)}",
            "ticket_url": url_for("appointments", highlight=row["booking_ref"]) if is_booking_owner else url_for("login", next=f"/appointments?highlight={row['booking_ref']}"),
            "download_pass_url": url_for("download_booking_pass", apt_id=row["id"], dl=1) if allow_full_pii else "",
        }
        attach_token_qr(pass_info, size_px=152, base_url=qr_base_url, secret_key=secret_key)
    conn.close()
    return render_template(
        "pass_verify.html",
        pass_info=pass_info,
        can_manage=can_manage,
        is_booking_owner=is_booking_owner,
        allow_full_pii=allow_full_pii,
        qr_error=qr_error,
        query_ref=ref or token,
    )


@app.route("/pass/verify.ics")
def pass_verify_ics():
    """Download standard iCalendar (.ics) pass file without exposing customer personal PII."""
    ref = request.args.get("ref", "").strip().upper()
    if not ref:
        abort(400)
    conn = get_db_connection()
    row = conn.execute(
        """
        SELECT a.booking_ref, a.token_number, a.appointment_date, a.appointment_time, a.center_id, a.qr_token, a.user_id, sc.owner_user_id,
               sc.name as center_name, sc.address as center_address, sc.city as center_city,
               s.name as service_name, s.avg_duration_mins
        FROM appointments a
        JOIN service_centers sc ON a.center_id = sc.id
        JOIN services s ON a.service_id = s.id
        WHERE UPPER(a.booking_ref) = ?
        """,
        (ref,),
    ).fetchone()
    conn.close()
    if not row:
        abort(404)
    _uid = session.get("user_id"); _role = session.get("user_role")
    _privileged = bool(_uid and (row["user_id"] == _uid or _role == "admin"
                                 or (_role == "shopkeeper" and row["owner_user_id"] == _uid)))
    _k = request.args.get("k", "").strip()
    if not _privileged and not (_k and verify_signed_pass_key(_k, row["booking_ref"], row["center_id"], row["qr_token"] or "", app.config.get("SECRET_KEY", ""))):
        abort(403)
    try:
        dt_s = datetime.strptime(f"{row['appointment_date']} {(row['appointment_time'] or '09:00')[:5]}", "%Y-%m-%d %H:%M")
    except ValueError:
        dt_s = datetime.now()
    dt_e = dt_s + timedelta(minutes=max(15, int(row["avg_duration_mins"] or 30)))
    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SlotNow//DigitalPass//EN",
        "BEGIN:VEVENT",
        f"UID:{row['booking_ref']}@slotnow.in",
        f"DTSTAMP:{datetime.now().strftime('%Y%m%dT%H%M%SZ')}",
        f"DTSTART:{dt_s.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{dt_e.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:SlotNow {row['token_number']} - {row['service_name']}",
        f"LOCATION:{row['center_name']}, {row['center_address']}, {row['center_city']}",
        f"DESCRIPTION:Booking Ref {row['booking_ref']} | Verified Pass",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    return Response(ics, mimetype="text/calendar", headers={"Content-Disposition": f"attachment; filename={row['booking_ref']}.ics"})


@app.route("/vendor/onboard", methods=["GET", "POST"])
def vendor_onboard():
    """Request-based Vendor Partner onboarding with mandatory personal Terms & Conditions acceptance."""
    conn = get_db_connection()
    categories = [dict(r) for r in conn.execute("SELECT * FROM service_categories ORDER BY id ASC").fetchall()]

    if request.method == "POST":
        applicant_name = request.form.get("applicant_name", "").strip()
        applicant_email = request.form.get("applicant_email", "").strip().lower()
        applicant_phone = request.form.get("applicant_phone", "").strip()
        password = request.form.get("password", "")
        business_name = request.form.get("business_name", "").strip()
        category_id = request.form.get("category_id", type=int) or 1
        address = request.form.get("address", "").strip()
        state = request.form.get("state", "Uttar Pradesh").strip()
        city = request.form.get("city", "Meerut").strip()
        area = request.form.get("area", "").strip()
        pincode = request.form.get("pincode", "").strip()
        description = request.form.get("description", "").strip()
        accept_terms = request.form.get("accept_terms") == "1"

        if not all([applicant_name, applicant_email, applicant_phone, password, business_name, address]):
            conn.close()
            flash("Please complete all required vendor and business fields.", "danger")
            return render_template("vendor_onboard.html", categories=categories)
        if len(password) < 8:
            conn.close()
            flash("Account password must be at least 8 characters.", "warning")
            return render_template("vendor_onboard.html", categories=categories)
        if not accept_terms:
            conn.close()
            flash("You must read and accept the SlotNow Partner Terms & Conditions before submitting.", "danger")
            return render_template("vendor_onboard.html", categories=categories)

        if not _valid_email(applicant_email) or not _valid_phone(applicant_phone):
            conn.close()
            flash("Please enter a valid email address and phone number.", "danger")
            return render_template("vendor_onboard.html", categories=categories)
        if not conn.execute("SELECT id FROM service_categories WHERE id = ?", (category_id,)).fetchone():
            conn.close()
            flash("Please select a valid business category.", "danger")
            return render_template("vendor_onboard.html", categories=categories)
        existing_user = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (applicant_email,)).fetchone()
        if existing_user:
            conn.close()
            flash("An account with this email already exists. Sign in instead or use another business email.", "warning")
            return render_template("vendor_onboard.html", categories=categories)
        pending_req = conn.execute(
            "SELECT id FROM vendor_onboarding_requests WHERE LOWER(applicant_email) = ? AND status IN ('pending_review','under_review','pending_agreement')",
            (applicant_email,),
        ).fetchone()
        if pending_req:
            conn.close()
            flash("A vendor application with this email is already pending review.", "warning")
            return render_template("vendor_onboard.html", categories=categories)

        now = datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        seq = conn.execute("SELECT COUNT(*) as c FROM vendor_onboarding_requests").fetchone()["c"] + 1
        req_ref = f"VONB-{now.strftime('%Y%m%d')}-{seq:04d}"

        conn.execute(
            """
            INSERT INTO vendor_onboarding_requests (
                request_ref, request_source, applicant_name, applicant_email, applicant_phone,
                password_hash, business_name, category_id, address, state, city, area, pincode,
                description, commission_type, commission_value_bp, settlement_cycle,
                terms_accepted, terms_version, terms_accepted_at, acceptance_token, status, created_at
            ) VALUES (?, 'self_request', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'percentage', 500, 'weekly', 1, 'v2.0-2026', ?, ?, 'pending_review', ?)
            """,
            (
                req_ref,
                applicant_name,
                applicant_email,
                applicant_phone,
                generate_password_hash(password),
                business_name,
                category_id,
                address,
                state,
                city,
                area or city,
                pincode or "250001",
                description,
                now_str,
                secrets.token_urlsafe(16),
                now_str,
            ),
        )
        conn.commit()
        conn.close()
        flash(
            f"Application {req_ref} submitted with Partner Terms (v2.0-2026) accepted! Admin approval activates your workspace.",
            "success",
        )
        return redirect(url_for("login"))

    conn.close()
    return render_template("vendor_onboard.html", categories=categories)


@app.route("/vendor/accept-terms", methods=["GET", "POST"])
@login_required
def vendor_accept_terms():
    """Ensure manually onboarded vendors personally accept Terms & Conditions before dashboard activation."""
    if session.get("user_role") != "shopkeeper":
        abort(403)
    conn = get_db_connection()
    centers = _get_shopkeeper_centers(conn, session["user_id"])
    onb_req = conn.execute(
        "SELECT * FROM vendor_onboarding_requests WHERE created_user_id = ? ORDER BY id DESC LIMIT 1",
        (session["user_id"],),
    ).fetchone()

    if request.method == "POST":
        if request.form.get("accept_terms") != "1":
            conn.close()
            flash("Please check the mandatory Terms & Conditions box to activate your account.", "danger")
            return render_template("vendor_accept_terms.html", centers=centers, onb_req=onb_req)

        if not _shopkeeper_needs_terms(session["user_id"]):
            conn.close()
            flash("Your partner terms are already accepted.", "info")
            return redirect(url_for("shopkeeper_dashboard"))
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE users SET account_status = 'active' WHERE id = ? AND COALESCE(account_status,'active') = 'pending_agreement'",
            (session["user_id"],),
        )
        conn.execute(
            """
            UPDATE service_centers
            SET terms_accepted = 1, terms_version = 'v2.0-2026', terms_accepted_at = ?, vendor_status = 'active'
            WHERE owner_user_id = ? AND COALESCE(terms_accepted, 1) = 0
            """,
            (now_str, session["user_id"]),
        )
        conn.execute(
            """
            UPDATE vendor_onboarding_requests
            SET terms_accepted = 1, terms_version = 'v2.0-2026', terms_accepted_at = ?, status = 'approved'
            WHERE created_user_id = ? AND status = 'pending_agreement'
            """,
            (now_str, session["user_id"]),
        )
        for c in centers:
            log_financial_audit(
                conn,
                "vendor_agreement",
                c["id"],
                c["id"],
                session["user_id"],
                "shopkeeper",
                "accepted_partner_terms",
                {"terms_version": "v2.0-2026", "accepted_at": now_str},
            )
        conn.commit()
        conn.close()
        flash("Partner Terms & Conditions (v2.0-2026) accepted! Your Shopkeeper Workspace is now active.", "success")
        return redirect(url_for("shopkeeper_dashboard"))

    conn.close()
    return render_template("vendor_accept_terms.html", centers=centers, onb_req=onb_req)


# ------------------------------------------------------------------------------
# SHOPKEEPER SIDEBAR SUBPAGES & PAYOUT / SLOT CONFIGURATION
# ------------------------------------------------------------------------------

@app.route("/shopkeeper/queue")
@shopkeeper_required
def shopkeeper_queue_page():
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], request.args.get("provider_id", type=int))
    conn.close()
    return render_template("shopkeeper_queue.html", **ctx)


@app.route("/shopkeeper/appointments")
@shopkeeper_required
def shopkeeper_appointments_page():
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], request.args.get("provider_id", type=int))
    conn.close()
    return render_template("shopkeeper_appointments.html", **ctx)


@app.route("/shopkeeper/slots")
@shopkeeper_required
def shopkeeper_slots_page():
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], request.args.get("provider_id", type=int))
    weekly_calendar = {"days": [], "hours": [], "matrix": [], "preview_date": "", "preview_slots": []}
    if ctx["active_center"]:
        ac = ctx["active_center"]
        today = datetime.now().date()
        monday = today - timedelta(days=today.weekday())
        day_dates = [(monday + timedelta(days=i)) for i in range(7)]
        date_strs = [d.strftime("%Y-%m-%d") for d in day_dates]

        ph = ",".join("?" for _ in date_strs)
        booked_rows = conn.execute(
            f"""
            SELECT appointment_date, appointment_time, COUNT(*) as cnt
            FROM appointments
            WHERE center_id = ? AND appointment_date IN ({ph})
              AND status IN ('Pending', 'Confirmed', 'Checked In', 'In Progress')
            GROUP BY appointment_date, appointment_time
            """,
            [ac["id"]] + date_strs,
        ).fetchall()
        booked_map = {(r["appointment_date"], r["appointment_time"][:2]): int(r["cnt"]) for r in booked_rows}
        # Also normalize exact HH:MM keys
        exact_map = {(r["appointment_date"], r["appointment_time"]): int(r["cnt"]) for r in booked_rows}

        break_ranges = _parse_break_windows(ac.get("break_windows_json"))
        cap_val = int(ac.get("slot_capacity") or 0) or max(1, (ac.get("wait_metrics") or {}).get("available_staff", 1))
        hours_rows = ctx["operating_hours"]
        day_hours_meta = [get_center_operating_hours_for_date(hours_rows, ds, center_row=ac) for ds in date_strs]

        weekly_calendar["days"] = [
            {
                "label": d.strftime("%a"),
                "date_short": d.strftime("%d %b"),
                "date_str": d.strftime("%Y-%m-%d"),
                "is_closed": bool(day_hours_meta[idx]["is_closed"]),
                "closed_reason": day_hours_meta[idx].get("closed_reason", ""),
                "open_time": day_hours_meta[idx]["open_time"],
                "close_time": day_hours_meta[idx]["close_time"],
            }
            for idx, d in enumerate(day_dates)
        ]

        grid_hours = [f"{h:02d}:00" for h in range(9, 20)]
        matrix = []
        for hr in grid_hours:
            hr_m = _parse_hhmm(hr) or 0
            hr_lbl = datetime.strptime(hr, "%H:%M").strftime("%-I %p")
            cells = []
            for idx, ds in enumerate(date_strs):
                dh = day_hours_meta[idx]
                open_m = _parse_hhmm(dh["open_time"]) or 540
                close_m = _parse_hhmm(dh["close_time"]) or 1140
                is_brk = _is_break_slot(hr_m, break_ranges)
                if dh["is_closed"] or hr_m < open_m or hr_m >= close_m:
                    state = "closed"
                elif is_brk:
                    state = "break"
                else:
                    cnt = exact_map.get((ds, hr), 0) + exact_map.get((ds, f"{hr[:2]}:30"), 0)
                    state = "booked" if cnt > 0 else "available"
                cells.append({
                    "date_str": ds,
                    "hour": hr,
                    "state": state,
                    "booked_count": exact_map.get((ds, hr), 0) + exact_map.get((ds, f"{hr[:2]}:30"), 0),
                    "capacity": cap_val,
                })
            matrix.append({"hour": hr, "label": hr_lbl, "cells": cells})
        weekly_calendar["hours"] = grid_hours
        weekly_calendar["matrix"] = matrix

        preview_date = request.args.get("preview_date", today.strftime("%Y-%m-%d"))
        weekly_calendar["preview_date"] = preview_date
        weekly_calendar["preview_slots"] = get_smart_slot_recommendations(conn, ac["id"], None, preview_date)

    ctx["weekly_calendar"] = weekly_calendar
    conn.close()
    return render_template("shopkeeper_slots.html", **ctx)


@app.route("/shopkeeper/slots/config", methods=["POST"])
@shopkeeper_required
def shopkeeper_update_slot_config():
    """Save vendor slot capacity, duration, break times, peak hours, holidays & blocked dates."""
    center_id = request.form.get("center_id", type=int) or 0
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    if not active_center:
        conn.close()
        abort(403)

    slot_capacity = max(0, min(50, request.form.get("slot_capacity", type=int) or 0))
    def_duration = max(10, min(180, request.form.get("default_slot_duration_mins", type=int) or 30))
    raw_breaks = [
        b.strip()
        for b in request.form.get("break_windows", "").replace(",", "\n").splitlines()
        if re.match(r"^\d{2}:\d{2}\s*-\s*\d{2}:\d{2}$", b.strip())
    ]
    raw_breaks = [re.sub(r"\s+", "", b) for b in raw_breaks]
    raw_peaks = [p.strip() for p in request.form.get("peak_hours", "").split(",") if p.strip()]
    raw_blocked = [d.strip() for d in request.form.get("blocked_dates", "").replace(",", "\n").splitlines() if re.match(r"^\d{4}-\d{2}-\d{2}$", d.strip())]
    raw_holidays = []
    for line in request.form.get("holidays", "").splitlines():
        clean = line.strip()
        if not clean:
            continue
        if "|" in clean:
            d_part, l_part = [x.strip() for x in clean.split("|", 1)]
        else:
            d_part, l_part = clean, "Holiday"
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d_part):
            raw_holidays.append({"date": d_part, "label": l_part or "Holiday"})

    conn.execute(
        """
        UPDATE service_centers
        SET slot_capacity = ?, default_slot_duration_mins = ?, break_windows_json = ?,
            peak_hours_json = ?, holidays_json = ?, blocked_dates_json = ?
        WHERE id = ?
        """,
        (
            slot_capacity,
            def_duration,
            json.dumps(raw_breaks),
            json.dumps(raw_peaks),
            json.dumps(raw_holidays),
            json.dumps(raw_blocked),
            active_center["id"],
        ),
    )
    conn.commit()
    conn.close()
    flash("Weekly availability, break windows, slot capacity, peak hours & holiday rules saved.", "success")
    return _redirect_back_or("shopkeeper_slots_page", provider_id=active_center["id"])


@app.route("/shopkeeper/services")
@shopkeeper_required
def shopkeeper_services_page():
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], request.args.get("provider_id", type=int))
    conn.close()
    return render_template("shopkeeper_services.html", **ctx)


@app.route("/shopkeeper/verify")
@shopkeeper_required
def shopkeeper_verify_page():
    conn = get_db_connection()
    ctx = _build_shopkeeper_context(conn, session["user_id"], request.args.get("provider_id", type=int))
    conn.close()
    return render_template("shopkeeper_verify.html", **ctx)


def _save_vendor_image_upload(file_storage, center_id):
    """Validate and store an uploaded vendor photo/logo cleanly inside static/uploads/vendors/."""
    return _save_uploaded_image(file_storage, center_id, subdir="vendors", file_prefix="vendor")


@app.route("/shopkeeper/agreement/accept", methods=["POST"])
@shopkeeper_required
def shopkeeper_accept_policy_update():
    """Genuine vendor acknowledgement of the latest Partner Terms & Policies inside Business Document Centre."""
    center_id = request.form.get("center_id", type=int) or 0
    if request.form.get("accept_policy") != "1":
        flash("Please tick the mandatory acknowledgement checkbox before signing the agreement.", "warning")
        return _redirect_back_or("shopkeeper_profile_page", provider_id=center_id)

    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    if not active_center:
        conn.close()
        abort(403)
    ps = get_platform_settings_dict(conn)
    version = ps.get("active_terms_version") or "v2.0-2026"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    u = conn.execute("SELECT full_name FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    owner_name = u["full_name"] if u else session.get("user_name", "Vendor Owner")
    c_summary = f"{active_center['commission_type']} ({active_center['commission_value_bp']})"
    doc_hash = hashlib.sha256(f"{active_center['id']}|{owner_name}|{version}|{now_str}".encode()).hexdigest()[:16].upper()

    conn.execute(
        "UPDATE service_centers SET terms_accepted = 1, terms_version = ?, terms_accepted_at = ? WHERE id = ?",
        (version, now_str, active_center["id"]),
    )
    conn.execute(
        """
        INSERT INTO vendor_agreement_acceptances (
            provider_id, user_id, owner_name, business_name, agreement_version,
            commission_summary, accepted_at, ip_or_source, document_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'shopkeeper_doc_centre', ?)
        """,
        (active_center["id"], session["user_id"], owner_name, active_center["name"], version, c_summary, now_str, doc_hash),
    )
    log_financial_audit(
        conn,
        "vendor_agreement",
        active_center["id"],
        active_center["id"],
        session["user_id"],
        "shopkeeper",
        "accepted_partner_agreement_version",
        {"version": version, "document_hash": doc_hash, "accepted_at": now_str},
    )
    conn.commit()
    conn.close()
    flash(f"Signed Agreement {version} recorded (Hash {doc_hash}).", "success")
    return redirect(url_for("shopkeeper_profile_page", provider_id=active_center["id"]))


@app.route("/shopkeeper/agreement/<int:center_id>/download")
@login_required
def shopkeeper_agreement_download(center_id):
    """Printable/downloadable formal Partner Agreement with vendor & platform identity, version & timestamp."""
    role = session.get("user_role")
    if role not in ("admin", "shopkeeper"):
        abort(403)
    conn = get_db_connection()
    if role == "shopkeeper":
        owned = _get_shopkeeper_centers(conn, session["user_id"])
        if not any(c["id"] == center_id for c in owned):
            conn.close()
            abort(403)
    row = conn.execute(
        """
        SELECT sc.*, u.full_name as owner_name, u.email as owner_email, cat.name as category_name
        FROM service_centers sc
        LEFT JOIN users u ON sc.owner_user_id = u.id
        JOIN service_categories cat ON sc.category_id = cat.id
        WHERE sc.id = ?
        """,
        (center_id,),
    ).fetchone()
    if not row:
        conn.close()
        abort(404)
    center = dict(row)
    summary = get_provider_financial_summary(conn, center_id)
    history = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM vendor_agreement_acceptances WHERE provider_id = ? ORDER BY id DESC",
            (center_id,),
        ).fetchall()
    ]
    ps = get_platform_settings_dict(conn)
    conn.close()
    return render_template("vendor_agreement_doc.html", center=center, summary=summary, history=history, platform_settings=ps)


@app.route("/shopkeeper/profile", methods=["GET", "POST"])
@shopkeeper_required
def shopkeeper_profile_page():
    conn = get_db_connection()
    requested_pid = request.form.get("center_id", type=int) if request.method == "POST" else request.args.get("provider_id", type=int)
    owned, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], requested_pid)

    if request.method == "POST" and active_center:
        name = request.form.get("name", "").strip() or active_center["name"]
        phone = request.form.get("phone", "").strip() or active_center["phone"]
        email = request.form.get("email", "").strip() or active_center["email"]
        address = request.form.get("address", "").strip() or active_center["address"]
        area = request.form.get("area", "").strip() or active_center["area"]
        city = request.form.get("city", "").strip() or active_center["city"]
        state = request.form.get("state", "").strip() or active_center["state"]
        pincode = request.form.get("pincode", "").strip() or active_center["pincode"]
        description = request.form.get("description", "").strip() or active_center["description"]

        uploaded_rel = None
        if "business_image" in request.files and request.files["business_image"].filename:
            try:
                uploaded_rel = _save_vendor_image_upload(request.files["business_image"], active_center["id"])
            except ValueError as exc:
                flash(str(exc), "danger")
                conn.close()
                return redirect(url_for("shopkeeper_profile_page", provider_id=active_center["id"]))

        if uploaded_rel:
            conn.execute(
                """
                UPDATE service_centers
                SET name = ?, phone = ?, email = ?, address = ?, area = ?, city = ?, state = ?, pincode = ?, description = ?,
                    logo_url = ?, image_url = ?, photo_is_uploaded = 1
                WHERE id = ?
                """,
                (name, phone, email, address, area, city, state, pincode, description, uploaded_rel, uploaded_rel, active_center["id"]),
            )
        else:
            conn.execute(
                """
                UPDATE service_centers
                SET name = ?, phone = ?, email = ?, address = ?, area = ?, city = ?, state = ?, pincode = ?, description = ?
                WHERE id = ?
                """,
                (name, phone, email, address, area, city, state, pincode, description, active_center["id"]),
            )
        conn.commit()
        flash("Business profile & media updated.", "success")
        conn.close()
        return redirect(url_for("shopkeeper_profile_page", provider_id=active_center["id"]))

    ctx = _build_shopkeeper_context(conn, session["user_id"], active_center["id"] if active_center else None)
    conn.close()
    return render_template("shopkeeper_profile.html", **ctx)


@app.route("/shopkeeper/profile/upload-image", methods=["POST"])
@shopkeeper_required
def shopkeeper_upload_image():
    """Dedicated endpoint for uploading a vendor business logo/photograph."""
    center_id = request.form.get("center_id", type=int) or 0
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    if not active_center:
        conn.close()
        abort(403)
    try:
        rel_url = _save_vendor_image_upload(request.files.get("business_image"), active_center["id"])
        if not rel_url:
            raise ValueError("Please choose an image file (PNG/JPG/WEBP) to upload.")
        conn.execute(
            "UPDATE service_centers SET logo_url = ?, image_url = ?, photo_is_uploaded = 1 WHERE id = ?",
            (rel_url, rel_url, active_center["id"]),
        )
        conn.commit()
        flash("Verified business photo/logo uploaded.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    conn.close()
    return redirect(url_for("shopkeeper_profile_page", provider_id=active_center["id"]))


@app.route("/shopkeeper/bank-account", methods=["POST"])
@shopkeeper_required
def shopkeeper_upsert_bank_account():
    """Submit or update masked payout bank account details for Admin verification."""
    center_id = request.form.get("center_id", type=int) or 0
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    if not active_center:
        conn.close()
        abort(403)
    try:
        upsert_vendor_bank_account(
            conn,
            active_center["id"],
            request.form.get("account_holder_name", ""),
            request.form.get("bank_name", ""),
            request.form.get("account_number", ""),
            request.form.get("ifsc_code", ""),
            session["user_id"],
            "shopkeeper",
        )
        flash("Bank account saved (masked for privacy) and submitted for Administrator verification.", "success")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return redirect(url_for("shopkeeper_settlements", provider_id=active_center["id"]))


@app.route("/shopkeeper/payouts/request", methods=["POST"])
@shopkeeper_required
def shopkeeper_request_payout():
    """Submit a payout request for eligible unbatched online prepaid earnings."""
    center_id = request.form.get("center_id", type=int) or 0
    payout_mode = request.form.get("payout_mode", "simulated").strip()
    bank_note = request.form.get("bank_account_note", "").strip()
    conn = get_db_connection()
    _, active_center = _resolve_shopkeeper_active_center(conn, session["user_id"], center_id)
    if not active_center:
        conn.close()
        abort(403)
    pid = active_center["id"]
    try:
        req = create_vendor_payout_request(
            conn,
            pid,
            session["user_id"],
            session.get("user_role"),
            payout_mode=payout_mode,
            bank_account_note=bank_note,
            allow_simulated=bool(app.config.get("DEMO_MODE")),
        )
        flash(
            f"Payout request {req['request_ref']} submitted for {format_inr(req['requested_net_paise'])} ({'Simulated Payout' if req['payout_mode'] == 'simulated' else 'Bank Transfer'}).",
            "success",
        )
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "warning")
    conn.close()
    return redirect(url_for("shopkeeper_settlements", provider_id=pid))


# ------------------------------------------------------------------------------
# ADMIN SIDEBAR PAGES, VENDOR MANAGEMENT & ONBOARDING APPROVALS
# ------------------------------------------------------------------------------

@app.route("/admin/vendors")
@admin_required
def admin_vendors_page():
    q = request.args.get("q", "").strip().lower()
    cat_filter = request.args.get("category", "").strip().lower()
    status_filter = request.args.get("status", "").strip().lower()

    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()

    filtered = []
    for c in ctx["centers"]:
        v_st = (c.get("vendor_status") or "active").lower()
        if cat_filter and (c.get("category_slug") or "").lower() != cat_filter:
            continue
        if status_filter and v_st != status_filter:
            continue
        if q:
            hay = f"{c.get('name','')} {c.get('city','')} {c.get('state','')} {c.get('category_name','')} {c.get('owner_email','')}".lower()
            if q not in hay:
                continue
        filtered.append(c)

    ctx["filtered_vendors"] = filtered
    ctx["vendor_filters"] = {"q": q, "category": cat_filter, "status": status_filter}
    return render_template("admin_vendors.html", **ctx)


@app.route("/admin/vendors/<int:center_id>")
@admin_required
def admin_vendor_profile(center_id):
    tab = request.args.get("tab", "personal").strip().lower()
    if tab not in ("personal", "payouts", "requests", "orders"):
        tab = "personal"

    conn = get_db_connection()
    center_row = conn.execute(
        """
        SELECT sc.*, cat.name as category_name, cat.slug as category_slug, cat.icon as category_icon,
               cat.accent_color, u.full_name as owner_name, u.email as owner_email, u.phone as owner_phone,
               COALESCE(u.account_status, 'active') as owner_account_status
        FROM service_centers sc
        JOIN service_categories cat ON sc.category_id = cat.id
        LEFT JOIN users u ON sc.owner_user_id = u.id
        WHERE sc.id = ?
        """,
        (center_id,),
    ).fetchone()
    if not center_row:
        conn.close()
        flash("Vendor center not found.", "danger")
        return redirect(url_for("admin_vendors_page"))

    vendor = _enrich_centers_with_metrics(conn, [center_row], include_internal=True)[0]
    summary = get_provider_financial_summary(conn, center_id)
    payout_batches = [
        dict(r)
        for r in conn.execute("SELECT * FROM payout_batches WHERE provider_id = ? ORDER BY id DESC", (center_id,)).fetchall()
    ]
    payout_requests = [
        dict(r)
        for r in conn.execute(
            """
            SELECT pr.*, pb.batch_ref, pb.utr_reference, pb.settlement_status as batch_settlement_status
            FROM payout_requests pr
            LEFT JOIN payout_batches pb ON pr.payout_batch_id = pb.id
            WHERE pr.provider_id = ?
            ORDER BY pr.id DESC
            """,
            (center_id,),
        ).fetchall()
    ]
    onboarding_reqs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM vendor_onboarding_requests WHERE created_center_id = ? OR LOWER(applicant_email) = ? ORDER BY id DESC",
            (center_id, (vendor.get("owner_email") or vendor.get("email") or "").lower()),
        ).fetchall()
    ]
    orders = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.*, s.name as service_name
            FROM appointments a
            JOIN services s ON a.service_id = s.id
            WHERE a.center_id = ?
            ORDER BY a.id DESC LIMIT 80
            """,
            (center_id,),
        ).fetchall()
    ]
    ledger_entries = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM commission_ledger WHERE provider_id = ? ORDER BY id DESC LIMIT 60",
            (center_id,),
        ).fetchall()
    ]
    shopkeeper_users = [
        dict(r)
        for r in conn.execute("SELECT id, full_name, email FROM users WHERE role = 'shopkeeper' ORDER BY id ASC").fetchall()
    ]
    conn.close()

    return render_template(
        "admin_vendor_profile.html",
        vendor=vendor,
        summary=summary,
        bank_account=summary.get("bank_account") if summary else None,
        permitted_modes=summary.get("permitted_settlement_modes") if summary else ["simulated", "manual_confirm"],
        payout_batches=payout_batches,
        payout_requests=payout_requests,
        onboarding_reqs=onboarding_reqs,
        orders=orders,
        ledger_entries=ledger_entries,
        shopkeeper_users=shopkeeper_users,
        active_tab=tab,
    )


@app.route("/admin/vendors/<int:center_id>/bank-verify", methods=["POST"])
@admin_required
def admin_verify_vendor_bank(center_id):
    decision = request.form.get("decision", "").strip().lower()
    note = request.form.get("verification_note", "").strip()
    conn = get_db_connection()
    try:
        verify_vendor_bank_account(conn, center_id, decision, session["user_id"], session.get("user_role"), note=note)
        flash(f"Vendor bank account marked {decision}.", "success")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_vendor_profile", center_id=center_id, tab="payouts")


@app.route("/admin/vendors/<int:center_id>/settlement-modes", methods=["POST"])
@admin_required
def admin_update_vendor_modes(center_id):
    modes = request.form.getlist("modes")
    conn = get_db_connection()
    try:
        clean = update_vendor_settlement_modes(conn, center_id, modes, session["user_id"], session.get("user_role"))
        flash(f"Permitted settlement modes updated: {', '.join(clean)}.", "success")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_vendor_profile", center_id=center_id, tab="payouts")


@app.route("/admin/vendors/<int:center_id>/status", methods=["POST"])
@admin_required
def admin_update_vendor_status(center_id):
    """Suspend, reactivate, or deactivate a vendor while preserving all historical orders and ledger records."""
    action = request.form.get("action", "").strip().lower()
    reason = request.form.get("reason", "").strip()
    status_map = {
        "suspend": "suspended",
        "reactivate": "active",
        "activate": "active",
        "deactivate": "deactivated",
    }
    if action not in status_map:
        flash("Invalid vendor lifecycle action.", "danger")
        return _redirect_back_or("admin_vendors_page")

    new_status = status_map[action]
    conn = get_db_connection()
    center = conn.execute("SELECT id, name, owner_user_id, vendor_status FROM service_centers WHERE id = ?", (center_id,)).fetchone()
    if not center:
        conn.close()
        flash("Vendor not found.", "danger")
        return _redirect_back_or("admin_vendors_page")

    conn.execute("UPDATE service_centers SET vendor_status = ? WHERE id = ?", (new_status, center_id))
    owner_id = center["owner_user_id"]
    if owner_id:
        if new_status == "active":
            conn.execute("UPDATE users SET account_status = 'active' WHERE id = ?", (owner_id,))
        else:
            still_active = conn.execute(
                "SELECT id FROM service_centers WHERE owner_user_id = ? AND id != ? AND COALESCE(vendor_status, 'active') = 'active' LIMIT 1",
                (owner_id, center_id),
            ).fetchone()
            if not still_active:
                conn.execute("UPDATE users SET account_status = ? WHERE id = ?", (new_status, owner_id))

    log_financial_audit(
        conn,
        "vendor_lifecycle",
        center_id,
        center_id,
        session["user_id"],
        "admin",
        f"vendor_status_{new_status}",
        {"previous_status": center["vendor_status"], "new_status": new_status, "reason": reason},
    )
    conn.commit()
    conn.close()
    flash(f"Vendor '{center['name']}' status changed to {new_status.title()}. Historical records preserved.", "success")
    return _redirect_back_or("admin_vendor_profile", center_id=center_id)


@app.route("/admin/onboarding")
@admin_required
def admin_onboarding_page():
    status_filter = request.args.get("status", "").strip().lower()
    q_filter = request.args.get("q", "").strip().lower()
    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()
    reqs = ctx["onboarding_requests"]
    if status_filter and status_filter != "all":
        reqs = [r for r in reqs if (r.get("status") or "").lower() == status_filter]
    if q_filter:
        reqs = [
            r for r in reqs
            if q_filter in f"{r.get('request_ref','')} {r.get('business_name','')} {r.get('applicant_name','')} {r.get('applicant_email','')} {r.get('city','')}".lower()
        ]
    ctx["onboarding_requests"] = reqs
    ctx["onb_filters"] = {"status": status_filter, "q": q_filter}
    return render_template("admin_onboarding.html", **ctx)


@app.route("/admin/onboarding/manual", methods=["POST"])
@admin_required
def admin_manual_vendor_onboard():
    """Manually create a vendor workspace requiring personal vendor T&C acceptance before activation."""
    owner_name = request.form.get("owner_name", "").strip()
    owner_email = request.form.get("owner_email", "").strip().lower()
    owner_phone = request.form.get("owner_phone", "").strip()
    temp_password = request.form.get("temp_password", "Vendor@123").strip()
    business_name = request.form.get("business_name", "").strip()
    category_id = request.form.get("category_id", type=int) or 1
    address = request.form.get("address", "").strip()
    state = request.form.get("state", "Uttar Pradesh").strip()
    city = request.form.get("city", "Meerut").strip()
    commission_type = request.form.get("commission_type", "percentage").strip()
    raw_comm = request.form.get("commission_value", "5").strip()
    settlement_cycle = request.form.get("settlement_cycle", "weekly").strip()

    if not all([owner_name, owner_email, owner_phone, business_name, address]) or len(temp_password) < 6:
        flash("Owner details, temp password (6+ chars), business name & address are required.", "danger")
        return redirect(url_for("admin_onboarding_page"))

    try:
        comm_val = float(raw_comm or 0)
        comm_bp = 0 if commission_type == "zero" else (int(round(comm_val * 100)))
    except ValueError:
        flash("Invalid commission rate/amount.", "danger")
        return redirect(url_for("admin_onboarding_page"))

    conn = get_db_connection()
    existing = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (owner_email,)).fetchone()
    if existing:
        conn.close()
        flash("A user account with that email already exists.", "warning")
        return redirect(url_for("admin_onboarding_page"))

    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    pw_hash = generate_password_hash(temp_password)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (
            full_name, email, phone, password_hash, role, account_status, city, security_question, security_answer_hash, created_at
        ) VALUES (?, ?, ?, ?, 'shopkeeper', 'pending_agreement', ?, 'What is your favorite city?', ?, ?)
        """,
        (owner_name, owner_email, owner_phone, pw_hash, city, generate_password_hash(secrets.token_urlsafe(32)), now_str),
    )
    owner_id = cur.lastrowid

    cid = _provision_vendor_records(
        conn,
        owner_id,
        business_name,
        category_id,
        address,
        state,
        city,
        request.form.get("area", city).strip(),
        request.form.get("pincode", "250001").strip(),
        owner_phone,
        owner_email,
        request.form.get("description", "").strip(),
        commission_type=commission_type,
        commission_value_bp=comm_bp,
        settlement_cycle=settlement_cycle,
        vendor_status="pending_agreement",
        terms_accepted=0,
        terms_version="v2.0-2026",
        terms_accepted_at="",
        service_name=request.form.get("service_name", "Primary Service").strip(),
        service_price=request.form.get("service_price", type=float) or 499.0,
        service_duration=request.form.get("service_duration", type=int) or 30,
        staff_name=owner_name,
    )

    seq = conn.execute("SELECT COUNT(*) as c FROM vendor_onboarding_requests").fetchone()["c"] + 1
    req_ref = f"MONB-{now.strftime('%Y%m%d')}-{seq:04d}"
    conn.execute(
        """
        INSERT INTO vendor_onboarding_requests (
            request_ref, request_source, applicant_name, applicant_email, applicant_phone,
            password_hash, business_name, category_id, address, state, city, area, pincode,
            commission_type, commission_value_bp, settlement_cycle,
            terms_accepted, terms_version, terms_accepted_at, status,
            created_user_id, created_center_id, reviewed_by_user_id, reviewed_at, created_at
        ) VALUES (?, 'admin_manual', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'v2.0-2026', '', 'pending_agreement', ?, ?, ?, ?, ?)
        """,
        (
            req_ref, owner_name, owner_email, owner_phone, pw_hash, business_name, category_id,
            address, state, city, city, "250001", commission_type, comm_bp, settlement_cycle,
            owner_id, cid, session["user_id"], now_str, now_str,
        ),
    )
    log_financial_audit(
        conn,
        "vendor_onboarding",
        cid,
        cid,
        session["user_id"],
        "admin",
        "manual_vendor_created_pending_agreement",
        {"request_ref": req_ref, "owner_email": owner_email},
    )
    conn.commit()
    conn.close()
    flash(
        f"Manual vendor '{business_name}' created ({req_ref}). Vendor '{owner_email}' must sign in and personally accept Terms & Conditions to go live.",
        "success",
    )
    return redirect(url_for("admin_onboarding_page"))


@app.route("/admin/onboarding/<int:req_id>/review", methods=["POST"])
@admin_required
def admin_review_onboarding(req_id):
    """Approve or reject a submitted self-service vendor onboarding application."""
    decision = request.form.get("decision", "").strip().lower()
    admin_notes = request.form.get("admin_notes", "").strip()
    conn = get_db_connection()
    req = conn.execute("SELECT * FROM vendor_onboarding_requests WHERE id = ?", (req_id,)).fetchone()
    if not req:
        conn.close()
        flash("Onboarding request not found.", "danger")
        return redirect(url_for("admin_onboarding_page"))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    doc_status = request.form.get("document_status", "").strip().lower()
    if doc_status not in ("verified", "pending", "flagged"):
        doc_status = req["document_status"] if "document_status" in req.keys() else "pending"

    if req["status"] not in ("pending_review", "under_review", "pending_agreement"):
        conn.close()
        flash(f"Application {req['request_ref']} is already {req['status']} and cannot be reviewed again.", "warning")
        return redirect(url_for("admin_onboarding_page"))

    if decision == "under_review":
        conn.execute(
            "UPDATE vendor_onboarding_requests SET status = 'under_review', document_status = ?, admin_notes = ?, reviewed_by_user_id = ?, reviewed_at = ? WHERE id = ?",
            (doc_status, admin_notes or "Application placed under document verification.", session["user_id"], now_str, req_id),
        )
        conn.commit()
        conn.close()
        flash(f"Application {req['request_ref']} marked Under Review (Docs: {doc_status}).", "info")
        return redirect(url_for("admin_onboarding_page"))

    if decision == "reject":
        rej_reason = request.form.get("rejection_reason", "").strip() or admin_notes or "Application did not meet verification criteria."
        # Rejecting a manually-provisioned vendor disables its user + center.
        if req["created_center_id"]:
            conn.execute("UPDATE service_centers SET vendor_status = 'inactive' WHERE id = ?", (req["created_center_id"],))
        if req["created_user_id"]:
            conn.execute("UPDATE users SET account_status = 'suspended' WHERE id = ?", (req["created_user_id"],))
        conn.execute(
            "UPDATE vendor_onboarding_requests SET status = 'rejected', document_status = ?, rejection_reason = ?, admin_notes = ?, reviewed_by_user_id = ?, reviewed_at = ? WHERE id = ?",
            (doc_status, rej_reason, admin_notes or rej_reason, session["user_id"], now_str, req_id),
        )
        conn.commit()
        conn.close()
        flash(f"Application {req['request_ref']} rejected: {rej_reason}", "info")
        return redirect(url_for("admin_onboarding_page"))

    if decision != "approve":
        conn.close()
        flash("Invalid review action.", "danger")
        return redirect(url_for("admin_onboarding_page"))

    if int(req["terms_accepted"] or 0) != 1:
        conn.close()
        flash("Cannot activate: Vendor has not personally accepted Partner Terms & Conditions yet.", "warning")
        return redirect(url_for("admin_onboarding_page"))

    comm_type = request.form.get("commission_type", req["commission_type"] or "percentage").strip()
    raw_comm = request.form.get("commission_value", "").strip()
    comm_bp = int(req["commission_value_bp"] or 500)
    if raw_comm:
        try:
            comm_bp = 0 if comm_type == "zero" else int(round(float(raw_comm) * 100))
        except ValueError:
            pass

    existing_u = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (req["applicant_email"].lower(),)).fetchone()
    if existing_u:
        conn.close()
        flash("An account with the applicant email already exists. Approval cannot convert an existing account; ask the applicant to use a different business email.", "danger")
        return redirect(url_for("admin_onboarding_page"))
    else:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO users (
                full_name, email, phone, password_hash, role, account_status, city, security_question, security_answer_hash, created_at
            ) VALUES (?, ?, ?, ?, 'shopkeeper', 'active', ?, 'What is your favorite city?', ?, ?)
            """,
            (
                req["applicant_name"],
                req["applicant_email"],
                req["applicant_phone"],
                req["password_hash"] or generate_password_hash(secrets.token_urlsafe(12)),
                req["city"],
                generate_password_hash(secrets.token_urlsafe(32)),
                now_str,
            ),
        )
        owner_id = cur.lastrowid

    cid = _provision_vendor_records(
        conn,
        owner_id,
        req["business_name"],
        req["category_id"],
        req["address"],
        req["state"],
        req["city"],
        req["area"],
        req["pincode"],
        req["applicant_phone"],
        req["applicant_email"],
        req["description"],
        commission_type=comm_type,
        commission_value_bp=comm_bp,
        settlement_cycle=req["settlement_cycle"] or "weekly",
        vendor_status="active",
        terms_accepted=1,
        terms_version=req["terms_version"] or "v2.0-2026",
        terms_accepted_at=req["terms_accepted_at"] or now_str,
        staff_name=req["applicant_name"],
    )
    conn.execute(
        """
        UPDATE vendor_onboarding_requests
        SET status = 'approved', admin_notes = ?, created_user_id = ?, created_center_id = ?,
            commission_type = ?, commission_value_bp = ?, reviewed_by_user_id = ?, reviewed_at = ?
        WHERE id = ?
        """,
        (admin_notes, owner_id, cid, comm_type, comm_bp, session["user_id"], now_str, req_id),
    )
    log_financial_audit(
        conn,
        "vendor_onboarding",
        req_id,
        cid,
        session["user_id"],
        "admin",
        "approved_vendor_application",
        {"request_ref": req["request_ref"], "center_id": cid, "terms_accepted_at": req["terms_accepted_at"]},
    )
    conn.commit()
    conn.close()
    flash(f"Vendor '{req['business_name']}' approved & activated!", "success")
    return redirect(url_for("admin_vendor_profile", center_id=cid))


@app.route("/admin/appointments")
@admin_required
def admin_appointments_page():
    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()
    return render_template("admin_appointments.html", **ctx)


@app.route("/admin/queue")
@admin_required
def admin_queue_page():
    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()
    return render_template("admin_queue.html", **ctx)


@app.route("/admin/centers")
@admin_required
def admin_centers_page():
    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()
    return render_template("admin_centers.html", **ctx)


@app.route("/admin/payouts")
@admin_required
def admin_payouts_page():
    scope = request.args.get("scope", "all").strip().lower()
    conn = get_db_connection()
    ctx = _build_admin_context(conn, scope=scope)
    conn.close()
    if scope == "genuine":
        ctx["payout_requests"] = [r for r in ctx["payout_requests"] if int(r.get("is_demo") or 0) == 0]
        ctx["payout_batches"] = [b for b in ctx["payout_batches"] if int(b.get("is_demo") or 0) == 0]
    elif scope == "demo":
        ctx["payout_requests"] = [r for r in ctx["payout_requests"] if int(r.get("is_demo") or 0) == 1]
        ctx["payout_batches"] = [b for b in ctx["payout_batches"] if int(b.get("is_demo") or 0) == 1]
    return render_template("admin_payouts.html", **ctx)


@app.route("/admin/payouts/request/<int:req_id>/approve", methods=["POST"])
@admin_required
def admin_approve_payout_request(req_id):
    """Approve a pending payout request into an 'approved' settlement batch (strictly separate from transfer completion)."""
    admin_note = request.form.get("admin_note", "").strip()
    adj_rupees = request.form.get("adjustment_rupees", "0").strip()
    try:
        adjustment_paise = int(round(float(adj_rupees or 0) * 100))
    except ValueError:
        adjustment_paise = 0
    confirm_amount_change = request.form.get("confirm_amount_change") == "1"
    amount_change_reason = request.form.get("amount_change_reason", "").strip()

    conn = get_db_connection()
    try:
        res = approve_payout_request_to_batch(
            conn,
            req_id,
            session["user_id"],
            session.get("user_role"),
            admin_note=admin_note,
            adjustment_paise=adjustment_paise,
            confirm_amount_change=confirm_amount_change,
            amount_change_reason=amount_change_reason,
        )
        flash(
            f"Approved into batch {res['batch_ref']} ({format_inr(res['net_settlement_paise'])}). Release/complete transfer separately in the Batch Console below.",
            "success",
        )
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_payouts_page")


@app.route("/admin/payouts/request/<int:req_id>/reject", methods=["POST"])
@admin_required
def admin_reject_payout_request(req_id):
    admin_note = request.form.get("admin_note", "").strip()
    conn = get_db_connection()
    try:
        reject_payout_request(conn, req_id, session["user_id"], session.get("user_role"), admin_note=admin_note)
        flash("Payout request rejected.", "info")
    except (ValueError, PermissionError) as exc:
        flash(str(exc), "danger")
    conn.close()
    return _redirect_back_or("admin_payouts_page")


@app.route("/settlements/<int:batch_id>/receipt")
@login_required
def settlement_receipt(batch_id):
    """Downloadable/printable settlement receipt accessible ONLY to Admin or the owning Shopkeeper."""
    role = session.get("user_role")
    if role not in ("admin", "shopkeeper"):
        abort(403)
    conn = get_db_connection()
    data = get_settlement_receipt_data(conn, batch_id)
    if not data:
        conn.close()
        abort(404)
    if role == "shopkeeper":
        owned = _get_shopkeeper_centers(conn, session["user_id"])
        if not any(c["id"] == data["batch"]["provider_id"] for c in owned):
            conn.close()
            abort(403)
    conn.close()
    return render_template("settlement_receipt.html", **data)


@app.route("/notifications/read", methods=["POST"])
@login_required
def mark_notifications_read():
    """Mark visible notifications read across Admin, Shopkeeper, or Customer roles."""
    role = session.get("user_role")
    conn = get_db_connection()
    if role == "admin":
        conn.execute("UPDATE notifications SET is_read = 1 WHERE target_role = 'admin'")
    elif role == "shopkeeper":
        owned = conn.execute("SELECT id FROM service_centers WHERE owner_user_id = ?", (session["user_id"],)).fetchall()
        ids = [r["id"] for r in owned]
        if ids:
            ph = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE notifications SET is_read = 1 WHERE target_role = 'shopkeeper' AND (provider_id IN ({ph}) OR user_id = ?)",
                ids + [session["user_id"]],
            )
    else:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (session["user_id"],))
    conn.commit()
    conn.close()
    return _redirect_back_or("notifications_center")


@app.route("/notifications")
@login_required
def notifications_center():
    """Unified Notification Centre across Customer, Shopkeeper, and Admin workspaces."""
    conn = get_db_connection()
    role = session.get("user_role")
    uid = session.get("user_id")
    if role == "admin":
        rows = conn.execute("SELECT * FROM notifications WHERE target_role = 'admin' ORDER BY id DESC LIMIT 60").fetchall()
    elif role == "shopkeeper":
        owned = conn.execute("SELECT id FROM service_centers WHERE owner_user_id = ?", (uid,)).fetchall()
        ids = [r["id"] for r in owned]
        if ids:
            ph = ",".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT * FROM notifications WHERE target_role = 'shopkeeper' AND (provider_id IN ({ph}) OR user_id = ?) ORDER BY id DESC LIMIT 60",
                ids + [uid],
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 60", (uid,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE user_id = ? OR (target_role = 'customer' AND user_id IS NULL) ORDER BY id DESC LIMIT 60",
            (uid,),
        ).fetchall()
    conn.close()
    return render_template("notifications.html", notifications=[dict(r) for r in rows])


@app.route("/support", methods=["GET", "POST"])
@login_required
def customer_support_page():
    """Interactive Customer & Vendor Support Desk: create prioritized tickets and inspect admin responses."""
    conn = get_db_connection()
    role = session.get("user_role") or "customer"
    uid = session.get("user_id")
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        category = request.form.get("category", "General").strip()
        priority = request.form.get("priority", "Medium").strip()
        if priority not in ("High", "Medium", "Low"):
            priority = "Medium"
        message = request.form.get("message", "").strip()
        if not subject or not message:
            flash("Please provide both subject and description for your support ticket.", "warning")
        else:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO support_tickets (
                    user_id, name, email, topic, message, status, user_role, category, priority, updated_at, created_at
                ) VALUES (?, ?, ?, ?, ?, 'Open', ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    session.get("user_name", "SlotNow User"),
                    session.get("user_email", ""),
                    subject,
                    message,
                    role,
                    category,
                    priority,
                    now_str,
                    now_str,
                ),
            )
            tid = cur.lastrowid
            add_notification(
                conn,
                f"New {priority} Support Ticket #{tid}",
                f"{session.get('user_name')} ({role}): {subject}",
                target_role="admin",
                level="warning" if priority == "High" else "info",
                link_url="/admin/support",
            )
            conn.commit()
            flash(f"Support ticket #{tid} submitted. Track updates and admin resolution below.", "success")
            conn.close()
            return redirect(url_for("customer_support_page"))

    tickets = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM support_tickets WHERE user_id = ? OR LOWER(email) = LOWER(?) ORDER BY id DESC LIMIT 40",
            (uid, session.get("user_email", "")),
        ).fetchall()
    ]
    conn.close()
    return render_template("support.html", tickets=tickets)


@app.route("/api/search")
@login_required
def api_global_search():
    """Role-scoped quick command search across permitted entities without leaking restricted data."""
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify({"status": "ok", "results": []})
    like_q = f"%{q}%"
    role = session.get("user_role")
    uid = session.get("user_id")
    conn = get_db_connection()
    results = []

    if role == "admin":
        for r in conn.execute("SELECT id, name, city FROM service_centers WHERE name LIKE ? OR city LIKE ? LIMIT 5", (like_q, like_q)).fetchall():
            results.append({"type": "Vendor", "label": f"{r['name']} ({r['city']})", "url": f"/admin/vendors/{r['id']}"})
        for r in conn.execute("SELECT booking_ref, customer_name, status FROM appointments WHERE booking_ref LIKE ? OR customer_name LIKE ? OR token_number LIKE ? LIMIT 5", (like_q, like_q, like_q)).fetchall():
            results.append({"type": "Booking", "label": f"{r['booking_ref']} · {r['customer_name']} ({r['status']})", "url": "/admin/appointments"})
        for r in conn.execute("SELECT id, topic, status FROM support_tickets WHERE topic LIKE ? OR message LIKE ? LIMIT 4", (like_q, like_q)).fetchall():
            results.append({"type": "Ticket", "label": f"#{r['id']} {r['topic']} ({r['status']})", "url": "/admin/support"})
    elif role == "shopkeeper":
        owned = [r["id"] for r in conn.execute("SELECT id FROM service_centers WHERE owner_user_id = ?", (uid,)).fetchall()]
        if owned:
            ph = ",".join("?" for _ in owned)
            for r in conn.execute(
                f"SELECT booking_ref, token_number, customer_name, status FROM appointments WHERE center_id IN ({ph}) AND (booking_ref LIKE ? OR token_number LIKE ? OR customer_name LIKE ?) LIMIT 6",
                owned + [like_q, like_q, like_q],
            ).fetchall():
                results.append({"type": "Token", "label": f"{r['token_number']} ({r['booking_ref']}) · {r['customer_name']}", "url": f"/pass/verify?ref={r['booking_ref']}"})
            for r in conn.execute(f"SELECT id, center_id, name, price FROM services WHERE center_id IN ({ph}) AND name LIKE ? LIMIT 4", owned + [like_q]).fetchall():
                results.append({"type": "Service", "label": f"{r['name']} (₹{int(r['price'])})", "url": f"/shopkeeper/services?provider_id={r['center_id']}"})
    else:
        for r in conn.execute("SELECT id, name, city FROM service_centers WHERE COALESCE(vendor_status, 'active') = 'active' AND (name LIKE ? OR city LIKE ? OR area LIKE ?) LIMIT 6", (like_q, like_q, like_q)).fetchall():
            results.append({"type": "Provider", "label": f"{r['name']} ({r['city']})", "url": f"/service/{r['id']}"})
        for r in conn.execute("SELECT booking_ref, token_number, status FROM appointments WHERE user_id = ? AND (booking_ref LIKE ? OR token_number LIKE ?) LIMIT 4", (uid, like_q, like_q)).fetchall():
            results.append({"type": "My Pass", "label": f"{r['token_number']} · {r['booking_ref']} ({r['status']})", "url": f"/appointments?highlight={r['booking_ref']}"})

    conn.close()
    return jsonify({"status": "ok", "results": results[:12]})


@app.route("/admin/support")
@admin_required
def admin_support_page():
    status_f = request.args.get("status", "").strip()
    priority_f = request.args.get("priority", "").strip()
    role_f = request.args.get("role", "").strip().lower()
    q_f = request.args.get("q", "").strip().lower()

    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    conn.close()

    rows = ctx["support_tickets"]
    if status_f and status_f != "All":
        rows = [t for t in rows if t.get("status") == status_f]
    if priority_f and priority_f != "All":
        rows = [t for t in rows if (t.get("priority") or "Medium") == priority_f]
    if role_f and role_f != "all":
        rows = [t for t in rows if (t.get("user_role") or "customer").lower() == role_f]
    if q_f:
        rows = [
            t for t in rows
            if q_f in f"{t.get('topic','')} {t.get('message','')} {t.get('name','')} {t.get('email','')} {t.get('category','')}".lower()
        ]
    ctx["support_tickets"] = rows
    ctx["support_filters"] = {"status": status_f, "priority": priority_f, "role": role_f, "q": q_f}
    return render_template("admin_support.html", **ctx)


@app.route("/admin/settings")
@admin_required
def admin_settings_page():
    conn = get_db_connection()
    ctx = _build_admin_context(conn)
    ctx["db_path"] = Config.DATABASE_PATH
    try:
        ctx["db_size_kb"] = round(os.path.getsize(Config.DATABASE_PATH) / 1024.0, 1)
    except OSError:
        ctx["db_size_kb"] = 0.0
    conn.close()
    return render_template("admin_settings.html", **ctx)


@app.route("/admin/settings/save", methods=["POST"])
@admin_required
def admin_save_platform_settings():
    """Persist functional platform settings (QR Public URL, commission defaults, booking/settlement rules, notifications)."""
    updates = {
        "public_app_url": request.form.get("public_app_url", "").strip().rstrip("/"),
        "default_commission_type": request.form.get("default_commission_type", "percentage").strip(),
        "default_commission_bp": str(max(0, min(5000, int(round(float(request.form.get("default_commission_pct", "5") or 5) * 100))))),
        "min_payout_rupees": str(max(0, int(request.form.get("min_payout_rupees", "100") or 0))),
        "max_advance_days": str(max(1, min(90, int(request.form.get("max_advance_days", "30") or 30)))),
        "cancellation_cutoff_mins": str(max(0, min(1440, int(request.form.get("cancellation_cutoff_mins", "30") or 30)))),
        "active_terms_version": request.form.get("active_terms_version", "v2.0-2026").strip()[:24] or "v2.0-2026",
        "allow_pay_at_shop": "1" if request.form.get("allow_pay_at_shop") == "1" else "0",
        "enforce_booking_capacity": "1" if request.form.get("enforce_booking_capacity") == "1" else "0",
        "strict_bank_verification": "1" if request.form.get("strict_bank_verification") == "1" else "0",
        "notify_admin_on_payout": "1" if request.form.get("notify_admin_on_payout") == "1" else "0",
        "notify_vendor_on_settlement": "1" if request.form.get("notify_vendor_on_settlement") == "1" else "0",
        "demo_showcase_enabled": "1" if request.form.get("demo_showcase_enabled") == "1" else "0",
    }
    conn = get_db_connection()
    update_platform_settings(conn, updates, actor_user_id=session.get("user_id"))
    log_financial_audit(
        conn,
        "platform_settings",
        1,
        None,
        session.get("user_id"),
        "admin",
        "updated_platform_settings",
        updates,
    )
    conn.commit()
    conn.close()
    flash("Platform configuration settings saved and activated.", "success")
    return redirect(url_for("admin_settings_page"))


@app.route("/admin/settings/maintenance", methods=["POST"])
@admin_required
def admin_database_maintenance():
    """Execute repeatable demo seeding, safe demo-only purge, or SQLite index verification."""
    action = request.form.get("maintenance_action", "").strip().lower()
    conn = get_db_connection()
    if action == "reseed_demo":
        ensure_premium_demo_dataset(conn)
        conn.commit()
        flash("Repeatable demo dataset verified & missing demo records populated cleanly.", "success")
    elif action == "purge_demo":
        purge_demo_dataset(conn)
        flash("Isolated demo bookings, customers & demo ledger rows purged. Genuine accounts & transactions preserved.", "info")
    elif action == "integrity_check":
        res = conn.execute("PRAGMA quick_check").fetchone()[0]
        flash(f"SQLite Database Integrity Check: {res}", "success")
    elif action == "regenerate_all_qr":
        rotated = regenerate_appointment_qr_tokens(conn)
        conn.commit()
        flash(f"Regenerated {rotated} unique signed QR verification tokens using active public URL.", "success")
    else:
        flash("Unsupported maintenance action.", "warning")
    conn.close()
    return redirect(url_for("admin_settings_page"))


@app.errorhandler(403)
def handle_forbidden(err):
    if request.path.startswith("/api/"):
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    return render_template("error.html", code=403, title="Access Denied", message="You do not have permission to view this resource."), 403


@app.errorhandler(404)
def handle_not_found(err):
    if request.path.startswith("/api/"):
        return jsonify({"status": "error", "message": "Not found"}), 404
    return render_template("error.html", code=404, title="Page Not Found", message="The requested page could not be found."), 404


@app.errorhandler(500)
def handle_internal_error(err):
    if request.path.startswith("/api/"):
        return jsonify({"status": "error", "message": "Internal server error"}), 500
    return render_template("error.html", code=500, title="Something Went Wrong", message="An unexpected server error occurred. Please try again."), 500

def _pick_available_port(preferred_ports=(5050, 5001, 8000, 5000)):
    """Return the first port that can be bound locally without colliding with OS services."""
    env_port = os.environ.get("PORT")
    if env_port:
        return int(env_port)
    for port in preferred_ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return 5050


if __name__ == "__main__":
    chosen_port = _pick_available_port()
    print(f" * SlotNow running at http://127.0.0.1:{chosen_port}/home")
    app.run(host="127.0.0.1", port=chosen_port, debug=os.environ.get("FLASK_DEBUG") == "1", use_reloader=False)
