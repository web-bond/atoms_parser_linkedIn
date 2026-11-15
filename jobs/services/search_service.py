"""Part 1 - Search: walk all slices of a SearchQuery page by page and upsert job cards."""
import logging
import os

from django.db import transaction
from django.utils import timezone

from jobs.models import Company, GeoRegion, Job, SearchQuery, SearchRun
from jobs.parsers.search_parser import parse_search_page
from jobs.services import slicer
from jobs.services.http_client import BadRequest, FetchError, LinkedInClient, RateLimited

logger = logging.getLogger(__name__)

SEARCH_PATH = "/jobs-guest/jobs/api/seeMoreJobPostings/search"
PAGE_SIZE = 10
MAX_START = 990  # start >= 1000 returns HTTP 400
EMPTY_PAGE_RETRIES = 2  # guest API sometimes returns an empty page in the middle of results
MAX_PAGE_ERRORS_IN_ROW = 3

JOB_UPDATE_FIELDS = [
    "url", "title", "company", "company_name", "location", "posted_date", "posted_ago", "salary", "insight",
    "updated_at",
]


class AlreadyRunning(Exception):
    pass


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def save_cards(query, cards):
    """Upsert companies and jobs from search cards, link jobs to the query. Returns number of new jobs."""
    if not cards:
        return 0
    with transaction.atomic():
        companies = {}
        for c in cards:
            if c["company_slug"] and c["company_slug"] not in companies:
                companies[c["company_slug"]] = Company(
                    slug=c["company_slug"], name=c["company_name"], linkedin_url=c["company_url"],
                    logo_url=c["company_logo"][:1000],
                )
        Company.objects.bulk_create(companies.values(), ignore_conflicts=True)
        # A merged company (same LinkedIn id under another slug) resolves to its target
        company_ids = {
            slug: merged_into or pk
            for slug, pk, merged_into in Company.objects.filter(slug__in=companies).values_list("slug", "id", "merged_into")
        }

        ids = [c["linkedin_job_id"] for c in cards]
        existing = set(Job.objects.filter(linkedin_job_id__in=ids).values_list("linkedin_job_id", flat=True))
        Job.objects.bulk_create(
            [
                Job(
                    linkedin_job_id=c["linkedin_job_id"], url=c["url"], title=c["title"][:500],
                    company_id=company_ids.get(c["company_slug"]), company_name=c["company_name"][:255],
                    location=c["location"][:255], posted_date=c["posted_date"], posted_ago=c["posted_ago"][:100],
                    salary=c["salary"][:255], insight=c["insight"][:255],
                )
                for c in cards
            ],
            update_conflicts=True,
            unique_fields=["linkedin_job_id"],
            update_fields=JOB_UPDATE_FIELDS,
        )

        Through = Job.search_queries.through
        job_pks = Job.objects.filter(linkedin_job_id__in=ids).values_list("id", flat=True)
        Through.objects.bulk_create(
            [Through(job_id=pk, searchquery_id=query.id) for pk in job_pks], ignore_conflicts=True
        )
    return len(set(ids) - existing)


class SearchService:
    def __init__(self, client=None, max_pages=None):
        self.client = client or LinkedInClient()
        self.max_pages = max_pages  # per slice, for quick test runs

    # --- run lifecycle ---

    def _get_run(self, query, resume):
        for run in query.runs.filter(status=SearchRun.Status.RUNNING):
            if pid_alive(run.pid) and run.pid != os.getpid():
                raise AlreadyRunning(f"Query #{query.pk} is already running (run #{run.pk}, pid {run.pid})")
            run.status = SearchRun.Status.INTERRUPTED
            run.save(update_fields=["status"])

        if resume:
            run = (
                query.runs.filter(status__in=[SearchRun.Status.INTERRUPTED, SearchRun.Status.FAILED])
                .order_by("-started_at")
                .first()
            )
            if run and (run.cursor.get("queue") or run.cursor.get("current")):
                logger.info("Resuming run #%s of %s", run.pk, query)
                run.status, run.pid, run.finished_at = SearchRun.Status.RUNNING, os.getpid(), None
                run.save(update_fields=["status", "pid", "finished_at"])
                return run

        root = slicer.root_slice(query)
        return SearchRun.objects.create(
            query=query, pid=os.getpid(), slices_total=1,
            cursor={"queue": [root], "current": None, "start": 0, "done": []},
        )

    def _finish(self, run, status, error=""):
        run.status = status
        run.finished_at = timezone.now()
        if error:
            run.last_error = error[:2000]
        run.save()
        query = run.query
        query.last_run_at = run.finished_at
        query.jobs_found = query.jobs.count()
        query.save(update_fields=["last_run_at", "jobs_found", "updated_at"])

    def run(self, query: SearchQuery, resume=False):
        run = self._get_run(query, resume)
        try:
            self._process(run)
        except RateLimited as exc:
            logger.error("Run #%s interrupted by rate limit: %s. Resume later with --resume.", run.pk, exc)
            self._finish(run, SearchRun.Status.INTERRUPTED, str(exc))
        except KeyboardInterrupt:
            self._finish(run, SearchRun.Status.INTERRUPTED, "Stopped by user")
            raise
        except Exception as exc:
            logger.exception("Run #%s failed", run.pk)
            self._finish(run, SearchRun.Status.FAILED, f"{type(exc).__name__}: {exc}")
        else:
            self._finish(run, SearchRun.Status.DONE)
            logger.info(
                "Run #%s done: slices %s, pages %s, jobs seen %s, new %s",
                run.pk, run.slices_done, run.pages_fetched, run.jobs_seen, run.jobs_created,
            )
        return run

    # --- crawling ---

    def _regions(self, query):
        if not query.split_by_regions:
            return []
        return [
            (r.geo_id, r.name, query.country.name)
            for r in GeoRegion.objects.filter(country=query.country).order_by("name")
        ]

    def _process(self, run):
        query, cursor = run.query, run.cursor
        regions = self._regions(query)
        while cursor["current"] or cursor["queue"]:
            if not cursor["current"]:
                cursor["current"], cursor["start"] = cursor["queue"].pop(0), 0
            current = cursor["current"]
            if slicer.slice_key(current) in cursor["done"]:
                cursor["current"] = None
                continue

            logger.info("Slice %s from start=%s", slicer.slice_label(current), cursor["start"])
            saturated = self._crawl_slice(run, current)

            if saturated:
                children = [c for c in slicer.split_slice(current, regions) if slicer.slice_key(c) not in cursor["done"]]
                if children:
                    logger.info("Slice %s hit the 1000 cap, split into %s", slicer.slice_label(current), len(children))
                    cursor["queue"].extend(children)
                    run.slices_total += len(children)
                else:
                    logger.warning("Slice %s hit the 1000 cap and cannot be split further", slicer.slice_label(current))
            cursor["done"].append(slicer.slice_key(current))
            cursor["current"] = None
            run.slices_done += 1
            run.save()

    def _crawl_slice(self, run, s):
        """Fetch pages from cursor['start']. Returns True if the slice is saturated (reached the cap)."""
        cursor = run.cursor
        params = slicer.slice_params(s, run.query.keywords)
        pages, errors_in_row = 0, 0
        while cursor["start"] <= MAX_START:
            if self.max_pages and pages >= self.max_pages:
                return False
            try:
                cards = self._fetch_page(params, cursor["start"])
            except FetchError as exc:
                errors_in_row += 1
                run.errors_count += 1
                run.last_error = str(exc)[:2000]
                logger.warning("Page start=%s skipped: %s", cursor["start"], exc)
                if errors_in_row >= MAX_PAGE_ERRORS_IN_ROW:
                    raise
                cursor["start"] += PAGE_SIZE
                continue
            errors_in_row = 0
            if cards is None:
                return False

            created = save_cards(run.query, cards)
            pages += 1
            run.pages_fetched += 1
            run.jobs_seen += len(cards)
            run.jobs_created += created
            logger.debug("start=%s cards=%s new=%s", cursor["start"], len(cards), created)
            cursor["start"] += PAGE_SIZE
            run.save(update_fields=["cursor", "pages_fetched", "jobs_seen", "jobs_created", "errors_count",
                                    "last_error"])
        return True

    def _fetch_page(self, params, start):
        """Cards of one page, or None when the slice is exhausted."""
        for _ in range(EMPTY_PAGE_RETRIES + 1):
            try:
                resp = self.client.get(SEARCH_PATH, {**params, "start": start})
            except BadRequest:
                return None
            cards = parse_search_page(resp.text)
            if cards:
                return cards
        return None
