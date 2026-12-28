"""Disposable visitor workspaces for the single-worker public demo."""

import secrets
import sqlite3
import time
from collections import OrderedDict
from datetime import date, timedelta
from threading import Lock

from flask import abort, session

IDLE_LIMIT = timedelta(minutes=30)
MAX_VISITORS = 128
MAX_APPLICATIONS = 100


def configure_demo(app, secure):
    app.config.update(
        DEMO_MODE=True,
        TRACKER_API_KEY="",
        DATABASE=None,
        SESSION_COOKIE_NAME="tracker_demo",
        SESSION_COOKIE_SECURE=secure,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=IDLE_LIMIT,
        MAX_CONTENT_LENGTH=32 * 1024,
        MAX_FORM_PARTS=20,
    )


def seed(db):
    """Use invented employers, reserved domains and dates relative to the visit."""
    applications = [
        ("Lumen Orchard", "Software Engineering Intern", 2, "Applied"),
        ("Mossbird Labs", "Data Science Intern", 5, "Interview"),
        ("Copper Kite Studio", "Product Design Intern", 8, "Applied"),
        ("Tidal Finch", "Backend Engineering Intern", 11, "Interview"),
        ("Juniper Circuit", "QA Intern", 15, "Offer"),
        ("Thimble Atlas", "Research Intern", 18, "Rejected"),
    ]
    messages = [
        ("sample-1", "Northloop Paper <team@northloop.example>",
         "We received your UX Research Intern application", "Applied",
         "Northloop Paper", "UX Research Intern"),
        ("sample-2", "Mossbird Labs <hiring@mossbird.example>",
         "An update on your Data Science Intern application", "Needs review",
         "Mossbird Labs", "Data Science Intern"),
        ("sample-3", "Lumen Orchard <careers@lumen-orchard.example>",
         "Interview invitation for Software Engineering Intern", "Interview",
         "Lumen Orchard", "Software Engineering Intern"),
    ]
    today = date.today()
    with db:
        db.executemany("""
            INSERT INTO applications (company, position, applied_on, status)
            VALUES (?, ?, ?, ?)
        """, [(company, role, (today - timedelta(days=days)).isoformat(), status)
              for company, role, days, status in applications])
        db.executemany("""
            INSERT INTO email_events
                (message_id, sender, subject, status, suggested_company, suggested_position)
            VALUES (?, ?, ?, ?, ?, ?)
        """, messages)


def sample_jobs():
    """Return a fresh set of fictional vacancies for this visitor's search."""
    from jobs import normalize_job

    rows = [
        ("Backend Engineering Intern", "Cedar Comet", "Austin, TX", "Internship", "$31 / hour",
         "Remote. Build Python APIs and test new search tools with a mentor. CPT accepted. OPT accepted."),
        ("Frontend Developer", "Bloom Relay", "Chicago, IL", "Full-time", "$86,000 / year",
         "Hybrid. Design accessible dashboards for neighborhood gardens. Visa sponsorship available."),
        ("Data Analyst Intern", "Opal Almanac", "Boston, MA", "Part-time", "$28 / hour",
         "On-site. Explore transit data and design dashboards for city planners. CPT accepted."),
        ("AI / ML Engineer", "Spruce Metric", "Seattle, WA", "Full-time", "$118,000 / year",
         "Remote. Evaluate language models for science classrooms. STEM OPT accepted. Visa sponsorship offered."),
        ("QA Automation Intern", "Cloudberry Loom", "Denver, CO", "Internship", "",
         "Hybrid. Write end-to-end tests for our web development team. No visa sponsorship."),
        ("Full-Stack Software Engineering Intern", "Maple Fjord", "New York, NY", "Internship", "$35 / hour",
         "On-site. Develop web applications for local art studios. OPT accepted."),
    ]
    return [normalize_job({
        "id": index, "title": title, "company": company, "location": location, "type": kind,
        "salary": salary, "snippet": snippet, "source": "Demo", "link": f"https://jobs.example/{index}",
        "updated": (date.today() - timedelta(days=index)).isoformat(),
    }) for index, (title, company, location, kind, salary, snippet) in enumerate(rows)]


class DemoStore:
    """Keep SQLite connections in one worker, ordered by last activity."""

    def __init__(self):
        self.lock = Lock()
        self.visitors = OrderedDict()

    def discard(self, visitor):
        entry = self.visitors.pop(visitor, None)
        if entry:
            entry[1].close()

    def prune(self):
        cutoff = time.monotonic() - IDLE_LIMIT.total_seconds()
        while self.visitors:
            oldest = next(iter(self.visitors))
            if self.visitors[oldest][0] > cutoff:
                break
            self.discard(oldest)

    def open(self, initialize, *, writing):
        # The caller holds the lock until the request finishes, including rollback.
        self.prune()
        visitor = session.get("visitor")
        if visitor in self.visitors:
            _, db = self.visitors.pop(visitor)
        else:
            if writing:
                abort(409, "This demo expired. Reload the dashboard before editing.")
            if len(self.visitors) >= MAX_VISITORS:
                self.discard(next(iter(self.visitors)))
            session.clear()
            session.permanent = True
            visitor = session["visitor"] = secrets.token_urlsafe(32)
            session["token"] = secrets.token_hex(32)
            db = sqlite3.connect(":memory:", check_same_thread=False)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA temp_store = MEMORY")
                initialize(db)
                seed(db)
            except Exception:
                db.close()
                raise
        self.visitors[visitor] = (time.monotonic(), db)
        return db
