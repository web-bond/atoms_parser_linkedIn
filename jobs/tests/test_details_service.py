from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from django.test import TestCase, override_settings
from django.utils import timezone

from jobs.models import Company, Job, ProcessingStatus as S, WorkerState
from jobs.services.details_service import CompanyDetailsWorker, JobDetailsWorker
from jobs.services.http_client import FetchError, NotFound, RateLimited

FIXTURES = Path(__file__).parent / "fixtures"
DETAIL = (FIXTURES / "job_detail.html").read_text()  # Venmo, slug "venmo"
COMPANY = (FIXTURES / "company_full.html").read_text()  # LinkedIn company id 78853259

PARSER = {
    "REQUEST_DELAY_MIN": 2, "REQUEST_DELAY_MAX": 4, "COMPANY_DELAY_MIN": 6, "COMPANY_DELAY_MAX": 10,
    "TIMEOUT": 5, "BAN_BASE_PAUSE": 60, "BAN_PAUSE_SECONDS": 900, "BAN_MAX_RETRIES": 0, "NETWORK_RETRIES": 0,
    "PROXY_URL": "", "MAX_ATTEMPTS": 3, "DEFER_BASE_MINUTES": 15, "DEFER_MAX_MINUTES": 360, "FAIL_RETRY_MINUTES": 5,
    "SLOWDOWN_FACTOR": 1.5, "MAX_DELAY": 30.0, "RECOVER_AFTER": 2, "MAX_BLOCKED_IN_ROW": 3,
    "LOOP_IDLE_SECONDS": 300, "LOOP_BLOCKED_SLEEP": 1800, "PAUSE_MAX_SECONDS": 21600, "PAUSE_MAX_PROBES": 3,
    "STALE_LOCK_MINUTES": 30,
}


def company_page(path):
    """Company page with a distinct LinkedIn id per slug."""
    return COMPANY.replace("78853259", str(abs(hash(path)) % 10**8))


class FakeClient:
    """routes: {path: html | Exception | list of them (consumed in order)}; default may be a callable(path)."""

    def __init__(self, routes=None, default=None):
        self.routes, self.default, self.calls = routes or {}, default, []
        self.requests_count = self.bans_count = 0
        self.delay_min = self.delay_max = 0

    def get(self, path, params=None):
        self.calls.append(path)
        self.requests_count += 1
        result = self.routes.get(path, self.default)
        if isinstance(result, list):
            result = result.pop(0) if len(result) > 1 else result[0]
        if callable(result) and not isinstance(result, BaseException):
            result = result(path)
        if isinstance(result, RateLimited):
            self.bans_count += 1
        if isinstance(result, BaseException):
            raise result
        return SimpleNamespace(text=result)


def job(n, **kw):
    return Job.objects.create(linkedin_job_id=n, url=f"https://www.linkedin.com/jobs/view/{n}/", title=f"Job {n}", **kw)


def job_path(n):
    return f"/jobs-guest/jobs/api/jobPosting/{n}"


@override_settings(PARSER=PARSER)
class JobWorkerTests(TestCase):
    def worker(self, client=None, **kw):
        self.sleeps = []
        return JobDetailsWorker(client=client or FakeClient(default=DETAIL), sleep=self.sleeps.append, **kw)

    def test_done_and_company_linked(self):
        j = job(1, salary="$1")
        self.assertEqual(self.worker().run(), {"done": 1})
        j.refresh_from_db()
        self.assertEqual(j.status, S.DONE)
        self.assertEqual(j.title, "Senior Software Engineer - Python")
        self.assertEqual((j.employment_type, j.applicants_count), ("Full-time", 200))
        self.assertEqual(j.salary, "$1")  # kept: detail page has no salary
        self.assertEqual(j.company.slug, "venmo")
        self.assertIn("Seniority level", j.raw["criteria"])
        self.assertEqual(self.worker().run(), {})  # nothing left, restart is a no-op

    def test_company_record_shared(self):
        Company.objects.create(slug="venmo", name="Venmo")
        job(1)
        job(2)
        self.worker().run()
        self.assertEqual(Company.objects.count(), 1)
        self.assertEqual(Job.objects.filter(company__slug="venmo").count(), 2)

    def test_not_found_is_closed(self):
        j = job(1)
        self.worker(FakeClient(default=NotFound("x"))).run()
        j.refresh_from_db()
        self.assertEqual((j.status, j.is_closed), (S.CLOSED, True))

    def test_rate_limit_defers_without_spending_attempt(self):
        job(1)
        job(2)
        w = self.worker(FakeClient(routes={job_path(1): RateLimited("999")}, default=DETAIL))
        stats = w.run()
        self.assertEqual(stats, {"deferred": 1, "done": 1})
        j = Job.objects.get(linkedin_job_id=1)
        self.assertEqual((j.status, j.attempts, j.blocked_count), (S.DEFERRED, 0, 1))
        self.assertAlmostEqual((j.next_attempt_at - timezone.now()).total_seconds(), 15 * 60, delta=5)
        self.assertEqual(self.sleeps, [60])  # cooldown
        self.assertEqual(w.client.delay_min, 3.0)  # slowed down x1.5 after the block
        # not due yet -> skipped by the next run
        self.assertEqual(self.worker().run(), {})

    def test_deferred_record_processed_when_due(self):
        job(1, status=S.DEFERRED, blocked_count=1, next_attempt_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.worker().run(), {"done": 1})

    def test_defer_backoff_grows(self):
        j = job(1, status=S.DEFERRED, blocked_count=2, next_attempt_at=timezone.now())
        self.worker(FakeClient(default=RateLimited("999"))).run()
        j.refresh_from_db()
        self.assertEqual(j.blocked_count, 3)
        self.assertAlmostEqual((j.next_attempt_at - timezone.now()).total_seconds(), 60 * 60, delta=5)

    def test_blocks_in_row_stop_and_release(self):
        for i in range(1, 6):
            job(i)
        w = self.worker(FakeClient(default=RateLimited("999")), batch_size=10)
        stats = w.run()
        self.assertTrue(stats["stopped"].startswith("paused until"))
        st = dict(Job.objects.values_list("linkedin_job_id", "status"))
        self.assertEqual([st[i] for i in range(1, 6)], [S.DEFERRED] * 3 + [S.NEW] * 2)
        self.assertEqual(self.sleeps, [60, 120])  # 3rd block: stop at once, no cooldown

    def test_pacer_recovers_but_never_below_base(self):
        for i in range(1, 6):
            job(i)
        client = FakeClient(routes={job_path(1): RateLimited("999")}, default=DETAIL)
        w = self.worker(client)
        w.run()
        # 1 block (x1.5), then 4 successes -> two recoveries (/1.25 each), floored at 1.0
        self.assertEqual(w.pacer.multiplier, 1.0)
        self.assertEqual((client.delay_min, client.delay_max), (2, 4))

    def test_failure_backoff_and_attempt_limit(self):
        j = job(1)
        self.worker(FakeClient(default=FetchError("HTTP 500"))).run()
        j.refresh_from_db()
        self.assertEqual((j.status, j.attempts), (S.FAILED, 1))
        self.assertGreater(j.next_attempt_at, timezone.now())
        # make it due and exhaust attempts
        for _ in range(5):
            Job.objects.filter(pk=j.pk).update(next_attempt_at=timezone.now())
            self.worker(FakeClient(default=FetchError("HTTP 500"))).run()
        j.refresh_from_db()
        self.assertEqual(j.attempts, 3)
        w = self.worker()
        self.assertEqual(w.retry_failed(), 1)
        self.assertEqual(w.run(), {"done": 1})

    def test_unexpected_error_does_not_stop(self):
        job(1)
        job(2)
        stats = self.worker(FakeClient(routes={job_path(1): ValueError("weird")}, default=DETAIL)).run()
        self.assertEqual(stats, {"failed": 1, "done": 1})

    def test_interrupt_returns_records_to_queue(self):
        for i in range(1, 4):
            job(i)
        client = FakeClient(routes={job_path(2): KeyboardInterrupt()}, default=DETAIL)
        with self.assertRaises(KeyboardInterrupt):
            self.worker(client).run()
        st = dict(Job.objects.values_list("linkedin_job_id", "status"))
        self.assertEqual([st[i] for i in range(1, 4)], [S.DONE, S.NEW, S.NEW])

    def test_interrupt_during_cooldown_returns_records(self):
        for i in range(1, 4):
            job(i)
        w = self.worker(FakeClient(routes={job_path(1): RateLimited("999")}, default=DETAIL))

        def interrupted_sleep(seconds):
            raise KeyboardInterrupt
        w.pacer._sleep = interrupted_sleep
        with self.assertRaises(KeyboardInterrupt):
            w.run()
        st = dict(Job.objects.values_list("linkedin_job_id", "status"))
        self.assertEqual([st[i] for i in range(1, 4)], [S.DEFERRED, S.NEW, S.NEW])

    def test_stale_processing_reset(self):
        job(1, status=S.PROCESSING, locked_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.worker().run(), {"done": 1})

    def test_limit(self):
        for i in range(1, 6):
            job(i)
        self.assertEqual(self.worker().run(limit=2), {"done": 2})


@override_settings(PARSER=PARSER)
class CompanyWorkerTests(TestCase):
    def worker(self, client, **kw):
        self.sleeps = []
        return CompanyDetailsWorker(client=client, sleep=self.sleeps.append, **kw)

    def test_done_and_skip_without_page(self):
        Company.objects.create(slug="kommercehubofficial", name="KH")
        Company.objects.create(slug=None, name="No page")
        self.assertEqual(self.worker(FakeClient(default=company_page)).run(), {"done": 1})
        c = Company.objects.get(slug="kommercehubofficial")
        self.assertEqual((c.status, c.name, c.founded, c.followers), (S.DONE, "Kommerce Hub", 2020, 1668))
        self.assertEqual(c.raw["@type"], "Organization")

    def test_company_delay_is_slower(self):
        w = self.worker(FakeClient(default=company_page))
        self.assertEqual((w.client.delay_min, w.client.delay_max), (6, 10))

    def test_priority_by_jobs_count(self):
        small = Company.objects.create(slug="small", name="S")
        big = Company.objects.create(slug="big", name="B")
        job(1, company=small)
        for i in range(2, 5):
            job(i, company=big)
        client = FakeClient(default=company_page)
        self.worker(client).run()
        self.assertEqual(client.calls, ["/company/big", "/company/small"])
        self.assertEqual(Company.objects.get(slug="big").priority, 3)

    def test_blocked_company_deferred_others_continue(self):
        for slug in ("a", "b", "c"):
            Company.objects.create(slug=slug, name=slug)
        client = FakeClient(routes={"/company/b": RateLimited("999")}, default=company_page)
        stats = self.worker(client).run()
        self.assertEqual(stats, {"done": 2, "deferred": 1})
        self.assertEqual(Company.objects.get(slug="b").status, S.DEFERRED)

    def test_same_linkedin_id_merged(self):
        old = Company.objects.create(slug="old-name", name="Old")
        new = Company.objects.create(slug="new-name", name="New")
        job(1, company=old)
        job(2, company=new)
        job(3, company=new)
        stats = self.worker(FakeClient(default=COMPANY)).run()  # both pages report the same LinkedIn id
        self.assertEqual(stats, {"done": 1, "merged": 1})
        old.refresh_from_db()
        self.assertEqual((old.merged_into, old.status), (new, S.CLOSED))
        self.assertEqual(Job.objects.filter(company=new).count(), 3)


@override_settings(PARSER=PARSER)
class CircuitBreakerTests(TestCase):
    """Persistent 999 on company pages: pause, single probes, give up. Never more requests than the limits allow."""

    def setUp(self):
        for i in range(20):
            Company.objects.create(slug=f"c{i}", name=f"C{i}")
        self.sleeps = []

    def worker(self, client, **kw):
        return CompanyDetailsWorker(client=client, sleep=self.sleeps.append, **kw)

    def state(self):
        return WorkerState.objects.get(name="company_details")

    def test_loop_gives_up_with_bounded_requests(self):
        client = FakeClient(default=RateLimited("999"))
        stats = self.worker(client, loop=True).run()
        # 3 blocks in a row, then 3 single probes after pauses of 30m, 1h, 2h, then stop
        self.assertEqual(client.requests_count, 3 + 3)
        self.assertEqual([s for s in self.sleeps if s >= 1800], [1800, 3600, 7200])
        self.assertEqual(stats["stopped"], "rate limited, gave up")
        st = self.state()
        self.assertEqual(st.state, WorkerState.State.STOPPED)
        self.assertEqual(st.stats["rate_limited_999"], 6)
        self.assertEqual(Company.objects.filter(status=S.DEFERRED).count(), 6)
        self.assertEqual(Company.objects.filter(status=S.PROCESSING).count(), 0)

    def test_probe_success_resumes_normal_work(self):
        blocked = [RateLimited("999")] * 3
        client = FakeClient(default=company_page)
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] <= 3:
                raise blocked[calls["n"] - 1]
            return company_page(path)
        client.default = flaky
        stats = self.worker(client, loop=False, batch_size=5).run()
        # without --loop: stop after 3 blocks, worker paused
        self.assertTrue(stats["stopped"].startswith("paused until"))
        self.assertEqual(self.state().state, WorkerState.State.PAUSED)

        # restart before the pause ends: no requests at all
        client2 = FakeClient(default=company_page)
        self.assertTrue(self.worker(client2).run()["stopped"].startswith("paused until"))
        self.assertEqual(client2.requests_count, 0)

        # pause is over: the first request is a single probe, then normal batches
        WorkerState.objects.filter(name="company_details").update(paused_until=timezone.now() - timedelta(seconds=1))
        client3 = FakeClient(default=company_page)
        stats = self.worker(client3, batch_size=5).run()
        self.assertEqual(stats["done"], 17)
        st = self.state()
        self.assertEqual((st.state, st.pause_level, st.paused_until), (WorkerState.State.IDLE, 0, None))

    def test_loop_waits_for_pause_with_pid_recorded(self):
        WorkerState.objects.create(name="company_details", state=WorkerState.State.PAUSED,
                                   paused_until=timezone.now() + timedelta(hours=1))
        pids = []
        w = CompanyDetailsWorker(client=FakeClient(default=company_page), loop=False,
                                 sleep=lambda s: pids.append(self.state().pid))
        w.loop = True
        w.run(limit=1)
        self.assertTrue(pids and pids[0])  # pid stored before the first (pause) sleep
        self.assertEqual(self.state().pid, None)  # cleared on exit

    def test_force_ignores_pause(self):
        WorkerState.objects.create(name="company_details", state=WorkerState.State.PAUSED,
                                   paused_until=timezone.now() + timedelta(hours=1))
        client = FakeClient(default=company_page)
        self.assertEqual(self.worker(client).run(force=True)["done"], 20)

    def test_report_contains_queue_summary(self):
        Company.objects.filter(slug="c0").update(status=S.DEFERRED, next_attempt_at=timezone.now() + timedelta(hours=1))
        Company.objects.filter(slug="c1").update(status=S.FAILED, attempts=3)
        w = self.worker(FakeClient(default=company_page))
        w.run(limit=5)
        q = w.report()["queue"]
        self.assertEqual((q["total"], q["done"], q["deferred_waiting"], q["failed_final"], q["pending_now"]),
                         (20, 5, 1, 1, 13))


@override_settings(PARSER=PARSER)
class IndependenceTests(TestCase):
    """Search and job details keep working while the company worker is paused or stopped."""

    def test_jobs_and_search_ignore_company_pause(self):
        from jobs.models import Country, SearchQuery
        from jobs.services.search_service import SearchService
        from jobs.tests.test_search_service import FakeClient as SearchClient

        WorkerState.objects.create(name="company_details", state=WorkerState.State.STOPPED,
                                   paused_until=timezone.now() + timedelta(hours=6), reason="rate limited")
        us = Country.objects.create(name="United States", code="US", geo_id="100")
        query = SearchQuery.objects.create(keywords="Python", country=us, split_by_regions=False)
        run = SearchService(SearchClient({"100": 15})).run(query)
        self.assertEqual((run.status, Job.objects.count()), ("done", 15))

        stats = JobDetailsWorker(client=FakeClient(default=DETAIL), sleep=lambda s: None).run()
        self.assertEqual(stats, {"done": 15})
        self.assertEqual(WorkerState.objects.get(name="job_details").state, WorkerState.State.IDLE)
