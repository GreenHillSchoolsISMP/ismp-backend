"""Tests for ticket search and filters (Sprint 4, steps 1 and 2)."""
import itertools
from datetime import timedelta
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from freezegun import freeze_time
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    ServiceRequest,
    Subcategory,
    UserProfile,
)


def search():
    """URL of the search endpoint, found by name so any URL prefix works."""
    return reverse("ticket-search")



_counter = itertools.count(1)


class SearchTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.main = Campus.objects.create(name="Main")
        cls.north = Campus.objects.create(name="North")
        cls.it = Department.objects.create(name="IT")
        cls.estates = Department.objects.create(name="Estates")
        cls.it_cat = Category.objects.create(department=cls.it, name="Hardware")
        cls.est_cat = Category.objects.create(department=cls.estates, name="Repairs")
        cls.it_sub = Subcategory.objects.create(
            category=cls.it_cat, name="Printer", priority="P2", sla="8h"
        )
        cls.est_sub = Subcategory.objects.create(
            category=cls.est_cat, name="Door", priority="P3", sla="24h"
        )

        cls.officer = cls._user("officer", "Campus Action Officer", cls.main, cls.it)
        cls.officer2 = cls._user("officer2", "Campus Action Officer", cls.main, cls.it)
        cls.supervisor = cls._user("supervisor", "Department Supervisor", cls.main, cls.it)
        cls.head = cls._user("head", "Department Head", None, cls.it)
        cls.admin = cls._user("admin", "Administrator", None, None)
        cls.student = cls._user("student", "Student", cls.main, None)

    @staticmethod
    def _user(name, role, campus, department):
        user = get_user_model().objects.create_user(name, f"{name}@x.test", "pw")
        UserProfile.objects.create(
            user=user, role=role, campus=campus, department=department,
            full_name=name.title(),
        )
        return user

    def login(self, user):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client

    # -- factories -------------------------------------------------------

    def incident(self, campus=None, department=None, **kwargs):
        n = next(_counter)
        department = department or self.it
        category = self.it_cat if department == self.it else self.est_cat
        sub = self.it_sub if department == self.it else self.est_sub
        defaults = {
            "department": department,
            "category": category,
            "subcategory": sub,
            "campus": campus or self.main,
            "title": f"Incident {n}",
            "location": "Room 1",
            "description": "Something broke",
            "priority": "P2",
            "sla": "8h",
            "ticket_number": f"INC-T{n:04d}",
            "status": "OPEN",
        }
        defaults.update(kwargs)
        created_at = defaults.pop("created_at", None)
        obj = Incident.objects.create(**defaults)
        if created_at:
            Incident.objects.filter(pk=obj.pk).update(created_at=created_at)
            obj.refresh_from_db()
        return obj

    def service(self, campus=None, department=None, **kwargs):
        n = next(_counter)
        defaults = {
            "ticket_type": "SERVICE",
            "department": department or self.it,
            "campus": campus or self.main,
            "category": "Access",
            "title": f"Service {n}",
            "description": "Need access",
            "reportedBy": "Pat",
            "status": "OPEN",
            "ticketNumber": f"REQ-T{n:04d}",
        }
        defaults.update(kwargs)
        created_at = defaults.pop("created_at", None)
        obj = ServiceRequest.objects.create(**defaults)
        if created_at:
            ServiceRequest.objects.filter(pk=obj.pk).update(createdAt=created_at)
            obj.refresh_from_db()
        return obj

    def numbers(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        return [row["ticket_number"] for row in response.json()["results"]]


class PermissionTests(SearchTestBase):
    def setUp(self):
        self.mine = self.incident(title="mine")
        self.other_campus = self.incident(campus=self.north, title="north")
        self.other_dept = self.incident(department=self.estates, title="estates")
        self.mine_req = self.service(title="my request")
        self.north_req = self.service(campus=self.north)

    def test_anonymous_and_non_queue_roles_are_refused(self):
        for user in (None, self.student):
            self.assertEqual(self.login(user).get(search()).status_code, 403)

    def test_officer_sees_only_own_campus_and_department(self):
        found = self.numbers(self.login(self.officer).get(search()))
        self.assertCountEqual(
            found, [self.mine.ticket_number, self.mine_req.ticketNumber]
        )

    def test_department_head_sees_all_campuses_of_own_department(self):
        found = self.numbers(self.login(self.head).get(search()))
        self.assertCountEqual(
            found,
            [
                self.mine.ticket_number, self.other_campus.ticket_number,
                self.mine_req.ticketNumber, self.north_req.ticketNumber,
            ],
        )

    def test_admin_sees_everything(self):
        found = self.numbers(self.login(self.admin).get(search()))
        self.assertEqual(len(found), 5)

    def test_filters_cannot_widen_the_scope(self):
        client = self.login(self.officer)
        for query in (
            f"?campus={self.north.pk}",
            f"?department={self.estates.pk}",
            f"?campus={self.north.pk}&department={self.estates.pk}",
        ):
            self.assertEqual(self.numbers(client.get(search() + query)), [], query)

    def test_head_can_narrow_to_one_campus(self):
        found = self.numbers(
            self.login(self.head).get(search() + f"?campus={self.north.pk}")
        )
        self.assertCountEqual(
            found, [self.other_campus.ticket_number, self.north_req.ticketNumber]
        )

    def test_binned_tickets_are_excluded(self):
        Incident.objects.filter(pk=self.mine.pk).update(deleted_at=timezone.now())
        found = self.numbers(self.login(self.officer).get(search()))
        self.assertNotIn(self.mine.ticket_number, found)



class TextSearchTests(SearchTestBase):
    def test_matches_title_description_location_and_both_ticket_kinds(self):
        a = self.incident(title="Projector flickers")
        b = self.incident(description="the projector is dead")
        c = self.incident(location="Projector store")
        d = self.service(title="Projector loan")
        self.incident(title="Unrelated")
        found = self.numbers(self.login(self.officer).get(search() + "?q=projector"))
        self.assertCountEqual(
            found,
            [a.ticket_number, b.ticket_number, c.ticket_number, d.ticketNumber],
        )

    def test_ticket_number_prefix(self):
        a = self.incident()
        self.incident()
        found = self.numbers(
            self.login(self.officer).get(search() + f"?q={a.ticket_number[:-1]}")
        )
        self.assertIn(a.ticket_number, found)
        found = self.numbers(self.login(self.officer).get(search() + "?q=REQ-"))
        self.assertEqual(found, [])

    def test_no_match(self):
        self.incident(title="Printer jam")
        self.assertEqual(
            self.numbers(self.login(self.officer).get(search() + "?q=zebra")), []
        )

    def test_search_is_confined_to_scope(self):
        self.incident(campus=self.north, title="Secret projector")
        self.assertEqual(
            self.numbers(self.login(self.officer).get(search() + "?q=projector")), []
        )

    def test_too_long_query_is_rejected(self):
        response = self.login(self.officer).get(search() + "?q=" + "a" * 201)
        self.assertEqual(response.status_code, 400)
        self.assertIn("q", response.json())

    @skipUnless(connection.vendor == "postgresql", "full-text search is PostgreSQL only")
    def test_postgres_full_text_stems_words(self):
        a = self.incident(title="Printers are jammed")
        found = self.numbers(self.login(self.officer).get(search() + "?q=printer"))
        self.assertEqual(found, [a.ticket_number])

    @skipUnless(connection.vendor == "postgresql", "full-text search is PostgreSQL only")
    def test_postgres_search_can_use_the_gin_index(self):
        from django.db import connection as conn

        from ismp.campus_queue import get_queue_scope
        from ismp.ticket_search import build_querysets, parse_search_params

        _, scope = get_queue_scope(self.admin)
        params = parse_search_params({"q": "printer"}, self.admin)
        incidents, services = build_querysets(scope, params, timezone.now())
        with conn.cursor() as cursor:
            cursor.execute("SET enable_seqscan = off")
            cursor.execute("SET enable_indexscan = off") 
            for queryset, index in ((incidents, "inc_search_gin_idx"),
                                    (services, "req_search_gin_idx")):
                sql, sql_params = queryset.query.sql_with_params()
                cursor.execute("EXPLAIN " + sql, sql_params)
                plan = "\n".join(row[0] for row in cursor.fetchall())
                self.assertIn(index, plan)
            cursor.execute("RESET enable_seqscan")
            cursor.execute("RESET enable_indexscan") 


class AssignmentFilterTests(SearchTestBase):
    def setUp(self):
        self.mine = self.incident(assigned_to=self.officer, accepted_at=timezone.now())
        self.theirs = self.incident(assigned_to=self.officer2, accepted_at=timezone.now())
        self.free = self.incident()
        self.tagged = self.incident(assigned_to=self.officer2, auto_assigned=True)
        self.svc_mine = self.service(assigned_to=self.officer, accepted_at=timezone.now())
        self.client = self.login(self.supervisor)

    def test_me(self):
        found = self.numbers(self.client.get(search() + "?assigned=me"))
        self.assertEqual(found, [])  # supervisor owns nothing
        found = self.numbers(self.login(self.officer).get(search() + "?assigned=me"))
        self.assertCountEqual(found, [self.mine.ticket_number, self.svc_mine.ticketNumber])

    def test_unassigned_includes_auto_tagged_not_accepted(self):
        found = self.numbers(self.client.get(search() + "?assigned=unassigned"))
        self.assertCountEqual(found, [self.free.ticket_number, self.tagged.ticket_number])

    def test_assigned_excludes_auto_tagged_not_accepted(self):
        found = self.numbers(self.client.get(search() + "?assigned=assigned"))
        self.assertCountEqual(
            found,
            [self.mine.ticket_number, self.theirs.ticket_number, self.svc_mine.ticketNumber],
        )

    def test_assignee_id(self):
        found = self.numbers(self.client.get(search() + f"?assignee={self.officer2.pk}"))
        self.assertCountEqual(found, [self.theirs.ticket_number, self.tagged.ticket_number])

    def test_invalid_values(self):
        self.assertEqual(self.client.get(search() + "?assigned=nobody").status_code, 400)
        self.assertEqual(self.client.get(search() + "?assignee=abc").status_code, 400)


class SlaFilterTests(SearchTestBase):
    def setUp(self):
        now = timezone.now()
        self.breached = self.incident(sla_due_at=now - timedelta(hours=1))
        self.at_risk = self.incident(sla_due_at=now + timedelta(hours=1))
        self.on_track = self.incident(sla_due_at=now + timedelta(hours=5))
        self.no_sla = self.incident(sla_due_at=None)
        self.resolved = self.incident(
            sla_due_at=now - timedelta(hours=2), status="RESOLVED"
        )
        self.service_req = self.service()
        IncidentSlaEscalation.objects.create(
            incident=self.at_risk, episode=1, event_type="AT_RISK"
        )
        IncidentSlaEscalation.objects.create(
            incident=self.breached, episode=1, event_type="AT_RISK"
        )
        IncidentSlaEscalation.objects.create(
            incident=self.breached, episode=1, event_type="BREACHED"
        )
        self.client = self.login(self.supervisor)

    def get(self, query):
        return self.numbers(self.client.get(search() + query))

    def test_sla_states(self):
        self.assertEqual(self.get("?sla_state=breached"), [self.breached.ticket_number])
        self.assertEqual(self.get("?sla_state=at_risk"), [self.at_risk.ticket_number])
        self.assertEqual(self.get("?sla_state=on_track"), [self.on_track.ticket_number])
        self.assertEqual(self.get("?sla_state=no_sla"), [self.no_sla.ticket_number])

    def test_sla_states_combine(self):
        self.assertCountEqual(
            self.get("?sla_state=breached,at_risk"),
            [self.breached.ticket_number, self.at_risk.ticket_number],
        )

    def test_resolved_tickets_have_no_sla_state(self):
        for state in ("breached", "on_track", "no_sla", "at_risk"):
            self.assertNotIn(self.resolved.ticket_number, self.get(f"?sla_state={state}"))

    def test_service_requests_are_excluded_by_sla_filters(self):
        self.assertNotIn(self.service_req.ticketNumber, self.get("?sla_state=on_track,no_sla"))
        self.assertNotIn(self.service_req.ticketNumber, self.get("?escalation_tier=none"))

    def test_escalation_tier_uses_highest_event(self):
        self.assertEqual(self.get("?escalation_tier=breached"), [self.breached.ticket_number])
        self.assertEqual(self.get("?escalation_tier=at_risk"), [self.at_risk.ticket_number])
        self.assertCountEqual(
            self.get("?escalation_tier=none"),
            [self.on_track.ticket_number, self.no_sla.ticket_number],
        )

    def test_old_episode_events_are_ignored(self):
        self.on_track.sla_escalation_episode = 2
        self.on_track.save(update_fields=["sla_escalation_episode"])
        IncidentSlaEscalation.objects.create(
            incident=self.on_track, episode=1, event_type="BREACHED"
        )
        self.assertNotIn(self.on_track.ticket_number, self.get("?escalation_tier=breached"))
        self.assertIn(self.on_track.ticket_number, self.get("?escalation_tier=none"))

    def test_rows_report_sla_state_and_tier(self):
        rows = {
            row["ticket_number"]: row
            for row in self.client.get(search()).json()["results"]
        }
        self.assertEqual(rows[self.breached.ticket_number]["sla_state"], "BREACHED")
        self.assertEqual(rows[self.breached.ticket_number]["escalation_tier"], "BREACHED")
        self.assertEqual(rows[self.at_risk.ticket_number]["sla_state"], "AT_RISK")
        self.assertEqual(rows[self.on_track.ticket_number]["sla_state"], "ON_TRACK")
        self.assertEqual(rows[self.no_sla.ticket_number]["sla_state"], "NO_SLA")
        self.assertIsNone(rows[self.resolved.ticket_number]["sla_state"])
        self.assertIsNone(rows[self.service_req.ticketNumber]["sla_state"])

    def test_unknown_values_are_rejected(self):
        for query in ("?sla_state=late", "?escalation_tier=level9"):
            self.assertEqual(self.client.get(search() + query).status_code, 400)


class DateAndKindFilterTests(SearchTestBase):
    def setUp(self):
        tz = timezone.get_current_timezone()
        make = lambda y, m, d, h: timezone.datetime(y, m, d, h, 0, tzinfo=tz)
        self.first = self.incident(created_at=make(2026, 10, 1, 0))
        self.mid = self.incident(created_at=make(2026, 10, 15, 23))
        self.last = self.service(created_at=make(2026, 10, 31, 23))
        self.outside = self.incident(created_at=make(2026, 11, 1, 0))
        self.client = self.login(self.supervisor)

    def test_range_is_inclusive_of_both_days(self):
        found = self.numbers(
            self.client.get(search() + "?date_from=2026-10-01&date_to=2026-10-31")
        )
        self.assertCountEqual(
            found, [self.first.ticket_number, self.mid.ticket_number, self.last.ticketNumber]
        )

    def test_single_day(self):
        found = self.numbers(
            self.client.get(search() + "?date_from=2026-10-15&date_to=2026-10-15")
        )
        self.assertEqual(found, [self.mid.ticket_number])

    def test_open_ended(self):
        found = self.numbers(self.client.get(search() + "?date_from=2026-10-31"))
        self.assertCountEqual(found, [self.last.ticketNumber, self.outside.ticket_number])

    def test_bad_dates(self):
        for query in ("?date_from=31/10/2026", "?date_from=2026-10-31&date_to=2026-10-01"):
            self.assertEqual(self.client.get(search() + query).status_code, 400, query)

    def test_kind(self):
        found = self.numbers(self.client.get(search() + "?kind=service"))
        self.assertEqual(found, [self.last.ticketNumber])
        found = self.numbers(self.client.get(search() + "?kind=incident"))
        self.assertNotIn(self.last.ticketNumber, found)
        self.assertEqual(self.client.get(search() + "?kind=problem").status_code, 400)

    def test_existing_queue_filters_still_work(self):
        self.mid.status = "IN_PROGRESS"
        self.mid.save(update_fields=["status"])
        found = self.numbers(self.client.get(search() + "?state=in_progress&priority=p2"))
        self.assertEqual(found, [self.mid.ticket_number])


class PagingAndOrderingTests(SearchTestBase):
    ORDERINGS = (
        "created_at", "-created_at", "priority", "-priority",
        "status", "-status", "required_by", "-required_by",
    )

    def setUp(self):
        base = timezone.now() - timedelta(days=60)
        statuses = ["OPEN", "IN_PROGRESS", "PENDING_PARTS", "RESOLVED"]
        for i in range(17):
            self.incident(
                created_at=base + timedelta(hours=2 * i),
                priority=["P1", "P2", "P3", "P4"][i % 4],
                status=statuses[i % 4],
                required_by=(base + timedelta(days=i)) if i % 3 else None,
            )
        for i in range(14):
            self.service(
                created_at=base + timedelta(hours=2 * i + 1),
                status=["SUBMITTED", "OPEN", "IN_PROGRESS"][i % 3],
                required_by=(base + timedelta(days=i)) if i % 2 else None,
            )
        self.client = self.login(self.supervisor)

    def all_pages(self, ordering, size):
        collected, page = [], 1
        while True:
            body = self.client.get(
                search() + f"?ordering={ordering}&page_size={size}&page={page}"
            ).json()
            collected += [row["ticket_number"] for row in body["results"]]
            if page >= body["total_pages"]:
                return collected, body
            page += 1

    def test_pages_add_up_to_the_full_ordered_list_for_every_ordering(self):
        for ordering in self.ORDERINGS:
            full = self.numbers(
                self.client.get(search() + f"?ordering={ordering}&page_size=100")
            )
            self.assertEqual(len(full), 31)
            for size in (4, 7, 10):
                paged, body = self.all_pages(ordering, size)
                self.assertEqual(paged, full, f"{ordering} size {size}")
                self.assertEqual(body["count"], 31)

    def test_ordering_semantics(self):
        rows = self.client.get(search() + "?ordering=priority&page_size=100").json()["results"]
        priorities = [r["priority"] for r in rows if r["priority"]]
        self.assertEqual(priorities, sorted(priorities))
        self.assertTrue(all(r["priority"] is None for r in rows[len(priorities):]))
        rows = self.client.get(search() + "?ordering=-required_by&page_size=100").json()["results"]
        values = [r["required_by"] for r in rows]
        present = [v for v in values if v]
        self.assertEqual(present, sorted(present, reverse=True))
        self.assertTrue(all(v is None for v in values[len(present):]))

    def test_page_beyond_the_end_is_empty(self):
        body = self.client.get(search() + "?page=99").json()
        self.assertEqual(body["results"], [])
        self.assertEqual(body["count"], 31)

    def test_invalid_paging(self):
        for query in ("?page=0", "?page=x", "?page_size=0", "?page_size=101", "?ordering=bogus"):
            self.assertEqual(self.client.get(search() + query).status_code, 400, query)

    def test_query_count_does_not_grow_with_the_number_of_tickets(self):
        from django.db import connection as conn
        from django.test.utils import CaptureQueriesContext

        counts = []
        for size in (2, 30):
            with CaptureQueriesContext(conn) as queries:
                self.client.get(search() + f"?page_size={size}")
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1], counts)

    def test_default_page_size(self):
        body = self.client.get(search()).json()
        self.assertEqual(body["page_size"], 25)
        self.assertEqual(len(body["results"]), 25)
        self.assertEqual(body["total_pages"], 2)

@freeze_time("2026-11-04 08:00:00+03:00")
class SlaClockFieldsTests(SearchTestBase):
    def setUp(self):
        now = timezone.now()
        self.running = self.incident(
            sla_due_at=now + timedelta(days=2), sla_target_minutes=1440
        )
        self.paused_late = self.incident(
            status="PENDING_PARTS",
            sla_due_at=now - timedelta(days=1),
            sla_target_minutes=240,
            sla_paused_at=now,
            sla_remaining_seconds=3600,
        )
        self.no_sla = self.incident(sla_due_at=None)
        self.client = self.login(self.supervisor)

    def rows(self, query=""):
        response = self.client.get(search() + query)
        return {r["ticket_number"]: r for r in response.data["results"]}

    def test_rows_carry_the_clock_fields(self):
        rows = self.rows()

        running = rows[self.running.ticket_number]
        self.assertEqual(running["sla_clock"], "running")
        self.assertEqual(running["sla_target_minutes"], 1440)
        self.assertGreater(running["sla_remaining_minutes"], 0)
        self.assertFalse(running["sla_paused"])

        paused = rows[self.paused_late.ticket_number]
        self.assertEqual(paused["sla_clock"], "paused")
        self.assertTrue(paused["sla_paused"])
        self.assertEqual(paused["sla_remaining_minutes"], 60)
        self.assertEqual(paused["sla_percent_elapsed"], 75.0)

        bare = rows[self.no_sla.ticket_number]
        self.assertIsNone(bare["sla_clock"])
        self.assertIsNone(bare["sla_remaining_minutes"])

    def test_service_rows_carry_the_clock_fields(self):
        ticket = self.service(
            sla_due_at=timezone.now() + timedelta(days=2),
            sla_target_minutes=480,
        )

        row = self.rows()[ticket.ticketNumber]

        self.assertEqual(row["sla_clock"], "running")
        self.assertEqual(row["sla_target_minutes"], 480)
        self.assertGreater(row["sla_remaining_minutes"], 0)
        self.assertIsNotNone(row["sla_due_at"])

    def test_a_paused_overdue_ticket_is_not_breached(self):
        breached = self.client.get(search() + "?sla_state=breached")
        on_track = self.client.get(search() + "?sla_state=on_track")

        self.assertNotIn(
            self.paused_late.ticket_number,
            [r["ticket_number"] for r in breached.data["results"]],
        )
        self.assertIn(
            self.paused_late.ticket_number,
            [r["ticket_number"] for r in on_track.data["results"]],
        )
        self.assertEqual(
            self.rows()[self.paused_late.ticket_number]["sla_state"],
            "ON_TRACK",
        )