import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app import app, get_db, status_distribution, weekly_activity
from demo import DemoStore, configure_demo


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, DEMO_MODE=False,
                          DATABASE=Path(folder.name) / "analytics.sqlite3")
        self.client = app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as state:
            self.form = dict(token=state["token"], company="Example", position="Intern",
                             applied_on=date.today().isoformat(), status="Applied")

    def chart(self, client=None, url="/"):
        page = (client or self.client).get(url)
        self.assertEqual(page.status_code, 200)
        return page.text.split('<section id="analytics"', 1)[1].split("</section>", 1)[0]

    def test_empty_workspace(self):
        chart = self.chart()
        self.assertIn("<b>0</b>Total applications", chart)
        self.assertEqual(chart.count("<b>0.0%</b>"), 4)
        self.assertEqual(chart.count('class="bar-space"'), 8)
        self.assertIn("No applications in the last eight weeks", chart)
        self.assertNotIn("stroke-dasharray", chart)

    def test_week_boundaries_include_zero_weeks_and_exclude_future_dates(self):
        today = date(2026, 1, 1)  # Thursday
        monday = date(2025, 12, 29)
        first = monday - timedelta(weeks=7)
        dates = [first - timedelta(days=1), first, first + timedelta(days=6),
                 first + timedelta(days=7), monday - timedelta(days=1),
                 monday, today, today, today + timedelta(days=1)]
        with app.app_context():
            db = get_db()
            db.executemany("INSERT INTO applications (company, position, applied_on, status) "
                           "VALUES ('Sample', 'Intern', ?, 'Offer')",
                           [(day.isoformat(),) for day in dates])
            weeks = weekly_activity(db, today)
        self.assertEqual([week["count"] for week in weeks], [2, 1, 0, 0, 0, 0, 1, 3])
        self.assertEqual(weeks[0]["start"], first)
        self.assertEqual(weeks[-1]["start"], monday)
        self.assertEqual(weeks[-1]["end"], today)

    def test_shares_use_all_statuses_and_exact_segment_sizes(self):
        parts = status_distribution(dict(Applied=2, Interview=1, Offer=2, Rejected=1))
        self.assertEqual([row["offset"] for row in parts], [0, 2, 3, 5])
        self.assertEqual([row["count"] for row in parts], [2, 1, 2, 1])
        self.assertEqual([row["percentage"] for row in parts],
                         ["33.3%", "16.7%", "33.3%", "16.7%"])

    def test_filters_do_not_change_denominator_or_weekly_activity(self):
        self.client.post("/add", data=self.form)
        self.client.post("/add", data=dict(self.form, status="Offer", applied_on="2001-04-02"))
        chart = self.chart()
        self.assertEqual(chart, self.chart(url="/?status=Rejected"))
        self.assertIn("Current status shares", chart)
        self.assertIn("Historical conversion rates", chart)
        self.assertIn("<b>2</b>Total applications", chart)
        self.assertEqual(chart.count("<b>50.0%</b>"), 2)
        self.assertEqual(re.findall(r'bar-space">\s*<b>(\d+)</b>', chart), ["0"] * 7 + ["1"])

    def test_edits_replace_status_and_move_activity_then_delete(self):
        self.client.post("/add", data=dict(self.form, status="Interview"))
        self.assertIn('circle class="Interview"', self.chart())
        self.client.post("/edit/1", data=dict(self.form, status="Offer", applied_on="2001-04-02"))
        chart = self.chart()
        self.assertNotIn('circle class="Interview"', chart)
        self.assertIn('circle class="Offer"', chart)
        self.assertIn("<b>100.0%</b>", chart)
        self.assertIn("No applications in the last eight weeks", chart)
        self.client.post("/delete/1", data=self.form)
        self.assertIn("<b>0</b>Total applications", self.chart())

    @patch("app.demo_store", new_callable=DemoStore)
    def test_demo_changes_are_private_and_reset_restores_charts(self, demo_store):
        configure_demo(app, secure=True)
        a, b = app.test_client(), app.test_client()
        baseline = self.chart(a)
        self.assertIn("<b>6</b>Total applications", baseline)
        self.assertEqual(self.chart(b), baseline)
        with a.session_transaction() as state:
            token = state["token"]
        a.post("/add", data=dict(self.form, token=token, status="Rejected"))
        self.assertIn("<b>7</b>Total applications", self.chart(a))
        self.assertEqual(self.chart(b), baseline)
        a.post("/demo/reset", data={"token": token})
        self.assertEqual(self.chart(a), baseline)
        for visitor in list(demo_store.visitors):
            demo_store.discard(visitor)
