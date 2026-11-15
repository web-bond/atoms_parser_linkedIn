import json
import signal

from django.core.management.base import BaseCommand, CommandError


class DetailsCommand(BaseCommand):
    worker_class = None

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, help="Max records to process in this run.")
        parser.add_argument("--loop", action="store_true",
                            help="Keep running: wait for new and deferred records, pause on persistent rate limits.")
        parser.add_argument("--retry-failed", action="store_true", help="Reset attempts of failed records first.")
        parser.add_argument("--force", action="store_true", help="Ignore a pause left by a previous run (manual override).")
        parser.add_argument("--batch-size", type=int, default=10)

    def handle(self, *args, **opts):
        # Graceful stop: claimed records go back to the queue, nothing is lost
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        signal.signal(signal.SIGINT, signal.default_int_handler)

        worker = self.worker_class(batch_size=opts["batch_size"], loop=opts["loop"])
        if opts["retry_failed"]:
            self.stdout.write(f"Failed records reset: {worker.retry_failed()}")
        try:
            worker.run(limit=opts["limit"], force=opts["force"])
        except KeyboardInterrupt:
            raise CommandError("Stopped. Unprocessed records returned to the queue, run the command again to continue.")
        finally:
            self.stdout.write(self.format_report(worker))

    @staticmethod
    def format_report(worker):
        state = worker.state
        report = worker.report()
        lines = [
            f"=== {worker.label}: state {state.state if state else '-'}"
            + (f" ({state.reason})" if state and state.reason else ""),
            f"This run: {json.dumps(report['run'])}, requests {report['requests']}, "
            f"rate limited (999/429) {report['rate_limited_999']}, duration {report['duration_sec']}s",
            f"Queue: {json.dumps(report['queue'])}",
        ]
        if state and state.paused_until and state.state != "idle":
            lines.append(f"Paused until {state.paused_until:%Y-%m-%d %H:%M} UTC")
        return "\n".join(lines)
