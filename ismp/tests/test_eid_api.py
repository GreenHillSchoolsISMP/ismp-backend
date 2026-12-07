import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Service,
    ServiceRequest,
    Subcategory,
    WorkOrder,
)

BASE = "/api/v1/operations/"
SECRET_EMAIL = "parent.secret@example.com"
SECRET_TEXT = "child was hurt near the gate"


@override_settings(EID_API_TOKENS=["test-token"])
class EidApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.now = now
        cls.kibuli = Campus.objects.create(name="Kibuli")
        cls.gis = Campus.objects.create(name="Greenhill International (GIS)")
        Campus.objects.create(name="Buwaate")
        cls.dept = Department.objects.create(name="ICT")
        cat = Category.objects.create(department=cls.dept, name="ICT")
        sub = Subcategory.objects.create(category=cat, name="Network", priority="P2", sla="4h")
        cls.sub, cls.cat = sub, cat
        n = [0]

        def inc(status="OPEN", priority="P3", campus=None, due=None, resolved=None,
                created=None, deleted=False, paused=False, assigned=None):
            n[0] += 1
            i = Incident.objects.create(
                category=cat, subcategory=sub, campus=campus or cls.kibuli, department=cls.dept,
                title=f"Incident {n[0]}", location="Block A", description=SECRET_TEXT,
                reporter_name="Jane Parent", reporter_email=SECRET_EMAIL, reporter_phone="0700000000",
                priority=priority, sla="4h", ticket_number=f"INC-{n[0]:04d}", status=status,
                sla_due_at=due, resolved_at=resolved,
                sla_paused_at=now if paused else None,
                deleted_at=now if deleted else None,
            )
            if created:
                Incident.objects.filter(pk=i.pk).update(created_at=created)
            return i

        cls.overdue_p1 = inc("OPEN", "P1", due=now - timedelta(hours=2))
        cls.escalated = inc("IN_PROGRESS", "P3", due=now + timedelta(hours=5))
        IncidentSlaEscalation.objects.create(incident=cls.escalated, episode=1, event_type="TIER2_ELAPSED")
        inc("RESOLVED", "P3", due=now + timedelta(hours=1), resolved=now - timedelta(hours=1),
            created=now - timedelta(hours=49))  # met, 48h to resolve
        inc("CLOSED", "P4", campus=cls.gis, due=now - timedelta(hours=30),
            resolved=now - timedelta(hours=5), created=now - timedelta(hours=53))  # late, 48h
        inc("OPEN", "P3", due=now - timedelta(hours=9), paused=True)  # paused: not overdue
        inc("OPEN", "P2", deleted=True)  # excluded
        inc("OPEN", "P3", created=now - timedelta(days=500))  # outside default window

        svc = Service.objects.create(name="Projector", description="d", department=cls.dept,
                                     approval_person="HOD", fulfilment_target="1d")
        m = [0]

        def req(status="SUBMITTED", **kw):
            m[0] += 1
            return ServiceRequest.objects.create(
                ticket_type="SERVICE", status=status, service=kw.pop("service", svc),
                department=cls.dept, campus=kw.pop("campus", cls.kibuli), category="Facilities",
                description=SECRET_TEXT, reportedBy="Jane Parent", title=f"Req {m[0]}",
                urgency="HIGH", **kw,
            )

        req("PENDING_APPROVAL")
        req("OPEN", required_by=now - timedelta(days=1))  # overdue
        done = req("RESOLVED", resolved_at=now, required_by=now + timedelta(days=1))
        ServiceRequest.objects.filter(pk=done.pk).update(createdAt=now - timedelta(hours=10))
        req("CLOSED", declined_at=now)  # declined
        req("OPEN", deleted_at=now)  # excluded
        req("OPEN", service=None, service_other="Cake")
        WorkOrder.objects.create(title="Fix tap", department=cls.dept, campus=cls.kibuli,
                                 due_date=timezone.localdate() - timedelta(days=2), assignee_name="Joe Plumber",
                                 completion_note="secret note")
        WorkOrder.objects.create(title="Paint", department=cls.dept, campus=cls.gis, status="COMPLETED",
                                 due_date=timezone.localdate() - timedelta(days=2))

    def setUp(self):
        self.c = APIClient()
        self.c.credentials(HTTP_AUTHORIZATION="Bearer test-token")

    # ---- access
    def test_no_token_is_401(self):
        r = APIClient().get(BASE + "incidents/dashboard/")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r["WWW-Authenticate"], "Bearer")

    def test_wrong_token_is_401(self):
        c = APIClient(); c.credentials(HTTP_AUTHORIZATION="Bearer nope")
        self.assertEqual(c.get(BASE + "incidents/").status_code, 401)

    @override_settings(EID_API_TOKENS=[""])
    def test_empty_configured_token_never_matches(self):
        c = APIClient(); c.credentials(HTTP_AUTHORIZATION="Bearer ")
        self.assertEqual(c.get(BASE + "incidents/").status_code, 401)

    def test_read_only(self):
        for path in ("incidents/", "work-orders/", "incidents/dashboard/"):
            self.assertEqual(self.c.post(BASE + path, {}).status_code, 405)
            self.assertEqual(self.c.delete(BASE + path).status_code, 405)

    # ---- incident dashboard
    def test_incident_dashboard_numbers(self):
        r = self.c.get(BASE + "incidents/dashboard/")
        self.assertEqual(r.status_code, 200)
        s = r.json()["summary"]
        self.assertEqual(s["total"], 5)  # deleted and old ones excluded
        self.assertEqual(s["open"], 2)
        self.assertEqual(s["in_progress"], 1)
        self.assertEqual(s["resolved"], 1)
        self.assertEqual(s["closed"], 1)
        self.assertEqual(s["overdue"], 1)  # paused one is not overdue
        self.assertEqual(s["escalated"], 1)
        self.assertEqual(s["serious_open"], 1)  # P1 open
        self.assertEqual(s["avg_resolution_hours"], 48.0)
        self.assertEqual(s["avg_resolution_days"], 2.0)
        self.assertEqual(s["sla"]["met"], 1)
        self.assertEqual(s["sla"]["breached"], 2)  # one late + one overdue
        self.assertEqual(s["sla"]["compliance_rate"], 33.3)

    def test_incident_dashboard_breakdowns(self):
        d = self.c.get(BASE + "incidents/dashboard/").json()
        campus = {x["label"]: x["incidents"] for x in d["by_campus"]}
        self.assertEqual(campus, {"Kibuli": 4, "Greenhill International (GIS)": 1})
        self.assertEqual(d["by_campus"][0]["code"], "kibuli")
        self.assertEqual({x["code"]: x["incidents"] for x in d["by_priority"]},
                         {"p1": 1, "p2": 0, "p3": 3, "p4": 1})
        self.assertEqual({x["code"]: x["incidents"] for x in d["by_source"]}, {"public": 0, "portal": 5})
        self.assertEqual(sum(x["incidents"] for x in d["by_month"]), 5)
        self.assertGreaterEqual(len(d["by_month"]), 12)
        cov = {x["label"]: x for x in d["coverage"]}
        self.assertEqual(cov["Buwaate"]["months_with_records"], 0)
        self.assertEqual(cov["Kibuli"]["months_with_records"] + len(cov["Kibuli"]["months_without_records"]),
                         len(d["by_month"]))

    def test_needs_attention(self):
        d = self.c.get(BASE + "incidents/dashboard/").json()
        by_ref = {x["reference"]: x for x in d["needs_attention"]}
        self.assertEqual(set(by_ref), {self.overdue_p1.ticket_number, self.escalated.ticket_number})
        self.assertEqual(by_ref[self.overdue_p1.ticket_number]["reasons"], ["overdue", "serious_open"])
        self.assertEqual(by_ref[self.escalated.ticket_number]["reasons"], ["escalated"])

    def test_dashboard_campus_filter_and_dates(self):
        d = self.c.get(BASE + "incidents/dashboard/", {"campus": self.gis.id}).json()
        self.assertEqual(d["summary"]["total"], 1)
        d = self.c.get(BASE + "incidents/dashboard/", {"start": "2020-01-01", "end": "2026-12-31"}).json()
        self.assertEqual(d["summary"]["total"], 6)  # includes the 500-day-old one

    def test_empty_window_matches_eid_shape(self):
        d = self.c.get(BASE + "incidents/dashboard/", {"start": "2001-01-01", "end": "2001-03-31"}).json()
        self.assertEqual(d["summary"]["total"], 0)
        self.assertIsNone(d["summary"]["avg_resolution_days"])
        self.assertEqual([m["month"] for m in d["by_month"]], ["2001-01", "2001-02", "2001-03"])
        for key in ("start", "end", "summary", "by_campus", "by_category", "by_priority",
                    "by_source", "by_month", "coverage", "needs_attention"):
            self.assertIn(key, d)

    def test_bad_params(self):
        self.assertEqual(self.c.get(BASE + "incidents/dashboard/", {"start": "12/01/2026"}).status_code, 400)
        self.assertEqual(self.c.get(BASE + "incidents/dashboard/", {"start": "2026-02-01", "end": "2026-01-01"}).status_code, 400)
        self.assertEqual(self.c.get(BASE + "incidents/", {"campus": "x"}).status_code, 400)
        self.assertEqual(self.c.get(BASE + "incidents/", {"status": "BOGUS"}).status_code, 400)

    # ---- service request dashboard
    def test_service_dashboard(self):
        d = self.c.get(BASE + "service-requests/dashboard/").json()
        s = d["summary"]
        self.assertEqual(s["total"], 5)
        self.assertEqual(s["pending_approval"], 1)
        self.assertEqual(s["completed"], 1)
        self.assertEqual(s["declined"], 1)
        self.assertEqual(s["overdue"], 1)
        self.assertEqual(s["avg_fulfilment_hours"], 10.0)
        self.assertEqual(s["completion_rate"], 25.0)  # 1 of 4 non-declined
        services = {x["label"]: x["requests"] for x in d["by_service"]}
        self.assertEqual(services, {"Projector": 4, "Cake": 1})
        self.assertEqual(sum(x["requests"] for x in d["by_month"]), 5)

    # ---- lists
    def test_incident_list_is_paginated_and_pii_free(self):
        r = self.c.get(BASE + "incidents/", {"page_size": 2})
        body = r.json()
        self.assertEqual(body["count"], 6)  # no default date window on lists; deleted excluded
        self.assertEqual(len(body["results"]), 2)
        text = json.dumps(self.c.get(BASE + "incidents/", {"page_size": 200}).json())
        for secret in (SECRET_EMAIL, "Jane Parent", "0700000000", SECRET_TEXT):
            self.assertNotIn(secret, text)

    def test_incident_list_filters(self):
        r = self.c.get(BASE + "incidents/", {"status": "open", "priority": "p1"}).json()
        self.assertEqual(r["count"], 1)
        row = r["results"][0]
        self.assertTrue(row["overdue"])
        self.assertTrue(row["campus"] == "Kibuli")
        esc = self.c.get(BASE + "incidents/", {"status": "IN_PROGRESS"}).json()["results"][0]
        self.assertEqual(esc["escalation_tier"], 2)

    def test_service_request_list(self):
        r = self.c.get(BASE + "service-requests/").json()
        self.assertEqual(r["count"], 5)
        text = json.dumps(r)
        for secret in ("Jane Parent", SECRET_TEXT):
            self.assertNotIn(secret, text)
        cake = [x for x in r["results"] if x["service"] == "Cake"]
        self.assertEqual(len(cake), 1)
        self.assertEqual(self.c.get(BASE + "service-requests/", {"status": "PENDING_APPROVAL"}).json()["count"], 1)

    def test_work_orders(self):
        r = self.c.get(BASE + "work-orders/").json()
        self.assertEqual(r["count"], 2)
        text = json.dumps(r)
        self.assertNotIn("Joe Plumber", text)
        self.assertNotIn("secret note", text)
        overdue = self.c.get(BASE + "work-orders/", {"overdue": "true"}).json()
        self.assertEqual(overdue["count"], 1)
        self.assertEqual(overdue["results"][0]["title"], "Fix tap")
        self.assertTrue(overdue["results"][0]["assigned"])

    def test_query_counts_are_bounded(self):
        # One count and one page, however many rows: no per-row queries.
        with self.assertNumQueries(2):
            self.c.get(BASE + "incidents/", {"page_size": 50})
        with self.assertNumQueries(2):
            self.c.get(BASE + "service-requests/", {"page_size": 50})
        with self.assertNumQueries(2):
            self.c.get(BASE + "work-orders/", {"page_size": 50})