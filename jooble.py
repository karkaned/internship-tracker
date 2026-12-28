"""Local-only Jooble client. The API key is part of the request path."""

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from http.client import HTTPSConnection
from urllib.parse import quote

from jobs import normalize_job

DAILY_LIMIT = 80
CACHE_SECONDS = 30 * 60
TIMEOUT = 7
MAX_BYTES = 1_000_000
BATCH_SIZE = 3

UNAVAILABLE = "Jooble is unavailable. Try again later."
LIMIT = "Daily job search limit reached. Try again after midnight UTC."
KEY_ERROR = "Check the US Jooble key in your local .env file and restart Flask."


class SearchError(Exception):
    """Only use fixed, public messages here. Never forward upstream errors."""


def queries(prefs):
    """Search titles together, with a separate request for each saved location."""
    titles = prefs["roles"] + prefs["custom_titles"]
    if not titles:
        titles = ["internship" if not prefs["employment_types"] else
                  ", ".join(prefs["employment_types"])]
    elif prefs["employment_types"] == ["Internship"]:
        titles = [title if re.search(r"\bintern(ship)?\b", title, re.I) else title + " intern"
                  for title in titles]

    groups = []
    keywords = ""
    for title in titles:
        if len(keywords) + len(title) + 2 > 200:
            groups.append(keywords)
            keywords = ""
        keywords = ", ".join(filter(None, (keywords, title)))
    groups.append(keywords)

    locations = ["USA"] if prefs["anywhere_usa"] else prefs["locations"] or ["USA"]
    return [
        {"keywords": group, "location": location, "page": 1,
         "ResultOnPage": 20, "companysearch": False}
        for group in groups for location in locations
    ]


def request_jobs(payload, key):
    """One HTTPS POST, with no redirect following, automatic retries or URL logging."""
    connection = None
    try:
        connection = HTTPSConnection("jooble.org", timeout=TIMEOUT)
        connection.set_debuglevel(0)
        connection.request("POST", "/api/" + quote(key, safe=""), json.dumps(payload),
                           {"Content-Type": "application/json", "Accept": "application/json"})
        response = connection.getresponse()
        if response.status == 429:
            raise SearchError(LIMIT)
        if response.status in (401, 403):
            raise SearchError(KEY_ERROR)
        if response.status != 200:
            raise SearchError(UNAVAILABLE)
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise SearchError(UNAVAILABLE)
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise SearchError(UNAVAILABLE)
        listings = []
        for item in data["jobs"][:20]:
            if not isinstance(item, dict):
                continue
            job = normalize_job(item)
            # Even a provider echo of the credential must stay out of the cache and UI.
            if job:
                encoded = json.dumps(job, ensure_ascii=False)
                if key not in encoded and quote(key, safe="") not in encoded:
                    listings.append(job)
        return listings
    except SearchError:
        raise
    except TimeoutError:
        raise SearchError("Jooble took too long to respond. Try again later.") from None
    except Exception:
        # Transport exceptions and malformed responses can contain a credentialed URL.
        raise SearchError(UNAVAILABLE) from None
    finally:
        if connection is not None:
            connection.close()


def prepare_storage(db):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS job_cache (
            query_hash TEXT PRIMARY KEY, expires REAL NOT NULL, listings TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS jooble_usage (
            id INTEGER PRIMARY KEY CHECK (id = 1), day TEXT NOT NULL, requests INTEGER NOT NULL
        )""")
        db.execute("DELETE FROM job_cache WHERE expires <= ?", (time.time(),))


def get_listings(db, payload, key):
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    with db:
        # Reserve before going online. Other tabs and restarted processes share the cap.
        db.execute("BEGIN IMMEDIATE")
        cached = db.execute("SELECT listings FROM job_cache WHERE query_hash=? AND expires>?",
                            (fingerprint, time.time())).fetchone()
        if cached:
            return json.loads(cached[0]), True
        today = datetime.now(timezone.utc).date().isoformat()
        db.execute("""INSERT INTO jooble_usage VALUES (1, ?, 0)
                      ON CONFLICT(id) DO UPDATE SET day=excluded.day, requests=0
                      WHERE day != excluded.day""", (today,))
        if not db.execute("UPDATE jooble_usage SET requests=requests+1 WHERE requests < ?",
                          (DAILY_LIMIT,)).rowcount:
            raise SearchError(LIMIT)

    try:
        jobs = request_jobs(payload, key)
    except SearchError as error:
        if str(error) == LIMIT:
            with db:
                db.execute("UPDATE jooble_usage SET requests=? WHERE day=?", (DAILY_LIMIT, today))
        raise
    with db:
        db.execute("INSERT OR REPLACE INTO job_cache VALUES (?, ?, ?)",
                   (fingerprint, time.time() + CACHE_SECONDS, json.dumps(jobs)))
    return jobs, False


def search(db, prefs, batch):
    key = os.getenv("JOOBLE_API_KEY", "").strip()
    if not key:
        raise SearchError(KEY_ERROR)
    requests = queries(prefs)
    start = batch * BATCH_SIZE
    if not 0 <= start < len(requests):
        raise SearchError("Search options changed. Click Find Jobs again.")
    prepare_storage(db)
    listings = []
    cached = 0
    warning = ""
    window = requests[start:start + BATCH_SIZE]
    completed = []
    for payload in window:
        try:
            jobs, hit = get_listings(db, payload, key)
        except SearchError as error:
            if not listings:
                raise
            warning = "Partial results. " + str(error)
            break
        completed.append(payload["location"])
        listings.extend(jobs)
        cached += hit
    more = start + len(window) < len(requests)
    return listings, {
        "cached": cached == len(window), "warning": warning,
        "next_batch": batch + 1 if more and not warning else None,
        "locations": list(dict.fromkeys(completed)),
    }
