"""Discovery runs entirely on temporary data with both services mocked."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, get_db
from demo import configure_demo, DemoStore
from test_jobs import listing

URL = "/api/jobs/discover"


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, DEMO_MODE=False, TRACKER_API_KEY="synthetic",
                          DATABASE=Path(folder.name) / "test.sqlite3")
        self.headers = {"X-API-Key": "synthetic"}
        self.client = app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as state:
            self.token = state["token"]
        env = patch.dict(os.environ, JOOBLE_API_KEY="test-only")
        env.start()
        self.addCleanup(env.stop)
        api = patch("jooble.request_jobs")
        ai = patch("matching.ollama_evidence")
        self.api = api.start()
        self.ai = ai.start()
        self.addCleanup(api.stop)
        self.addCleanup(ai.stop)
        from jobs import normalize_job
        self.first = normalize_job(listing(title="Engineering Intern", snippet="Build Python APIs."))
        self.second = normalize_job(listing(2))
        self.api.return_value = [self.first]
        self.ai.return_value = {"role": "Backend", "quote": "Build Python APIs."}

    def discover(self, **payload):
        return self.client.post(URL, headers=self.headers, json=payload)

    def save(self, **fields):
        self.client.post("/preferences", data=dict(fields, token=self.token))

    def expire(self):
        with app.app_context(), get_db() as db:
            db.execute("UPDATE job_cache SET expires=0")
            db.execute("UPDATE job_analysis SET expires=0")

    def test_auth_and_input_before_any_network(self):
        self.assertEqual(self.client.get(URL).status_code, 405)
        self.assertEqual(self.client.post(URL, json={}).status_code, 401)
        self.assertEqual(self.client.post(URL, headers={"X-API-Key":"invalid"}, json={}).status_code, 401)
        self.assertEqual(self.client.post(URL, headers=self.headers, data="bad").status_code, 415)
        for invalid in ({"url": "no"}, {"batch": -1}, {"batch": True}, {"batch": 2}, {"roles": []}):
            self.assertEqual(self.discover(**invalid).status_code, 400)
        app.config["TRACKER_API_KEY"] = ""
        self.assertEqual(self.discover().status_code, 503)
        self.api.assert_not_called()
        self.ai.assert_not_called()

    def test_saved_preferences_snapshot_badge_and_no_auto_apply(self):
        self.save(roles="Backend", locations="Denver", future_sponsorship="Yes")
        result = self.discover()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["new_jobs"], 1)
        self.assertNotIn("test-only", result.text)
        self.assertNotIn("Build Python", result.text)
        self.assertEqual(self.api.call_args.args[0]["keywords"], "Backend")
        self.assertEqual(self.api.call_args.args[0]["location"], "Denver")
        self.assertEqual(self.ai.call_args.args[1]["roles"], ["Backend"])
        other = app.test_client()
        status = other.get("/jobs/notifications")
        self.assertEqual(status.json["unread"], 1)
        self.assertEqual(status.json["last_success"], result.json["last_success"])
        self.assertIn("no-store", status.headers["Cache-Control"])
        dashboard = other.get("/").text
        self.assertIn("New Jobs · 1", dashboard)
        self.assertIn(result.json["last_success"], dashboard)
        archive = other.get("/jobs/discovered").text
        for field in ("Ollama", "Build Python APIs.", "Sponsorship — Unknown", "Add to Tracker"):
            self.assertIn(field, archive)
        self.assertNotIn("data-analysis=", archive)
        with app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM email_events").fetchone()[0], 0)

    def test_cache_daily_retries_and_new_aliases(self):
        self.discover()
        again = self.discover().json
        self.assertEqual(again["new_jobs"], 0)
        self.assertTrue(again["cached"])
        self.api.assert_called_once()
        self.expire()
        self.api.return_value = [self.first | {"id": "new", "link": self.first["link"] + "?utm_source=x"}]
        self.assertEqual(self.discover().json["new_jobs"], 0)
        self.expire()
        self.api.return_value = [self.second | {"id": "new"}, self.first | {"id":"3", "link":"https://jobs.example/3"}]
        self.assertEqual(self.discover().json["new_jobs"], 0)
        self.ai.assert_called_once()
        self.assertEqual(self.client.get("/jobs/discovered").text.count('class="job-card"'), 1)

    def test_manual_cache_shared_in_both_directions(self):
        manual = self.client.post("/jobs/search", data={"token": self.token})
        key = manual.text.split('data-analysis="')[1].split('"')[0]
        self.client.post("/jobs/analyze", data={"token": self.token, "id": key})
        self.assertTrue(self.discover().json["cached"])
        self.assertIn("Ollama · cached", self.client.get("/jobs/discovered").text)
        self.api.assert_called_once()
        self.ai.assert_called_once()

    def test_seen_requires_token_preserves_new_arrivals_and_does_not_delete(self):
        self.discover()
        self.expire()
        self.api.return_value = [self.second]
        self.discover()
        self.assertEqual(self.client.post("/jobs/seen", data={"through": 1}).status_code, 400)
        self.client.post("/jobs/seen", data={"through": 1, "token": self.token})
        self.assertEqual(self.discover().json["unread"], 1)
        self.assertIn("New Jobs · 1", self.client.get("/").text)
        self.assertEqual(self.client.get("/jobs/discovered").text.count('class="job-card"'), 2)

    def test_failed_search_preserves_last_success_including_empty_batch(self):
        import jooble
        self.api.return_value = []
        stamp = self.discover().json["last_success"]
        self.assertTrue(stamp)
        self.expire()
        self.api.side_effect = jooble.SearchError(jooble.UNAVAILABLE)
        self.assertEqual(self.discover().status_code, 503)
        self.assertIn(stamp, self.client.get("/").text)
        self.ai.assert_not_called()

    def test_partial_quota_and_shared_daily_limit(self):
        self.save(locations="Austin\nDenver")
        with patch("jooble.DAILY_LIMIT", 1):
            result = self.discover().json
            self.assertTrue(result["partial"])
            self.assertEqual(result["new_jobs"], 1)
            self.assertIsNone(result["last_success"])
            self.save(locations="Miami")
            self.assertEqual(self.discover().status_code, 429)
        self.api.assert_called_once()

    def test_fallback_and_pagination(self):
        self.save(locations="Austin\nDenver\nBoston\nChicago")
        self.ai.side_effect = TimeoutError()
        self.api.return_value = [self.first, self.second]
        with patch("discovery.PAGE_SIZE", 1):
            first = self.discover().json
            self.assertEqual(first["next_batch"], 1)
            self.assertEqual(first["new_jobs"], 2)
            self.assertIsNone(self.discover(batch=1).json["next_batch"])
            page = self.client.get("/jobs/discovered").text
            self.assertIn("Rule-based", page)
            self.assertIn("Older discoveries", page)
            self.assertIn("Newer discoveries", self.client.get("/jobs/discovered?page=2").text)
        self.ai.assert_called_once()

    @patch("app.demo_store", new_callable=DemoStore)
    def test_demo_cannot_discover_or_read_local_records(self, store):
        configure_demo(app, secure=True)
        client = app.test_client()
        self.assertNotIn("New Jobs", client.get("/").text)
        self.assertEqual(client.post(URL, headers=self.headers, json={}).status_code, 403)
        self.assertEqual(client.get("/jobs/discovered").status_code, 403)
        self.assertEqual(client.get("/jobs/notifications").status_code, 403)
        self.api.assert_not_called()
        self.ai.assert_not_called()
        for visitor in list(store.visitors):
            store.discard(visitor)
