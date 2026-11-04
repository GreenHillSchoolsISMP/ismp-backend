from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from ismp.models import ServiceRequest


def make_service(**overrides):
    fields = {
        "ticket_type": "SERVICE",
        "category": "Transport",
        "description": "Book a bus",
        "reportedBy": "Pat",
        "urgency": "HIGH",
        "status": "IN_PROGRESS",
    }
    fields.update(overrides)
    return ServiceRequest.objects.create(**fields)


def run(*args):
    out = StringIO()
    call_command("backfill_sla_clock", *args, stdout=out)
    return out.getvalue()


class ServiceBackfillCommandTests(TestCase):
    def test_a_dry_run_changes_nothing(self):
        ticket = make_service()

        output = run("--dry-run", "--kind", "service")

        ticket.refresh_from_db()
        self.assertIsNone(ticket.sla_clock_started_at)
        self.assertIsNone(ticket.sla_due_at)
        self.assertIn("DRY RUN", output)
        self.assertIn("examined=1", output)

    def test_an_open_service_request_gets_a_clock_from_creation(self):
        ticket = make_service(urgency="HIGH")

        run("--kind", "service")

        ticket.refresh_from_db()
        self.assertEqual(ticket.sla_target_minutes, 480)
        self.assertEqual(ticket.sla_clock_started_at, ticket.createdAt)
        self.assertIsNotNone(ticket.sla_due_at)
        self.assertIsNone(ticket.sla_paused_at)

    def test_a_second_run_skips_tickets_that_already_have_a_clock(self):
        make_service()
        run("--kind", "service")

        output = run("--kind", "service")

        self.assertIn("examined=0", output)

    def test_the_default_leaves_service_requests_alone(self):
        ticket = make_service()

        run()

        ticket.refresh_from_db()
        self.assertIsNone(ticket.sla_clock_started_at)

    def test_a_request_on_hold_is_stored_paused_with_a_date(self):
        ticket = make_service(status="PENDING_PARTS")

        run("--kind", "service")

        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.sla_paused_at)
        self.assertIsNotNone(ticket.sla_remaining_seconds)
        self.assertIsNotNone(ticket.sla_due_at)

    def test_resolved_and_unknown_urgency_are_skipped(self):
        resolved = make_service(status="RESOLVED")
        unknown = make_service(urgency="")

        output = run("--kind", "service")

        resolved.refresh_from_db()
        unknown.refresh_from_db()
        self.assertIsNone(resolved.sla_clock_started_at)
        self.assertIsNone(unknown.sla_clock_started_at)
        self.assertIn("skipped_no_target=1", output)