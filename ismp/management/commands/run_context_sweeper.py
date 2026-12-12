"""Revoke contexts that have run out of time, even when nobody is looking.

A context expires two ways: it has not been used for a while (the idle clock),
or it was created too long ago to keep using (the absolute clock). Expiry is
implemented as revocation -- a partial index predicate cannot contain ``now()``,
so "expired" has to become a stored ``revoked_at``. That write has to happen on
a schedule, because a context that only expires when it is next used is a
context that never expires for a stolen handle: the thief's next request would
touch it and slide the idle clock forever.

``resolve`` also revokes on sight, so this sweep is the safety net rather than
the only mechanism. Running both is deliberate: the request path covers the
handle in use, the sweep covers the ones abandoned.

Run it the way the other evaluators run::

    python manage.py run_context_sweeper --interval 300

It uses no human scope. The work is not somebody's, so it does not borrow an
Administrator account and it does not appear in the audit trail against a
person who was asleep -- :func:`ismp.access.system_scope` names the actor.
"""

import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from ismp import access, context_service

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 300


class Command(BaseCommand):
    help = (
        "Revoke expired role contexts on a fixed interval until stopped. "
        "Idle and absolute deadlines are both enforced."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=DEFAULT_INTERVAL_SECONDS,
            help=f"Seconds to wait between runs (default: {DEFAULT_INTERVAL_SECONDS}).",
        )
        parser.add_argument(
            "--max-runs",
            type=int,
            default=None,
            help="Stop after this many runs (default: run until stopped).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Sweep once and exit; for cron or a one-off repair.",
        )

    def handle(self, *args, **options):
        interval = options["interval"]
        max_runs = options["max_runs"]
        if interval <= 0:
            raise CommandError("--interval must be greater than zero.")
        if max_runs is not None and max_runs <= 0:
            raise CommandError("--max-runs must be greater than zero.")

        # Resolved up front so a typo in the job name fails before the loop
        # rather than on every tick.
        actor = access.system_scope(access.SYSTEM_CONTEXT_SWEEP)

        if options["once"]:
            self.sweep(actor)
            return

        self.stdout.write(f"Context sweeper started (every {interval} seconds).")
        runs = 0
        try:
            while True:
                self.sweep(actor)
                runs += 1
                if max_runs is not None and runs >= max_runs:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Context sweeper stopped.")

    def sweep(self, actor):
        close_old_connections()
        if not access.placements_enabled():
            # Nothing to sweep: on an un-migrated deployment the table is empty
            # and contexts are never created. Saying so once is clearer than a
            # silent zero every five minutes.
            self.stdout.write(
                "Role placements are disabled; nothing to sweep."
            )
            return 0
        try:
            count = context_service.sweep_expired()
        except Exception:
            logger.exception("Context sweep failed; will retry.")
            self.stderr.write(
                self.style.ERROR("Context sweep failed; will retry next run.")
            )
            return 0
        if count:
            self.stdout.write(f"{actor.name}: revoked {count} expired context(s).")
        return count
