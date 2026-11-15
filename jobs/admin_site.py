import tempfile
from pathlib import Path

from django.contrib import admin, messages
from django.db.models import Count
from django.http import FileResponse, HttpResponseRedirect
from django.urls import path, reverse
from django.utils import timezone

from jobs.models import Company, Job, ProcessingStatus as S, SearchQuery, SearchRun, WorkerState
from jobs.services.export_service import jobs_queryset, write_csv, write_xlsx
from jobs.services.launcher import start_command, stop_process
from jobs.services.search_service import pid_alive

WORKERS = [
    ("job_details", "Job details", "run_job_details"),
    ("company_details", "Company details", "run_company_details"),
]
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATUS_ORDER =[S.DONE, S.CLOSED, S.PROCESSING, S.NEW, S.DEFERRED, S.FAILED]


def status_breakdown(model, qs=None):
    qs = qs if qs is not None else model.objects.all()
    counts = dict(qs.values_list("status").annotate(n=Count("id")))
    total = sum(counts.values()) or 1
    return [
        {"status": s.value, "label": s.label, "count": counts.get(s.value, 0),
         "pct": round(counts.get(s.value, 0) * 100 / total, 1)}
        for s in STATUS_ORDER
    ]


def pct(part, total):
    return round(part * 100 / total) if total else 0


def send_export(queryset, fmt):
    """Build an export file and stream it to the browser."""
    tmp = Path(tempfile.mkdtemp())
    name = f"linkedin_jobs_{timezone.localtime():%Y%m%d_%H%M%S}.{fmt}"
    (write_csv if fmt == "csv" else write_xlsx)(tmp / name, queryset)
    # Explicit type: slim Docker images have no system mime.types, so .xlsx would not be guessed
    content_type = "text/csv" if fmt == "csv" else XLSX_MIME
    return FileResponse(open(tmp / name, "rb"), as_attachment=True, filename=name, content_type=content_type)


class ParserAdminSite(admin.AdminSite):
    site_header = "LinkedIn Jobs Parser"
    site_title = "LinkedIn Jobs Parser"
    index_title = "Overview"

    # Menu shows the two sections required by the task; other pages stay reachable by links
    MENU_MODELS = ["SearchQuery", "Job"]

    def get_app_list(self, request, app_label=None):
        apps = []
        for app in super().get_app_list(request, app_label):
            models = [m for m in app["models"] if m["object_name"] in self.MENU_MODELS]
            if models:
                models.sort(key=lambda m: self.MENU_MODELS.index(m["object_name"]))
                apps.append({**app, "models": models})
        return apps

    def get_urls(self):
        return [
            path("export/<str:fmt>/", self.admin_view(self.export_view), name="jobs_export"),
            path("workers/<str:name>/<str:action>/", self.admin_view(self.worker_view), name="jobs_worker"),
            *super().get_urls(),
        ]

    def worker_view(self, request, name, action):
        commands = {n: c for n, _, c in WORKERS}
        if request.method != "POST" or name not in commands or action not in ("start", "stop"):
            return HttpResponseRedirect(reverse("admin:index"))
        state, _ = WorkerState.objects.get_or_create(name=name)
        alive = state.pid and pid_alive(state.pid)
        if action == "start":
            if alive:
                messages.warning(request, f"{name} is already running (pid {state.pid})")
            else:
                pid, log = start_command(commands[name], "--loop")
                messages.success(request, f"{name} started in --loop mode (pid {pid}, log {log.name})")
        else:
            ok = alive and stop_process(state.pid)
            messages.info(request, f"{name}: {'stop signal sent, progress is kept' if ok else 'not running'}")
        return HttpResponseRedirect(reverse("admin:index"))

    def export_view(self, request, fmt):
        fmt = "csv" if fmt == "csv" else "xlsx"
        return send_export(jobs_queryset(request.GET.get("query")), fmt)

    def index(self, request, extra_context=None):
        jobs_total = Job.objects.count()
        companies = Company.objects.exclude(slug__isnull=True).filter(merged_into__isnull=True)
        jobs_done = Job.objects.filter(status__in=[S.DONE, S.CLOSED]).count()
        jobs_with_company = Job.objects.filter(company__status=S.DONE).count()
        companies_done = companies.filter(status=S.DONE).count()

        states = {w.name: w for w in WorkerState.objects.all()}
        workers = []
        for name, title, command in WORKERS:
            st = states.get(name)
            alive = bool(st and st.pid and pid_alive(st.pid))
            workers.append({
                "title": title, "command": command, "state": st,
                "status": (st.state if st else "idle") if (alive or not st or st.state != "running") else "stopped",
                "alive": alive, "queue": (st.stats or {}).get("queue", {}) if st else {},
                "rate_limited": (st.stats or {}).get("rate_limited_999", 0) if st else 0,
            })

        context = {
            "kpi": [
                {"label": "Jobs collected", "value": jobs_total, "note": f"{SearchQuery.objects.count()} search queries"},
                {"label": "Job details", "value": f"{pct(jobs_done, jobs_total)}%", "note": f"{jobs_done} of {jobs_total}"},
                {"label": "Jobs with company data", "value": f"{pct(jobs_with_company, jobs_total)}%",
                 "note": f"{jobs_with_company} jobs"},
                {"label": "Companies enriched", "value": f"{pct(companies_done, companies.count())}%",
                 "note": f"{companies_done} of {companies.count()}"},
            ],
            "job_statuses": status_breakdown(Job),
            "company_statuses": status_breakdown(Company, companies),
            "workers": workers,
            "runs": SearchRun.objects.select_related("query__country")[:6],
            "now": timezone.now(),
        }
        context.update(extra_context or {})
        return super().index(request, context)
