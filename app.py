import os
import re
import sqlite3
import uuid
from datetime import date, datetime
from difflib import SequenceMatcher
from functools import wraps
from pathlib import Path

from flask import (
    Flask, flash, g, jsonify, redirect, render_template, request,
    send_from_directory, session, url_for
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent

IS_VERCEL = os.environ.get("VERCEL") == "1"

DATA_DIR = Path("/tmp/campusfind") if IS_VERCEL else BASE_DIR

DB_DIR = DATA_DIR / "database"
DB_PATH = DB_DIR / "campusfind.db"

UPLOAD_DIR = DATA_DIR / "uploads"
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
CATEGORIES = ["Electronics", "Documents", "Accessories", "Bags", "Keys", "Wallets", "Clothing", "Other"]
LOCATIONS = ["Library", "Student Center", "Engineering Building", "Cafeteria", "Main Gate", "Sports Complex", "Lecture Hall", "Other"]

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("CAMPUSFIND_SECRET", "campusfind-local-secret-change-me"),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="None" if os.environ.get("CAMPUSFIND_PREVIEW") == "1" else "Lax",
    SESSION_COOKIE_SECURE=os.environ.get("CAMPUSFIND_PREVIEW") == "1",
)
DB_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query(sql, params=(), one=False):
    cur = get_db().execute(sql, params)
    rows = cur.fetchone() if one else cur.fetchall()
    cur.close()
    return rows


def execute(sql, params=()):
    db = get_db()
    cur = db.execute(sql, params)
    db.commit()
    return cur.lastrowid


def init_db():
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'student' CHECK(role IN ('student','admin')),
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('LOST','FOUND')),
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            category TEXT NOT NULL,
            location TEXT NOT NULL,
            item_date TEXT NOT NULL,
            image TEXT,
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REJECTED','RETURNED')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            claimant_id INTEGER NOT NULL,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REJECTED','HANDED_OVER')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(item_id, claimant_id),
            FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE CASCADE,
            FOREIGN KEY(claimant_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
        CREATE INDEX IF NOT EXISTS idx_items_type ON items(type);
        CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(status);
        """
    )
    db.commit()
    seed_demo_data()


def seed_demo_data():
    db = get_db()
    demo_users = [
        ("Campus Admin", "admin@campus.com", "Admin123!", "admin"),
        ("Maya Hassan", "student1@campus.com", "Student123!", "student"),
        ("Omar Khaled", "student2@campus.com", "Student123!", "student"),
    ]
    for name, email, password, role in demo_users:
        existing = query("SELECT id FROM users WHERE email = ?", (email,), one=True)
        if not existing:
            execute(
                "INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
                (name, email, generate_password_hash(password), role),
            )
    if query("SELECT COUNT(*) AS c FROM items", one=True)["c"] == 0:
        student1 = query("SELECT id FROM users WHERE email = ?", ("student1@campus.com",), one=True)["id"]
        student2 = query("SELECT id FROM users WHERE email = ?", ("student2@campus.com",), one=True)["id"]
        samples = [
            (student1, "LOST", "Black leather wallet", "Slim wallet with a small university sticker inside. Contains two cards.", "Wallets", "Library", "2026-12-10", "APPROVED"),
            (student2, "FOUND", "Black leather wallet", "Found near the east reading room. A blue transit card was visible inside.", "Wallets", "Library", "2026-12-11", "APPROVED"),
            (student2, "FOUND", "Silver laptop charger", "65W USB-C charger left beside a power outlet.", "Electronics", "Engineering Building", "2026-12-09", "APPROVED"),
            (student1, "LOST", "Blue canvas backpack", "Medium blue backpack with a stitched mountain patch.", "Bags", "Student Center", "2026-12-08", "APPROVED"),
            (student2, "FOUND", "Set of brass keys", "Three brass keys on a purple loop.", "Keys", "Cafeteria", "2026-12-12", "PENDING"),
        ]
        for row in samples:
            execute(
                "INSERT INTO items(user_id,type,name,description,category,location,item_date,status) VALUES(?,?,?,?,?,?,?,?)",
                row,
            )


@app.context_processor
def inject_globals():
    user = None
    if session.get("user_id"):
        user = query("SELECT id,name,email,role,is_active FROM users WHERE id = ?", (session["user_id"],), one=True)
    return {"current_user": user, "categories": CATEGORIES, "locations": LOCATIONS, "today": date.today().isoformat()}


@app.template_filter("pretty_date")
def pretty_date(value):
    if not value:
        return "—"
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").strftime("%b %d, %Y")
    except ValueError:
        return value


@app.template_filter("status_label")
def status_label(value):
    return value.replace("_", " ").title() if value else "Unknown"


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please sign in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        user = query("SELECT * FROM users WHERE id = ?", (session["user_id"],), one=True)
        if not user or not user["is_active"]:
            session.clear()
            flash("Your account is not active.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        user = query("SELECT role FROM users WHERE id = ?", (session["user_id"],), one=True)
        if not user or user["role"] != "admin":
            flash("Admin access is required for that page.", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)
    return wrapped


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_upload(file):
    if not file or not file.filename:
        return None, None
    if not allowed_file(file.filename):
        return None, "Please upload a PNG, JPG, GIF, or WEBP image."
    if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
        return None, "Image must be smaller than 5 MB."
    suffix = file.filename.rsplit(".", 1)[1].lower()
    filename = f"{uuid.uuid4().hex}.{suffix}"
    file.save(UPLOAD_DIR / secure_filename(filename))
    return filename, None


def parse_item_form(existing=None):
    item_type = request.form.get("type", "LOST").upper()
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    category = request.form.get("category", "").strip()
    location = request.form.get("location", "").strip()
    item_date = request.form.get("item_date", "").strip()
    errors = []
    if item_type not in {"LOST", "FOUND"}:
        errors.append("Choose Lost or Found.")
    if not 2 <= len(name) <= 100:
        errors.append("Item title must be between 2 and 100 characters.")
    if not 10 <= len(description) <= 1000:
        errors.append("Description must be between 10 and 1,000 characters.")
    if category not in CATEGORIES:
        errors.append("Choose a valid category.")
    if not location or len(location) > 120:
        errors.append("Enter a valid location.")
    try:
        datetime.strptime(item_date, "%Y-%m-%d")
    except ValueError:
        errors.append("Choose a valid date.")
    return {"type": item_type, "name": name, "description": description, "category": category, "location": location, "item_date": item_date}, errors


def search_items():
    term = request.args.get("q", "").strip()
    item_type = request.args.get("type", "").upper()
    category = request.args.get("category", "")
    clauses = ["i.status IN ('APPROVED','RETURNED')"]
    params = []
    if term:
        like = f"%{term}%"
        clauses.append("(i.name LIKE ? OR i.description LIKE ? OR i.category LIKE ? OR i.location LIKE ? OR i.item_date LIKE ?)")
        params.extend([like] * 5)
    if item_type in {"LOST", "FOUND"}:
        clauses.append("i.type = ?")
        params.append(item_type)
    if category in CATEGORIES:
        clauses.append("i.category = ?")
        params.append(category)
    sql = f"""
        SELECT i.*, u.name AS reporter_name
        FROM items i JOIN users u ON u.id = i.user_id
        WHERE {' AND '.join(clauses)}
        ORDER BY CASE i.status WHEN 'APPROVED' THEN 0 ELSE 1 END, i.created_at DESC
    """
    return query(sql, params)


def match_score(item, candidate):
    name_score = SequenceMatcher(None, item["name"].lower(), candidate["name"].lower()).ratio()
    location_score = SequenceMatcher(None, item["location"].lower(), candidate["location"].lower()).ratio()
    category_score = 1.0 if item["category"].lower() == candidate["category"].lower() else 0.0
    try:
        days = abs((datetime.strptime(item["item_date"], "%Y-%m-%d") - datetime.strptime(candidate["item_date"], "%Y-%m-%d")).days)
        date_score = max(0.0, 1.0 - min(days, 14) / 14)
    except ValueError:
        date_score = 0.0
    score = (name_score * 0.45) + (category_score * 0.25) + (location_score * 0.20) + (date_score * 0.10)
    return round(score * 100)


def find_matches(item):
    candidates = query(
        "SELECT i.*, u.name AS reporter_name FROM items i JOIN users u ON u.id=i.user_id "
        "WHERE i.type != ? AND i.status IN ('APPROVED','RETURNED') AND i.id != ?",
        (item["type"], item["id"]),
    )
    scored = []
    for candidate in candidates:
        score = match_score(item, candidate)
        if score >= 25:
            scored.append((score, candidate))
    return sorted(scored, key=lambda row: row[0], reverse=True)[:5]


@app.route("/")
def home():
    term = request.args.get("q", "").strip()
    items = search_items()[:6]
    return render_template("home.html", items=items, search_term=term)


@app.route("/browse")
def browse():
    items = search_items()
    return render_template("browse.html", items=items, search_term=request.args.get("q", ""), selected_type=request.args.get("type", ""), selected_category=request.args.get("category", ""))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if not user or not check_password_hash(user["password_hash"], password):
            flash("Email or password is incorrect.", "error")
        elif not user["is_active"]:
            flash("This account has been disabled.", "error")
        else:
            session.clear()
            session["user_id"] = user["id"]
            flash(f"Good to see you, {user['name'].split()[0]}.", "success")
            next_url = request.args.get("next") or request.form.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            return redirect(url_for("admin_dashboard" if user["role"] == "admin" else "dashboard"))
    return render_template("auth.html", mode="login")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if len(name) < 2 or len(name) > 80:
            flash("Please enter your full name.", "error")
        elif not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            flash("Please enter a valid email.", "error")
        elif len(password) < 8 or password != confirm:
            flash("Passwords must match and be at least 8 characters.", "error")
        elif query("SELECT id FROM users WHERE email = ?", (email,), one=True):
            flash("An account with that email already exists.", "error")
        else:
            execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?)", (name, email, generate_password_hash(password)))
            flash("Account created. You can sign in now.", "success")
            return redirect(url_for("login"))
    return render_template("auth.html", mode="register")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("home"))


@app.route("/submit", methods=["GET", "POST"])
@login_required
def submit_item():
    if request.method == "POST":
        form, errors = parse_item_form()
        image, upload_error = save_upload(request.files.get("image"))
        if upload_error:
            errors.append(upload_error)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("submit_item.html", form=form, editing=False)
        execute(
            "INSERT INTO items(user_id,type,name,description,category,location,item_date,image) VALUES(?,?,?,?,?,?,?,?)",
            (session["user_id"], form["type"], form["name"], form["description"], form["category"], form["location"], form["item_date"], image),
        )
        flash("Your report is in review. We will show it after admin approval.", "success")
        return redirect(url_for("dashboard"))
    return render_template("submit_item.html", form={"type": "LOST", "item_date": date.today().isoformat()}, editing=False)


@app.route("/item/<int:item_id>")
def item_detail(item_id):
    item = query("SELECT i.*, u.name AS reporter_name FROM items i JOIN users u ON u.id=i.user_id WHERE i.id = ?", (item_id,), one=True)
    if not item:
        return render_template("error.html", code=404, message="Item not found"), 404
    if item["status"] not in {"APPROVED", "RETURNED"} and (not session.get("user_id") or session["user_id"] != item["user_id"]):
        return render_template("error.html", code=404, message="Item not found"), 404
    claims = query("SELECT c.*, u.name AS claimant_name FROM claims c JOIN users u ON u.id=c.claimant_id WHERE c.item_id=? ORDER BY c.created_at DESC", (item_id,))
    return render_template("item_detail.html", item=item, matches=find_matches(item), claims=claims)


@app.route("/item/<int:item_id>/edit", methods=["GET", "POST"])
@login_required
def edit_item(item_id):
    item = query("SELECT * FROM items WHERE id=? AND user_id=?", (item_id, session["user_id"]), one=True)
    if not item:
        flash("That report is not yours.", "error")
        return redirect(url_for("dashboard"))
    if item["status"] != "PENDING":
        flash("Only pending reports can be edited.", "error")
        return redirect(url_for("item_detail", item_id=item_id))
    if request.method == "POST":
        form, errors = parse_item_form(item)
        image, upload_error = save_upload(request.files.get("image"))
        if upload_error:
            errors.append(upload_error)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("submit_item.html", form=form, item=item, editing=True)
        execute("UPDATE items SET type=?,name=?,description=?,category=?,location=?,item_date=?,image=COALESCE(?,image) WHERE id=?", (form["type"], form["name"], form["description"], form["category"], form["location"], form["item_date"], image, item_id))
        flash("Your report was updated.", "success")
        return redirect(url_for("dashboard"))
    return render_template("submit_item.html", form=dict(item), item=item, editing=True)


@app.post("/item/<int:item_id>/delete")
@login_required
def delete_item(item_id):
    item = query("SELECT * FROM items WHERE id=? AND user_id=? AND status='PENDING'", (item_id, session["user_id"]), one=True)
    if item:
        execute("DELETE FROM items WHERE id=?", (item_id,))
        flash("Pending report deleted.", "success")
    else:
        flash("Only your pending reports can be deleted.", "error")
    return redirect(url_for("dashboard"))


@app.post("/item/<int:item_id>/claim")
@login_required
def claim_item(item_id):
    item = query("SELECT * FROM items WHERE id=?", (item_id,), one=True)
    if not item or item["type"] != "FOUND" or item["status"] != "APPROVED":
        flash("This item is not available for a claim.", "error")
    elif item["user_id"] == session["user_id"]:
        flash("You cannot claim an item you reported as found.", "error")
    elif query("SELECT id FROM claims WHERE item_id=? AND claimant_id=?", (item_id, session["user_id"]), one=True):
        flash("You already submitted a claim for this item.", "info")
    else:
        message = request.form.get("message", "").strip()
        if len(message) < 10:
            flash("Please add a few details to help verify ownership.", "error")
        else:
            execute("INSERT INTO claims(item_id,claimant_id,message) VALUES(?,?,?)", (item_id, session["user_id"], message))
            flash("Claim submitted for admin review.", "success")
    return redirect(url_for("item_detail", item_id=item_id))


@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    stats = {
        "lost": query("SELECT COUNT(*) AS c FROM items WHERE user_id=? AND type='LOST'", (uid,), one=True)["c"],
        "found": query("SELECT COUNT(*) AS c FROM items WHERE user_id=? AND type='FOUND'", (uid,), one=True)["c"],
        "claims": query("SELECT COUNT(*) AS c FROM claims WHERE claimant_id=? AND status='PENDING'", (uid,), one=True)["c"],
        "returned": query("SELECT COUNT(*) AS c FROM claims WHERE claimant_id=? AND status='HANDED_OVER'", (uid,), one=True)["c"],
    }
    my_items = query("SELECT * FROM items WHERE user_id=? ORDER BY created_at DESC", (uid,))
    my_claims = query("SELECT c.*, i.name AS item_name, i.image, i.location FROM claims c JOIN items i ON i.id=c.item_id WHERE c.claimant_id=? ORDER BY c.created_at DESC", (uid,))
    activity = query("SELECT 'report' AS kind, name AS label, status, created_at FROM items WHERE user_id=? UNION ALL SELECT 'claim', i.name, c.status, c.created_at FROM claims c JOIN items i ON i.id=c.item_id WHERE c.claimant_id=? ORDER BY created_at DESC LIMIT 6", (uid, uid))
    return render_template("dashboard.html", stats=stats, my_items=my_items, my_claims=my_claims, activity=activity)


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = query("SELECT * FROM users WHERE id=?", (session["user_id"],), one=True)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if len(name) < 2:
            flash("Please enter a valid name.", "error")
        else:
            execute("UPDATE users SET name=? WHERE id=?", (name, user["id"]))
            flash("Profile updated.", "success")
            return redirect(url_for("profile"))
    return render_template("profile.html", user=user)


@app.context_processor
def inject_admin_counts():
    if session.get("user_id"):
        user = query("SELECT role FROM users WHERE id=?", (session["user_id"],), one=True)
        if user and user["role"] == "admin":
            return {"admin_pending_reports": query("SELECT COUNT(*) AS c FROM items WHERE status='PENDING'", one=True)["c"], "admin_pending_claims": query("SELECT COUNT(*) AS c FROM claims WHERE status='PENDING'", one=True)["c"]}
    return {"admin_pending_reports": 0, "admin_pending_claims": 0}


@app.route("/admin")
@admin_required
def admin_dashboard():
    stats = {
        "students": query("SELECT COUNT(*) AS c FROM users WHERE role='student'", one=True)["c"],
        "reports": query("SELECT COUNT(*) AS c FROM items", one=True)["c"],
        "pending_reports": query("SELECT COUNT(*) AS c FROM items WHERE status='PENDING'", one=True)["c"],
        "approved_reports": query("SELECT COUNT(*) AS c FROM items WHERE status='APPROVED'", one=True)["c"],
        "pending_claims": query("SELECT COUNT(*) AS c FROM claims WHERE status='PENDING'", one=True)["c"],
        "returned": query("SELECT COUNT(*) AS c FROM items WHERE status='RETURNED'", one=True)["c"],
    }
    latest = query("SELECT i.*, u.name AS reporter_name FROM items i JOIN users u ON u.id=i.user_id ORDER BY i.created_at DESC LIMIT 8")
    return render_template("admin/dashboard.html", stats=stats, latest=latest)


@app.route("/admin/reports")
@admin_required
def admin_reports():
    status = request.args.get("status", "")
    item_type = request.args.get("type", "").upper()
    clauses, params = [], []
    if status in {"PENDING", "APPROVED", "REJECTED", "RETURNED"}:
        clauses.append("i.status=?")
        params.append(status)
    if item_type in {"LOST", "FOUND"}:
        clauses.append("i.type=?")
        params.append(item_type)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    reports = query(f"SELECT i.*, u.name AS reporter_name FROM items i JOIN users u ON u.id=i.user_id {where} ORDER BY i.created_at DESC", params)
    return render_template("admin/reports.html", reports=reports, selected_status=status, selected_type=item_type)


@app.post("/admin/reports/<int:item_id>/<action>")
@admin_required
def admin_report_action(item_id, action):
    if action == "approve":
        execute("UPDATE items SET status='APPROVED' WHERE id=?", (item_id,))
        flash("Report approved.", "success")
    elif action == "reject":
        execute("UPDATE items SET status='REJECTED' WHERE id=?", (item_id,))
        flash("Report rejected.", "info")
    elif action == "return":
        execute("UPDATE items SET status='RETURNED' WHERE id=?", (item_id,))
        flash("Item marked as returned.", "success")
    return redirect(request.referrer or url_for("admin_reports"))


@app.route("/admin/claims")
@admin_required
def admin_claims():
    claims = query("SELECT c.*, i.name AS item_name, i.location, u.name AS claimant_name, owner.name AS owner_name FROM claims c JOIN items i ON i.id=c.item_id JOIN users u ON u.id=c.claimant_id JOIN users owner ON owner.id=i.user_id ORDER BY c.created_at DESC")
    return render_template("admin/claims.html", claims=claims)


@app.post("/admin/claims/<int:claim_id>/<action>")
@admin_required
def admin_claim_action(claim_id, action):
    claim = query("SELECT * FROM claims WHERE id=?", (claim_id,), one=True)
    if claim:
        if action == "approve":
            execute("UPDATE claims SET status='APPROVED' WHERE id=?", (claim_id,))
            flash("Claim approved. Handover can now be confirmed.", "success")
        elif action == "reject":
            execute("UPDATE claims SET status='REJECTED' WHERE id=?", (claim_id,))
            flash("Claim rejected.", "info")
        elif action == "handover" and claim["status"] == "APPROVED":
            execute("UPDATE claims SET status='HANDED_OVER' WHERE id=?", (claim_id,))
            execute("UPDATE items SET status='RETURNED' WHERE id=?", (claim["item_id"],))
            flash("Handover confirmed and item marked returned.", "success")
    return redirect(url_for("admin_claims"))


@app.route("/admin/users")
@admin_required
def admin_users():
    users = query("SELECT id,name,email,role,is_active,created_at FROM users ORDER BY created_at DESC")
    return render_template("admin/users.html", users=users)


@app.post("/admin/users/<int:user_id>/toggle")
@admin_required
def admin_toggle_user(user_id):
    if user_id == session["user_id"]:
        flash("You cannot disable your own account.", "error")
    else:
        execute("UPDATE users SET is_active = CASE is_active WHEN 1 THEN 0 ELSE 1 END WHERE id=?", (user_id,))
        flash("User account status updated.", "success")
    return redirect(url_for("admin_users"))


@app.get("/api/matches/<int:item_id>")
def api_matches(item_id):
    item = query("SELECT * FROM items WHERE id=?", (item_id,), one=True)
    if not item:
        return jsonify({"error": "not_found"}), 404
    return jsonify({"matches": [{"score": score, "item_id": row["id"], "name": row["name"], "category": row["category"], "location": row["location"]} for score, row in find_matches(item)]})


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)


@app.get("/manus-routes.json")
def manus_routes():
    return send_from_directory(BASE_DIR / "public", "manus-routes.json", mimetype="application/json")


@app.errorhandler(413)
def too_large(_error):
    flash("Image must be smaller than 5 MB.", "error")
    return redirect(request.referrer or url_for("submit_item"))


with app.app_context():
    init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "3000")), debug=os.environ.get("FLASK_DEBUG") == "1")
