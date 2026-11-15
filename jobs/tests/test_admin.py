from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from jobs.models import Company, Country, Job, ProcessingStatus as S, SearchQuery, SearchRun, WorkerState


class AdminTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.client.force_login(self.user)
        us = Country.objects.create(name="United States", code="US", geo_id="100")
        self.query = SearchQuery.objects.create(keywords="Python Developer", country=us)
        SearchRun.objects.create(query=self.query, status="done", slices_total=3, slices_done=3, pages_fetched=12)
        self.company = Company.objects.create(slug="acme", name="Acme", status=S.DONE, employees_count=10, priority=1)
        self.job = Job.objects.create(linkedin_job_id=1, url="https://www.linkedin.com/jobs/view/1/", title="Dev",
                                      company=self.company, company_name="Acme", status=S.DONE,
                                      description_text="<script>x</script>")
        self.job.search_queries.add(self.query)
        WorkerState.objects.create(name="company_details", state="paused", reason="rate limited",
                                   stats={"queue": {"done": 1, "pending_now": 0}, "rate_limited_999": 5})

    def test_dashboard(self):
        r = self.client.get(reverse("admin:index"))
        self.assertEqual(r.status_code, 200)
        # menu: only the two sections from the task, other pages are linked from them
        names = [m["object_name"] for app in r.context["app_list"] for m in app["models"]]
        self.assertEqual(names, ["SearchQuery", "Job"])
        self.assertContains(r, reverse("admin:jobs_company_changelist"))
        for text in ("Collection status", "Jobs collected", "Company details", "paused", "Recent search runs"):
            self.assertContains(r, text)

    def test_changelists_and_change_pages(self):
        for model in ("searchquery", "searchrun", "job", "company", "workerstate", "country"):
            r = self.client.get(reverse(f"admin:jobs_{model}_changelist"))
            self.assertEqual(r.status_code, 200, model)
        r = self.client.get(reverse("admin:jobs_job_change", args=[self.job.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "<script>x</script>")  # description is escaped
        self.assertEqual(self.client.get(reverse("admin:jobs_company_change", args=[self.company.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:jobs_searchquery_change", args=[self.query.pk])).status_code, 200)

    def test_job_filters_and_search(self):
        url = reverse("admin:jobs_job_changelist")
        for params in ({"status__exact": "done"}, {"company__status__exact": "new"}, {"q": "Acme"},
                       {"search_queries__id__exact": self.query.pk}):
            self.assertEqual(self.client.get(url, params).status_code, 200, params)

    def test_export_view(self):
        for fmt, ctype in (("xlsx", "spreadsheetml"), ("csv", "text/csv")):
            r = self.client.get(reverse("admin:jobs_export", args=[fmt]))
            self.assertEqual(r.status_code, 200)
            self.assertIn(ctype, r["Content-Type"])
            body = b"".join(r.streaming_content)
            self.assertGreater(len(body), 100)

    def test_job_actions(self):
        url = reverse("admin:jobs_job_changelist")
        r = self.client.post(url, {"action": "export_csv", "_selected_action": [self.job.pk]})
        self.assertIn("text/csv", r["Content-Type"])
        self.client.post(url, {"action": "retry_now", "_selected_action": [self.job.pk]})
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, S.NEW)

    @mock.patch("jobs.admin.start_command", return_value=(4242, Path("logs/run_search.log")))
    def test_run_search_action(self, start):
        self.client.post(reverse("admin:jobs_searchquery_changelist"),
                         {"action": "run_search", "_selected_action": [self.query.pk]})
        start.assert_called_once_with("run_search", "--query-id", self.query.pk)

    @mock.patch("jobs.admin_site.start_command", return_value=(4242, Path("logs/x.log")))
    def test_worker_start_and_stop(self, start):
        r = self.client.post(reverse("admin:jobs_worker", args=["job_details", "start"]))
        self.assertEqual(r.status_code, 302)
        start.assert_called_once_with("run_job_details", "--loop")
        with mock.patch("jobs.admin_site.stop_process") as stop, mock.patch("jobs.admin_site.pid_alive", return_value=True):
            WorkerState.objects.filter(name="job_details").update(pid=4242)
            self.client.post(reverse("admin:jobs_worker", args=["job_details", "stop"]))
            stop.assert_called_once_with(4242)
        # GET does nothing
        self.client.get(reverse("admin:jobs_worker", args=["job_details", "start"]))
        self.assertEqual(start.call_count, 1)

    def test_login_page_renders(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 200)
