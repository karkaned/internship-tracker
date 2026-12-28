import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, get_db
from demo import DemoStore, configure_demo
from preferences import OPTIONS, load_preferences


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        self.path = Path(folder.name) / "tracker.sqlite3"
        app.config.update(TESTING=True, DEMO_MODE=False, DATABASE=self.path)
        self.client = app.test_client()
        self.sample = {
            "work_modes": ["Remote", "Hybrid", "On-site"],
            "locations": "Chicago, IL\r\nAustin, TX\r\n chicago, il \n",
            "anywhere_usa": "yes",
            "roles": list(OPTIONS["roles"]),
            "custom_titles": "Cloud Engineer\n QA   Analyst \ncloud engineer",
            "employment_types": ["Full-time", "Internship", "Part-time"],
            "work_authorizations": ["CPT", "OPT", "STEM OPT"],
            "future_sponsorship": "Yes",
        }

    def token(self, client):
        client.get("/")
        with client.session_transaction() as state:
            return state["token"]

    def stored(self):
        with app.app_context():
            return load_preferences(get_db())

    def test_initial_choices_and_unknown_sponsorship(self):
        page = self.client.get("/").text
        self.assertIn("Job Preferences", page)
        for field, options in OPTIONS.items():
            for value in options:
                self.assertIn(f'name="{field}" value="{value}"', page)
        settings = self.stored()
        self.assertEqual(settings["future_sponsorship"], "Unknown")
        self.assertFalse(settings["anywhere_usa"])
        self.assertFalse(settings["roles"])
        self.assertIn("Unspecified employer sponsorship stays Unknown", page)
        self.assertNotIn("preferred_companies", page)

    def test_save_and_reopen_in_a_different_local_session(self):
        form = dict(self.sample, token=self.token(self.client))
        response = self.client.post("/preferences?status=Offer", data=form)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/?status=Offer#job-preferences")
        self.assertTrue(self.path.exists())
        settings = self.stored()
        for name, options in OPTIONS.items():
            self.assertEqual(settings[name], list(options))
        self.assertEqual(settings["locations"], ["Chicago, IL", "Austin, TX"])
        self.assertEqual(settings["custom_titles"], ["Cloud Engineer", "QA Analyst"])
        self.assertTrue(settings["anywhere_usa"])
        self.assertEqual(settings["future_sponsorship"], "Yes")
        page = app.test_client().get("/").text
        self.assertIn("Chicago, IL\nAustin, TX", page)
        self.assertIn('name="anywhere_usa" value="yes" checked', page)
        self.assertIn("Cloud Engineer\nQA Analyst", page)
        with self.client.session_transaction() as session:
            self.assertNotIn("Chicago", str(dict(session)))

    def test_overwrite_clear_and_no_inference_from_work_authorization(self):
        token = self.token(self.client)
        self.client.post("/preferences", data=dict(self.sample, token=token))
        self.client.post("/preferences", data=dict(token=token, work_authorizations="OPT",
                                                   future_sponsorship="No"))
        saved = self.stored()
        self.assertEqual(saved["work_authorizations"], ["OPT"])
        self.assertEqual(saved["future_sponsorship"], "No")
        self.assertFalse(saved["roles"])
        self.assertFalse(saved["anywhere_usa"])
        self.assertFalse(saved["locations"])
        self.client.post("/preferences", data=dict(token=token, work_authorizations="CPT"))
        self.assertEqual(self.stored()["future_sponsorship"], "Unknown")
        with app.app_context():
            count = get_db().execute("SELECT COUNT(*) FROM job_preferences").fetchone()[0]
            self.assertEqual(count, 1)

    def test_bad_inputs_cannot_overwrite_saved_preferences(self):
        token = self.token(self.client)
        self.client.post("/preferences", data=dict(self.sample, token=token))
        before = self.stored()
        for invalid in [dict(token="invalid"), dict(roles=["AI", "Invalid"]),
                        dict(anywhere_usa="no"), dict(work_authorizations="Invalid"),
                        dict(future_sponsorship=["Yes", "No"]), dict(future_sponsorship="Invalid"),
                        dict(custom_titles="X" * 101), dict(locations="A\n" * 501)]:
            with self.subTest(invalid=invalid):
                response = self.client.post("/preferences", data={"token": token} | invalid)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.stored(), before)

    def test_existing_records_preserved_and_free_text_escaped(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute("""CREATE TABLE applications (
                    id INTEGER PRIMARY KEY, company TEXT, position TEXT, applied_on TEXT, status TEXT)""")
                db.execute("INSERT INTO applications VALUES (1,'Other employer','Intern','2026-01-01','Applied')")
        finally:
            db.close()
        form = dict(self.sample, token=self.token(self.client),
                    custom_titles="</textarea><script>alert(1)</script>")
        response = self.client.post("/preferences", data=form, follow_redirects=True)
        self.assertIn("Other employer", response.text)
        self.assertNotIn("<script>alert(1)</script>", response.text)
        self.assertIn("&lt;script&gt;", response.text)

    @patch("app.demo_store", new_callable=DemoStore)
    def test_demo_isolation_and_reset(self, store):
        configure_demo(app, secure=True)
        first, second = app.test_client(), app.test_client()
        token = self.token(first)
        first.post("/preferences", data=dict(self.sample, token=token))
        self.assertIn("Cloud Engineer", first.get("/").text)
        self.assertNotIn("Cloud Engineer", second.get("/").text)
        second.post("/preferences", data=dict(token=self.token(second), locations="Boston, MA"))
        self.assertNotIn("Boston, MA", first.get("/").text)
        first.post("/demo/reset", data={"token": token})
        self.assertNotIn("Cloud Engineer", first.get("/").text)
        self.assertIn("Boston, MA", second.get("/").text)
        self.assertFalse(self.path.exists())
        for visitor in list(store.visitors):
            store.discard(visitor)
