import unittest

from django.db import DatabaseError, connection, transaction
from django.test import TestCase

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    TicketAuditEntry,
)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "The append-only trigger only exists on PostgreSQL.",
)
class AuditDatabaseTriggerTests(TestCase):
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
            ticket_number="INC-20261110-5501",
        )

    def make_entry(self):
        return record_audit(
            "incident",
            self.incident,
            None,
            TicketAuditEntry.ACTION_PRIORITY_CHANGED,
            field="priority",
            old_value="P3",
            new_value="P1",
        )

    def test_inserting_entries_still_works(self):
        entry = self.make_entry()
        self.assertTrue(TicketAuditEntry.objects.filter(pk=entry.pk).exists())

    def test_raw_sql_update_is_rejected(self):
        entry = self.make_entry()
        with (
            self.assertRaises(DatabaseError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE ismp_ticketauditentry SET new_value = %s "
                "WHERE id = %s",
                ["tampered", entry.pk],
            )
        entry.refresh_from_db()
        self.assertEqual(entry.new_value, "P1")

    def test_raw_sql_delete_is_rejected(self):
        entry = self.make_entry()
        with (
            self.assertRaises(DatabaseError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "DELETE FROM ismp_ticketauditentry WHERE id = %s",
                [entry.pk],
            )
        self.assertTrue(TicketAuditEntry.objects.filter(pk=entry.pk).exists())