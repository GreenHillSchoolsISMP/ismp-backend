from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    ImmutableAuditEntryError,
    Incident,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

User = get_user_model()


class AuditImmutabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(name="Facilities")
        campus = Campus.objects.create(name="Kibuli")
        category = Category.objects.create(
            department=department, name="Electrical"
        )
        subcategory = Subcategory.objects.create(
            category=category, name="Lighting", priority="P3", sla="24 hours"
        )
        cls.incident = Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title="Broken light",
            location="Block A",
            description="The light is out.",
            priority="P3",
            sla="24 hours",
            ticket_number="INC-20261110-0001",
        )
        cls.actor = User.objects.create_user("audit.actor", password="x")
        UserProfile.objects.create(
            user=cls.actor,
            role="Department Supervisor",
            full_name="Sam Supervisor",
        )

    def make_entry(self, **overrides):
        values = {
            "field": "priority",
            "old_value": "P3",
            "new_value": "P1",
            "reason": "Urgent",
        }
        values.update(overrides)
        return record_audit(
            "incident",
            self.incident,
            self.actor,
            TicketAuditEntry.ACTION_PRIORITY_CHANGED,
            **values,
        )

    def test_entry_records_actor_and_ticket_snapshots(self):
        entry = self.make_entry()
        entry.refresh_from_db()
        self.assertEqual(entry.actor, self.actor)
        self.assertEqual(entry.actor_name, "Sam Supervisor")
        self.assertEqual(entry.actor_role, "Department Supervisor")
        self.assertEqual(entry.ticket_number, "INC-20261110-0001")
        self.assertEqual(entry.field, "priority")
        self.assertEqual(entry.old_value, "P3")
        self.assertEqual(entry.new_value, "P1")
        self.assertIsNotNone(entry.created_at)

    def test_entry_without_actor_has_blank_snapshots(self):
        entry = record_audit(
            "incident",
            self.incident,
            None,
            TicketAuditEntry.ACTION_AUTO_CLOSED,
        )
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.actor_name, "")
        self.assertEqual(entry.actor_role, "")

    def test_created_at_can_be_set_when_the_entry_is_created(self):
        moment = timezone.now() - timedelta(days=1)
        entry = self.make_entry(created_at=moment)
        entry.refresh_from_db()
        self.assertEqual(entry.created_at, moment)

    def test_saving_an_existing_entry_is_refused(self):
        entry = self.make_entry()
        entry.new_value = "P2"
        with self.assertRaises(ImmutableAuditEntryError):
            entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.new_value, "P1")

    def test_deleting_an_entry_is_refused(self):
        entry = self.make_entry()
        with self.assertRaises(ImmutableAuditEntryError):
            entry.delete()
        self.assertTrue(TicketAuditEntry.objects.filter(pk=entry.pk).exists())

    def test_bulk_update_is_refused(self):
        entry = self.make_entry()
        with self.assertRaises(ImmutableAuditEntryError):
            TicketAuditEntry.objects.filter(pk=entry.pk).update(
                new_value="P4"
            )
        entry.refresh_from_db()
        self.assertEqual(entry.new_value, "P1")

    def test_bulk_delete_is_refused(self):
        self.make_entry()
        with self.assertRaises(ImmutableAuditEntryError):
            TicketAuditEntry.objects.all().delete()
        self.assertEqual(TicketAuditEntry.objects.count(), 1)

    def test_bulk_update_method_is_refused(self):
        entry = self.make_entry()
        entry.new_value = "P4"
        with self.assertRaises(ImmutableAuditEntryError):
            TicketAuditEntry.objects.bulk_update([entry], ["new_value"])

    def test_deleting_a_user_with_audit_history_is_blocked(self):
        entry = self.make_entry()
        with self.assertRaises(ProtectedError):
            self.actor.delete()
        entry.refresh_from_db()
        self.assertEqual(entry.actor, self.actor)