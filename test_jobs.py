"""Offline coverage of job search, recommendation cards and tracker confirmation."""

import json
import os
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jooble
from app import app, get_db
from demo import DemoStore, configure_demo
from jobs import eligibility, normalize_job, recommend
from preferences import load_preferences


class CardLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs))


def listing(number=1, **changes):
    return dict({
        "id": number, "title": f"Backend Developer {number}", "company": "Sample Studio",
        "location": "Boston, MA", "type": "Full-time", "source": "Sample board",
        "updated": "2026-07-16T12:00:00.0000000Z", "salary": "$88,000",
        "snippet": "Remote. Build <b>platforms</b> &amp; APIs.",
        "link": f"https://jooble.org/jdp/{number}",
    }, **changes)


class JobTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tracker.sqlite3"
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(DATABASE=self.path, DEMO_MODE=False, TESTING=True)
        self.key = "synthetic-test-value"
        env = patch.dict(os.environ, JOOBLE_API_KEY=self.key)
        env.start()
        self.addCleanup(env.stop)
        mock = patch("jooble.HTTPSConnection")
        self.connect = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.results(listing())
        self.client = app.test_client()
        self.token = self.visit(self.client)

    def visit(self, client):
        self.assertIn("Find Jobs", client.get("/").text)
        with client.session_transaction() as state:
            return state["token"]

    def search(self, **fields):
        return self.client.post("/jobs/search", data={"token": self.token} | fields)

    def save(self, **fields):
        result = self.client.post("/preferences", data={"token": self.token} | fields)
        self.assertEqual(result.status_code, 302)

    def results(self, *items):
        self.response.read.return_value = json.dumps({"jobs": items}).encode()

    def payloads(self):
        return [json.loads(call.args[2]) for call in self.conn.request.call_args_list]

    def test_only_saved_keywords_and_locations_sent(self):
        self.save(roles=["Backend", "AI"], custom_titles="Platform Engineer",
                  locations="Chicago, IL\nBoston, MA", work_modes="Hybrid",
                  work_authorizations=["OPT", "STEM OPT"], future_sponsorship="Yes")
        self.connect.assert_not_called()
        response = self.search(location="Override", keywords="Override")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.payloads(), [
            {"keywords": "Backend, AI, Platform Engineer", "location": place,
             "ResultOnPage": 20, "page": 1, "companysearch": False}
            for place in ("Chicago, IL", "Boston, MA")])
        self.connect.assert_called_with("jooble.org", timeout=jooble.TIMEOUT)
        self.assertEqual(self.conn.request.call_args.args[:2], ("POST", "/api/" + self.key))
        self.assertEqual(response.text.count('class="job-card"'), 1)
        self.save(anywhere_usa="yes", locations="Denver", roles="Data", employment_types="Internship")
        self.search()
        self.assertEqual(self.payloads()[-1]["location"], "USA")
        self.assertEqual(self.payloads()[-1]["keywords"], "Data intern")

    def test_no_automatic_search_or_unprotected_posts(self):
        self.assertEqual(self.client.get("/jobs/search").status_code, 405)
        self.assertEqual(self.search(token="bad").status_code, 400)
        self.assertEqual(self.search(batch="-1").status_code, 503)
        self.assertEqual(self.search(batch="bad").status_code, 400)
        with patch.dict(os.environ, JOOBLE_API_KEY=""):
            self.assertIn(".env", self.search().text)
        self.connect.assert_not_called()

    def test_render_fields_escaping_and_safe_links(self):
        self.results(listing(company='A & B "Co"'), listing(2, link="javascript:alert(1)"),
                     listing(3, link="https://user:pw@example.org"), listing(4, link=None),
                     listing(5, link="http://[broken"), None, {},
                     listing(6, title="<script>alert(1)</script>Dev", updated="bad", salary=None))
        html = self.search().text
        for word in ("A &amp; B", "Boston, MA", "Remote", "Full-time", "$88,000",
                     "Build platforms &amp; APIs", "Sample board", "Jul 16, 2026",
                     "View Job", "Add to Tracker", "Unknown", "STEM OPT", "Sponsorship"):
            self.assertIn(word, html)
        self.assertEqual(html.count('class="job-card"'), 2)
        for unsafe in ("javascript:", "<script>", "user:pw", self.key):
            self.assertNotIn(unsafe, html)

    def test_view_job_preserves_original_url_on_first_and_cached_search(self):
        url = ("https://jooble.org/jdp/123?source=a&ref=first&utm_source=job"
               "&x=%2F%26%3D+%2B&x=again&empty=&signature=" + "a" * 2500 + "#apply")
        self.results(listing(link=url))
        for _ in range(2):
            view, fallback = CardLinks(self.search().text).links
            self.assertEqual(view["href"], url)
            for link in (view, fallback):
                self.assertEqual(link["target"], "_blank")
                self.assertTrue({"noopener", "noreferrer"} <= set(link["rel"].split()))
        self.assertEqual(self.connect.call_count, 1)

    def test_company_search_encodes_only_public_posting_terms(self):
        self.results(listing(company="A & B", title="C++ Developer #1", link="https://jooble.org/jdp/123?ref=private"))
        html = self.search().text
        self.assertIn("Find on company website", html)
        _, fallback = CardLinks(html).links
        url = urlsplit(fallback["href"])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "www.google.com", "/search"))
        self.assertEqual(parse_qs(url.query), {"q": ["A & B C++ Developer #1 careers"]})

    def test_company_button_on_every_card_including_cached_and_hidden(self):
        self.results(*(listing(i, company="Studio" if i % 2 else "") for i in range(10)))
        for cached in (False, True):
            html = self.search().text
            self.assertEqual("Cached" in html, cached)
            cards = html.split('<article class="job-card"')[1:]
            self.assertEqual(len(cards), 10)
            for card in cards:
                self.assertEqual(card.count('class="company-search"'), 1)
                self.assertEqual(card.count("Find on company website"), 1)
        self.assertEqual(self.connect.call_count, 1)

    def test_missing_employer_uses_title_only(self):
        self.results(listing(company=None, title="Developer"))
        html = self.search().text
        self.assertIn("Find on company website", html)
        self.assertIn("Search Google by title", html)
        _, fallback = CardLinks(html).links
        self.assertEqual(parse_qs(urlsplit(fallback["href"]).query), {"q": ["Developer careers"]})

    def test_eligibility_requires_direct_unambiguous_evidence(self):
        for line in ("", "CPT, OPT or STEM OPT.", "Visa sponsorship may be available.",
                     "Authorized to work in the US.", "Visa sponsorship available?",
                     "No visa sponsorship required.", "OPT accepted only if approved.",
                     "No visa sponsorship. Visa sponsorship offered.", "CPT accepted. No CPT."):
            self.assertEqual(set(eligibility(line).values()), {"Unknown"}, line)
        self.assertEqual(eligibility("CPT/OPT accepted. STEM OPT not accepted. No visa sponsorship."),
                         {"CPT": "Yes", "OPT": "Yes", "STEM OPT": "No", "Sponsorship": "No"})
        info = eligibility("STEM OPT eligible. Visa sponsorship is available.")
        self.assertEqual(info["OPT"], "Unknown")
        self.assertEqual(info["STEM OPT"], "Yes")
        self.assertEqual(info["Sponsorship"], "Yes")

    def test_limited_visa_language_and_explicit_statements(self):
        self.assertEqual(eligibility("No H-1B sponsorship.")["Sponsorship"], "Unknown")
        self.assertEqual(eligibility("We sponsor work visas.")["Sponsorship"], "Yes")
        self.assertEqual(eligibility("We will not sponsor visas.")["Sponsorship"], "No")

    def test_title_boundaries_and_schedule_priority(self):
        with app.app_context():
            prefs = load_preferences(get_db())
        first = normalize_job(listing(1, snippet="On-site, not hybrid. Part-time roles also available."))
        second = normalize_job(listing(2, title="Retail Assistant"))
        self.assertEqual(first["mode"], "On-site")
        self.assertEqual(first["employment"], ["Full-time"])
        self.assertEqual(recommend([first, second], prefs | {"roles": ["AI"]}), [first, second])

    def test_all_preference_groups_rank_known_matches_without_removing_unknown(self):
        with app.app_context():
            prefs = load_preferences(get_db())
        other = normalize_job(listing(2, title="UX Designer", snippet="", type="Contract"))
        for field, value, changes in [
            ("roles", ["Backend"], {}), ("custom_titles", ["Platform"], {"title": "Platform Engineer"}),
            ("work_modes", ["Remote"], {}), ("work_modes", ["Hybrid"], {"snippet": "Hybrid"}),
            ("work_modes", ["On-site"], {"snippet": "Onsite"}),
            ("locations", ["Seattle"], {"location": "Seattle, WA"}),
            ("employment_types", ["Full-time"], {}),
            ("employment_types", ["Part-time"], {"type": "Part time"}),
            ("employment_types", ["Internship"], {"title": "Data Intern"}),
            ("work_authorizations", ["OPT", "CPT"], {"snippet": "CPT accepted."}),
            ("work_authorizations", ["STEM OPT"], {"snippet": "STEM OPT accepted."}),
            ("future_sponsorship", "Yes", {"snippet": "Visa sponsorship available."}),
        ]:
            match = normalize_job(listing(**changes))
            self.assertEqual(recommend([other, match], prefs | {field: value}), [match, other], field)
        negative = normalize_job(listing(snippet="No visa sponsorship."))
        self.assertEqual(recommend([negative, other], prefs | {"future_sponsorship": "Yes"}),
                         [other, negative])

    def test_deduplicate_id_link_and_normalized_company_role_location(self):
        self.results(listing(), listing(1, title="Different", link="https://jobs.example/different"),
                     listing(3, link="https://jooble.org/jdp/1?utm_source=board#item"),
                     listing(4, title=" backend   DEVELOPER 1 ", company="SAMPLE STUDIO"),
                     listing(5, title="Backend Developer 1", location="Austin"))
        self.assertEqual(self.search().text.count('class="job-card"'), 2)

    def test_cached_across_sessions_reranked_and_expires(self):
        self.results(listing(), listing(2, snippet="Hybrid."))
        page = self.search().text
        self.assertLess(page.index("Developer 1"), page.index("Developer 2"))
        self.save(work_modes="Hybrid")
        other = app.test_client()
        page = other.post("/jobs/search", data={"token": self.visit(other)}).text
        self.assertIn("Cached", page)
        self.assertLess(page.index("Developer 2"), page.index("Developer 1"))
        self.assertEqual(self.connect.call_count, 1)
        with app.app_context(), get_db() as db:
            db.execute("UPDATE job_cache SET expires=0")
        self.assertEqual(self.search().status_code, 200)
        self.assertEqual(self.connect.call_count, 2)

    def test_batch_boundaries_and_empty_result_cache(self):
        self.save(locations="Boston\nAustin\nDenver\nChicago")
        self.results()
        page = self.search().text
        self.assertIn("No jobs found", page)
        self.assertIn('data-batch="1"', page)
        self.assertEqual(self.connect.call_count, 3)
        self.search()
        self.assertEqual(self.connect.call_count, 3)
        self.search(batch=1)
        self.assertEqual(self.payloads()[-1]["location"], "Chicago")

    def test_budget_across_requests_counts_failures_preserves_cache_and_resets(self):
        self.assertLess(jooble.DAILY_LIMIT, 100)
        with patch("jooble.DAILY_LIMIT", 2):
            self.search()
            self.save(roles="Data")
            self.conn.request.side_effect = TimeoutError(self.key)
            self.assertIn("too long", self.search().text)
            self.assertIn("midnight UTC", self.search().text)
            self.save()
            self.assertIn("Cached", self.search().text)
            self.assertEqual(self.connect.call_count, 2)
            with app.app_context(), get_db() as db:
                db.execute("UPDATE jooble_usage SET day='2000-01-01'")
            self.save(roles="ML")
            self.conn.request.side_effect = None
            self.assertEqual(self.search().status_code, 200)

    def test_429_blocks_more_requests_until_reset(self):
        self.response.status = 429
        for _ in range(2):
            self.assertIn("midnight UTC", self.search().text)
        self.assertEqual(self.connect.call_count, 1)

    def test_partial_results_when_budget_runs_out(self):
        self.save(locations="Denver\nDallas")
        with patch("jooble.DAILY_LIMIT", 1):
            result = self.search()
        self.assertEqual(result.status_code, 200)
        self.assertIn("Partial results", result.text)
        self.assertIn("Sample Studio", result.text)
        self.assertEqual(self.connect.call_count, 1)

    def test_malformed_data_redirects_and_exception_messages_are_private(self):
        with self.assertNoLogs(level="WARNING"):
            for status in (301, 403, 404, 500, 200):
                self.response.status = status
                self.response.read.return_value = self.key.encode()
                result = self.search()
                self.assertEqual(result.status_code, 503)
                self.assertNotIn(self.key, result.text)
            self.conn.request.side_effect = OSError("bad URL /api/" + self.key)
            self.assertEqual(self.search().text, jooble.UNAVAILABLE)
        self.assertEqual(self.connect.call_count, 6)
        self.assertEqual(self.conn.close.call_count, 6)

    def test_provider_cannot_echo_credentials_into_cache_or_html(self):
        self.results(listing(link="https://jooble.org/api/" + self.key),
                     listing(2, snippet=self.key), listing(3, company=self.key))
        self.assertNotIn(self.key, self.search().text)
        self.assertNotIn(self.key.encode(), self.path.read_bytes())

    def test_search_does_not_write_applications_and_confirmation_checks_duplicates(self):
        self.search()
        with app.app_context():
            self.assertEqual(get_db().execute("SELECT count(*) FROM applications").fetchone()[0], 0)
        form = dict(token=self.token, from_job="yes", company="Sample Studio", position="Developer",
                    status="Applied", applied_on="")
        self.assertEqual(self.client.post("/add", data=form).status_code, 400)
        form.update(applied_on="2026-06-01")
        self.assertEqual(self.client.post("/add", data=form).status_code, 302)
        self.assertEqual(self.client.post("/add", data=form).status_code, 409)
        self.assertIn("Sample Studio", self.client.get("/").text)

    @patch("app.demo_store", new_callable=DemoStore)
    def test_demo_uses_only_visitor_data_and_reset_clears_changes(self, store):
        configure_demo(app, secure=True)
        first, second = app.test_client(), app.test_client()
        token, other = self.visit(first), self.visit(second)
        first.post("/preferences", data={"token": token, "roles": "QA"})
        result = first.post("/jobs/search", data={"token": token}).text
        self.assertLess(result.index("QA Automation"), result.index("Backend Engineering"))
        self.assertNotIn("https://", result)
        result = second.post("/jobs/search", data={"token": other}).text
        self.assertGreater(result.index("QA Automation"), result.index("Backend Engineering"))
        form = dict(token=token, from_job="yes", company="Cloudberry Loom", position="QA",
                    status="Applied", applied_on="2026-06-01")
        first.post("/add", data=form)
        self.assertIn("Cloudberry Loom", first.get("/").text)
        self.assertNotIn("Cloudberry Loom", second.get("/").text)
        first.post("/demo/reset", data={"token": token})
        self.assertNotIn("Cloudberry Loom", first.get("/").text)
        self.connect.assert_not_called()
        for visitor in list(store.visitors):
            store.discard(visitor)
