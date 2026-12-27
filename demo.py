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
