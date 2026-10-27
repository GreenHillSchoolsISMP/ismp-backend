import logging
import time

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 300


class Command(BaseCommand):
    help = (
        "Run the SLA breach evaluator (check_sla_escalations) repeatedly "
        "on a fixed interval until stopped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=DEFAULT_INTERVAL_SECONDS,
            help="Seconds to wait between checks (default: 300).",
        )
        parser.add_argument(
            "--max-runs",
            type=int,
            default=None,
            help="Stop after this many checks (default: run until stopped).",
        )

    def handle(self, *args, **options):
        interval = options["interval"]
        max_runs = options["max_runs"]
        if interval <= 0:
            raise CommandError("--interval must be greater than zero.")
        if max_runs is not None and max_runs <= 0:
            raise CommandError("--max-runs must be greater than zero.")

        self.stdout.write(
            f"SLA evaluator started (every {interval} seconds)."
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
            self.stdout.write("SLA evaluator stopped.")

    def run_check(self):
        # Drop stale database connections between long sleeps.
        close_old_connections()
        try:
            call_command("check_sla_escalations")
        except Exception:
            logger.exception("SLA evaluator check failed; will retry.")
            self.stderr.write(
                self.style.ERROR("SLA check failed; will retry next run.")
            )
