import tempfile
import unittest
from pathlib import Path

from app import app


class TrackerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, DATABASE=Path(folder.name) / "test.sqlite3")
        self.client = app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as session:
            self.data = dict(token=session["token"], company="Northwind",
                             position="Data Intern", applied_on="2026-05-10",
                             status="Applied")

    def test_add_edit_delete(self):
        self.client.post("/add", data=self.data)
        self.assertIn(b"Northwind", self.client.get("/").data)
        self.data.update(company="Southwind", status="Interview")
        page = self.client.post("/edit/1", data=self.data, follow_redirects=True)
        self.assertIn(b"Southwind", page.data)
        self.assertIn(b"badge Interview", page.data)
        self.assertNotIn(b"Northwind", page.data)
        page = self.client.post("/delete/1", data=self.data, follow_redirects=True)
        self.assertIn(b"No applications yet", page.data)

    def test_filter_and_totals(self):
        self.client.post("/add", data=self.data)
        self.data.update(company="Contoso", status="Offer")
        self.client.post("/add", data=self.data)
        page = self.client.get("/?status=Offer")
        self.assertIn(b"Contoso", page.data)
        self.assertNotIn(b"Northwind", page.data)
        self.assertIn(b"<strong>2</strong>", page.data)

    def test_invalid_input(self):
        for change in [dict(company=" "), dict(position=""), dict(status="Maybe"),
                       dict(applied_on="2026-02-30"), dict(token="invalid")]:
            response = self.client.post("/add", data=self.data | change)
            self.assertEqual(response.status_code, 400)
        self.assertIn(b"No applications yet", self.client.get("/").data)

    def test_missing_record(self):
        for url in ["/edit/99", "/delete/99"]:
            self.assertEqual(self.client.post(url, data=self.data).status_code, 404)
