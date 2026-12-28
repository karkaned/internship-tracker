"""Persistent, local-only job discovery. This module never writes applications."""

import http.client
import json
import time
from datetime import datetime, timezone

import jooble
from jobs import identity_keys, recommend
from matching import analyze_listing, prepare_matches
from preferences import load_preferences

PAGE_SIZE = 20


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS discovered_jobs (
        id INTEGER PRIMARY KEY,
        listing TEXT NOT NULL,
        discovered_at TEXT NOT NULL,
        seen INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_keys (
        identity TEXT PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES discovered_jobs(id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        last_success TEXT NOT NULL
    )""")


def summary(db):
    row = db.execute("SELECT last_success FROM discovery_state WHERE id=1").fetchone()
    unread, latest = db.execute(
        "SELECT COUNT(*), MAX(id) FROM discovered_jobs WHERE seen=0"
    ).fetchone()
    return {"unread": unread, "latest": latest, "last_success": row[0] if row else None}


def page(db, number):
    rows = db.execute("""SELECT listing, seen, discovered_at FROM discovered_jobs
                         ORDER BY id DESC LIMIT ? OFFSET ?""",
                      (PAGE_SIZE + 1, (number - 1) * PAGE_SIZE)).fetchall()
    jobs = []
    for data, seen, stamp in rows[:PAGE_SIZE]:
        job = json.loads(data)
        job.update(unread=not seen, discovered_at=stamp)
        jobs.append(job)
    return sorted(jobs, key=lambda j: j["match"]["score"], reverse=True), {
        "archive": True, "page": number, "more": len(rows) > PAGE_SIZE,
    }


def identities(job):
    return [json.dumps(key) for key in identity_keys(job)]


def existing(db, keys):
    for key in keys:
        row = db.execute("SELECT job_id FROM discovery_keys WHERE identity=?", (key,)).fetchone()
        if row:
            return row[0]
    return None


def discover(db, batch):
    prefs = load_preferences(db)
    if batch * jooble.BATCH_SIZE >= len(jooble.queries(prefs)):
        raise ValueError("Invalid batch.")
    listings, info = jooble.search(db, prefs, batch)
    jobs = recommend(listings, prefs)
    fresh = [job for job in jobs if existing(db, identities(job)) is None]

    # Avoid holding a SQLite write lock while waiting for the local model.
    deadline = time.monotonic() + 40
    for job in prepare_matches(db, fresh, prefs, demo=False):
        key = job.pop("analysis_id", None)
        if key and time.monotonic() < deadline:
            original = {k: v for k, v in job.items() if k != "match"}
            try:
                job["match"] = analyze_listing(db, original, prefs, key)
            except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
                deadline = 0  # Keep rule-based scores if Ollama is offline.

    added = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for job in jobs:
            # Recheck after acquiring the lock in case two schedules overlapped.
            keys = identities(job)
            job_id = existing(db, keys)
            if job_id is None:
                job_id = db.execute(
                    "INSERT INTO discovered_jobs (listing, discovered_at) VALUES (?, ?)",
                    (json.dumps(job), stamp),
                ).lastrowid
                added += 1
            # Remember alternate links and IDs even when the posting was already seen.
            db.executemany("INSERT OR IGNORE INTO discovery_keys VALUES (?, ?)",
                           [(key, job_id) for key in keys])
        if not info["warning"]:
            db.execute("""INSERT INTO discovery_state VALUES (1, ?)
                          ON CONFLICT(id) DO UPDATE SET last_success=excluded.last_success""", (stamp,))
        state = summary(db)

    return {"new_jobs": added, "total_found": len(jobs), "unread": state["unread"],
            "last_success": state["last_success"], "cached": info["cached"],
            "next_batch": info["next_batch"], "partial": bool(info["warning"]),
            "warning": info["warning"]}
