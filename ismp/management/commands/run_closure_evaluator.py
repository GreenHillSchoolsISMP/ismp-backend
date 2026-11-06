import logging
import time

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 900


class Command(BaseCommand):
    help = (
        "Run close_resolved_tickets (24-hour reminder and 48-hour automatic "
        "closure) repeatedly on a fixed interval until stopped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=DEFAULT_INTERVAL_SECONDS,
            help="Seconds to wait between runs (default: 900).",
        )
        parser.add_argument(
            "--max-runs",
            type=int,
            default=None,
            help="Stop after this many runs (default: run until stopped).",
        )

    def handle(self, *args, **options):
        interval = options["interval"]
        max_runs = options["max_runs"]
        if interval <= 0:
            raise CommandError("--interval must be greater than zero.")
        if max_runs is not None and max_runs <= 0:
            raise CommandError("--max-runs must be greater than zero.")

        self.stdout.write(
            f"Closure evaluator started (every {interval} seconds)."
        )
        runs = 0
        try:
            while True:
                self.run_check()
                runs += 1
                if max_runs is not None and runs >= max_runs:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Closure evaluator stopped.")

    def run_check(self):
        # Drop stale database connections between long sleeps.
        close_old_connections()
        try:
            call_command("close_resolved_tickets")
        except Exception:
            logger.exception("Closure check failed; will retry.")
            self.stderr.write(
                self.style.ERROR("Closure check failed; will retry next run.")
            )