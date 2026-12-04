"""Reports page: month calendar counts, filters and the list of old cases."""

import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from labapp import history
from labapp.registration import create_case, create_patient
from tests.helpers import logged_in_client
from tests.test_step1 import DbTestCase

LOCAL = datetime.now().astimezone().tzinfo   # same time zone SQLite's 'localtime' uses


def at(y, m, d, hh=10, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=LOCAL)


class HistoryQueryTests(DbTestCase):
    def setUp(self):
        super().setUp()
        self.ali = create_patient(self.conn, name="Ali Khan", sex="M", dob=date(1990, 1, 1), phone="0300-1112223")
        self.sara = create_patient(self.conn, name="Sara Bibi", sex="F", dob=date(1985, 1, 1))
        hb, urine = self.test_ids["HBSAG"], self.test_ids["URINE_RE"]
        self.c1 = create_case(self.conn, self.ali["id"], consultant=None, test_ids=[hb], now=at(2026, 11, 26, 9))
        self.c2 = create_case(self.conn, self.sara["id"], consultant=None, test_ids=[urine], now=at(2026, 11, 26, 23, 30))
        self.c3 = create_case(self.conn, self.ali["id"], consultant=None, test_ids=[urine], now=at(2026, 11, 27, 0, 30))
        self.c4 = create_case(self.conn, self.sara["id"], consultant=None, test_ids=[hb], now=at(2026, 12, 1, 9))

    def test_counts_by_local_day(self):
        self.assertEqual(history.day_counts(self.conn, 2026, 11), {"2026-11-26": 2, "2026-11-27": 1})
        self.assertEqual(history.day_counts(self.conn, 2026, 12), {"2026-12-01": 1})

    def test_filters_by_name_phone_reg_and_case_no(self):
        self.assertEqual(history.day_counts(self.conn, 2026, 11, q="ali"), {"2026-11-26": 1, "2026-11-27": 1})
        self.assertEqual(history.day_counts(self.conn, 2026, 11, q="0300"), {"2026-11-26": 1, "2026-11-27": 1})
        self.assertEqual(history.day_counts(self.conn, 2026, 11, q=self.sara["reg_no"]), {"2026-11-26": 1})
        case_no = f"{self.ali['reg_no']}-2"
        self.assertEqual(history.day_counts(self.conn, 2026, 11, q=case_no), {"2026-11-27": 1})

    def test_filter_by_test(self):
        self.assertEqual(history.day_counts(self.conn, 2026, 11, test_id=self.test_ids["URINE_RE"]),
                         {"2026-11-26": 1, "2026-11-27": 1})

    def test_find_cases_for_a_day_newest_first(self):
        rows = history.find_cases(self.conn, date(2026, 11, 26), date(2026, 11, 27))
        self.assertEqual([r["id"] for r in rows], [self.c2["id"], self.c1["id"]])
        self.assertEqual(rows[0]["test_names"], "Urine RE")
        self.assertIsNone(rows[0]["last_print_id"])

    def test_month_bounds_across_year_end(self):
        self.assertEqual(history.month_bounds(2026, 12), (date(2026, 12, 1), date(2027, 1, 1)))

    def test_calendar_weeks_start_monday(self):
        weeks = history.calendar_weeks(2026, 11)
        self.assertEqual(weeks[0][0].weekday(), 0)
        self.assertIn(date(2026, 11, 30), [d for w in weeks for d in w])


class HistoryPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "lab.db"
        _, self.client = logged_in_client(self.db_path)
        with sqlite3.connect(self.db_path) as c:
            self.hb = c.execute("SELECT id FROM tests WHERE code = 'HBSAG'").fetchone()[0]
        c.close()
        resp = self.client.post("/patients/new", data={
            "name": "Ali Khan", "sex": "M", "age_years": "30", "test_id": [str(self.hb)]})
        self.case_id = int(resp.headers["Location"].rsplit("/", 1)[-1])

    def tearDown(self):
        self.tmp.cleanup()

    def page(self, **params):
        resp = self.client.get("/reports", query_string=params)
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def test_opens_on_today(self):
        page = self.page()
        today = date.today()
        self.assertIn(today.strftime("%B %Y"), page)
        self.assertIn(today.strftime("%A, %d %B %Y"), page)
        self.assertIn("Ali Khan", page)
        self.assertIn('<span class="daycount">1</span>', page)
        self.assertIn('class="active" aria-current="page">Reports</a>', page)

    def test_other_month_without_day_asks_to_pick(self):
        page = self.page(month="2020-01")
        self.assertIn("January 2020", page)
        self.assertIn("Click a day on the calendar", page)
        self.assertIn("month=2019-12", page)      # previous-month link
        self.assertIn("month=2020-02", page)      # next-month link

    def test_empty_day(self):
        page = self.page(month="2020-01", day="2020-01-15")
        self.assertIn("No reports on this day", page)

    def test_filter_lists_whole_month(self):
        today = date.today()
        page = self.page(month=today.strftime("%Y-%m"), q="ali")
        self.assertIn(f"All of {today.strftime('%B %Y')}", page)
        self.assertIn("Ali Khan", page)
        page = self.page(month=today.strftime("%Y-%m"), q="nobody")
        self.assertIn("matching your search", page)

    def test_bad_month_falls_back_to_current(self):
        self.assertIn(date.today().strftime("%B %Y"), self.page(month="banana"))

    def test_pdf_button_after_printing(self):
        from unittest import mock
        from labapp import reports
        with sqlite3.connect(self.db_path) as c:
            ct, p = c.execute("SELECT ct.id, p.id FROM case_tests ct JOIN test_parameters p "
                              "ON p.test_id = ct.test_id WHERE ct.case_id = ?", (self.case_id,)).fetchone()
        c.close()
        self.client.post(f"/cases/{self.case_id}/results",
                         data={f"value-{ct}-{p}": "Negative", f"flag-{ct}-{p}": "auto"})
        self.client.post(f"/cases/{self.case_id}/verify")
        with mock.patch.object(reports, "html_to_pdf", return_value=b"%PDF-1.4 test"):
            self.client.post(f"/cases/{self.case_id}/print", data={"printed_by": "Mehtab ur Rehman"})
        page = self.page()
        self.assertIn('href="/prints/1.pdf"', page)
        self.assertIn("Printed", page)


if __name__ == "__main__":
    unittest.main()
