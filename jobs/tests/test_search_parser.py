from datetime import date
from pathlib import Path

from django.test import SimpleTestCase

from jobs.parsers.search_parser import company_slug, parse_search_page

FIXTURES = Path(__file__).parent / "fixtures"


class SearchParserTests(SimpleTestCase):
    def test_page(self):
        jobs = parse_search_page((FIXTURES / "search_page.html").read_text())
        self.assertEqual(len(jobs), 10)
        first = jobs[0]
        self.assertEqual(first["linkedin_job_id"], 4465604021)
        self.assertEqual(first["url"], "https://www.linkedin.com/jobs/view/4465604021/")
        self.assertEqual(first["title"], "Senior Software Engineer - Python")
        self.assertEqual(first["company_name"], "Venmo")
        self.assertEqual(first["company_slug"], "venmo")
        self.assertEqual(first["location"], "San Jose, CA")
        self.assertEqual(first["posted_date"], date(2026, 11, 13))
        self.assertTrue(first["company_logo"].startswith("https://media.licdn.com/"))
        self.assertEqual(jobs[1]["insight"], "Actively Hiring")
        self.assertTrue(all(j["title"] and j["company_name"] for j in jobs))

    def test_empty_page(self):
        self.assertEqual(parse_search_page((FIXTURES / "search_empty.html").read_text()), [])

    def test_anchor_card_fallback(self):
        html = """<li><a class="base-card" href="https://www.linkedin.com/jobs/view/python-dev-at-acme-123456?trk=x">
        <h3 class="base-search-card__title">Python Dev</h3>
        <h4 class="base-search-card__subtitle">Acme</h4></a></li>"""
        jobs = parse_search_page(html)
        self.assertEqual(jobs[0]["linkedin_job_id"], 123456)
        self.assertEqual(jobs[0]["company_slug"], "")

    def test_company_slug(self):
        self.assertEqual(company_slug("https://ca.linkedin.com/company/cgi?trk=1"), "cgi")
        self.assertEqual(company_slug("https://www.linkedin.com/company/l%27oreal"), "l'oreal")
        self.assertEqual(company_slug(""), "")

    def test_company_slug_variants_normalized(self):
        variants = [
            "https://www.linkedin.com/company/Venmo?trk=public_jobs",
            "https://ca.linkedin.com/company/venmo/",
            "https://linkedin.com/company/VENMO/jobs",
            "https://www.linkedin.com/company/venmo#about",
        ]
        self.assertEqual({company_slug(u) for u in variants}, {"venmo"})
