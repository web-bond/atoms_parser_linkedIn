"""Export jobs with company data to CSV / XLSX.

Works at any moment of processing: fields not collected yet are empty, job and company statuses are exported
as separate columns so the reader sees what is complete.
"""
import csv
from datetime import date, datetime
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from jobs.models import Job

XLSX_CELL_LIMIT = 32767


def _queries(job):
    return "; ".join(f"{q.keywords} / {q.country.name}" for q in job.search_queries.all())


def _c(attr):
    return lambda j: getattr(j.company, attr) if j.company else None


COLUMNS = [
    ("job_id", lambda j: j.linkedin_job_id),
    ("job_url", lambda j: j.url),
    ("title", lambda j: j.title),
    ("company_name", lambda j: j.company_name),
    ("location", lambda j: j.location),
    ("posted_date", lambda j: j.posted_date),
    ("posted_ago", lambda j: j.posted_ago),
    ("salary", lambda j: j.salary),
    ("insight", lambda j: j.insight),
    ("seniority_level", lambda j: j.seniority_level),
    ("employment_type", lambda j: j.employment_type),
    ("job_function", lambda j: j.job_function),
    ("industries", lambda j: j.industries),
    ("applicants", lambda j: j.applicants),
    ("applicants_count", lambda j: j.applicants_count),
    ("apply_type", lambda j: j.get_apply_type_display() if j.apply_type else ""),
    ("is_closed", lambda j: j.is_closed),
    ("description", lambda j: j.description_text),
    ("search_queries", _queries),
    ("job_status", lambda j: j.status),
    ("job_details_fetched_at", lambda j: j.details_fetched_at),
    ("job_first_seen_at", lambda j: j.created_at),
    ("company_linkedin_url", _c("linkedin_url")),
    ("company_linkedin_id", _c("linkedin_id")),
    ("company_title", _c("name")),
    ("company_website", _c("website")),
    ("company_industry", _c("industry")),
    ("company_size", _c("company_size")),
    ("company_employees_count", _c("employees_count")),
    ("company_headquarters", _c("headquarters")),
    ("company_street", _c("street")),
    ("company_city", _c("city")),
    ("company_region", _c("region")),
    ("company_postal_code", _c("postal_code")),
    ("company_country", _c("country_code")),
    ("company_type", _c("company_type")),
    ("company_founded", _c("founded")),
    ("company_specialties", _c("specialties")),
    ("company_followers", _c("followers")),
    ("company_slogan", _c("slogan")),
    ("company_description", _c("description")),
    ("company_logo_url", _c("logo_url")),
    ("company_status", _c("status")),
    ("company_fetched_at", _c("fetched_at")),
]
HEADERS = [name for name, _ in COLUMNS]


def jobs_queryset(query_id=None, statuses=None):
    qs = Job.objects.select_related("company").prefetch_related("search_queries__country").order_by("id")
    if query_id:
        qs = qs.filter(search_queries__id=query_id)
    if statuses:
        qs = qs.filter(status__in=statuses)
    return qs


def _plain(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


def rows(qs):
    for job in qs.iterator(chunk_size=1000):
        yield [_plain(getter(job)) for _, getter in COLUMNS]


def write_csv(path, qs):
    n = 0
    # utf-8-sig: Excel opens it with the right encoding
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(HEADERS)
        for row in rows(qs):
            writer.writerow(row)
            n += 1
    return n


def _xlsx_value(value):
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)[:XLSX_CELL_LIMIT]
    return value


def write_xlsx(path, qs):
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("jobs")
    ws.freeze_panes = "A2"
    ws.append(HEADERS)
    n = 0
    for row in rows(qs):
        ws.append([_xlsx_value(v) for v in row])
        n += 1
    wb.save(path)
    return n


def export(fmt="xlsx", output_dir=None, query_id=None, statuses=None):
    """Returns list of (path, rows)."""
    output_dir = Path(output_dir or settings.BASE_DIR / "exports")
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    qs = jobs_queryset(query_id, statuses)
    result = []
    for ext in (["csv", "xlsx"] if fmt == "both" else [fmt]):
        path = output_dir / f"linkedin_jobs_{stamp}.{ext}"
        n = (write_csv if ext == "csv" else write_xlsx)(path, qs)
        result.append((path, n))
    return result
