"""Offline checks for explainable scoring and the local-only model boundary."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, get_db
from demo import configure_demo, DemoStore
from jobs import normalize_job
from matching import compare, fingerprint
from preferences import load_preferences
from test_jobs import listing


class MatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, DEMO_MODE=False, DATABASE=Path(folder.name) / "test.sqlite3")
        self.client = app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as session:
            self.token = session["token"]
        with app.app_context():
            self.prefs = load_preferences(get_db())
        self.job = normalize_job(listing(title="Engineer", snippet="Build APIs. Visa sponsorship available."))
        self.job2 = normalize_job(listing(2, title="Backend Engineer", snippet="Hybrid. CPT accepted."))
        self.client.post("/preferences", data={"token": self.token, "roles": "Backend"})
        client = patch("matching.HTTPConnection")
        self.http = client.start()
        self.addCleanup(client.stop)
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200
        self.reply({"role": 1, "sentence": 1})

    def reply(self, answer):
        message = {"content": json.dumps(answer)}
        self.response.read.return_value = json.dumps({"message": message}).encode()

    def search(self):
        with app.app_context(), get_db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS job_cache (listings TEXT, expires REAL)")
            db.execute("INSERT INTO job_cache VALUES (?, 9999999999)", (json.dumps([self.job, self.job2]),))
        with patch("app.jooble.search", return_value=([dict(self.job), dict(self.job2)], {})):
            return self.client.post("/jobs/search", data={"token": self.token}).text

    def key(self):
        return fingerprint(self.job, self.prefs | {"roles": ["Backend"]})

    def analyze(self, **changes):
        return self.client.post("/jobs/analyze", data={"token": self.token, "id": self.key()} | changes)

    def test_weighted_score_and_breakdown(self):
        prefs = self.prefs | dict(roles=["Backend"], locations=["Boston"], work_modes=["Remote"],
                                  employment_types=["Full-time"], work_authorizations=["CPT"],
                                  future_sponsorship="Yes")
        result = compare(self.job2, prefs)
        self.assertEqual(result["score"], 30 + 16 + 16 + 12 + 5)
        self.assertEqual(len(result["matches"]), 4)
        self.assertIn("Hybrid", result["mismatches"][0])
        self.assertIn("5/10", result["unknown"][0])
        self.assertEqual(compare(self.job, self.prefs)["score"], 50)

    def test_extremes_and_unknowns(self):
        prefs = self.prefs | {"work_authorizations": ["OPT", "CPT"], "future_sponsorship": "Yes"}
        for text, score in [("No CPT/OPT. No visa sponsorship.", 0), ("No CPT.", 50),
                            ("CPT accepted. Visa sponsorship offered.", 100)]:
            job = normalize_job(listing(snippet=text))
            self.assertEqual(compare(job, prefs)["score"], score)
        self.assertEqual(compare(self.job, prefs | {"anywhere_usa": True, "locations": ["Seattle"]}),
                         compare(self.job, prefs))

    def test_rule_order_and_model_comparison(self):
        page = self.search()
        self.assertLess(page.index("Backend Engineer"), page.index(">Engineer<"))
        self.assertIn("Rule-based", page)
        self.http.assert_not_called()
        result = self.analyze()
        self.assertIn("100% match", result.text)
        self.assertIn("Build APIs.", result.text)
        self.http.assert_called_once_with("127.0.0.1", 11434, timeout=20)
        payload = json.loads(self.http.return_value.request.call_args.args[2])
        self.assertEqual(payload["model"], "qwen2.5:3b")
        self.assertNotIn("jooble.org", str(payload))

    def test_cache_reuse_expiration_and_invalidation(self):
        self.search()
        self.analyze()
        self.assertIn("cached", self.analyze().text)
        self.assertIn("Ollama · cached", self.search())
        self.assertEqual(self.http.call_count, 1)
        with app.app_context(), get_db() as db:
            db.execute("UPDATE job_analysis SET expires=0")
        self.analyze()
        self.assertEqual(self.http.call_count, 2)
        self.client.post("/preferences", data={"token": self.token, "roles": "Data"})
        self.assertEqual(self.analyze().status_code, 404)
        self.assertNotEqual(fingerprint(self.job, self.prefs),
                            fingerprint(self.job | {"snippet": "New details"}, self.prefs))

    def test_no_arbitrary_prompt_or_unprotected_access(self):
        self.assertEqual(self.analyze().status_code, 404)
        self.search()
        self.assertEqual(self.analyze(token="bad").status_code, 400)
        self.assertEqual(self.analyze(id="arbitrary text").status_code, 404)
        self.http.assert_not_called()

    def test_unavailable_model_and_bad_output_preserve_rules(self):
        self.search()
        for failure in [TimeoutError(), ConnectionRefusedError()]:
            self.http.return_value.request.side_effect = failure
            self.assertEqual(self.analyze().status_code, 503)
        self.http.return_value.request.side_effect = None
        for invalid in [{"role": 1, "sentence": 8}, {"role": True, "sentence": 1},
                        {"role": 1, "sentence": 1, "visa": "Yes"}, "invalid"]:
            self.reply(invalid)
            self.assertEqual(self.analyze().status_code, 503)
        self.assertNotIn("Ollama · cached", self.search())

    def test_visa_text_cannot_prove_role_fit(self):
        self.search()
        self.reply({"role": 1, "sentence": 2})
        result = self.analyze()
        self.assertIn(">0% match", result.text)
        self.assertNotIn("Possible role fit", result.text)

    @patch("app.demo_store", new_callable=DemoStore)
    def test_demo_never_contacts_ollama(self, store):
        configure_demo(app, secure=True)
        client = app.test_client()
        client.get("/")
        with client.session_transaction() as state:
            form = {"token": state["token"]}
        page = client.post("/jobs/search", data=form).text
        self.assertIn("Simulated analysis", page)
        self.assertNotIn("data-analysis=", page)
        self.assertEqual(client.post("/jobs/analyze", data=form).status_code, 403)
        self.http.assert_not_called()
        for visitor in list(store.visitors):
            store.discard(visitor)
