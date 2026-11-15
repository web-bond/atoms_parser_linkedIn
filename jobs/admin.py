from django.contrib import admin, messages
from django.db.models import Count
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from jobs.admin_site import send_export
from jobs.models import Company, Country, GeoRegion, Job, ProcessingStatus as S, SearchQuery, SearchRun, WorkerState
from jobs.services.launcher import start_command, stop_process
from jobs.services.search_service import pid_alive


def pill(value, label=None):
    if not value:
        return format_html('<span class="pill pill--none">-</span>')
    return format_html('<span class="pill pill--{}">{}</span>', value, label or value)


def mono(value):
    return format_html('<span class="mono">{}</span>', "-" if value in (None, "") else value)


def ago(dt):
    if not dt:
        return "-"
    seconds = int((timezone.now() - dt).total_seconds())
    if seconds < 0:
        return f"in {(-seconds) // 60} min"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if seconds >= size:
            return f"{seconds // size} {unit} ago"
    return "just now"


# --- Geo ---

class GeoRegionInline(admin.TabularInline):
    model = GeoRegion
    extra = 0


@admin.register(Country)
class CountryAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "geo", "regions_count", "queries_count"]
    search_fields = ["name", "code"]
    inlines = [GeoRegionInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            n_regions=Count("regions", distinct=True), n_queries=Count("search_queries", distinct=True))

    @admin.display(description="geoId")
    def geo(self, obj):
        return mono(obj.geo_id)

    @admin.display(description="Regions", ordering="n_regions")
    def regions_count(self, obj):
        return mono(obj.n_regions)

    @admin.display(description="Queries", ordering="n_queries")
    def queries_count(self, obj):
        return mono(obj.n_queries)


# --- Search ---

class SearchRunInline(admin.TabularInline):
    model = SearchRun
    extra = 0
    max_num = 0
    can_delete = False
    fields = ["status_pill", "started_at", "finished_at", "slices", "pages_fetched", "jobs_seen", "jobs_created",
              "errors_count"]
    readonly_fields = fields
    ordering = ["-started_at"]
    show_change_link = True

    @admin.display(description="Status")
    def status_pill(self, obj):
        return pill(obj.status)

    @admin.display(description="Slices")
    def slices(self, obj):
        return f"{obj.slices_done}/{obj.slices_total}"


@admin.register(SearchQuery)
class SearchQueryAdmin(admin.ModelAdmin):
    list_display = ["keywords", "country", "is_active", "split_by_regions", "age_limit", "jobs", "last_run",
                    "last_run_at"]
    list_editable = ["is_active"]
    list_filter = ["is_active", "country"]
    search_fields = ["keywords"]
    autocomplete_fields = ["country"]
    readonly_fields = ["jobs_found", "last_run_at", "created_at", "updated_at"]
    inlines = [SearchRunInline]
    actions = ["run_search", "resume_search"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("country").prefetch_related("runs")

    @admin.display(description="Posted within")
    def age_limit(self, obj):
        return f"{obj.max_age_days} d" if obj.max_age_days else "any time"

    @admin.display(description="Jobs", ordering="jobs_found")
    def jobs(self, obj):
        return mono(obj.jobs_found)

    @admin.display(description="Last run")
    def last_run(self, obj):
        run = obj.runs.all()[:1]
        return pill(run[0].status) if run else pill(None)

    def _start(self, request, queryset, resume):
        for query in queryset:
            args = ["--query-id", query.pk] + (["--resume"] if resume else [])
            pid, log = start_command("run_search", *args)
            self.message_user(request, f"Search started for «{query}» (pid {pid}, log {log.name})", messages.SUCCESS)

    @admin.action(description="Run search (background)")
    def run_search(self, request, queryset):
        self._start(request, queryset, resume=False)

    @admin.action(description="Resume last interrupted search")
    def resume_search(self, request, queryset):
        self._start(request, queryset, resume=True)


@admin.register(SearchRun)
class SearchRunAdmin(admin.ModelAdmin):
    list_display = ["id", "query", "status_pill", "progress", "pages_fetched", "jobs_seen", "jobs_created",
                    "errors_count", "started_at", "duration"]
    list_filter = ["status", "query"]
    actions = ["stop_run"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("query__country")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Status", ordering="status")
    def status_pill(self, obj):
        alive = obj.status == SearchRun.Status.RUNNING and pid_alive(obj.pid)
        return pill(obj.status, f"{obj.status}{'' if alive or obj.status != 'running' else ' (no process)'}")

    @admin.display(description="Slices")
    def progress(self, obj):
        width = round(obj.slices_done * 100 / obj.slices_total) if obj.slices_total else 0
        return format_html('<span class="meter"><span style="width:{}%"></span></span> <span class="mono">{}/{}</span>',
                           width, obj.slices_done, obj.slices_total)

    @admin.display(description="Duration")
    def duration(self, obj):
        end = obj.finished_at or timezone.now()
        minutes = int((end - obj.started_at).total_seconds() // 60)
        return mono(f"{minutes // 60}h {minutes % 60:02d}m")

    @admin.action(description="Stop selected runs (progress is kept)")
    def stop_run(self, request, queryset):
        for run in queryset.filter(status=SearchRun.Status.RUNNING):
            ok = stop_process(run.pid)
            self.message_user(request, f"Run #{run.pk}: {'stop signal sent' if ok else 'process not found'}")


# --- Jobs & companies ---

@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ["title", "company_link", "location", "posted_date", "salary", "job_status", "company_status",
                    "seniority_level", "employment_type"]
    list_filter = ["status", "search_queries", "search_queries__country", "company__status", "seniority_level",
                   "employment_type", "apply_type", "is_closed"]
    search_fields = ["title", "company_name", "location", "=linkedin_job_id"]
    date_hierarchy = "posted_date"
    list_select_related = ["company"]
    list_per_page = 50
    actions = ["retry_now", "export_xlsx", "export_csv"]
    readonly_fields = [
        "linkedin_job_id", "open_on_linkedin", "title", "company", "company_name", "location", "posted_date",
        "posted_ago", "salary", "insight", "seniority_level", "employment_type", "job_function", "industries",
        "applicants", "applicants_count", "apply_type", "is_closed", "description", "queries", "status",
        "attempts", "blocked_count", "next_attempt_at", "last_error", "locked_at", "details_fetched_at",
        "created_at", "updated_at", "raw",
    ]
    fieldsets = [
        (None, {"fields": ["title", "company", "company_name", "location", "open_on_linkedin", "linkedin_job_id"]}),
        ("Job", {"fields": ["posted_date", "posted_ago", "salary", "insight", "seniority_level", "employment_type",
                            "job_function", "industries", "applicants", "applicants_count", "apply_type", "is_closed",
                            "queries"]}),
        ("Description", {"fields": ["description"]}),
        ("Processing", {"fields": ["status", "attempts", "blocked_count", "next_attempt_at", "last_error",
                                   "locked_at", "details_fetched_at", "created_at", "updated_at"]}),
        ("Raw data", {"classes": ["collapse"], "fields": ["raw"]}),
    ]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Company", ordering="company_name")
    def company_link(self, obj):
        if obj.company_id:
            return format_html('<a href="../company/{}/change/">{}</a>', obj.company_id, obj.company_name)
        return obj.company_name

    @admin.display(description="Details", ordering="status")
    def job_status(self, obj):
        return pill(obj.status)

    @admin.display(description="Company data", ordering="company__status")
    def company_status(self, obj):
        return pill(obj.company.status if obj.company else None)

    @admin.display(description="LinkedIn")
    def open_on_linkedin(self, obj):
        return format_html('<a href="{}" target="_blank" rel="noopener">{} ↗</a>', obj.url, obj.url)

    @admin.display(description="Description")
    def description(self, obj):
        # Plain text only: LinkedIn HTML is not rendered in the admin
        return format_html('<div class="job-description">{}</div>', obj.description_text or "-")

    @admin.display(description="Search queries")
    def queries(self, obj):
        return format_html_join(", ", "{}", ((str(q),) for q in obj.search_queries.all())) or "-"

    @admin.action(description="Retry details now")
    def retry_now(self, request, queryset):
        n = queryset.exclude(status=S.PROCESSING).update(status=S.NEW, attempts=0, next_attempt_at=None)
        self.message_user(request, f"{n} jobs queued for details")

    @admin.action(description="Export selected to XLSX")
    def export_xlsx(self, request, queryset):
        return send_export(queryset.select_related("company").prefetch_related("search_queries__country"), "xlsx")

    @admin.action(description="Export selected to CSV")
    def export_csv(self, request, queryset):
        return send_export(queryset.select_related("company").prefetch_related("search_queries__country"), "csv")


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ["name", "slug_link", "industry", "company_size", "employees", "jobs", "status_pill",
                    "next_try", "blocked_count"]
    list_filter = ["status", "company_type"]
    search_fields = ["name", "slug", "=linkedin_id", "website"]
    ordering = ["-priority", "name"]
    list_per_page = 50
    actions = ["retry_now"]
    readonly_fields = [
        "slug", "linkedin_id", "linkedin_url", "merged_into", "name", "website", "industry", "company_size",
        "employees_count", "headquarters", "street", "city", "region", "postal_code", "country_code", "company_type",
        "founded", "specialties", "slogan", "description", "followers", "logo", "priority", "status", "attempts",
        "blocked_count", "next_attempt_at", "last_error", "locked_at", "fetched_at", "created_at", "updated_at", "raw",
    ]
    fieldsets = [
        (None, {"fields": ["name", "logo", "slug", "linkedin_url", "linkedin_id", "merged_into", "website"]}),
        ("Profile", {"fields": ["industry", "company_type", "company_size", "employees_count", "followers", "founded",
                                "headquarters", "street", "city", "region", "postal_code", "country_code",
                                "specialties", "slogan", "description"]}),
        ("Processing", {"fields": ["priority", "status", "attempts", "blocked_count", "next_attempt_at", "last_error",
                                   "locked_at", "fetched_at", "created_at", "updated_at"]}),
        ("Raw JSON-LD", {"classes": ["collapse"], "fields": ["raw"]}),
    ]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Slug", ordering="slug")
    def slug_link(self, obj):
        if not obj.slug:
            return "-"
        return format_html('<a class="mono" href="{}" target="_blank" rel="noopener">{}</a>',
                           obj.linkedin_url or f"https://www.linkedin.com/company/{obj.slug}/", obj.slug)

    @admin.display(description="Employees", ordering="employees_count")
    def employees(self, obj):
        return mono(obj.employees_count)

    @admin.display(description="Jobs", ordering="priority")
    def jobs(self, obj):
        return mono(obj.priority)

    @admin.display(description="Status", ordering="status")
    def status_pill(self, obj):
        return pill(obj.status, "merged" if obj.merged_into_id else None)

    @admin.display(description="Next try", ordering="next_attempt_at")
    def next_try(self, obj):
        if obj.status not in (S.DEFERRED, S.FAILED) or not obj.next_attempt_at:
            return mono("")
        return mono("due now" if obj.next_attempt_at <= timezone.now() else ago(obj.next_attempt_at))

    @admin.display(description="Logo")
    def logo(self, obj):
        return format_html('<img src="{}" class="company-logo" alt="">', obj.logo_url) if obj.logo_url else "-"

    @admin.action(description="Retry now (ignores the deferral time)")
    def retry_now(self, request, queryset):
        n = queryset.exclude(status=S.PROCESSING).exclude(slug__isnull=True).update(
            status=S.NEW, attempts=0, next_attempt_at=None)
        self.message_user(request, f"{n} companies queued")


@admin.register(WorkerState)
class WorkerStateAdmin(admin.ModelAdmin):
    list_display = ["name", "state_pill", "process", "paused_until", "heartbeat", "reason", "last_run"]
    readonly_fields = [f.name for f in WorkerState._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="State")
    def state_pill(self, obj):
        return pill(obj.state)

    @admin.display(description="Process")
    def process(self, obj):
        return mono(f"pid {obj.pid}" if obj.pid and pid_alive(obj.pid) else "not running")

    @admin.display(description="Heartbeat")
    def heartbeat(self, obj):
        return mono(ago(obj.heartbeat_at))

    @admin.display(description="Last run")
    def last_run(self, obj):
        stats = obj.stats or {}
        run = ", ".join(f"{k} {v}" for k, v in stats.get("run", {}).items()) or "-"
        return format_html('<span class="mono">{}</span> · <span class="mono">999: {}</span>',
                           run, stats.get("rate_limited_999", 0))
