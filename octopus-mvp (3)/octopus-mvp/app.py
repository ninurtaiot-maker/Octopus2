"""
Octopus v1 — Connect OR to implant suppliers with estimate → actual trail.
Pilot: AAR Hospital + Orthopharm.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

APP_DIR = Path(__file__).resolve().parent
# Local default: next to app.py (Windows-safe). On Railway set OCTOPUS_DB=/data/octopus.db + volume.
_default_db = APP_DIR / "octopus.db"
DB_PATH = Path(os.environ.get("OCTOPUS_DB", str(_default_db)))
FEE_PERCENT = 0.05
IS_PRODUCTION = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("OCTOPUS_PRODUCTION"))

app = Flask(__name__)
app.secret_key = os.environ.get(
    "OCTOPUS_SECRET",
    "octopus-pilot-dev-secret-change-me" if not IS_PRODUCTION else os.urandom(24).hex(),
)
# Ensure DB parent folder exists (e.g. /data on Railway volume)
try:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query_all(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def query_one(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def execute(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    return cur


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Schema + seed
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS hospitals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    city TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS supplier_companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    phone TEXT,
    email TEXT,
    focus TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    hospital_id INTEGER,
    supplier_company_id INTEGER,
    is_theatre_in_charge INTEGER NOT NULL DEFAULT 0,
    phone TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (hospital_id) REFERENCES hospitals(id),
    FOREIGN KEY (supplier_company_id) REFERENCES supplier_companies(id)
);

CREATE TABLE IF NOT EXISTS catalog_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    discipline TEXT NOT NULL,
    procedure_tags TEXT,
    unit_price_kes INTEGER NOT NULL,
    is_kit INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id TEXT NOT NULL UNIQUE,
    hospital_id INTEGER NOT NULL,
    requester_user_id INTEGER NOT NULL,
    supplier_company_id INTEGER NOT NULL,
    discipline TEXT NOT NULL,
    procedure_code TEXT NOT NULL,
    procedure_label TEXT NOT NULL,
    patient_initials TEXT NOT NULL,
    patient_uhid_tail TEXT NOT NULL,
    notes TEXT,
    status TEXT NOT NULL,
    ordered_total_kes INTEGER NOT NULL DEFAULT 0,
    actual_total_kes INTEGER,
    variance_kes INTEGER,
    on_day_person TEXT,
    on_day_person_role TEXT,
    ordered_at TEXT NOT NULL,
    notified_at TEXT,
    accepted_at TEXT,
    delivered_at TEXT,
    usage_confirmed_at TEXT,
    usage_confirmed_by INTEGER,
    invoiced_at TEXT,
    invoice_number TEXT,
    invoice_total_kes INTEGER,
    fee_kes INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (hospital_id) REFERENCES hospitals(id),
    FOREIGN KEY (requester_user_id) REFERENCES users(id),
    FOREIGN KEY (supplier_company_id) REFERENCES supplier_companies(id),
    FOREIGN KEY (usage_confirmed_by) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS request_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    catalog_item_id INTEGER,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    unit_price_kes INTEGER NOT NULL,
    qty_ordered INTEGER NOT NULL DEFAULT 0,
    qty_actual INTEGER,
    FOREIGN KEY (request_id) REFERENCES requests(id) ON DELETE CASCADE,
    FOREIGN KEY (catalog_item_id) REFERENCES catalog_items(id)
);

CREATE TABLE IF NOT EXISTS notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER,
    channel TEXT NOT NULL,
    event TEXT NOT NULL,
    recipient TEXT NOT NULL,
    body TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (request_id) REFERENCES requests(id)
);
"""


# Pilot lean: Orthopedics = TKR + THR only. Arthroscopy / spine / ORIF later.
PROCEDURES = {
    "ortho": [
        ("tkr", "Total Knee Replacement (TKR)"),
        ("thr", "Total Hip Replacement (THR)"),
    ],
    "obs": [
        ("cs", "Caesarean Section (CS)"),
        ("myomectomy", "Myomectomy"),
        ("hysterectomy", "Hysterectomy"),
    ],
}

DISCIPLINE_LABELS = {"ortho": "Orthopedics", "obs": "Obstetrics & Gynaecology"}


def seed_catalog(db):
    """Procedure-tagged catalog. Illustrative KSh pilot prices — refine with Orthopharm/AAR."""
    items = [
        # --- TKR sterile implants (primary + size backups) ---
        ("TKR-FEM-5", "Femoral Component Size 5 (CR/PS) — downsize backup", "ortho", "tkr", 95000, 0),
        ("TKR-FEM-6", "Femoral Component Size 6 (CR/PS) — primary", "ortho", "tkr", 98000, 0),
        ("TKR-FEM-7", "Femoral Component Size 7 (CR/PS) — upsize backup", "ortho", "tkr", 98000, 0),
        ("TKR-TIB-5", "Tibial Baseplate Size 5 — downsize backup", "ortho", "tkr", 72000, 0),
        ("TKR-TIB-6", "Tibial Baseplate Size 6 — primary", "ortho", "tkr", 75000, 0),
        ("TKR-TIB-7", "Tibial Baseplate Size 7 — upsize backup", "ortho", "tkr", 75000, 0),
        ("TKR-PE-9", "Tibial Poly Insert 9 mm (Size 6 profile, CR/PS)", "ortho", "tkr", 28000, 0),
        ("TKR-PE-10", "Tibial Poly Insert 10 mm (Size 6 profile)", "ortho", "tkr", 28000, 0),
        ("TKR-PE-11", "Tibial Poly Insert 11–12 mm (Size 6 profile)", "ortho", "tkr", 30000, 0),
        ("TKR-PE-13", "Tibial Poly Insert 13–14 mm (Size 6 profile)", "ortho", "tkr", 32000, 0),
        ("TKR-PE-16", "Tibial Poly Insert 16 mm+ thick backup", "ortho", "tkr", 35000, 0),
        ("TKR-PAT-29", "Patellar Component 29/32 mm all-poly", "ortho", "tkr", 22000, 0),
        ("TKR-PAT-35", "Patellar Component 35 mm all-poly", "ortho", "tkr", 24000, 0),
        ("TKR-PAT-38", "Patellar Component 38 mm all-poly", "ortho", "tkr", 24000, 0),
        ("ORT-CEMENT", "Bone Cement", "ortho", "tkr,thr", 12000, 0),
        # --- THR sterile / set items (illustrative pilot list; expand with Orthopharm) ---
        ("THR-CUP-PRIM", "Acetabular Cup — primary", "ortho", "thr", 95000, 0),
        ("THR-CUP-BAK", "Acetabular Cup — backup size", "ortho", "thr", 95000, 0),
        ("THR-LINER", "Acetabular Liner", "ortho", "thr", 45000, 0),
        ("THR-HEAD-28", "Femoral Head 28 mm", "ortho", "thr", 38000, 0),
        ("THR-HEAD-32", "Femoral Head 32 mm", "ortho", "thr", 40000, 0),
        ("THR-HEAD-36", "Femoral Head 36 mm", "ortho", "thr", 42000, 0),
        ("THR-STEM-PRIM", "Femoral Stem — primary", "ortho", "thr", 120000, 0),
        ("THR-STEM-BAK", "Femoral Stem — backup", "ortho", "thr", 120000, 0),
        # --- Obs ---
        ("OBS-SUT-001", "Absorbable Suture Kit (CS)", "obs", "cs", 4500, 1),
        ("OBS-STAP-01", "Skin Stapler", "obs", "cs", 4100, 0),
        ("OBS-DRAIN-01", "Wound Drain Kit", "obs", "cs", 3200, 0),
        ("OBS-TROC-01", "Trocar Set 5/10/12mm", "obs", "myomectomy,hysterectomy", 9800, 1),
        ("OBS-CLP-01", "Laparoscopic Clip Applier", "obs", "myomectomy,hysterectomy", 22000, 0),
    ]
    for sku, name, disc, tags, price, kit in items:
        db.execute(
            """INSERT OR IGNORE INTO catalog_items
               (sku, name, discipline, procedure_tags, unit_price_kes, is_kit)
               VALUES (?,?,?,?,?,?)""",
            (sku, name, disc, tags, price, kit),
        )
    db.commit()


def seed_if_empty():
    db = get_db()
    db.executescript(SCHEMA)
    # Always refresh catalog SKUs (safe INSERT OR IGNORE)
    seed_catalog(db)

    if query_one("SELECT id FROM hospitals LIMIT 1"):
        return

    ts = now_iso()
    db.execute(
        "INSERT INTO hospitals (name, city, created_at) VALUES (?,?,?)",
        ("AAR Hospital", "Nairobi", ts),
    )
    hid = db.execute("SELECT id FROM hospitals WHERE name='AAR Hospital'").fetchone()["id"]

    db.execute(
        """INSERT INTO supplier_companies (name, phone, email, focus, created_at)
           VALUES (?,?,?,?,?)""",
        (
            "Orthopharm",
            "+254 700 000 100",
            "orders@orthopharm.example",
            "Orthopedic & trauma implants; OR consumables",
            ts,
        ),
    )
    sid = db.execute("SELECT id FROM supplier_companies WHERE name='Orthopharm'").fetchone()["id"]

    users = [
        (
            "theatre.lead@aar.demo",
            "AAR Theatre-in-Charge",
            "theatre",
            hid,
            None,
            1,
            "+254 711 000 001",
        ),
        (
            "theatre@aar.demo",
            "AAR Theatre Staff",
            "theatre",
            hid,
            None,
            0,
            "+254 711 000 002",
        ),
        (
            "supplier@orthopharm.demo",
            "Orthopharm Coordinator",
            "supplier",
            None,
            sid,
            0,
            "+254 700 000 101",
        ),
        (
            "admin@octopus.demo",
            "Octopus Platform Admin",
            "admin",
            None,
            None,
            0,
            None,
        ),
    ]
    pw = generate_password_hash("demo1234")
    for email, name, role, h, s, tic, phone in users:
        db.execute(
            """INSERT INTO users
               (email, password_hash, name, role, hospital_id, supplier_company_id,
                is_theatre_in_charge, phone, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (email, pw, name, role, h, s, tic, phone, ts),
        )

    db.commit()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return query_one("SELECT * FROM users WHERE id=?", (uid,))


def login_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user():
            flash("Please log in.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)

    return wrapped


def role_required(*roles):
    def deco(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            u = current_user()
            if not u or u["role"] not in roles:
                flash("You do not have access to that page.", "danger")
                return redirect(url_for("dashboard"))
            return f(*args, **kwargs)

        return wrapped

    return deco


@app.context_processor
def inject_globals():
    u = current_user()
    return {
        "current_user": u,
        "fee_percent": FEE_PERCENT,
        "discipline_labels": DISCIPLINE_LABELS,
    }


# ---------------------------------------------------------------------------
# Notifications (logged; pilot simulates email/WhatsApp)
# ---------------------------------------------------------------------------

def log_notification(request_id, channel, event, recipient, body):
    execute(
        """INSERT INTO notification_log
           (request_id, channel, event, recipient, body, created_at)
           VALUES (?,?,?,?,?,?)""",
        (request_id, channel, event, recipient, body, now_iso()),
    )


def notify_channels(request_id, event, recipient, body):
    for ch in ("email", "whatsapp"):
        log_notification(request_id, ch, event, recipient, body)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def fmt_kes(n):
    n = int(n or 0)
    return f"KSh {n:,}"


def make_public_id():
    return "OCT-" + datetime.now(timezone.utc).strftime("%y%m%d%H%M%S")


def request_lines(request_id):
    return query_all(
        "SELECT * FROM request_lines WHERE request_id=? ORDER BY id",
        (request_id,),
    )


def enrich_request(row):
    if not row:
        return None
    d = dict(row)
    d["lines"] = [dict(x) for x in request_lines(row["id"])]
    d["hospital"] = query_one("SELECT * FROM hospitals WHERE id=?", (row["hospital_id"],))
    d["supplier"] = query_one(
        "SELECT * FROM supplier_companies WHERE id=?", (row["supplier_company_id"],)
    )
    d["requester"] = query_one("SELECT * FROM users WHERE id=?", (row["requester_user_id"],))
    if row["usage_confirmed_by"]:
        d["confirmed_by_user"] = query_one(
            "SELECT * FROM users WHERE id=?", (row["usage_confirmed_by"],)
        )
    else:
        d["confirmed_by_user"] = None
    return d


app.jinja_env.filters["kes"] = fmt_kes


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.before_request
def _ensure_db():
    seed_if_empty()


@app.route("/")
def index():
    if current_user():
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        u = query_one("SELECT * FROM users WHERE email=?", (email,))
        if u and check_password_hash(u["password_hash"], password):
            session["user_id"] = u["id"]
            flash(f"Welcome, {u['name']}.", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "info")
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required
def dashboard():
    u = current_user()
    if u["role"] == "theatre":
        rows = query_all(
            """SELECT r.*, s.name AS supplier_name
               FROM requests r
               JOIN supplier_companies s ON s.id = r.supplier_company_id
               WHERE r.hospital_id=?
               ORDER BY r.created_at DESC""",
            (u["hospital_id"],),
        )
        return render_template("theatre_dashboard.html", requests=rows, user=u)
    if u["role"] == "supplier":
        rows = query_all(
            """SELECT r.*, h.name AS hospital_name
               FROM requests r
               JOIN hospitals h ON h.id = r.hospital_id
               WHERE r.supplier_company_id=?
               ORDER BY r.created_at DESC""",
            (u["supplier_company_id"],),
        )
        return render_template("supplier_dashboard.html", requests=rows, user=u)
    if u["role"] == "admin":
        rows = query_all(
            """SELECT r.*, h.name AS hospital_name, s.name AS supplier_name
               FROM requests r
               JOIN hospitals h ON h.id = r.hospital_id
               JOIN supplier_companies s ON s.id = r.supplier_company_id
               ORDER BY r.created_at DESC"""
        )
        fees = query_one(
            "SELECT COALESCE(SUM(fee_kes),0) AS total FROM requests WHERE status='invoiced'"
        )["total"]
        return render_template("admin_dashboard.html", requests=rows, fees=fees, user=u)
    flash("Unknown role.", "danger")
    return redirect(url_for("logout"))


@app.route("/requests/new", methods=["GET", "POST"])
@login_required
@role_required("theatre")
def new_request():
    u = current_user()
    suppliers = query_all("SELECT * FROM supplier_companies ORDER BY name")
    if request.method == "POST":
        discipline = request.form.get("discipline") or "ortho"
        procedure_code = request.form.get("procedure_code") or ""
        supplier_id = int(request.form.get("supplier_company_id") or 0)
        initials = (request.form.get("patient_initials") or "").strip().upper()
        uhid_tail = (request.form.get("patient_uhid_tail") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        if not initials or not uhid_tail or not supplier_id:
            flash("Patient initials, UHID tail, and supplier are required.", "warning")
            return redirect(url_for("new_request"))

        proc_label = procedure_code
        for code, label in PROCEDURES.get(discipline, []):
            if code == procedure_code:
                proc_label = label
                break

        # Collect qty from form: qty_<catalog_id>
        catalog = query_all(
            "SELECT * FROM catalog_items WHERE discipline=? ORDER BY name",
            (discipline,),
        )
        lines = []
        total = 0
        for item in catalog:
            raw = request.form.get(f"qty_{item['id']}")
            try:
                qty = int(raw) if raw else 0
            except ValueError:
                qty = 0
            if qty > 0:
                lines.append((item, qty))
                total += item["unit_price_kes"] * qty

        if not lines:
            flash("Select at least one implant / consumable.", "warning")
            return redirect(url_for("new_request"))

        ts = now_iso()
        public_id = make_public_id()
        cur = execute(
            """INSERT INTO requests (
                public_id, hospital_id, requester_user_id, supplier_company_id,
                discipline, procedure_code, procedure_label,
                patient_initials, patient_uhid_tail, notes, status,
                ordered_total_kes, ordered_at, notified_at, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                public_id,
                u["hospital_id"],
                u["id"],
                supplier_id,
                discipline,
                procedure_code,
                proc_label,
                initials,
                uhid_tail,
                notes,
                "notified",
                total,
                ts,
                ts,
                ts,
                ts,
            ),
        )
        rid = cur.lastrowid
        for item, qty in lines:
            execute(
                """INSERT INTO request_lines
                   (request_id, catalog_item_id, sku, name, unit_price_kes, qty_ordered)
                   VALUES (?,?,?,?,?,?)""",
                (rid, item["id"], item["sku"], item["name"], item["unit_price_kes"], qty),
            )

        sup = query_one("SELECT * FROM supplier_companies WHERE id=?", (supplier_id,))
        body = (
            f"New Octopus request {public_id} from AAR Hospital. "
            f"Procedure: {proc_label}. Patient: {initials} · {uhid_tail}. "
            f"Estimate: {fmt_kes(total)}."
        )
        notify_channels(rid, "new_request", sup["email"] or "supplier", body)

        flash(f"Request {public_id} submitted. Supplier notified (email + WhatsApp log).", "success")
        return redirect(url_for("view_request", request_id=rid))

    return render_template(
        "new_request.html",
        suppliers=suppliers,
        procedures=PROCEDURES,
        catalog_all=query_all(
            "SELECT * FROM catalog_items ORDER BY discipline, name"
        ),
        user=u,
    )


@app.route("/requests/<int:request_id>")
@login_required
def view_request(request_id):
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row:
        flash("Request not found.", "danger")
        return redirect(url_for("dashboard"))

    # Access control
    if u["role"] == "theatre" and row["hospital_id"] != u["hospital_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if u["role"] == "supplier" and row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))

    data = enrich_request(row)
    notes_log = query_all(
        "SELECT * FROM notification_log WHERE request_id=? ORDER BY id DESC",
        (request_id,),
    )
    show_fee = u["role"] in ("supplier", "admin")
    return render_template(
        "view_request.html",
        r=data,
        notifications=notes_log,
        show_fee=show_fee,
        user=u,
    )


@app.route("/requests/<int:request_id>/accept", methods=["POST"])
@login_required
@role_required("supplier")
def accept_request(request_id):
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row or row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if row["status"] not in ("notified",):
        flash("Request cannot be accepted in its current status.", "warning")
        return redirect(url_for("view_request", request_id=request_id))

    on_day = (request.form.get("on_day_person") or "").strip()
    on_day_role = (request.form.get("on_day_person_role") or "Coordinator").strip()
    ts = now_iso()
    execute(
        """UPDATE requests SET status='accepted', accepted_at=?, updated_at=?,
           on_day_person=COALESCE(NULLIF(?,''), on_day_person),
           on_day_person_role=COALESCE(NULLIF(?,''), on_day_person_role)
           WHERE id=?""",
        (ts, ts, on_day, on_day_role, request_id),
    )

    # Hospital must know — switch path
    hospital_users = query_all(
        "SELECT * FROM users WHERE hospital_id=? AND role='theatre'",
        (row["hospital_id"],),
    )
    body = (
        f"Request {row['public_id']} has been ACCEPTED by Orthopharm and is proceeding to fulfilment. "
        f"If fulfilment cannot proceed, switch supplier promptly."
    )
    for hu in hospital_users:
        notify_channels(request_id, "accepted", hu["email"], body)

    flash("Accepted. Hospital notified (email + WhatsApp log).", "success")
    return redirect(url_for("view_request", request_id=request_id))


@app.route("/requests/<int:request_id>/deliver", methods=["POST"])
@login_required
@role_required("supplier")
def deliver_request(request_id):
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row or row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if row["status"] != "accepted":
        flash("Only accepted requests can be marked delivered.", "warning")
        return redirect(url_for("view_request", request_id=request_id))

    on_day = (request.form.get("on_day_person") or "").strip()
    on_day_role = (request.form.get("on_day_person_role") or "").strip() or "Theatre tech"
    ts = now_iso()
    execute(
        """UPDATE requests SET status='delivered', delivered_at=?, updated_at=?,
           on_day_person=COALESCE(NULLIF(?,''), on_day_person),
           on_day_person_role=COALESCE(NULLIF(?,''), on_day_person_role)
           WHERE id=?""",
        (ts, ts, on_day, on_day_role, request_id),
    )
    hospital_users = query_all(
        "SELECT email FROM users WHERE hospital_id=? AND role='theatre'",
        (row["hospital_id"],),
    )
    body = f"Request {row['public_id']}: stock marked DELIVERED to theatre."
    for hu in hospital_users:
        notify_channels(request_id, "delivered", hu["email"], body)

    flash("Marked delivered.", "success")
    return redirect(url_for("view_request", request_id=request_id))


@app.route("/requests/<int:request_id>/confirm-usage", methods=["GET", "POST"])
@login_required
@role_required("theatre")
def confirm_usage(request_id):
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row or row["hospital_id"] != u["hospital_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if row["status"] not in ("delivered", "usage_confirmed"):
        flash("Usage can be confirmed after delivery.", "warning")
        return redirect(url_for("view_request", request_id=request_id))
    if not u["is_theatre_in_charge"]:
        flash("Only the Theatre-in-Charge (logged in) can lock actual usage.", "danger")
        return redirect(url_for("view_request", request_id=request_id))

    lines = request_lines(request_id)
    # Catalog items not already on the request (for "add used item")
    existing_skus = {ln["sku"] for ln in lines}
    addable = query_all(
        """SELECT * FROM catalog_items
           WHERE discipline=? ORDER BY name""",
        (row["discipline"],),
    )
    addable = [c for c in addable if c["sku"] not in existing_skus]

    if request.method == "POST":
        actual_total = 0
        for line in lines:
            raw = request.form.get(f"actual_{line['id']}")
            try:
                qty = max(0, int(raw) if raw is not None else 0)
            except ValueError:
                qty = 0
            execute(
                "UPDATE request_lines SET qty_actual=? WHERE id=?",
                (qty, line["id"]),
            )
            actual_total += line["unit_price_kes"] * qty

        # Add catalog items used intra-op but not on original order
        for item in addable:
            raw = request.form.get(f"add_qty_{item['id']}")
            try:
                qty = max(0, int(raw) if raw else 0)
            except ValueError:
                qty = 0
            if qty > 0:
                execute(
                    """INSERT INTO request_lines
                       (request_id, catalog_item_id, sku, name, unit_price_kes, qty_ordered, qty_actual)
                       VALUES (?,?,?,?,?,0,?)""",
                    (
                        request_id,
                        item["id"],
                        item["sku"],
                        item["name"],
                        item["unit_price_kes"],
                        qty,
                    ),
                )
                actual_total += item["unit_price_kes"] * qty

        # Free-text extra line (unlisted consumable)
        extra_name = (request.form.get("extra_name") or "").strip()
        extra_price_raw = (request.form.get("extra_price") or "").strip()
        extra_qty_raw = (request.form.get("extra_qty") or "").strip()
        if extra_name and extra_qty_raw:
            try:
                extra_price = max(0, int(extra_price_raw or 0))
                extra_qty = max(0, int(extra_qty_raw))
            except ValueError:
                extra_price, extra_qty = 0, 0
            if extra_qty > 0:
                sku = "EXTRA-" + datetime.now(timezone.utc).strftime("%H%M%S")
                execute(
                    """INSERT INTO request_lines
                       (request_id, catalog_item_id, sku, name, unit_price_kes, qty_ordered, qty_actual)
                       VALUES (?,?,?,?,?,0,?)""",
                    (request_id, None, sku, extra_name, extra_price, extra_qty),
                )
                actual_total += extra_price * extra_qty

        variance = actual_total - row["ordered_total_kes"]
        ts = now_iso()
        execute(
            """UPDATE requests SET status='usage_confirmed', actual_total_kes=?, variance_kes=?,
               usage_confirmed_at=?, usage_confirmed_by=?, updated_at=?
               WHERE id=?""",
            (actual_total, variance, ts, u["id"], ts, request_id),
        )

        sup = query_one(
            "SELECT * FROM supplier_companies WHERE id=?", (row["supplier_company_id"],)
        )
        body = (
            f"Request {row['public_id']}: actual usage CONFIRMED by Theatre-in-Charge. "
            f"Actual total {fmt_kes(actual_total)} (ordered {fmt_kes(row['ordered_total_kes'])})."
        )
        notify_channels(request_id, "usage_confirmed", sup["email"] or "supplier", body)

        flash("Actual usage locked. Open consumption report to print / share PDF.", "success")
        return redirect(url_for("consumption_report", request_id=request_id))

    data = enrich_request(row)
    return render_template(
        "confirm_usage.html", r=data, user=u, addable=addable
    )


@app.route("/requests/<int:request_id>/report")
@login_required
def consumption_report(request_id):
    """Printable ordered vs actual report (browser → Save as PDF / share)."""
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row:
        flash("Request not found.", "danger")
        return redirect(url_for("dashboard"))
    if u["role"] == "theatre" and row["hospital_id"] != u["hospital_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if u["role"] == "supplier" and row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if row["status"] not in ("usage_confirmed", "invoiced"):
        flash("Report available after usage is confirmed.", "warning")
        return redirect(url_for("view_request", request_id=request_id))

    data = enrich_request(row)
    ordered = row["ordered_total_kes"] or 0
    actual = row["actual_total_kes"] if row["actual_total_kes"] is not None else ordered
    variance = actual - ordered
    return render_template(
        "consumption_report.html",
        r=data,
        user=u,
        ordered=ordered,
        actual=actual,
        variance=variance,
        show_fee=u["role"] in ("supplier", "admin"),
    )


@app.route("/requests/<int:request_id>/invoice", methods=["GET", "POST"])
@login_required
@role_required("supplier")
def generate_invoice(request_id):
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row or row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        if row["status"] != "usage_confirmed":
            flash("Official invoice is only after Theatre-in-Charge confirms actual usage.", "warning")
            return redirect(url_for("view_request", request_id=request_id))

        actual = row["actual_total_kes"] or 0
        fee = int(round(actual * FEE_PERCENT))
        inv = f"INV-{row['public_id']}-{datetime.now(timezone.utc).strftime('%H%M')}"
        ts = now_iso()
        execute(
            """UPDATE requests SET status='invoiced', invoiced_at=?, invoice_number=?,
               invoice_total_kes=?, fee_kes=?, updated_at=? WHERE id=?""",
            (ts, inv, actual, fee, ts, request_id),
        )
        flash(f"Official invoice {inv} created on actual total.", "success")
        return redirect(url_for("view_invoice", request_id=request_id))

    # GET: if already invoiced, show invoice
    if row["status"] == "invoiced":
        return redirect(url_for("view_invoice", request_id=request_id))
    flash("Generate invoice from the case after usage is confirmed.", "info")
    return redirect(url_for("view_request", request_id=request_id))


@app.route("/requests/<int:request_id>/invoice-view")
@login_required
def view_invoice(request_id):
    """Demo official invoice — supplier sees fee; hospital does not."""
    u = current_user()
    row = query_one("SELECT * FROM requests WHERE id=?", (request_id,))
    if not row:
        flash("Request not found.", "danger")
        return redirect(url_for("dashboard"))
    if u["role"] == "theatre" and row["hospital_id"] != u["hospital_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if u["role"] == "supplier" and row["supplier_company_id"] != u["supplier_company_id"]:
        flash("Access denied.", "danger")
        return redirect(url_for("dashboard"))
    if row["status"] != "invoiced":
        flash("No invoice yet for this case.", "warning")
        return redirect(url_for("view_request", request_id=request_id))

    data = enrich_request(row)
    show_fee = u["role"] in ("supplier", "admin")
    return render_template(
        "invoice.html", r=data, user=u, show_fee=show_fee
    )


@app.route("/account")
@login_required
@role_required("theatre")
def hospital_account():
    """AAR hospital account overview (users under org)."""
    u = current_user()
    hospital = query_one("SELECT * FROM hospitals WHERE id=?", (u["hospital_id"],))
    members = query_all(
        "SELECT id, email, name, is_theatre_in_charge, phone, created_at FROM users WHERE hospital_id=? ORDER BY is_theatre_in_charge DESC, name",
        (u["hospital_id"],),
    )
    return render_template(
        "hospital_account.html",
        hospital=hospital,
        members=members,
        user=u,
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# Seed when the process starts (gunicorn workers + local run)
with app.app_context():
    try:
        seed_if_empty()
    except Exception as exc:  # noqa: BLE001 — show on boot, don't crash import in edge cases
        print("DB seed warning:", exc)

if __name__ == "__main__":
    if DB_PATH.exists() and os.environ.get("OCTOPUS_RESET_DB") == "1":
        DB_PATH.unlink()
        with app.app_context():
            seed_if_empty()
    print(f"Octopus DB: {DB_PATH}")
    print("Demo logins (password demo1234):")
    print("  theatre.lead@aar.demo  — AAR Theatre-in-Charge")
    print("  theatre@aar.demo       — AAR Theatre staff")
    print("  supplier@orthopharm.demo — Orthopharm")
    print("  admin@octopus.demo     — Platform admin")
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5055)),
        debug=not IS_PRODUCTION,
    )
