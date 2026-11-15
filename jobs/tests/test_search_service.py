from types import SimpleNamespace

from django.test import TestCase

from jobs.models import Company, Country, GeoRegion, Job, SearchQuery, SearchRun
from jobs.services.http_client import RateLimited
from jobs.services.search_service import SearchService


def card(job_id, company="acme"):
    return f"""<li><div class="base-search-card" data-entity-urn="urn:li:jobPosting:{job_id}">
      <h3 class="base-search-card__title">Job {job_id}</h3>
      <h4 class="base-search-card__subtitle"><a href="https://www.linkedin.com/company/{company}?trk=x">{company}</a></h4>
      <span class="job-search-card__location">Austin, TX</span><time datetime="2026-11-10">3 days ago</time>
    </div></li>"""


class FakeClient:
    """totals: {geoId: number of results}. Ids are offset per geo so regions overlap with the country only if wanted."""

    def __init__(self, totals, id_base=None, fail_after=None, flaky_empty=()):
        self.totals, self.id_base = totals, id_base or {}
        self.fail_after, self.flaky_empty = fail_after, set(flaky_empty)
        self.calls = []
        self.requests_count = self.bans_count = 0

    def get(self, path, params):
        self.calls.append(params)
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise RateLimited("999")
        geo, start = params["geoId"], params["start"]
        key = (geo, start)
        if key in self.flaky_empty:
            self.flaky_empty.discard(key)
            return SimpleNamespace(text="<!DOCTYPE html>")
        base = self.id_base.get(geo, 0)
        ids = range(base + start, base + min(start + 10, self.totals.get(geo, 0)))
        return SimpleNamespace(text="".join(card(i) for i in ids))


class SearchServiceTests(TestCase):
    def setUp(self):
        self.us = Country.objects.create(name="United States", code="US", geo_id="100")
        GeoRegion.objects.create(country=self.us, name="Texas", geo_id="1")
        GeoRegion.objects.create(country=self.us, name="Ohio", geo_id="2")
        self.query = SearchQuery.objects.create(keywords="Python Developer", country=self.us)

    def test_small_slice_with_flaky_empty_page(self):
        client = FakeClient({"100": 25}, flaky_empty=[("100", 10)])
        run = SearchService(client).run(self.query)
        self.assertEqual(run.status, SearchRun.Status.DONE)
        self.assertEqual(Job.objects.count(), 25)
        self.assertEqual(run.slices_total, 1)
        self.assertEqual(Company.objects.count(), 1)
        self.query.refresh_from_db()
        self.assertEqual(self.query.jobs_found, 25)

    def test_saturated_country_splits_to_regions_and_dedups(self):
        # Texas results overlap with the country ones (ids 990..1004)
        client = FakeClient({"100": 5000, "1": 15, "2": 7}, id_base={"1": 990, "2": 20000})
        run = SearchService(client).run(self.query)
        self.assertEqual(run.status, SearchRun.Status.DONE)
        self.assertEqual(run.slices_total, 3)
        self.assertEqual(run.pages_fetched, 100 + 2 + 1)
        self.assertEqual(Job.objects.count(), 1000 + 5 + 7)
        self.assertNotIn(1000, [c["start"] for c in client.calls])

    def test_rerun_does_not_duplicate_and_links_second_query(self):
        SearchService(FakeClient({"100": 30})).run(self.query)
        run = SearchService(FakeClient({"100": 30})).run(self.query)
        self.assertEqual(run.jobs_created, 0)
        q2 = SearchQuery.objects.create(keywords="Django", country=self.us)
        SearchService(FakeClient({"100": 30})).run(q2)
        self.assertEqual(Job.objects.count(), 30)
        self.assertEqual(Job.objects.first().search_queries.count(), 2)

    def test_resume_after_rate_limit(self):
        run = SearchService(FakeClient({"100": 55}, fail_after=3)).run(self.query)
        self.assertEqual(run.status, SearchRun.Status.INTERRUPTED)
        self.assertEqual(run.cursor["start"], 30)
        self.assertEqual(Job.objects.count(), 30)

        client = FakeClient({"100": 55})
        resumed = SearchService(client).run(self.query, resume=True)
        self.assertEqual(resumed.pk, run.pk)
        self.assertEqual(resumed.status, SearchRun.Status.DONE)
        self.assertEqual(client.calls[0]["start"], 30)
        self.assertEqual(Job.objects.count(), 55)

    def test_max_age_days_sets_window(self):
        self.query.max_age_days = 7
        self.query.save()
        client = FakeClient({"100": 5})
        SearchService(client).run(self.query)
        self.assertEqual(client.calls[0]["f_TPR"], "r604800")

    def test_company_dedup_across_url_variants_and_merge(self):
        from jobs.services.search_service import save_cards
        from datetime import date

        def c(job_id, url, name):
            from jobs.parsers.search_parser import company_slug
            return {"linkedin_job_id": job_id, "url": f"u{job_id}", "title": "T", "company_name": name,
                    "company_slug": company_slug(url), "company_url": url, "company_logo": "", "location": "",
                    "posted_date": date(2026, 11, 1), "posted_ago": "", "salary": "", "insight": ""}

        save_cards(self.query, [
            c(1, "https://www.linkedin.com/company/Acme?trk=x", "Acme"),
            c(2, "https://de.linkedin.com/company/acme", "ACME Inc."),
            c(3, "https://www.linkedin.com/company/acme-corp", "Acme"),  # same name, other page: kept apart
        ])
        self.assertEqual(sorted(Company.objects.values_list("slug", flat=True)), ["acme", "acme-corp"])
        acme, acme_corp = Company.objects.get(slug="acme"), Company.objects.get(slug="acme-corp")
        self.assertEqual(Job.objects.filter(company=acme).count(), 2)

        # acme-corp turned out to be the same LinkedIn company: new cards go to the merge target
        acme_corp.merged_into = acme
        acme_corp.save()
        save_cards(self.query, [c(4, "https://www.linkedin.com/company/acme-corp", "Acme")])
        self.assertEqual(Job.objects.get(linkedin_job_id=4).company, acme)
