import os
import secrets
import sqlite3
from datetime import date
from pathlib import Path

from flask import Flask, abort, g, redirect, render_template, request, session, url_for

app = Flask(__name__)
app.config.update(
    DATABASE=Path(app.instance_path) / "tracker.sqlite3",
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
)
STATUSES = ("Applied", "Interview", "Offer", "Rejected")


def get_db():
    """Open one connection per request and create the table on first use."""
    if "db" not in g:
        path = Path(app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        g.db.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY,
                company TEXT NOT NULL,
                position TEXT NOT NULL,
                applied_on TEXT NOT NULL,
                status TEXT NOT NULL
            )
        """)
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def check_form_token():
    if "token" not in session:
        session["token"] = secrets.token_hex(32)
    if request.method == "POST" and request.form.get("token") != session["token"]:
        abort(400, "Please refresh the dashboard and try again.")


@app.get("/")
def dashboard():
    selected = request.args.get("status", "")
    if selected and selected not in STATUSES:
        abort(400)
    db = get_db()
    counts = dict(db.execute("SELECT status, COUNT(*) FROM applications GROUP BY status"))
    query = "SELECT * FROM applications"
    params = ()
    if selected:
        query += " WHERE status = ?"
        params = (selected,)
    rows = db.execute(query + " ORDER BY applied_on DESC, id DESC", params).fetchall()
    return render_template(
        "dashboard.html", rows=rows, counts=counts, total=sum(counts.values()),
        statuses=STATUSES, selected=selected, today=date.today().isoformat(),
    )


@app.template_filter("display_date")
def display_date(value):
    return date.fromisoformat(value).strftime("%b %d, %Y")


@app.post("/add")
@app.post("/edit/<int:application_id>")
def save(application_id=None):
    company = request.form["company"].strip()
    position = request.form["position"].strip()
    status = request.form["status"]
    try:
        applied_on = date.fromisoformat(request.form["applied_on"]).isoformat()
    except ValueError:
        abort(400, "Enter a valid application date.")
    if not company or not position or max(len(company), len(position)) > 100:
        abort(400, "Company and position must each contain 1 to 100 characters.")
    if status not in STATUSES:
        abort(400, "Unknown application status.")

    values = (company, position, applied_on, status)
    db = get_db()
    if application_id is None:
        db.execute("""
            INSERT INTO applications (company, position, applied_on, status)
            VALUES (?, ?, ?, ?)
        """, values)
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


if __name__ == "__main__":
    app.run()
