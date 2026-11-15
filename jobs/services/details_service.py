"""Part 2 - Details: two independent DB-backed queues (job pages and company pages).

- Records are claimed with SELECT ... FOR UPDATE SKIP LOCKED, so workers can run in parallel and be restarted
  at any time: progress lives in record statuses.
- A rate limit (999/429) never burns an attempt: the record is DEFERRED to a later time, the worker cools down
  and increases its delay. Request rate only goes down after a block and recovers slowly, never above the base.
- Persistent blocking trips a circuit breaker: the worker is PAUSED (state kept in WorkerState, respected by
  restarts), then sends a single probe request. Failed probes make the pause longer; --loop gives up after
  PAUSE_MAX_PROBES and stops.
- Real errors (5xx, parse) mark the record FAILED with backoff, up to MAX_ATTEMPTS.
"""
import logging
import os
import time
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from jobs.models import Company, Job, ProcessingStatus as S, WorkerState
from jobs.parsers.company_parser import parse_company
from jobs.parsers.detail_parser import parse_job_detail
from jobs.services.http_client import LinkedInClient, NotFound, RateLimited

logger = logging.getLogger(__name__)

JOB_PATH = "/jobs-guest/jobs/api/jobPosting/{}"
COMPANY_PATH = "/company/{}"

JOB_DETAIL_FIELDS = [
    "title", "company_name", "location", "posted_ago", "applicants", "applicants_count", "description_html",
    "description_text", "seniority_level", "employment_type", "job_function", "industries", "apply_type",
]
COMPANY_FIELDS = [
    "name", "linkedin_id", "website", "industry", "company_size", "employees_count", "headquarters", "street", "city",
    "region", "postal_code", "country_code", "company_type", "founded", "specialties", "slogan", "description",
    "followers", "logo_url",
]
LIMITS = {
    "title": 500, "company_name": 255, "location": 255, "posted_ago": 100, "applicants": 100, "seniority_level": 100,
    "employment_type": 100, "job_function": 255, "industries": 500, "salary": 255, "name": 255, "website": 500,
    "industry": 255, "company_size": 100, "headquarters": 255, "street": 255, "city": 150, "region": 150,
    "postal_code": 30, "country_code": 10, "company_type": 100, "logo_url": 1000, "linkedin_id": 30,
}

# Batch outcomes
CONTINUE, STOP, PAUSE = "continue", "stop", "pause"


def clip(field, value):
    limit = LIMITS.get(field)
    return value[:limit] if limit and isinstance(value, str) else value


def canonical(company):
    return company.merged_into if company and company.merged_into_id else company


class Stats(dict):
    def inc(self, key):
        self[key] = self.get(key, 0) + 1


class Pacer:
    """Adaptive request delay: slows down on blocks, recovers slowly to the base after successes."""

    def __init__(self, client, base_min, base_max, cfg, sleep):
        self.client, self.base_min, self.base_max = client, base_min, base_max
        self.cfg, self._sleep = cfg, sleep
        self.multiplier = 1.0
        self.blocked_in_row = 0
        self._success_streak = 0
        self._apply()

    def _apply(self):
        cap = self.cfg["MAX_DELAY"]
        self.client.delay_min = min(self.base_min * self.multiplier, cap)
        self.client.delay_max = min(self.base_max * self.multiplier, cap)

    def on_success(self):
        self.blocked_in_row = 0
        self._success_streak += 1
        if self.multiplier > 1 and self._success_streak >= self.cfg["RECOVER_AFTER"]:
            self.multiplier = max(1.0, self.multiplier / 1.25)
            self._success_streak = 0
            self._apply()

    def on_block(self):
        self.blocked_in_row += 1
        self._success_streak = 0
        max_mult = max(1.0, self.cfg["MAX_DELAY"] / self.base_max)
        self.multiplier = min(self.multiplier * self.cfg["SLOWDOWN_FACTOR"], max_mult)
        self._apply()

    def cooldown(self):
        pause = min(self.cfg["BAN_BASE_PAUSE"] * 2 ** (self.blocked_in_row - 1), self.cfg["BAN_PAUSE_SECONDS"])
        logger.warning("Rate limited (%s in a row): cooldown %ss, delay now %.1f-%.1fs",
                       self.blocked_in_row, pause, self.client.delay_min, self.client.delay_max)
        self._sleep(pause)


class QueueWorker:
    model = None
    name = ""
    label = ""
    order_by = ["id"]

    def __init__(self, client=None, delay=None, batch_size=10, loop=False, sleep=time.sleep):
        self.cfg = settings.PARSER
        base_min, base_max = delay or (self.cfg["REQUEST_DELAY_MIN"], self.cfg["REQUEST_DELAY_MAX"])
        # ban_max_retries=0: the client reports a block at once, the worker decides what to do
        self.client = client or LinkedInClient(delay_min=base_min, delay_max=base_max, ban_max_retries=0)
        self.pacer = Pacer(self.client, base_min, base_max, self.cfg, sleep)
        self.batch_size, self.loop, self._sleep = batch_size, loop, sleep
        self.stats = Stats()
        self.probing = False
        self.state = None
        self._started = None
        self._processed = 0

    # --- queue ---

    def queue(self):
        return self.model.objects.filter(
            Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now()),
            status__in=[S.NEW, S.FAILED, S.DEFERRED],
            attempts__lt=self.cfg["MAX_ATTEMPTS"],
        )

    def claim(self, n):
        with transaction.atomic():
            ids = list(
                self.queue().select_for_update(skip_locked=True).order_by(*self.order_by).values_list("id", flat=True)[:n]
            )
            self.model.objects.filter(id__in=ids).update(status=S.PROCESSING, locked_at=timezone.now())
        objs = {o.id: o for o in self.model.objects.filter(id__in=ids)}
        return [objs[i] for i in ids]

    def release(self, objs):
        ids = [o.id for o in objs]
        self.model.objects.filter(id__in=ids, status=S.PROCESSING).update(status=S.NEW, locked_at=None)

    def reset_stale(self):
        border = timezone.now() - timedelta(minutes=self.cfg["STALE_LOCK_MINUTES"])
        n = self.model.objects.filter(status=S.PROCESSING, locked_at__lt=border).update(status=S.NEW, locked_at=None)
        if n:
            logger.info("%s: %s stale records returned to the queue", self.label, n)

    def retry_failed(self):
        return self.model.objects.filter(status=S.FAILED).update(attempts=0, next_attempt_at=None)

    def prepare(self):
        """Hook called before each pass over the queue."""

    def next_due(self):
        return (
            self.model.objects.filter(status__in=[S.DEFERRED, S.FAILED], attempts__lt=self.cfg["MAX_ATTEMPTS"],
                                      next_attempt_at__isnull=False)
            .order_by("next_attempt_at").values_list("next_attempt_at", flat=True).first()
        )

    def queue_summary(self):
        now, max_attempts = timezone.now(), self.cfg["MAX_ATTEMPTS"]
        qs = self.model.objects.all()
        if self.model is Company:
            qs = qs.exclude(slug__isnull=True)
        return {
            "total": qs.count(),
            "done": qs.filter(status=S.DONE).count(),
            "closed": qs.filter(status=S.CLOSED).count(),
            "pending_now": self.queue().count(),
            "deferred_waiting": qs.filter(status=S.DEFERRED, next_attempt_at__gt=now).count(),
            "failed_retry_later": qs.filter(status=S.FAILED, attempts__lt=max_attempts, next_attempt_at__gt=now).count(),
            "failed_final": qs.filter(status=S.FAILED, attempts__gte=max_attempts).count(),
            "processing": qs.filter(status=S.PROCESSING).count(),
        }

    # --- worker state ---

    def _set_state(self, state, **fields):
        st = self.state
        st.state = state
        st.heartbeat_at = timezone.now()
        for k, v in fields.items():
            setattr(st, k, v)
        st.save()

    def report(self):
        return {
            "run": dict(self.stats),
            "rate_limited_999": self.client.bans_count,
            "requests": self.client.requests_count,
            "duration_sec": round(time.monotonic() - self._started) if self._started else 0,
            "queue": self.queue_summary(),
        }

    def _enter_pause(self):
        """Circuit breaker. Returns False when the worker must stop for good."""
        level = self.state.pause_level
        if self.loop and level >= self.cfg["PAUSE_MAX_PROBES"]:
            reason = f"rate limited: {level} probes failed, gave up. Run again later."
            logger.error("%s: %s", self.label, reason)
            self._set_state(WorkerState.State.STOPPED, reason=reason)
            self.stats["stopped"] = "rate limited, gave up"
            return False
        seconds = min(self.cfg["LOOP_BLOCKED_SLEEP"] * 2 ** level, self.cfg["PAUSE_MAX_SECONDS"])
        until = timezone.now() + timedelta(seconds=seconds)
        reason = f"rate limited {self.pacer.blocked_in_row} times in a row, pause {seconds // 60} min"
        self._set_state(WorkerState.State.PAUSED, paused_until=until, pause_level=min(level + 1, 100),
                        blocked_in_row=self.pacer.blocked_in_row, reason=reason)
        if not self.loop:
            logger.error("%s: %s. Paused until %s, progress is saved.", self.label, reason, f"{until:%H:%M} UTC")
            self.stats["stopped"] = f"paused until {until:%Y-%m-%d %H:%M} UTC"
            return False
        logger.error("%s: %s, then one probe request", self.label, reason)
        self._sleep(seconds)
        self.probing = True
        self._set_state(WorkerState.State.RUNNING, reason="probing after pause")
        return True

    def _check_pause_on_start(self, force):
        """Respect a pause left by a previous run. Returns False when this run must not start."""
        st = self.state
        if st.state not in (WorkerState.State.PAUSED, WorkerState.State.STOPPED) or not st.paused_until:
            return True
        if force:
            logger.warning("%s: pause ignored by --force", self.label)
            return True
        wait = (st.paused_until - timezone.now()).total_seconds()
        if wait > 0 and not self.loop:
            self.stats["stopped"] = f"paused until {st.paused_until:%Y-%m-%d %H:%M} UTC"
            logger.warning("%s: worker is paused until %s (%s). Use --force to override.",
                           self.label, f"{st.paused_until:%H:%M} UTC", st.reason)
            return False
        if wait > 0:
            logger.info("%s: paused, waiting %.0fs", self.label, wait)
            # Keep pid while waiting, so the admin sees the process and can stop it (and won't start a second one)
            self._set_state(st.state, pid=os.getpid())
            self._sleep(wait)
        self.probing = True  # first request after a pause is a single probe
        return True

    # --- record outcomes ---

    def _save(self, obj, **fields):
        for k, v in fields.items():
            setattr(obj, k, v)
        obj.save(update_fields=[*fields, "updated_at"])

    def defer(self, obj, error):
        blocked = obj.blocked_count + 1
        minutes = min(self.cfg["DEFER_BASE_MINUTES"] * 2 ** (blocked - 1), self.cfg["DEFER_MAX_MINUTES"])
        self._save(obj, status=S.DEFERRED, blocked_count=blocked, locked_at=None,
                   next_attempt_at=timezone.now() + timedelta(minutes=minutes), last_error=f"rate limited: {error}"[:2000])
        self.stats.inc("deferred")

    def fail(self, obj, error):
        attempts = obj.attempts + 1
        self._save(obj, status=S.FAILED, attempts=attempts, locked_at=None,
                   next_attempt_at=timezone.now() + timedelta(minutes=self.cfg["FAIL_RETRY_MINUTES"] * 2 ** (attempts - 1)),
                   last_error=str(error)[:2000])
        self.stats.inc("failed")

    # --- main loop ---

    def handle(self, obj):
        raise NotImplementedError

    def run(self, limit=None, force=False):
        self._started = time.monotonic()
        self.state, _ = WorkerState.objects.get_or_create(name=self.name)
        self.reset_stale()
        self.prepare()
        if not self._check_pause_on_start(force):
            self.state.stats = self.report()
            self.state.save(update_fields=["stats", "updated_at"])
            return self.stats

        self._set_state(WorkerState.State.RUNNING, pid=os.getpid(), started_at=timezone.now(), reason="")
        final_state, reason = WorkerState.State.IDLE, "finished"
        try:
            processed = 0
            while limit is None or processed < limit:
                size = 1 if self.probing else self.batch_size
                if limit is not None:
                    size = min(size, limit - processed)
                batch = self.claim(size)
                if not batch:
                    if not self.loop:
                        break
                    self._idle()
                    continue
                try:
                    outcome = self._process_batch(batch)
                finally:
                    # Whatever happened (stop, Ctrl+C, SIGTERM, crash), unprocessed records go back to the queue
                    self.release(batch)
                processed += len(batch)
                if outcome == PAUSE and not self._enter_pause():
                    final_state = None  # state already set by the breaker
                    break
                if outcome == STOP:
                    final_state = None
                    break
                self.state.heartbeat_at = timezone.now()
                self.state.save(update_fields=["heartbeat_at", "updated_at"])
                self.reset_stale()  # records left by a killed process (kill -9) come back without a restart
                self.prepare()
        except KeyboardInterrupt:
            final_state, reason = WorkerState.State.STOPPED, "stopped by user"
            raise
        except Exception as exc:
            final_state, reason = WorkerState.State.STOPPED, f"crashed: {type(exc).__name__}: {exc}"
            raise
        finally:
            fields = {"pid": None, "stats": self.report()}
            if final_state:
                fields.update(reason=reason)
                if final_state == WorkerState.State.IDLE:
                    fields.update(paused_until=None, pause_level=0, blocked_in_row=0)
                self._set_state(final_state, **fields)
            else:
                self._set_state(self.state.state, **fields)
        return self.stats

    def _process_batch(self, batch):
        for obj in batch:
            try:
                self.handle(obj)
                self.pacer.on_success()
                if self.probing:
                    logger.info("%s: probe succeeded, resuming", self.label)
                    self.probing = False
                    self._set_state(WorkerState.State.RUNNING, pause_level=0, paused_until=None, blocked_in_row=0,
                                    reason="")
            except RateLimited as exc:
                self.defer(obj, exc)
                self.pacer.on_block()
                if self.probing:
                    return PAUSE
                if self.pacer.blocked_in_row < self.cfg["MAX_BLOCKED_IN_ROW"]:
                    self.pacer.cooldown()
                else:
                    return PAUSE
            except Exception as exc:
                logger.warning("%s #%s failed: %s: %s", self.label, obj.pk, type(exc).__name__, exc)
                self.fail(obj, f"{type(exc).__name__}: {exc}")
            self._processed += 1
            if self._processed % 25 == 0:
                logger.info("%s: %s processed %s, delay x%.2f", self.label, self._processed, dict(self.stats),
                            self.pacer.multiplier)
        return CONTINUE

    def _idle(self):
        due = self.next_due()
        wait = self.cfg["LOOP_IDLE_SECONDS"]
        if due:
            wait = max(5, min(wait, (due - timezone.now()).total_seconds()))
        logger.info("%s: queue is empty, next check in %.0fs", self.label, wait)
        self._set_state(WorkerState.State.RUNNING, reason="waiting for records")
        self._sleep(wait)
        self.prepare()


class JobDetailsWorker(QueueWorker):
    model = Job
    name = "job_details"
    label = "Jobs"
    order_by = ["id"]

    def handle(self, job):
        try:
            data = parse_job_detail(self.client.get(JOB_PATH.format(job.linkedin_job_id)).text)
        except NotFound:
            self._save(job, status=S.CLOSED, is_closed=True, locked_at=None, next_attempt_at=None,
                       details_fetched_at=timezone.now())
            self.stats.inc("closed")
            return

        for field in JOB_DETAIL_FIELDS:
            if data.get(field) not in ("", None):
                setattr(job, field, clip(field, data[field]))
        if data["salary"]:
            job.salary = clip("salary", data["salary"])
        if data["company_slug"]:
            company, _ = Company.objects.get_or_create(
                slug=data["company_slug"],
                defaults={"name": clip("name", data["company_name"]), "linkedin_url": data["company_url"],
                          "logo_url": clip("logo_url", data["company_logo"])},
            )
            job.company = canonical(company)
        job.is_closed = data["is_closed"]
        job.raw = {"criteria": data["criteria"], "salary_note": data["salary_note"], "company_url": data["company_url"]}
        job.status = S.CLOSED if data["is_closed"] else S.DONE
        job.last_error, job.locked_at, job.next_attempt_at = "", None, None
        job.details_fetched_at = timezone.now()
        job.save()
        self.stats.inc("closed" if data["is_closed"] else "done")


class CompanyDetailsWorker(QueueWorker):
    model = Company
    name = "company_details"
    label = "Companies"
    order_by = ["-priority", "id"]

    def __init__(self, **kwargs):
        cfg = settings.PARSER
        kwargs.setdefault("delay", (cfg["COMPANY_DELAY_MIN"], cfg["COMPANY_DELAY_MAX"]))
        super().__init__(**kwargs)

    def queue(self):
        return super().queue().exclude(slug__isnull=True)

    def prepare(self):
        """Companies with more jobs go first: job coverage with company data grows fastest."""
        jobs_count = (
            Job.objects.filter(company=OuterRef("pk")).order_by().values("company").annotate(n=Count("id")).values("n")
        )
        Company.objects.update(priority=Coalesce(Subquery(jobs_count, output_field=IntegerField()), 0))

    def handle(self, company):
        try:
            data = parse_company(self.client.get(COMPANY_PATH.format(company.slug)).text)
        except NotFound:
            self._save(company, status=S.CLOSED, locked_at=None, next_attempt_at=None, fetched_at=timezone.now())
            self.stats.inc("closed")
            return

        # Same LinkedIn company already stored under another slug (renamed page / numeric URL): merge
        if data["linkedin_id"]:
            target = (
                Company.objects.filter(linkedin_id=data["linkedin_id"], merged_into__isnull=True)
                .exclude(pk=company.pk).order_by("id").first()
            )
            if target:
                Job.objects.filter(company=company).update(company=target)
                self._save(company, merged_into=target, linkedin_id=data["linkedin_id"], status=S.CLOSED, locked_at=None,
                           next_attempt_at=None, fetched_at=timezone.now(), last_error=f"merged into #{target.pk}")
                self.stats.inc("merged")
                return

        for field in COMPANY_FIELDS:
            if data.get(field) not in ("", None):
                setattr(company, field, clip(field, data[field]))
        company.raw = data["ld"]
        company.status, company.last_error, company.locked_at, company.next_attempt_at = S.DONE, "", None, None
        company.fetched_at = timezone.now()
        company.save()
        self.stats.inc("done")
