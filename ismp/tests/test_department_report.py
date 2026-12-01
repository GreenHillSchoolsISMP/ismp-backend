from datetime import timedelta
from itertools import count

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

_user_numbers = count(1)
_incident_numbers = count(1)


def make_user(role, campus=None, department=None, full_name=""):
    number = next(_user_numbers)
    user = get_user_model().objects.create_user(
        username=f"department-report-{number}",
        password="test-password",
    )
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
        full_name=full_name,
    )
    return user


@pytest.fixture
def report_context(db):
    department = Department.objects.create(name="Facilities")
    other_department = Department.objects.create(name="ICT")
    campus = Campus.objects.create(name="Kibuli")
    other_campus = Campus.objects.create(name="Kampala")
    category = Category.objects.create(
        department=department,
        name="Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Lighting",
        priority="P3",
        sla="24 hours",
    )
    supervisor = make_user(
        "Department Supervisor",
        campus=campus,
        department=department,
    )
    technician = make_user(
        "Campus Action Officer",
        campus=campus,
        department=department,
        full_name="Alex Technician",
    )
    client = APIClient()
    client.force_authenticate(supervisor)
    return {
        "client": client,
        "department": department,
        "other_department": other_department,
        "campus": campus,
        "other_campus": other_campus,
        "category": category,
        "subcategory": subcategory,
        "technician": technician,
    }


def make_incident(context, **overrides):
    fields = {
        "department": context["department"],
        "category": context["category"],
        "subcategory": context["subcategory"],
        "campus": context["campus"],
        "title": "Broken light",
        "location": "Block A",
        "description": "The light is not working.",
        "priority": "P3",
        "sla": "24 hours",
        "ticket_number": f"INC-REPORT-{next(_incident_numbers):05d}",
    }
    fields.update(overrides)
    return Incident.objects.create(**fields)


def make_service_request(context, **overrides):
    fields = {
        "ticket_type": "SERVICE",
        "department": context["department"],
        "campus": context["campus"],
        "category": "Transport",
        "description": "Book a vehicle.",
        "reportedBy": "Requester",
    }
    fields.update(overrides)
    return ServiceRequest.objects.create(**fields)


def report(context, **params):
    return context["client"].get(reverse("department-report"), params)


def test_report_returns_separate_incident_and_service_request_statistics(
    report_context,
):
    technician = report_context["technician"]
    make_incident(
        report_context,
        assigned_to=technician,
        status="IN_PROGRESS",
    )
    make_incident(report_context, status="PENDING")
    make_service_request(
        report_context,
        assigned_to=technician,
        status="SUBMITTED",
    )
    make_service_request(report_context, status="RESOLVED")
    make_service_request(report_context, ticket_type="INCIDENT")

    response = report(report_context)

    assert response.status_code == 200
    assert response.data["item_type"] == "all"
    assert response.data["summary"] == {
        "incidents": 2,
        "service_requests": 2,
        "total": 4,
    }
    assert response.data["incidents"]["total"] == 2
    assert response.data["incidents"]["by_status"] == [
        {"status": "OPEN", "label": "Open", "count": 0},
        {"status": "IN_PROGRESS", "label": "In Progress", "count": 1},
        {"status": "PENDING", "label": "Pending", "count": 1},
        {"status": "PENDING_PARTS", "label": "Pending Parts", "count": 0},
        
        {"status": "REOPENED", "label": "Reopened", "count": 0},
        {"status": "RESOLVED", "label": "Resolved", "count": 0},
        {"status": "CLOSED", "label": "Closed", "count": 0},
        
    ]
    assert response.data["incidents"]["by_category"] == [
        {"category": "Electrical", "count": 2},
    ]
    assert response.data["service_requests"]["total"] == 2
    assert response.data["service_requests"]["by_category"] == [
        {"category": "Transport", "count": 2},
    ]
    assert response.data["service_requests"]["sla"] is None


def test_incident_and_service_request_filters_keep_a_stable_response_shape(
    report_context,
):
    make_incident(report_context)
    make_service_request(report_context)

    incident_response = report(report_context, item_type="incident")
    service_response = report(report_context, item_type="service_request")

    assert incident_response.status_code == 200
    assert incident_response.data["summary"] == {
        "incidents": 1,
        "service_requests": None,
        "total": 1,
    }
    assert incident_response.data["incidents"] is not None
    assert incident_response.data["service_requests"] is None

    assert service_response.status_code == 200
    assert service_response.data["summary"] == {
        "incidents": None,
        "service_requests": 1,
        "total": 1,
    }
    assert service_response.data["incidents"] is None
    assert service_response.data["service_requests"] is not None


def test_invalid_item_type_is_rejected(report_context):
    response = report(report_context, item_type="both")

    assert response.status_code == 400
    assert response.data == {
        "item_type": "Choose incident, service_request, or all."
    }


def test_report_date_filters_use_record_creation_dates(report_context):
    incident = make_incident(report_context)
    service_request = make_service_request(report_context)
    Incident.objects.filter(pk=incident.pk).update(
        created_at=timezone.now() - timedelta(days=10),
    )
    ServiceRequest.objects.filter(pk=service_request.pk).update(
        createdAt=timezone.now() - timedelta(days=10),
    )
    make_incident(report_context)
    make_service_request(report_context)

    response = report(
        report_context,
        **{"from": timezone.localdate().isoformat()},
    )

    assert response.status_code == 200
    assert response.data["summary"] == {
        "incidents": 1,
        "service_requests": 1,
        "total": 2,
    }
    assert response.data["period"]["to"] is None


@pytest.mark.parametrize(
    ("from_date", "to_date"),
    [
        ("not-a-date", None),
        ("2026-02-30", None),
        ("2026-03-02", "2026-03-01"),
    ],
)
def test_invalid_date_ranges_are_rejected(
    report_context,
    from_date,
    to_date,
):
    params = {}
    if from_date is not None:
        params["from"] = from_date
    if to_date is not None:
        params["to"] = to_date

    response = report(report_context, **params)

    assert response.status_code == 400


def test_incident_sla_counts_follow_deadline_and_resolution_timestamps(
    report_context,
):
    now = timezone.now()
    make_incident(
        report_context,
        sla_due_at=now - timedelta(hours=2),
        status="RESOLVED",
        resolved_at=now - timedelta(hours=3),
    )
    make_incident(
        report_context,
        sla_due_at=now - timedelta(hours=2),
        status="RESOLVED",
        resolved_at=now - timedelta(hours=1),
    )
    make_incident(
        report_context,
        sla_due_at=now - timedelta(minutes=1),
        status="IN_PROGRESS",
    )
    make_incident(
        report_context,
        sla_due_at=now + timedelta(hours=1),
        status="OPEN",
    )
    make_incident(
        report_context,
        sla_due_at=None,
        status="OPEN",
    )
    make_incident(
        report_context,
        sla_due_at=now - timedelta(hours=1),
        status="CLOSED",
        resolved_at=None,
    )

    response = report(report_context, item_type="incident")

    assert response.status_code == 200
    assert response.data["incidents"]["sla"] == {
        "met": 1,
        "breached": 2,
        "pending": 1,
        "not_measured": 2,
        "compliance_rate": 33.3,
    }


def test_empty_report_returns_zero_counts_and_null_sla_rate(report_context):
    response = report(report_context)

    assert response.status_code == 200
    assert response.data["summary"] == {
        "incidents": 0,
        "service_requests": 0,
        "total": 0,
    }
    assert len(response.data["incidents"]["by_status"]) == len(
        Incident.STATUS_CHOICES
    )
    assert response.data["incidents"]["sla"] == {
        "met": 0,
        "breached": 0,
        "pending": 0,
        "not_measured": 0,
        "compliance_rate": None,
    }
    assert response.data["service_requests"]["by_status"]
    assert response.data["service_requests"]["sla"] is None


def test_technician_counts_include_assigned_and_unassigned_records(
    report_context,
):
    technician = report_context["technician"]
    make_incident(report_context, assigned_to=technician)
    make_incident(report_context)
    make_service_request(report_context, assigned_to=technician)

    response = report(report_context)

    assert response.status_code == 200
    assert response.data["incidents"]["by_technician"] == [
        {
            "technician_id": None,
            "technician_name": "Unassigned",
            "count": 1,
        },
        {
            "technician_id": technician.pk,
            "technician_name": "Alex Technician",
            "count": 1,
        },
    ]
    assert response.data["service_requests"]["by_technician"] == [
        {
            "technician_id": technician.pk,
            "technician_name": "Alex Technician",
            "count": 1,
        },
    ]


def test_report_is_restricted_to_supervisor_campus_and_department(
    report_context,
):
    make_incident(report_context)
    make_service_request(report_context)
    make_incident(
        report_context,
        campus=report_context["other_campus"],
    )
    make_service_request(
        report_context,
        campus=report_context["other_campus"],
    )
    make_incident(
        report_context,
        department=report_context["other_department"],
    )
    make_service_request(
        report_context,
        department=report_context["other_department"],
    )

    response = report(
        report_context,
        campus_id=report_context["other_campus"].pk,
        department_id=report_context["other_department"].pk,
    )

    assert response.status_code == 200
    assert response.data["summary"] == {
        "incidents": 1,
        "service_requests": 1,
        "total": 2,
    }


def test_only_scoped_department_supervisors_can_view_report(report_context):
    client = report_context["client"]
    client.force_authenticate(
        make_user(
            "Campus Action Officer",
            campus=report_context["campus"],
            department=report_context["department"],
        )
    )
    assert client.get(reverse("department-report")).status_code == 403

    client.force_authenticate(
        make_user(
            "Department Supervisor",
            campus=report_context["campus"],
        )
    )
    assert client.get(reverse("department-report")).status_code == 403

    client.force_authenticate(user=None)
    assert client.get(reverse("department-report")).status_code in (401, 403)


def test_department_report_is_documented_in_openapi(report_context):
    response = report_context["client"].get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    operation = response.data["paths"][
        "/api/v1/reports/department/"
    ]["get"]
    parameters = {parameter["name"] for parameter in operation["parameters"]}
    assert {"from", "to", "item_type"} <= parameters
    assert "200" in operation["responses"]
