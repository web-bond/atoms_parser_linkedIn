from jobs.management.commands._details_base import DetailsCommand
from jobs.services.details_service import CompanyDetailsWorker


class Command(DetailsCommand):
    help = "Part 2 - Details: enrich companies (companies with more jobs first)."
    worker_class = CompanyDetailsWorker
