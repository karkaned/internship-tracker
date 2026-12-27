import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, demo_store
from demo import configure_demo


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(app.config.update, app.config.copy())
        self.addCleanup(self.clear_store)
        configure_demo(app, secure=True)
        app.config.update(TESTING=True, TRACKER_API_KEY="test-only")
        self.a = app.test_client()
        self.b = app.test_client()
        self.values = dict(company="Visitor A", position="Design Intern",
                           status="Applied", applied_on="2026-05-01")

    def clear_store(self):
        for visitor in list(demo_store.visitors):
            demo_store.discard(visitor)

    def token(self, client):
        with client.session_transaction() as state:
            return state["token"]

    def test_seed_and_demo_headers(self):
        page = self.a.get("/")
        self.assertIn("Demo mode", page.text)
        self.assertIn('class="byline">by Karkaned', page.text)
        self.assertIn("AI suggestions are simulated", page.text)
        self.assertNotIn("Gmail Inbox", page.text)
        self.assertIn("3 pending", page.text)
        self.assertIn("Lumen Orchard", page.text)
        self.assertIn("no-store", page.headers["Cache-Control"])
        for flag in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(flag, page.headers["Set-Cookie"])
        with self.a.session_transaction() as state:
            self.assertEqual(set(state), {"visitor", "token", "_permanent"})

    def test_demo_never_opens_local_database(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / "personal.sqlite3"
            local.write_bytes(b"untouched")
            app.config["DATABASE"] = local
            self.a.get("/")
            self.a.post("/add", data=dict(self.values, token=self.token(self.a)))
            self.assertEqual(local.read_bytes(), b"untouched")

    def test_external_writes_blocked_even_with_key(self):
        for url in ("/api/applications", "/api/email-events"):
            result = self.a.post(url, headers={"X-API-Key": "test-only"}, json=self.values)
            self.assertEqual(result.status_code, 403)
            self.assertIn("disabled", result.json["error"])
        self.assertFalse(demo_store.visitors)

    def test_independent_crud_and_filter(self):
        self.a.get("/")
        other = self.b.get("/").text
        data = dict(self.values, token=self.token(self.a))
        self.assertEqual(self.b.post("/add", data=data).status_code, 400)
        self.assertEqual(self.a.post("/add", data=data).status_code, 302)
        self.assertIn("Visitor A", self.a.get("/").text)
        self.assertEqual(self.a.post("/edit/7", data=dict(data, status="Offer")).status_code, 302)
        self.assertIn("Visitor A", self.a.get("/?status=Offer").text)
        self.assertEqual(self.b.get("/").text, other)
        self.assertEqual(self.a.post("/delete/7", data=data).status_code, 302)
        self.assertNotIn("Visitor A", self.a.get("/").text)

    def test_review_and_create_are_private(self):
        page = self.a.get("/").text
        token = self.token(self.a)
        snapshot = re.search(r'value="1" data-status="Applied" data-snapshot="([^"]+)"', page)[1]
        form = dict(application_id=1, token=token, suggested_status="Interview", snapshot=snapshot)
        self.assertEqual(self.a.post("/inbox/3/apply", data=form).status_code, 302)
        self.assertIn("Applied to Lumen Orchard", self.a.get("/").text)
        form = dict(self.values, application_id="new", token=token, company="Northloop Paper",
                    suggested_status="Applied", confirm_status="yes")
        self.assertEqual(self.a.post("/inbox/1/apply", data=form).status_code, 302)
        self.assertIn("1 pending", self.a.get("/").text)
        self.assertIn("3 pending", self.b.get("/").text)
        self.assertNotIn("Applied to Lumen Orchard", self.b.get("/").text)

    def test_reset_rotates_session_and_preserves_other_visitor(self):
        self.a.get("/")
        self.b.get("/")
        token = self.token(self.a)
        self.a.post("/delete/1", data={"token": token})
        self.b.post("/add", data=dict(self.values, company="Visitor B", token=self.token(self.b)))
        self.assertEqual(self.a.post("/demo/reset").status_code, 400)
        self.assertNotIn("Edit Lumen Orchard", self.a.get("/").text)
        old_cookie = self.a.get_cookie("tracker_demo").value
        fresh = self.a.post("/demo/reset", data={"token": token}, follow_redirects=True)
        self.assertIn("Edit Lumen Orchard", fresh.text)
        self.assertNotEqual(token, self.token(self.a))
        self.assertIn("Visitor B", self.b.get("/").text)
        self.a.set_cookie("tracker_demo", old_cookie)
        self.assertEqual(self.a.post("/delete/1", data={"token": token}).status_code, 409)

    def test_expiration_closes_connections_and_rejects_stale_forms(self):
        with patch("demo.time.monotonic", return_value=10):
            self.a.get("/")
            token = self.token(self.a)
            db = next(iter(demo_store.visitors.values()))[1]
        with patch("demo.time.monotonic", return_value=1811):
            health = self.b.get("/healthz")
            self.assertEqual(health.status_code, 200)
            self.assertNotIn("Set-Cookie", health.headers)
            self.assertFalse(demo_store.visitors)
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")
            self.assertEqual(self.a.post("/delete/1", data={"token": token}).status_code, 409)
            self.a.get("/")
            self.assertNotEqual(token, self.token(self.a))

    def test_resource_limits(self):
        with patch("demo.MAX_VISITORS", 1):
            self.a.get("/")
            self.b.get("/")
            self.assertEqual(len(demo_store.visitors), 1)
        with patch("app.MAX_APPLICATIONS", 6):
            form = dict(self.values, token=self.token(self.b))
            self.assertEqual(self.b.post("/add", data=form).status_code, 409)
        self.assertEqual(self.b.post("/add", data=dict(form, company="x" * 40000)).status_code, 413)

    def test_local_mode_has_no_reset_or_demo_controls(self):
        with tempfile.TemporaryDirectory() as folder:
            app.config.update(DEMO_MODE=False, DATABASE=Path(folder) / "local.sqlite3")
            page = self.a.get("/").text
            self.assertNotIn("Reset demo", page)
            self.assertNotIn("by Karkaned", page)
            self.assertIn("Local workspace", page)
            self.assertEqual(self.a.post("/demo/reset", data={"token": self.token(self.a)}).status_code, 404)

    def test_session_capacity_evicts_least_recent_and_expires_at_boundary(self):
        with patch("demo.MAX_VISITORS", 2), patch("demo.time.monotonic", return_value=0) as clock:
            self.a.get("/")
            self.b.get("/")
            token_a = self.token(self.a)
            token_b = self.token(self.b)
            clock.return_value = 1
            self.a.get("/")
            self.assertEqual(self.token(self.a), token_a)
            app.test_client().get("/")
            self.assertEqual(len(demo_store.visitors), 2)
            self.assertEqual(self.b.post("/delete/1", data={"token": token_b}).status_code, 409)
            clock.return_value = 1800
            self.a.get("/healthz")
            self.assertEqual(len(demo_store.visitors), 2)
            clock.return_value = 1801
            self.a.get("/healthz")
            self.assertFalse(demo_store.visitors)

    def test_cap_blocks_inbox_creation_without_reviewing_email(self):
        self.a.get("/")
        form = dict(self.values, token=self.token(self.a), application_id="new",
                    suggested_status="Applied", confirm_status="yes")
        with patch("app.MAX_APPLICATIONS", 6):
            self.assertEqual(self.a.post("/inbox/1/apply", data=form).status_code, 409)
        self.assertIn("3 pending", self.a.get("/").text)
        self.assertEqual(self.a.post("/inbox/1/apply", data=form).status_code, 302)

    def test_matches_use_only_the_current_visitor_workspace(self):
        page = self.a.get("/").text
        self.assertIn('data-match-id="1"', page)
        self.assertIn('data-match-id="2"', page)
        self.assertEqual(page.count('data-match-count="0"'), 1)
        duplicate = dict(self.values, token=self.token(self.a), company="Lumen Orchard",
                         position="Software Engineering Intern")
        self.a.post("/add", data=duplicate)
        page = self.a.get("/").text
        self.assertIn('data-match-count="2"', page)
        self.assertNotIn('data-match-id="1"', page)
        self.assertIn('data-match-id="1"', self.b.get("/").text)
        self.assertIn("3 pending", page)
