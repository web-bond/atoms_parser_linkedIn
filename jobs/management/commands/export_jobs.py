from django.core.management.base import BaseCommand

from jobs.models import Company, Job
from jobs.services.export_service import export


class Command(BaseCommand):
    help = "Export jobs with company data to CSV / XLSX. Can be run at any time, unprocessed fields stay empty."

    def add_arguments(self, parser):
        parser.add_argument("--format", choices=["csv", "xlsx", "both"], default="both")
        parser.add_argument("--query-id", type=int, help="Only jobs of this search query.")
        parser.add_argument("--status", action="append", help="Job status filter (repeatable), e.g. --status done.")
        parser.add_argument("--output-dir", help="Default: exports/")

    def handle(self, *args, **opts):
        for path, n in export(opts["format"], opts["output_dir"], opts["query_id"], opts["status"]):
            self.stdout.write(f"{path}: {n} rows")
        jobs = Job.objects.count()
        with_company = Job.objects.filter(company__status="done").count()
        self.stdout.write(
            f"Jobs: {jobs}, details done: {Job.objects.filter(status='done').count()}, "
            f"with company details: {with_company} ({with_company * 100 // max(jobs, 1)}%), "
            f"companies done: {Company.objects.filter(status='done').count()}/{Company.objects.exclude(slug=None).count()}"
        )
