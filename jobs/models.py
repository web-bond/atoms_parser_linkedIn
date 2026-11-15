from django.db import models


class Country(models.Model):
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=2, unique=True)
    geo_id = models.CharField("LinkedIn geoId", max_length=20, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "countries"

    def __str__(self):
        return self.name


class GeoRegion(models.Model):
    """Sub-country location (state, metro area) used to split big searches."""

    country = models.ForeignKey(Country, on_delete=models.CASCADE, related_name="regions")
    name = models.CharField(max_length=150)
    geo_id = models.CharField("LinkedIn geoId", max_length=20, unique=True)

    class Meta:
        ordering = ["country", "name"]
        unique_together = [("country", "name")]

    def __str__(self):
        return f"{self.name}, {self.country.code}"


class SearchQuery(models.Model):
    keywords = models.CharField(max_length=255)
    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="search_queries")
    is_active = models.BooleanField(default=True)
    split_by_regions = models.BooleanField(
        default=True, help_text="Split by states/regions when the country search hits the 1000 results cap."
    )
    max_age_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Only jobs posted within N days (f_TPR). Empty - any time."
    )
    last_run_at = models.DateTimeField(null=True, blank=True)
    jobs_found = models.PositiveIntegerField(default=0, help_text="Unique jobs linked to this query.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "search queries"
        constraints = [
            models.UniqueConstraint(fields=["keywords", "country"], name="uniq_query_keywords_country"),
        ]

    def __str__(self):
        return f"{self.keywords} / {self.country}"


class SearchRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        INTERRUPTED = "interrupted", "Interrupted"
        FAILED = "failed", "Failed"

    query = models.ForeignKey(SearchQuery, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING, db_index=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    pid = models.PositiveIntegerField(null=True, blank=True)
    pages_fetched = models.PositiveIntegerField(default=0)
    jobs_seen = models.PositiveIntegerField(default=0)
    jobs_created = models.PositiveIntegerField(default=0)
    slices_total = models.PositiveIntegerField(default=0)
    slices_done = models.PositiveIntegerField(default=0)
    errors_count = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    # Pending slices and current offset, used by --resume
    cursor = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"Run #{self.pk} {self.query} [{self.status}]"


class ProcessingStatus(models.TextChoices):
    NEW = "new", "New"
    PROCESSING = "processing", "Processing"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"
    DEFERRED = "deferred", "Deferred (rate limited)"
    CLOSED = "closed", "Closed / not found"


class Company(models.Model):
    slug = models.CharField(max_length=255, unique=True, null=True, blank=True)
    linkedin_id = models.CharField("LinkedIn company id", max_length=30, blank=True, db_index=True)
    merged_into = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="aliases",
        help_text="Same LinkedIn company under another slug (renamed page). Jobs point to the target.",
    )
    name = models.CharField(max_length=255, db_index=True)
    linkedin_url = models.URLField(max_length=500, blank=True)
    website = models.URLField(max_length=500, blank=True)
    industry = models.CharField(max_length=255, blank=True)
    company_size = models.CharField(max_length=100, blank=True)
    employees_count = models.PositiveIntegerField(null=True, blank=True)
    headquarters = models.CharField(max_length=255, blank=True)
    street = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=150, blank=True)
    region = models.CharField(max_length=150, blank=True)
    postal_code = models.CharField(max_length=30, blank=True)
    country_code = models.CharField(max_length=10, blank=True)
    company_type = models.CharField(max_length=100, blank=True)
    founded = models.PositiveIntegerField(null=True, blank=True)
    specialties = models.TextField(blank=True)
    slogan = models.TextField(blank=True)
    description = models.TextField(blank=True)
    followers = models.PositiveIntegerField(null=True, blank=True)
    logo_url = models.URLField(max_length=1000, blank=True)

    status = models.CharField(
        max_length=20, choices=ProcessingStatus.choices, default=ProcessingStatus.NEW, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0, help_text="Real errors (5xx, parse). Limited by MAX_ATTEMPTS.")
    blocked_count = models.PositiveSmallIntegerField(default=0, help_text="Times deferred by LinkedIn rate limit (999/429).")
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    priority = models.PositiveIntegerField(default=0, db_index=True, help_text="Number of jobs, bigger goes first.")
    last_error = models.TextField(blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name


class Job(models.Model):
    class ApplyType(models.TextChoices):
        UNKNOWN = "", "Unknown"
        EASY_APPLY = "easy_apply", "Easy Apply"
        OFFSITE = "offsite", "Company website"

    linkedin_job_id = models.BigIntegerField(unique=True)
    url = models.URLField(max_length=500)
    title = models.CharField(max_length=500)
    company = models.ForeignKey(Company, on_delete=models.SET_NULL, null=True, blank=True, related_name="jobs")
    company_name = models.CharField(max_length=255, blank=True)
    location = models.CharField(max_length=255, blank=True)
    posted_date = models.DateField(null=True, blank=True, db_index=True)
    posted_ago = models.CharField(max_length=100, blank=True)
    salary = models.CharField(max_length=255, blank=True)
    insight = models.CharField(max_length=255, blank=True, help_text="Card badge, e.g. 'Actively Hiring'.")

    # Filled by Details
    description_html = models.TextField(blank=True)
    description_text = models.TextField(blank=True)
    seniority_level = models.CharField(max_length=100, blank=True)
    employment_type = models.CharField(max_length=100, blank=True)
    job_function = models.CharField(max_length=255, blank=True)
    industries = models.CharField(max_length=500, blank=True)
    applicants = models.CharField(max_length=100, blank=True)
    applicants_count = models.PositiveIntegerField(null=True, blank=True)
    apply_type = models.CharField(max_length=20, choices=ApplyType.choices, blank=True, default=ApplyType.UNKNOWN)
    is_closed = models.BooleanField(default=False)

    search_queries = models.ManyToManyField(SearchQuery, related_name="jobs", blank=True)

    status = models.CharField(
        max_length=20, choices=ProcessingStatus.choices, default=ProcessingStatus.NEW, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0, help_text="Real errors (5xx, parse). Limited by MAX_ATTEMPTS.")
    blocked_count = models.PositiveSmallIntegerField(default=0, help_text="Times deferred by LinkedIn rate limit (999/429).")
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_error = models.TextField(blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    details_fetched_at = models.DateTimeField(null=True, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "attempts"], name="job_status_attempts_idx")]

    def __str__(self):
        return f"{self.title} @ {self.company_name}"


class WorkerState(models.Model):
    """Live state of a Details worker: running / paused by rate limit / stopped. Survives restarts."""

    class State(models.TextChoices):
        IDLE = "idle", "Idle"
        RUNNING = "running", "Running"
        PAUSED = "paused", "Paused (rate limited)"
        STOPPED = "stopped", "Stopped"

    name = models.CharField(max_length=50, unique=True)
    state = models.CharField(max_length=20, choices=State.choices, default=State.IDLE)
    pid = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    paused_until = models.DateTimeField(null=True, blank=True)
    pause_level = models.PositiveSmallIntegerField(default=0, help_text="Failed probes in a row after a pause.")
    blocked_in_row = models.PositiveSmallIntegerField(default=0)
    reason = models.TextField(blank=True)
    stats = models.JSONField(default=dict, blank=True, help_text="Last run stats and queue summary.")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name}: {self.state}"
