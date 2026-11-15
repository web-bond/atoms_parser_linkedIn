import csv
import tempfile
from datetime import date

from django.test import TestCase
from openpyxl import load_workbook

from jobs.models import Company, Country, Job, ProcessingStatus as S, SearchQuery
from jobs.services.export_service import HEADERS, export


class ExportTests(TestCase):
    def setUp(self):
        us = Country.objects.create(name="United States", code="US", geo_id="100")
        q = SearchQuery.objects.create(keywords="Python Developer", country=us)
        done_co = Company.objects.create(
            slug="acme", name="Acme", status=S.DONE, website="https://acme.io", employees_count=120, founded=2001,
            industry="Software", followers=5000,
        )
        new_co = Company.objects.create(slug="beta", name="Beta", logo_url="https://media.licdn.com/beta.png")
        jobs = [
            Job.objects.create(linkedin_job_id=1, url="u1", title="Full", company=done_co, company_name="Acme",
                               status=S.DONE, employment_type="Full-time", description_text="Line1\nLine2\x0b",
                               posted_date=date(2026, 11, 10), applicants_count=50),
            Job.objects.create(linkedin_job_id=2, url="u2", title="Company pending", company=new_co,
                               company_name="Beta", status=S.DONE),
            Job.objects.create(linkedin_job_id=3, url="u3", title="Nothing yet", company_name="NoPage Ltd"),
        ]
        for j in jobs:
            j.search_queries.add(q)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_csv_with_partial_company_data(self):
        (path, n), = export("csv", self.tmp.name)
        self.assertEqual(n, 3)
        with open(path, encoding="utf-8-sig") as f:
            data = list(csv.DictReader(f))
        self.assertEqual(list(data[0].keys()), HEADERS)
        full, pending, bare = data
        self.assertEqual((full["company_website"], full["company_employees_count"], full["company_status"]),
                         ("https://acme.io", "120", "done"))
        self.assertEqual(full["posted_date"], "2026-11-10")
        self.assertEqual(full["search_queries"], "Python Developer / United States")
        # company not processed yet: what Search knows is there, the rest is empty
        self.assertEqual((pending["company_title"], pending["company_logo_url"]), ("Beta", "https://media.licdn.com/beta.png"))
        self.assertEqual((pending["company_website"], pending["company_employees_count"], pending["company_status"]),
                         ("", "", "new"))
        # job without company page and without details
        self.assertEqual((bare["company_name"], bare["company_status"], bare["job_status"], bare["employment_type"]),
                         ("NoPage Ltd", "", "new", ""))

    def test_xlsx_and_filters(self):
        results = export("both", self.tmp.name)
        self.assertEqual([n for _, n in results], [3, 3])
        xlsx = next(p for p, _ in results if p.suffix == ".xlsx")
        ws = load_workbook(xlsx, read_only=True)["jobs"]
        rows = list(ws.values)
        self.assertEqual(list(rows[0]), HEADERS)
        self.assertEqual(len(rows), 4)
        desc = rows[1][HEADERS.index("description")]
        self.assertEqual(desc, "Line1\nLine2")  # illegal control chars stripped
        self.assertIsNone(rows[3][HEADERS.index("company_website")])

        (_, n), = export("csv", self.tmp.name, statuses=["done"])
        self.assertEqual(n, 2)
