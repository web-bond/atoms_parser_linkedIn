from pathlib import Path

from django.test import SimpleTestCase

from jobs.parsers.company_parser import CompanyParseError, parse_company

FIXTURES = Path(__file__).parent / "fixtures"


class CompanyParserTests(SimpleTestCase):
    def test_small_company(self):
        d = parse_company((FIXTURES / "company_full.html").read_text())
        self.assertEqual(d["name"], "Kommerce Hub")
        self.assertEqual(d["linkedin_id"], "78853259")
        self.assertEqual(d["website"], "https://khub.biz")
        self.assertEqual(d["industry"], "Software Development")
        self.assertEqual(d["company_size"], "51-200 employees")
        self.assertEqual(d["employees_count"], 35)
        self.assertEqual(d["headquarters"], "Tampa, Florida")
        self.assertEqual((d["city"], d["region"], d["postal_code"], d["country_code"]), ("Tampa", "Florida", "33619", "US"))
        self.assertEqual(d["company_type"], "Privately Held")
        self.assertEqual(d["founded"], 2020)
        self.assertEqual(d["followers"], 1668)
        self.assertTrue(d["description"].startswith("Welcome to Kommerce Hub"))
        self.assertTrue(d["logo_url"].startswith("https://media.licdn.com/"))

    def test_large_company(self):
        d = parse_company((FIXTURES / "company_large.html").read_text())
        self.assertEqual(d["name"], "CGI")
        self.assertEqual(d["employees_count"], 71539)
        self.assertEqual(d["company_size"], "10,001+ employees")
        self.assertEqual(d["followers"], 2078015)
        self.assertIsNone(d["founded"])
        self.assertIn("cloud", d["specialties"])

    def test_unexpected_layout(self):
        with self.assertRaises(CompanyParseError):
            parse_company("<html><body></body></html>")
