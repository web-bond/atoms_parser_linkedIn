"""End-to-end: Search -> stop -> resume -> Details -> stop -> restart. No duplicates, no lost progress."""
import tempfile

from django.db.models import Count
from django.test import TestCase, override_settings

from jobs.models import Company, Country, GeoRegion, Job, ProcessingStatus as S, SearchQuery, SearchRun
from jobs.services.details_service import CompanyDetailsWorker, JobDetailsWorker
from jobs.services.export_service import export
from jobs.services.http_client import RateLimited
from jobs.services.search_service import SearchService
from jobs.tests.test_details_service import DETAIL, PARSER, FakeClient as DetailsClient, company_page
from jobs.tests.test_search_service import FakeClient as SearchClient


@override_settings(PARSER=PARSER)
class RestartEndToEndTests(TestCase):
    def setUp(self):
        us = Country.objects.create(name="United States", code="US", geo_id="100")
        GeoRegion.objects.create(country=us, name="Texas", geo_id="1")
        self.query = SearchQuery.objects.create(keywords="Python Developer", country=us)

    def assert_no_duplicates(self):
        dups = Job.objects.values("linkedin_job_id").annotate(n=Count("id")).filter(n__gt=1)
        self.assertFalse(dups.exists())

    def test_full_cycle_with_interruptions(self):
        # 1. Search interrupted by a ban after 40 pages, then resumed
        totals = {"100": 3000, "1": 120}
        run = SearchService(SearchClient(totals, id_base={"1": 950}, fail_after=40)).run(self.query)
        self.assertEqual(run.status, SearchRun.Status.INTERRUPTED)
        after_stop = Job.objects.count()
        self.assertEqual(after_stop, 400)

        run = SearchService(SearchClient(totals, id_base={"1": 950})).run(self.query, resume=True)
        self.assertEqual(run.status, SearchRun.Status.DONE)
        self.assertEqual(Job.objects.count(), 1000 + 70)  # Texas ids 950..1069 overlap the country ones
        self.assert_no_duplicates()

        # 2. Search again from scratch: nothing new, nothing duplicated
        SearchService(SearchClient(totals, id_base={"1": 950})).run(self.query)
        self.assertEqual(Job.objects.count(), 1070)
        self.assert_no_duplicates()

        # 3. Job details stopped by Ctrl+C in the middle, then restarted
        jobs = list(Job.objects.order_by("id").values_list("linkedin_job_id", flat=True))
        stop_at = f"/jobs-guest/jobs/api/jobPosting/{jobs[30]}"
        with self.assertRaises(KeyboardInterrupt):
            JobDetailsWorker(client=DetailsClient(routes={stop_at: KeyboardInterrupt()}, default=DETAIL),
                             sleep=lambda s: None).run()
        done_before = Job.objects.filter(status=S.DONE).count()
        self.assertEqual(done_before, 30)
        self.assertEqual(Job.objects.filter(status=S.PROCESSING).count(), 0)

        client = DetailsClient(default=DETAIL)
        JobDetailsWorker(client=client, sleep=lambda s: None).run()
        self.assertEqual(Job.objects.filter(status=S.DONE).count(), 1070)
        self.assertEqual(client.requests_count, 1070 - 30)  # nothing fetched twice
        self.assert_no_duplicates()

        # 4. Company worker blocked: jobs, search and export are unaffected
        CompanyDetailsWorker(client=DetailsClient(default=RateLimited("999")), sleep=lambda s: None).run()
        self.assertEqual(Company.objects.filter(status=S.DEFERRED).count(), Company.objects.count())
        self.assertEqual(Job.objects.filter(status=S.DONE).count(), 1070)
        with tempfile.TemporaryDirectory() as tmp:
            (_, n), = export("csv", tmp)
        self.assertEqual(n, Job.objects.count())
