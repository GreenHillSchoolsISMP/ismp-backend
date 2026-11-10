from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, full_name, is_staff=False):
    user = User.objects.create_user(
        username, password="test-password", is_staff=is_staff
    )
    UserProfile.objects.create(user=user, role=role, full_name=full_name)
    return user


class AuditLogApiTests(APITestCase):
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
        base = {
            "department": department,
            "category": category,
            "subcategory": subcategory,
            "campus": campus,
            "title": "Broken light",
            "location": "Block A",
            "description": "The light is out.",
            "priority": "P3",
            "sla": "24 hours",
        }
        cls.incident = Incident.objects.create(
            ticket_number="INC-20261110-6001", **base
        )
        cls.other_incident = Incident.objects.create(
            ticket_number="INC-20261110-6002", **base
        )
        cls.admin = make_user(
            "log.admin", "Administrator", "Ada Admin", is_staff=True
        )
        cls.officer = make_user(
            "log.officer", "Campus Action Officer", "Olu Officer"
        )
        cls.staff = make_user("log.staff", "Staff", "Sam Staff")

    def setUp(self):
        self.client.force_authenticate(self.admin)

    def when(self, day, hour=10):
        return timezone.make_aware(datetime(2026, 11, day, hour, 0))

    def add(self, ticket, actor, action, **kwargs):
        return record_audit("incident", ticket, actor, action, **kwargs)

    def make_three(self):
        a = self.add(
            self.incident,
            self.officer,
            TicketAuditEntry.ACTION_PRIORITY_CHANGED,
            field="priority",
            old_value="P3",
            new_value="P1",
            reason="Urgent",
            created_at=self.when(1),
        )
        b = self.add(
            self.other_incident,
            self.admin,
            TicketAuditEntry.ACTION_STATUS_CHANGED,
            field="status",
            old_value="OPEN",
            new_value="IN_PROGRESS",
            created_at=self.when(5),
        )
        c = self.add(
            self.incident,
            self.admin,
            TicketAuditEntry.ACTION_REASSIGNED,
            field="assigned_to",
            old_value="alice",
            new_value="bob",
            reason="Workload",
            created_at=self.when(9),
        )
        return a, b, c

    def ids(self, response):
        return [row["id"] for row in response.data["results"]]

    def get_list(self, **params):
        return self.client.get(reverse("audit-log-list"), params)

    def test_list_is_newest_first_with_all_fields(self):
        a, b, c = self.make_three()
        response = self.get_list()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["count"], 3)
        self.assertEqual(self.ids(response), [c.id, b.id, a.id])
        row = response.data["results"][2]
        self.assertEqual(row["ticket_number"], "INC-20261110-6001")
        self.assertEqual(row["kind"], "incident")
        self.assertFalse(row["ticket_deleted"])
        self.assertEqual(row["action"], "PRIORITY_CHANGED")
        self.assertEqual(row["action_label"], "Priority changed")
        self.assertEqual(row["field"], "priority")
        self.assertEqual(row["old_value"], "P3")
        self.assertEqual(row["new_value"], "P1")
        self.assertEqual(row["reason"], "Urgent")
        self.assertEqual(row["actor_id"], self.officer.pk)
        self.assertEqual(row["actor_name"], "Olu Officer")
        self.assertEqual(row["actor_role"], "Campus Action Officer")
        self.assertIsNotNone(row["created_at"])

    def test_filter_by_ticket(self):
        _a, b, _c = self.make_three()
        response = self.get_list(ticket="INC-20261110-6002")
        self.assertEqual(self.ids(response), [b.id])

    def test_filter_by_one_or_more_actions(self):
        a, b, c = self.make_three()
        response = self.get_list(action="PRIORITY_CHANGED,REASSIGNED")
        self.assertEqual(self.ids(response), [c.id, a.id])
        response = self.get_list(action="STATUS_CHANGED")
        self.assertEqual(self.ids(response), [b.id])

    def test_filter_by_actor(self):
        a, _b, _c = self.make_three()
        response = self.get_list(actor=self.officer.pk)
        self.assertEqual(self.ids(response), [a.id])

    def test_filter_by_date_range(self):
        a, b, c = self.make_three()
        response = self.get_list(date_from="2026-11-05", date_to="2026-11-05")
        self.assertEqual(self.ids(response), [b.id])
        response = self.get_list(date_from="2026-11-05")
        self.assertEqual(self.ids(response), [c.id, b.id])
        response = self.get_list(date_to="2026-11-05")
        self.assertEqual(self.ids(response), [b.id, a.id])

    def test_search(self):
        a, b, c = self.make_three()
        self.assertEqual(self.ids(self.get_list(search="workload")), [c.id])
        self.assertEqual(self.ids(self.get_list(search="Olu")), [a.id])
        self.assertEqual(
            self.ids(self.get_list(search="INC-20261110-6002")), [b.id]
        )

    def test_filters_combine(self):
        _a, _b, c = self.make_three()
        response = self.get_list(ticket="INC-20261110-6001", actor=self.admin.pk)
        self.assertEqual(self.ids(response), [c.id])

    def test_invalid_filters_are_rejected(self):
        self.make_three()
        cases = (
            {"actor": "abc"},
            {"date_from": "not-a-date"},
            {"date_to": "2026-13-45"},
            {"date_from": "2026-11-09", "date_to": "2026-11-01"},
        )
        for params in cases:
            with self.subTest(params=params):
                response = self.get_list(**params)
                self.assertEqual(response.status_code, 400)

    def test_pagination(self):
        for index in range(25):
            self.add(
                self.incident,
                self.admin,
                TicketAuditEntry.ACTION_FIELD_EDITED,
                field="title",
                created_at=self.when(1, hour=0) + timedelta(minutes=index)
            )
        response = self.get_list(page_size=10)
        self.assertEqual(response.data["count"], 25)
        self.assertEqual(len(response.data["results"]), 10)
        self.assertIsNotNone(response.data["next"])
        last = self.get_list(page=3, page_size=10)
        self.assertEqual(len(last.data["results"]), 5)
        self.assertIsNone(last.data["next"])

    def test_entries_of_binned_tickets_are_included_and_flagged(self):
        a, b, c = self.make_three()
        Incident.objects.filter(pk=self.incident.pk).update(
            deleted_at=timezone.now()
        )
        response = self.get_list()
        self.assertEqual(response.data["count"], 3)
        flags = {
            row["id"]: row["ticket_deleted"]
            for row in response.data["results"]
        }
        self.assertTrue(flags[a.id])
        self.assertTrue(flags[c.id])
        self.assertFalse(flags[b.id])

    def test_detail_view(self):
        a, _b, _c = self.make_three()
        response = self.client.get(reverse("audit-log-detail", args=[a.id]))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["id"], a.id)
        self.assertEqual(response.data["ticket_title"], "Broken light")
        self.assertEqual(response.data["ticket_status"], "OPEN")
        self.assertEqual(response.data["new_value"], "P1")

    def test_detail_of_unknown_entry_is_404(self):
        response = self.client.get(reverse("audit-log-detail", args=[999999]))
        self.assertEqual(response.status_code, 404)

    def test_actions_endpoint_lists_distinct_types(self):
        self.make_three()
        response = self.client.get(reverse("audit-log-actions"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["value"] for item in response.data["actions"]],
            ["PRIORITY_CHANGED", "REASSIGNED", "STATUS_CHANGED"],
        )

    def test_actors_endpoint_lists_each_person_once(self):
        self.make_three()
        response = self.client.get(reverse("audit-log-actors"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.data["actors"],
            [
                {
                    "id": self.admin.pk,
                    "name": "Ada Admin",
                    "role": "Administrator",
                },
                {
                    "id": self.officer.pk,
                    "name": "Olu Officer",
                    "role": "Campus Action Officer",
                },
            ],
        )

    def test_actors_use_latest_snapshot_and_survive_deactivation(self):
        self.make_three()
        UserProfile.objects.filter(user=self.officer).update(
            full_name="Olu Renamed", role="Department Supervisor"
        )
        officer = User.objects.get(pk=self.officer.pk)
        self.add(
            self.incident,
            officer,
            TicketAuditEntry.ACTION_FIELD_EDITED,
            field="title",
            created_at=self.when(12),
        )
        officer.is_active = False
        officer.save()

        response = self.client.get(reverse("audit-log-actors"))
        self.assertEqual(response.status_code, 200, response.content)
        actors = response.data["actors"]
        self.assertEqual(
            [actor["name"] for actor in actors], ["Ada Admin", "Olu Renamed"]
        )
        self.assertEqual(actors[1]["id"], self.officer.pk)
        self.assertEqual(actors[1]["role"], "Department Supervisor")

    def test_actors_exclude_system_events(self):
        self.add(
            self.incident,
            None,
            TicketAuditEntry.ACTION_STATUS_CHANGED,
            field="status",
            old_value="OPEN",
            new_value="CLOSED",
            created_at=self.when(2),
        )
        response = self.client.get(reverse("audit-log-actors"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data, {"actors": []})

    def test_non_administrators_are_refused(self):
        a, _b, _c = self.make_three()
        urls = (
            reverse("audit-log-list"),
            reverse("audit-log-detail", args=[a.id]),
            reverse("audit-log-actions"),
            reverse("audit-log-actors"),
        )
        for user in (self.officer, self.staff):
            self.client.force_authenticate(user)
            for url in urls:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(None)
        for url in urls:
            with self.subTest(user="anonymous", url=url):
                self.assertIn(self.client.get(url).status_code, (401, 403))

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_enforced_mode_needs_the_administrator_role(self):
        self.make_three()
        role_admin = make_user("log.role", "Administrator", "Role Admin")
        self.client.force_authenticate(role_admin, token="test-token")
        self.assertEqual(
            self.client.get(reverse("audit-log-list")).status_code, 200
        )
        self.client.force_authenticate(self.staff, token="test-token")
        self.assertEqual(
            self.client.get(reverse("audit-log-list")).status_code, 403
        )

    def test_the_log_is_read_only(self):
        a, _b, _c = self.make_three()
        for url in (
            reverse("audit-log-list"),
            reverse("audit-log-detail", args=[a.id]),
        ):
            for method in ("post", "put", "patch", "delete"):
                with self.subTest(method=method, url=url):
                    response = getattr(self.client, method)(url)
                    self.assertEqual(response.status_code, 405)
        self.assertEqual(TicketAuditEntry.objects.count(), 3)