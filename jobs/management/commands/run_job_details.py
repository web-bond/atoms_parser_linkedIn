from jobs.management.commands._details_base import DetailsCommand
from jobs.services.details_service import JobDetailsWorker


class Command(DetailsCommand):
    help = "Part 2 - Details: fetch full job info for jobs saved by Search."
    worker_class = JobDetailsWorker
