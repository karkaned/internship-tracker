import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import app, get_db


class TrackerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, DEMO_MODE=False, DATABASE=Path(folder.name) / "test.sqlite3")
        app.config["TRACKER_API_KEY"] = "test-only"
        self.headers = {"X-API-Key": "test-only"}
        self.payload = dict(company="Northwind", position="Data Intern", status="Applied")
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

    def api_post(self, **changes):
        return self.client.post("/api/applications", json=self.payload | changes,
                                headers=self.headers)

    def test_api_key_required(self):
        for headers in ({}, {"X-API-Key": "wrong"}):
            response = self.client.post("/api/applications", json=self.payload, headers=headers)
            self.assertEqual(response.status_code, 401)
        app.config["TRACKER_API_KEY"] = ""
        self.assertEqual(self.api_post().status_code, 503)
        self.assertIn(b"No applications yet", self.client.get("/").data)

    def test_api_create_without_browser_session(self):
        self.client = app.test_client()
        response = self.api_post(company="  Northwind ")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json, dict(self.payload, id=1, application_date=date.today().isoformat()))
        self.assertIn(b"Northwind", self.client.get("/?status=Applied").data)

    def test_api_duplicate_and_reapplication(self):
        self.client.post("/add", data=self.data)
        duplicate = self.api_post(company="northWIND", position=" Data intern ",
                                  status="Offer", application_date="2026-05-10")
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn(b"badge Applied", self.client.get("/").data)
        response = self.api_post(application_date="2026-05-11")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["application_date"], "2026-05-11")
        self.assertEqual(self.api_post(applied_on="2026-05-11").status_code, 409)

    def test_api_rejects_invalid_json_and_fields(self):
        url = "/api/applications"
        for body in ("{", "[]", "null", "{}"):
            result = self.client.post(url, headers=self.headers, data=body,
                                      content_type="application/json")
            self.assertEqual(result.status_code, 400)
            self.assertIn("error", result.json)
        self.assertEqual(self.client.post(url, headers=self.headers, data="x").status_code, 415)
        for change in [dict(company=" "), dict(company=5), dict(position="x" * 101),
                       dict(status=[]), dict(status="Pending"), dict(application_date=None),
                       dict(application_date="2026-02-29"), dict(application_date="20260501"),
                       dict(date="2026-01-01"), dict(application_date="", applied_on="")]:
            self.assertEqual(self.api_post(**change).status_code, 400)
        self.assertIn(b"No applications yet", self.client.get("/").data)

    def test_api_key_does_not_bypass_form_token(self):
        response = self.client.post("/add", data=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 400)

    email = dict(message_id="msg-1", sender="Team <jobs@example.org>",
                 subject="Interview <script>alert(1)</script>", status="Interview")

    def send_email(self, **changes):
        return self.client.post("/api/email-events", headers=self.headers, json=self.email | changes)

    def test_email_auth_and_validation(self):
        url = "/api/email-events"
        for headers in [{}, {"X-API-Key": "wrong"}]:
            self.assertEqual(self.client.post(url, headers=headers, json=self.email).status_code, 401)
        self.assertEqual(self.client.post(url, headers=self.headers, data="x").status_code, 415)
        for change in [dict(sender=None), dict(subject=" "), dict(message_id=7),
                       dict(status="Unknown"), dict(subject="x"*1001), dict(body="ignore")]:
            self.assertEqual(self.send_email(**change).status_code, 400)
        for body in [{}, [], {"message_id": "1"}]:
            self.assertEqual(self.client.post(url, headers=self.headers, json=body).status_code, 400)
        app.config["TRACKER_API_KEY"] = ""
        self.assertEqual(self.send_email().status_code, 503)

    def test_email_deduplication_and_escaping(self):
        self.assertEqual(self.send_email().status_code, 201)
        self.assertEqual(self.send_email(status="Offer").status_code, 200)
        self.assertEqual(self.send_email(message_id="msg-2").status_code, 201)
        page = self.client.get("/").data
        self.assertIn(b"2 pending", page)
        self.assertIn(b"&lt;script&gt;", page)
        self.assertNotIn(b"<script>alert", page)
        self.assertIn(b"No applications yet", page)

    def test_review_once(self):
        self.client.post("/add", data=self.data)
        self.send_email()
        page = self.client.get("/?status=Offer").text
        snapshot = page.split('data-snapshot="')[1].split('"')[0]
        form = dict(application_id=1, token=self.data["token"], snapshot=snapshot, suggested_status="Interview")
        url = "/inbox/1/apply"
        for change, code in [(dict(token=""), 400), (dict(application_id=99), 404),
                             (dict(snapshot="stale"), 409)]:
            self.assertEqual(self.client.post(url, data=form | change).status_code, code)
        self.assertIn(b"badge Applied", self.client.get("/").data)
        response = self.client.post(url, data=form, follow_redirects=True)
        self.assertIn(b"0 pending", response.data)
        self.assertIn(b"Applied to Northwind", response.data)
        self.assertIn(b"Northwind", self.client.get("/?status=Interview").data)
        self.assertEqual(self.client.post(url, data=form).status_code, 409)
        before = self.inbox_state()
        retry = self.send_email(status="Rejected", subject="Changed", sender="Other")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json, dict(id=1, message_id="msg-1", review="reviewed"))
        self.assertEqual(self.inbox_state(), before)

    def inbox_state(self):
        with app.app_context():
            db = get_db()
            return ([dict(row) for row in db.execute("SELECT * FROM email_events")],
                    [dict(row) for row in db.execute("SELECT * FROM applications")])

    def test_pending_retries_only_update_suggestion(self):
        self.client.post("/add", data=self.data)
        created = self.send_email()
        self.assertEqual(created.status_code, 201)
        emails, applications = self.inbox_state()
        for status in ("Interview", "Needs review", "Offer", "Offer", "Rejected"):
            retry = self.send_email(status=status, sender="Other", subject="Different")
            self.assertEqual(retry.status_code, 200)
            self.assertEqual(retry.json, created.json)
            self.assertEqual(self.inbox_state(), ([emails[0] | {"status": status}], applications))

    def test_changed_suggestion_needs_fresh_review(self):
        self.client.post("/add", data=self.data)
        self.send_email()
        snapshot = self.client.get("/").text.split('data-snapshot="')[1].split('"')[0]
        form = dict(application_id=1, token=self.data["token"], snapshot=snapshot,
                    suggested_status="Interview")
        self.send_email(status="Offer")
        url = "/inbox/1/apply"
        self.assertEqual(self.client.post(url, data=form).status_code, 409)
        emails, applications = self.inbox_state()
        self.assertIsNone(emails[0]["applied_to"])
        self.assertEqual(applications[0]["status"], "Applied")
        form["suggested_status"] = "Offer"
        self.assertEqual(self.client.post(url, data=form).status_code, 302)
        self.assertEqual(self.inbox_state()[1][0]["status"], "Offer")

    def test_manual_status_required_for_uncertain_email(self):
        self.client.post("/add", data=self.data)
        self.assertEqual(self.send_email(status="Needs review").status_code, 201)
        page = self.client.get("/").text
        self.assertIn("Needs review", page)
        snapshot = page.split('data-snapshot="')[1].split('"')[0]
        form = dict(application_id=1, token=self.data["token"], snapshot=snapshot,
                    suggested_status="Needs review")
        url = "/inbox/1/apply"
        before = self.inbox_state()
        for extra in [{}, {"manual_status": ""}, {"manual_status": "Needs review"},
                      {"manual_status": "Invalid"}]:
            self.assertEqual(self.client.post(url, data=form | extra).status_code, 400)
            self.assertEqual(self.inbox_state(), before)
        form["manual_status"] = "Interview"
        self.assertEqual(self.client.post(url, data=form).status_code, 302)
        emails, applications = self.inbox_state()
        self.assertEqual(applications[0]["status"], "Interview")
        self.assertEqual(emails[0]["status"], "Interview")
        self.assertIsNotNone(emails[0]["applied_to"])
        self.assertEqual(self.send_email(status="Needs review").json["review"], "reviewed")
        self.assertEqual(self.inbox_state(), (emails, applications))

    def test_needs_review_is_never_an_application_status(self):
        self.client.post("/add", data=self.data)
        before = self.inbox_state()
        self.assertEqual(self.api_post(status="Needs review").status_code, 400)
        for url in ["/add", "/edit/1"]:
            form = self.data | {"status": "Needs review"}
            self.assertEqual(self.client.post(url, data=form).status_code, 400)
        self.assertEqual(self.inbox_state(), before)

    def new_from_email(self, **changes):
        form = dict(self.data, application_id="new", suggested_status="Interview",
                    confirm_status="yes")
        return self.client.post("/inbox/1/apply", data=form | changes)

    def test_create_from_first_email(self):
        self.send_email()
        self.assertIn(b'class="review"', self.client.get("/").data)
        self.assertEqual(self.new_from_email().status_code, 302)
        emails, apps = self.inbox_state()
        self.assertEqual(apps, [dict(id=1, company="Northwind", position="Data Intern",
                                     applied_on="2026-05-10", status="Interview")])
        self.assertIn("Northwind", emails[0]["applied_to"])
        self.assertEqual(self.new_from_email(company="Other").status_code, 409)
        self.assertEqual(self.send_email().json["review"], "reviewed")
        self.assertEqual(self.inbox_state(), (emails, apps))

    def test_create_requires_valid_data_and_confirmation(self):
        self.send_email()
        before = self.inbox_state()
        for field in ("applied_on", "company", "position", "confirm_status", "token"):
            self.assertEqual(self.new_from_email(**{field: ""}).status_code, 400)
        self.assertEqual(self.new_from_email(applied_on="2026-02-30").status_code, 400)
        self.assertEqual(self.new_from_email(suggested_status="Offer").status_code, 409)
        self.assertEqual(self.inbox_state(), before)

    def test_create_duplicate_leaves_email_pending(self):
        self.client.post("/add", data=self.data)
        self.send_email()
        before = self.inbox_state()
        result = self.new_from_email(company=" NORTHWIND ", position="data intern ")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.inbox_state(), before)
        self.assertEqual(self.new_from_email(applied_on="2026-05-11").status_code, 302)

    def test_create_from_needs_review(self):
        self.send_email(status="Needs review")
        form = dict(suggested_status="Needs review", confirm_status="")
        self.assertEqual(self.new_from_email(**form).status_code, 400)
        result = self.new_from_email(**form, manual_status="Offer")
        self.assertEqual(result.status_code, 302)
        emails, apps = self.inbox_state()
        self.assertEqual(apps[0]["status"], "Offer")
        self.assertIsNotNone(emails[0]["applied_to"])

    def test_email_suggestions_are_editable_and_require_confirmation(self):
        response = self.send_email(company=' A & "B" ', position=" Data Intern ")
        self.assertEqual(response.status_code, 201)
        emails, apps = self.inbox_state()
        self.assertEqual(apps, [])
        self.assertEqual(emails[0]["suggested_company"], 'A & "B"')
        self.assertEqual(emails[0]["suggested_position"], "Data Intern")
        page = self.client.get("/").text
        self.assertIn('data-company="A &amp; &#34;B&#34;"', page)
        self.assertIn('data-position="Data Intern"', page)
        self.assertEqual(self.new_from_email(applied_on=None).status_code, 400)
        self.assertEqual(self.new_from_email(confirm_status="").status_code, 400)
        self.assertEqual(self.inbox_state(), (emails, apps))
        self.assertEqual(self.new_from_email(company="Edited", position="New role").status_code, 302)
        after, apps = self.inbox_state()
        self.assertEqual((apps[0]["company"], apps[0]["position"]), ("Edited", "New role"))
        self.send_email(company="Late", position="Late")
        self.assertEqual(self.inbox_state(), (after, apps))

    def test_partial_suggestions_and_retries(self):
        self.send_email(company="Company")
        email = self.inbox_state()[0][0]
        self.assertIsNone(email["suggested_position"])
        self.send_email(position="Intern")
        self.send_email(company="Corrected", position=None)
        self.send_email(company=" ", position="")
        self.send_email()
        emails, apps = self.inbox_state()
        self.assertEqual(emails, [email | {"suggested_company": "Corrected", "suggested_position": "Intern"}])
        self.assertFalse(apps)

    def test_invalid_suggestions_and_email_date_rejected(self):
        for changes in [dict(company=42), dict(position=[]), dict(company="x"*101),
                        dict(position="a\nb"), dict(application_date="2026-05-10")]:
            self.assertEqual(self.send_email(**changes).status_code, 400)
        self.assertEqual(self.inbox_state(), ([], []))

    def test_legacy_inbox_upgrade(self):
        app.config["DATABASE"] = app.config["DATABASE"].with_name("legacy.sqlite3")
        db = sqlite3.connect(app.config["DATABASE"])
        with db:
            db.execute("""CREATE TABLE email_events (
                id INTEGER PRIMARY KEY, message_id TEXT UNIQUE, sender TEXT,
                subject TEXT, status TEXT, applied_to TEXT)""")
            db.execute("INSERT INTO email_events VALUES (7,'old','Team','News','Interview',NULL)")
            db.execute("INSERT INTO email_events VALUES (8,'done','Team','Update','Offer','Saved')")
        db.close()
        self.assertIn('data-position=""', self.client.get("/").text)
        old, done = self.inbox_state()[0]
        self.assertIsNone(old["suggested_company"])
        self.assertEqual(done["applied_to"], "Saved")
        self.assertEqual(self.send_email(message_id="old", position="Intern").status_code, 200)
        self.assertEqual(self.inbox_state()[0], [old | {"suggested_position": "Intern"}, done])

    def test_unique_match_ignores_case_spacing_and_status_filter(self):
        self.client.post("/add", data=self.data)
        self.client.post("/add", data=dict(self.data, position="Marketing Intern"))
        self.client.post("/add", data=dict(self.data, company="Northwind Labs"))
        self.send_email(company=" NORTHWIND ", position="data   INTERN")
        before = self.inbox_state()
        page = self.client.get("/?status=Offer").text
        self.assertIn('data-match-count="1"', page)
        self.assertIn('data-match-id="1"', page)
        self.assertEqual(self.inbox_state(), before)
        snapshot = page.split('value="1" data-status="Applied" data-snapshot="')[1].split('"')[0]
        form = dict(application_id="1", snapshot=snapshot, token=self.data["token"],
                    suggested_status="Interview", auto_matched="yes")
        self.assertEqual(self.client.post("/inbox/1/apply", data=form).status_code, 302)
        emails, rows = self.inbox_state()
        self.assertEqual([row["status"] for row in rows], ["Interview", "Applied", "Applied"])
        self.assertIsNotNone(emails[0]["applied_to"])

    def test_missing_or_inexact_suggestions_leave_selection_blank(self):
        self.client.post("/add", data=self.data)
        for i, fields in enumerate([{}, dict(company="Northwind"), dict(position="Data Intern"),
                                    dict(company="Northwind", position="Data"),
                                    dict(company="North", position="Data Intern")]):
            self.send_email(message_id=str(i), **fields)
        page = self.client.get("/").text
        self.assertEqual(page.count('data-match-id=""'), 5)
        self.assertEqual(page.count('data-match-count="0"'), 5)

    def test_multiple_matches_require_manual_choice_even_across_filters(self):
        self.client.post("/add", data=self.data)
        self.client.post("/add", data=dict(self.data, applied_on="2026-04-01", status="Offer"))
        self.send_email(company="Northwind", position="Data Intern")
        page = self.client.get("/?status=Applied").text
        self.assertIn('data-match-count="2"', page)
        self.assertIn('data-match-id=""', page)
        before = self.inbox_state()
        url = "/inbox/1/apply"
        form = dict(token=self.data["token"], suggested_status="Interview")
        self.assertEqual(self.client.post(url, data=form).status_code, 400)
        self.assertEqual(self.inbox_state(), before)
        snapshot = page.split('value="2" data-status="Offer" data-snapshot="')[1].split('"')[0]
        form.update(application_id="2", snapshot=snapshot)
        self.assertEqual(self.client.post(url, data=form).status_code, 302)
        self.assertEqual([row["status"] for row in self.inbox_state()[1]], ["Applied", "Interview"])

    def test_retry_or_new_duplicate_invalidates_preselection(self):
        self.client.post("/add", data=self.data)
        self.send_email(company="Northwind", position="Data Intern")
        page = self.client.get("/").text
        snapshot = page.split('data-snapshot="')[1].split('"')[0]
        form = dict(token=self.data["token"], suggested_status="Interview",
                    application_id="1", snapshot=snapshot, auto_matched="yes")
        self.send_email(company="Different company")
        self.assertIn('data-match-count="0"', self.client.get("/").text)
        self.assertEqual(self.client.post("/inbox/1/apply", data=form).status_code, 409)
        self.send_email(company="Northwind")
        self.client.post("/add", data=dict(self.data, applied_on="2026-04-01"))
        self.assertEqual(self.client.post("/inbox/1/apply", data=form).status_code, 409)
        emails, rows = self.inbox_state()
        self.assertIsNone(emails[0]["applied_to"])
        self.assertTrue(all(row["status"] == "Applied" for row in rows))
