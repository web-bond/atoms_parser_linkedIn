import signal

from django.core.management.base import BaseCommand, CommandError

from jobs.models import SearchQuery
from jobs.services.search_service import AlreadyRunning, SearchService


class Command(BaseCommand):
    help = "Part 1 - Search: collect job cards for search queries and save them to the database."

    def add_arguments(self, parser):
        parser.add_argument("--query-id", type=int, action="append", help="Query id (repeatable). Default: all active.")
        parser.add_argument("--resume", action="store_true", help="Continue the last interrupted/failed run.")
        parser.add_argument("--max-pages", type=int, help="Max pages per slice (for quick tests).")

    def handle(self, *args, **opts):
        # Graceful stop (kill / admin "stop"): run is marked interrupted and can be resumed
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        signal.signal(signal.SIGINT, signal.default_int_handler)

        queries = SearchQuery.objects.select_related("country")
        queries = queries.filter(pk__in=opts["query_id"]) if opts["query_id"] else queries.filter(is_active=True)
        if not queries:
            raise CommandError("No search queries found. Add one in the admin.")

        service = SearchService(max_pages=opts["max_pages"])
        for query in queries:
            self.stdout.write(f"Search: {query}")
            try:
                run = service.run(query, resume=opts["resume"])
            except AlreadyRunning as exc:
                self.stderr.write(str(exc))
                continue
            except KeyboardInterrupt:
                raise CommandError("Stopped. Progress saved, continue with --resume.")
            self.stdout.write(
                f"  run #{run.pk} {run.status}: slices {run.slices_done}/{run.slices_total}, "
                f"pages {run.pages_fetched}, seen {run.jobs_seen}, new {run.jobs_created}, errors {run.errors_count}"
            )
        self.stdout.write(f"HTTP requests: {service.client.requests_count}, bans: {service.client.bans_count}")
