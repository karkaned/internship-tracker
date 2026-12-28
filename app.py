import hashlib
import http.client
import os
import secrets
import socket
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

import discovery
import jooble
from demo import DemoStore, MAX_APPLICATIONS, configure_demo, sample_jobs
from jobs import recommend
from matching import analyze_cached_job, prepare_matches
from preferences import OPTIONS, SPONSORSHIP, load_preferences, save_preferences

TRUE_VALUES = {"1", "true", "yes", "on"}
on_render = os.getenv("RENDER") == "true"
if not on_render and os.getenv("DEMO_MODE", "").strip().lower() not in TRUE_VALUES:
    load_dotenv(Path(__file__).with_name(".env"))
demo_mode = os.getenv("DEMO_MODE", "").strip().lower() in TRUE_VALUES
if on_render and not demo_mode:
    raise RuntimeError("This Render deployment requires DEMO_MODE=true.")

app = Flask(__name__)
app.config.update(
    DEMO_MODE=False,
    TEMPLATES_AUTO_RELOAD=not demo_mode,
    TRACKER_API_KEY=os.getenv("TRACKER_API_KEY", "").strip(),
    DATABASE=Path(app.instance_path) / "tracker.sqlite3",
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
)
if demo_mode:
    configure_demo(app, secure=on_render)
demo_store = DemoStore()

STATUSES = ("Applied", "Interview", "Offer", "Rejected")
SUGGESTIONS = STATUSES + ("Needs review",)


def get_db():
    """Open one connection per request and create the table on first use."""
    if "db" not in g:
        if app.config["DEMO_MODE"]:
            raise RuntimeError("A demo database requires an active visitor.")
        path = Path(app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        initialize_tables(g.db)
    return g.db


def initialize_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY,
            company TEXT NOT NULL,
            position TEXT NOT NULL,
            applied_on TEXT NOT NULL,
            status TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_events (
            id INTEGER PRIMARY KEY,
            message_id TEXT NOT NULL UNIQUE,
            sender TEXT NOT NULL,
            subject TEXT NOT NULL,
            status TEXT NOT NULL,
            applied_to TEXT,
            suggested_company TEXT,
            suggested_position TEXT
        )
    """)
    # One profile per database. Each demo visitor has a separate in-memory database.
    db.execute("""
        CREATE TABLE IF NOT EXISTS job_preferences (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            settings TEXT NOT NULL
        )
    """)
    if not app.config["DEMO_MODE"]:
        discovery.initialize(db)
    upgrade_email_table(db)


def upgrade_email_table(db):
    """Add nullable suggestion fields to older inboxes without rewriting records."""
    def columns():
        return {row["name"] for row in db.execute("PRAGMA table_info(email_events)")}

    fields = {"suggested_company", "suggested_position"}
    if not fields.issubset(columns()):
        with db:
            # Check again under the write lock in case another request upgraded first.
            db.execute("BEGIN IMMEDIATE")
            for field in sorted(fields - columns()):
                db.execute(f"ALTER TABLE email_events ADD COLUMN {field} TEXT")


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def prepare_request():
    if app.config["DEMO_MODE"]:
        if request.path.startswith("/api/") or request.endpoint in {"create_application", "create_email_event"}:
            return {"error": "External APIs are disabled in demo mode."}, 403
        if request.endpoint in (None, "static", "health"):
            return
        if request.method == "POST":
            if not session.get("token") or request.form.get("token") != session["token"]:
                abort(400, "Please refresh the demo and try again.")
        # Serialize access even when the local development server uses threads.
        demo_store.lock.acquire()
        g.demo_locked = True
        g.db = demo_store.open(initialize_tables, writing=request.method == "POST")
        return

    if request.endpoint in {"create_application", "create_email_event", "discover_jobs"}:
        return check_api_request()
    if "token" not in session:
        session["token"] = secrets.token_hex(32)
    if request.method == "POST" and request.form.get("token") != session["token"]:
        abort(400, "Please refresh the dashboard and try again.")


@app.teardown_request
def release_demo(error):
    if g.pop("demo_locked", False):
        try:
            db = g.pop("db", None)
            if db is not None:
                db.rollback()  # Discard any unfinished work before reusing this connection.
        finally:
            demo_store.lock.release()


@app.after_request
def protect_demo(response):
    if app.config["DEMO_MODE"]:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/healthz")
def health():
    if app.config["DEMO_MODE"]:
        with demo_store.lock:
            demo_store.prune()
    return {"status": "ok"}


@app.post("/demo/reset")
def reset_demo():
    if not app.config["DEMO_MODE"]:
        abort(404)
    g.pop("db")
    demo_store.discard(session["visitor"])
    session.clear()
    return redirect(url_for("dashboard"))


def check_api_request():
    key = app.config["TRACKER_API_KEY"]
    if not key:
        return {"error": "API key is not configured."}, 503
    supplied = request.headers.get("X-API-Key", "")
    if not secrets.compare_digest(key.encode(), supplied.encode()):
        return {"error": "Missing or invalid API key."}, 401

    if not request.is_json:
        return {"error": "Use Content-Type: application/json."}, 415
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "Expected a JSON object."}, 400


def match_key(company, position):
    """Only complete company and position pairs can match."""
    company = " ".join((company or "").casefold().split())
    position = " ".join((position or "").casefold().split())
    if company and position:
        return company, position
    return None


def application_matches(applications, emails):
    """Index all applications once, including those hidden by the dashboard filter."""
    by_role = {}
    for row in applications:
        key = match_key(row["company"], row["position"])
        if key:
            by_role.setdefault(key, []).append(row["id"])

    matches = {}
    for email in emails:
        if email["applied_to"] is None:
            key = match_key(email["suggested_company"], email["suggested_position"])
            matches[email["id"]] = by_role.get(key, [])
    return matches


def weekly_activity(db, today):
    """Group application dates into eight weeks, including this week through today."""
    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=7)
    weeks = []
    for index in range(8):
        start = first + timedelta(weeks=index)
        end = min(start + timedelta(days=6), today)
        weeks.append({"start": start, "end": end, "count": 0})

    daily = db.execute("""
        SELECT applied_on, COUNT(*) FROM applications
        WHERE applied_on BETWEEN ? AND ?
        GROUP BY applied_on
    """, (first.isoformat(), today.isoformat()))
    for applied_on, count in daily:
        index = (date.fromisoformat(applied_on) - first).days // 7
        weeks[index]["count"] += count
    return weeks


def status_distribution(counts):
    """Use exact counts for the chart and round only the displayed shares."""
    total = sum(counts.values())
    segments = []
    offset = 0
    for status in STATUSES:
        count = counts.get(status, 0)
        share = count / total if total else 0
        segments.append({"status": status, "count": count, "offset": offset,
                         "percentage": f"{share:.1%}"})
        offset += count
    return segments


@app.get("/")
def dashboard():
    selected = request.args.get("status", "")
    if selected and selected not in STATUSES:
        abort(400)
    db = get_db()
    today = date.today()
    counts = dict(db.execute("SELECT status, COUNT(*) FROM applications GROUP BY status"))
    query = "SELECT * FROM applications"
    params = ()
    if selected:
        query += " WHERE status = ?"
        params = (selected,)
    rows = db.execute(query + " ORDER BY applied_on DESC, id DESC", params).fetchall()
    emails = db.execute("SELECT * FROM email_events ORDER BY id DESC").fetchall()
    pending = sum(email["applied_to"] is None for email in emails)
    choices = []
    if pending:
        choices = db.execute("SELECT * FROM applications ORDER BY company, position, id").fetchall()
    return render_template(
        "dashboard.html", emails=emails, choices=choices,
        discovery_state=None if app.config["DEMO_MODE"] else discovery.summary(db),
        prefs=load_preferences(db), pref_options=OPTIONS, sponsorship_options=SPONSORSHIP,
        pending=pending, matches=application_matches(choices, emails),
        rows=rows, counts=counts, total=sum(counts.values()),
        weeks=weekly_activity(db, today), distribution=status_distribution(counts),
        statuses=STATUSES, selected=selected, today=today.isoformat(),
    )


@app.post("/api/jobs/discover")
def discover_jobs():
    data = request.get_json()
    batch = data.get("batch", 0)
    if data.keys() - {"batch"} or type(batch) is not int or batch < 0:
        return {"error": "Only an optional non-negative integer batch is accepted."}, 400
    try:
        return discovery.discover(get_db(), batch)
    except ValueError:
        return {"error": "Invalid discovery batch."}, 400
    except jooble.SearchError as error:
        return {"error": str(error)}, 429 if str(error) == jooble.LIMIT else 503


@app.get("/jobs/notifications")
def discovery_status():
    if app.config["DEMO_MODE"]:
        abort(403)
    return discovery.summary(get_db()), 200, {"Cache-Control": "no-store"}


@app.get("/jobs/discovered")
def discovered_jobs():
    if app.config["DEMO_MODE"]:
        abort(403)
    number = request.args.get("page", 1, type=int)
    if not 1 <= number <= 10**9:
        abort(400)
    jobs, info = discovery.page(get_db(), number)
    return render_template("jobs.html", jobs=jobs, info=info), 200, {"Cache-Control": "no-store"}


@app.post("/jobs/seen")
def mark_discoveries_seen():
    if app.config["DEMO_MODE"]:
        abort(403)
    latest = request.form.get("through", type=int)
    if not latest or not 0 < latest < 2**63:
        abort(400)
    db = get_db()
    with db:
        db.execute("UPDATE discovered_jobs SET seen=1 WHERE id <= ? AND seen=0", (latest,))
    return redirect(url_for("dashboard", status=request.args.get("status") or None,
                            _anchor="recommended-jobs"))


@app.post("/jobs/search")
def find_jobs():
    """The only search entry point. The browser submits a token and optional batch number."""
    db = get_db()
    prefs = load_preferences(db)
    info = {}
    if app.config["DEMO_MODE"]:
        listings = sample_jobs()
    else:
        try:
            batch = int(request.form.get("batch", "0"))
        except ValueError:
            abort(400)
        try:
            listings, info = jooble.search(db, prefs, batch)
        except jooble.SearchError as error:
            return str(error), 503, {"Content-Type": "text/plain", "Cache-Control": "no-store"}
    jobs = prepare_matches(db, recommend(listings, prefs), prefs, app.config["DEMO_MODE"])
    html = render_template("jobs.html", jobs=jobs, info=info)
    return html, 200, {"Cache-Control": "private, no-store"}


@app.post("/jobs/analyze")
def analyze_job():
    if app.config["DEMO_MODE"]:
        abort(403)
    db = get_db()
    tables = db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('job_cache','job_analysis')")
    if tables.fetchone()[0] != 2:
        abort(404)
    try:
        match = analyze_cached_job(db, load_preferences(db), request.form.get("id", ""))
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return "Rule-based matching available", 503
    if not match:
        abort(404)
    return render_template("match.html", match=match), 200, {"Cache-Control": "no-store"}


@app.post("/preferences")
def update_preferences():
    selected = request.args.get("status")
    if selected and selected not in STATUSES:
        abort(400)
    try:
        save_preferences(get_db(), request.form)
    except ValueError as error:
        abort(400, str(error))
    flash("Saved", "preferences")
    return redirect(url_for("dashboard", status=selected, _anchor="job-preferences"))


@app.template_filter("display_date")
def display_date(value):
    return date.fromisoformat(value).strftime("%b %d, %Y")


def application_values(data):
    """Validate fields shared by the dashboard and API."""
    fields = []
    for name in ("company", "position"):
        value = data.get(name)
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or "\x00" in value:
            raise ValueError(f"{name} must be a string of 1 to 100 characters.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(f"{name} contains invalid Unicode.") from None
        fields.append(value.strip())
    status = data.get("status")
    if status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES) + ".")
    applied_on = data.get("applied_on")
    try:
        if date.fromisoformat(applied_on).isoformat() != applied_on:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("Use a valid YYYY-MM-DD application date.") from None
    return (*fields, applied_on, status)


def insert_application(db, values):
    if app.config["DEMO_MODE"]:
        if db.execute("SELECT COUNT(*) FROM applications").fetchone()[0] >= MAX_APPLICATIONS:
            abort(409, "Demo limit reached. Delete an application or reset the demo.")
    return db.execute("""
        INSERT INTO applications (company, position, applied_on, status)
        VALUES (?, ?, ?, ?)
    """, values).lastrowid


def application_exists(db, values):
    company, position, applied_on, _ = values
    rows = db.execute(
        "SELECT company, position FROM applications WHERE applied_on=?", (applied_on,)
    )
    return any(row["company"].strip().casefold() == company.casefold()
               and row["position"].strip().casefold() == position.casefold()
               for row in rows)


@app.post("/api/applications")
def create_application():
    data = request.get_json()
    if data.keys() - {"company", "position", "status", "application_date", "applied_on"}:
        return {"error": "Unexpected application field."}, 400
    if "application_date" in data and "applied_on" in data:
        return {"error": "Provide only one application date."}, 400
    data.setdefault("applied_on", data.get("application_date", date.today().isoformat()))
    try:
        values = application_values(data)
    except ValueError as error:
        return {"error": str(error)}, 400
    company, position, applied_on, status = values

    # Lock before checking so simultaneous retries cannot both insert a row.
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if application_exists(db, values):
            return {"error": "Application already exists."}, 409
        new_id = insert_application(db, values)
    return {"id": new_id, "company": company, "position": position,
            "application_date": applied_on, "status": status}, 201


@app.post("/api/email-events")
def create_email_event():
    data = request.get_json()
    limits = {"message_id": 512, "sender": 512, "subject": 1000}
    required = set(limits) | {"status"}
    optional = {"company", "position"}
    if not required <= data.keys() or data.keys() - required - optional:
        return {"error": "Send message_id, sender, subject, status and optionally company and position."}, 400
    for field in optional:
        value = data.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            data[field] = None
        else:
            limits[field] = 100
    for field, limit in limits.items():
        value = data[field]
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            return {"error": f"{field} must contain 1 to {limit} characters."}, 400
        if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
            return {"error": f"Invalid characters in {field}."}, 400
        data[field] = value.strip()
    if data["status"] not in SUGGESTIONS:
        return {"error": "status must be one of " + ", ".join(SUGGESTIONS) + "."}, 400

    db = get_db()
    with db:
        result = db.execute("""
            INSERT INTO email_events
                (message_id, sender, subject, status, suggested_company, suggested_position)
            VALUES (:message_id, :sender, :subject, :status, :company, :position)
            ON CONFLICT(message_id) DO NOTHING
        """, data)
        if result.rowcount:
            return {"id": result.lastrowid, "message_id": data["message_id"], "review": "pending"}, 201

        # The insert holds the write lock until this transaction finishes.
        event = db.execute(
            "SELECT id, status, applied_to FROM email_events WHERE message_id=?",
            (data["message_id"],),
        ).fetchone()
        reviewed = event["applied_to"] is not None
        if not reviewed:
            db.execute("""
                UPDATE email_events
                SET status = :status,
                    suggested_company = COALESCE(:company, suggested_company),
                    suggested_position = COALESCE(:position, suggested_position)
                WHERE message_id = :message_id AND applied_to IS NULL
            """, data)
        return {"id": event["id"], "message_id": data["message_id"],
                "review": "reviewed" if reviewed else "pending"}, 200


@app.post("/inbox/<int:event_id>/apply")
def apply_email(event_id):
    creating = request.form.get("application_id") == "new"
    db = get_db()
    # Checking, creating or updating, and reviewing must succeed together.
    with db:
        db.execute("BEGIN IMMEDIATE")
        email = db.execute("SELECT * FROM email_events WHERE id=?", (event_id,)).fetchone()
        if not email:
            abort(404, "Email no longer exists.")
        if email["applied_to"] is not None:
            abort(409, "This suggestion was already applied.")
        if request.form.get("suggested_status") != email["status"]:
            abort(409, "Suggestion changed. Refresh and review the new status.")
        status = email["status"]
        if status == "Needs review":
            status = request.form.get("manual_status")
        elif creating and request.form.get("confirm_status") != "yes":
            abort(400, "Confirm the suggested status.")
        if status not in STATUSES:
            abort(400, "Select a valid application status before approving.")

        if creating:
            try:
                values = application_values({**request.form, "status": status})
            except ValueError as error:
                abort(400, str(error))
            if application_exists(db, values):
                abort(409, "Application already exists. Select it from the application list.")
            application_id = insert_application(db, values)
            company, position, _, _ = values
        else:
            application_id = request.form.get("application_id", type=int)
            if not application_id or not 0 < application_id < 2**63:
                abort(400, "Select an application.")
            # A retry or another tab may have changed the match since the page loaded.
            if request.form.get("auto_matched") == "yes":
                rows = db.execute("SELECT id, company, position FROM applications")
                if application_matches(rows, [email])[event_id] != [application_id]:
                    abort(409, "The application match changed. Refresh and review again.")
            target = db.execute("SELECT * FROM applications WHERE id=?", (application_id,)).fetchone()
            if not target:
                abort(404, "Application no longer exists.")
            if request.form.get("snapshot") != application_snapshot(target):
                abort(409, "Application changed. Refresh and review the suggestion again.")
            db.execute("UPDATE applications SET status=? WHERE id=?", (status, application_id))
            company, position = target["company"], target["position"]
        label = f"{company} / {position} (#{application_id})"
        db.execute("UPDATE email_events SET applied_to=?, status=? WHERE id=?",
                   (label, status, event_id))
    return redirect(url_for("dashboard", _anchor="inbox"))


@app.template_filter("snapshot")
def application_snapshot(row):
    # Detect edits or a reused SQLite ID while the review page was open.
    return hashlib.sha256(repr(tuple(row)).encode()).hexdigest()


@app.post("/add")
@app.post("/edit/<int:application_id>")
def save(application_id=None):
    try:
        values = application_values(request.form)
    except ValueError as error:
        abort(400, str(error))
    db = get_db()
    if application_id is None:
        if request.form.get("from_job") == "yes":
            db.execute("BEGIN IMMEDIATE")
            if application_exists(db, values):
                abort(409, "You already track this application for that date.")
        insert_application(db, values)
    else:
        result = db.execute("""
            UPDATE applications SET company=?, position=?, applied_on=?, status=?
            WHERE id=?
        """, (*values, application_id))
        if result.rowcount == 0:
            abort(404)
    db.commit()
    return redirect(url_for("dashboard"))


@app.post("/delete/<int:application_id>")
def delete(application_id):
    db = get_db()
    result = db.execute("DELETE FROM applications WHERE id=?", (application_id,))
    if result.rowcount == 0:
        abort(404)
    db.commit()
    return redirect(url_for("dashboard"))


def run_local_server():
    # Windows can allow two Flask development servers to listen on the same port.
    if os.name == "nt" and not os.getenv("WERKZEUG_RUN_MAIN"):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", 5000)) == 0:
                raise SystemExit("Port 5000 is already in use. Stop the previous server before restarting.")
    app.run()


if __name__ == "__main__":
    run_local_server()
