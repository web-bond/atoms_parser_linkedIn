from pathlib import Path

from django.test import SimpleTestCase

from jobs.parsers.detail_parser import DetailParseError, parse_applicants, parse_job_detail

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return parse_job_detail((FIXTURES / name).read_text())


class DetailParserTests(SimpleTestCase):
    def test_basic(self):
        d = load("job_detail.html")
        self.assertEqual(d["title"], "Senior Software Engineer - Python")
        self.assertEqual(d["company_name"], "Venmo")
        self.assertEqual(d["company_slug"], "venmo")
        self.assertEqual(d["location"], "San Jose, CA")
        self.assertEqual(d["applicants"], "Over 200 applicants")
        self.assertEqual(d["applicants_count"], 200)
        self.assertEqual(d["seniority_level"], "Not Applicable")
        self.assertEqual(d["employment_type"], "Full-time")
        self.assertEqual(d["industries"], "Financial Services")
        self.assertEqual(d["apply_type"], "offsite")
        self.assertFalse(d["is_closed"])
        self.assertGreater(len(d["description_text"]), 1000)
        self.assertIn("<", d["description_html"])
        self.assertNotIn("<", d["description_text"][:200])

    def test_applicants_number(self):
        self.assertEqual(load("job_detail_2.html")["applicants_count"], 71)

    def test_salary(self):
        d = load("job_detail_salary.html")
        self.assertEqual(d["salary"], "$106,900.00/yr - $147,000.00/yr")
        self.assertIn("pay", d["salary_note"].lower())

    def test_easy_apply(self):
        self.assertEqual(load("job_detail_easy_apply.html")["apply_type"], "easy_apply")

    def test_parse_applicants(self):
        self.assertIsNone(parse_applicants("Be among the first 25 applicants"))
        self.assertEqual(parse_applicants("1,234 applicants"), 1234)
        self.assertIsNone(parse_applicants(""))

    def test_unexpected_layout(self):
        with self.assertRaises(DetailParseError):
            parse_job_detail("<html><body>Sign in</body></html>")
