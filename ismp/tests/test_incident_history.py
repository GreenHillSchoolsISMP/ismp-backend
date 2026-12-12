import pytest
from django.contrib.auth.models import User
from django.test import override_settings
from rest_framework.test import APIClient

from django.utils import timezone

from ismp.models import (
    Campus,
    Category,
    Incident,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

HISTORY_URL = "/api/v1/incidents/history/"


@pytest.fixture
def history_data(db):
    user = User.objects.create_user(
        username="historyuser",
        password="testpassword",
    )

    other_user = User.objects.create_user(
        username="otherhistoryuser",
        password="testpassword",
    )

    campus = Campus.objects.create(
        name="History Test Campus",
        location="Kampala",
    )

    ict_category = Category.objects.create(name="ICT")
    facilities_category = Category.objects.create(name="Facilities")

    ict_subcategory = Subcategory.objects.create(
        category=ict_category,
        name="Laptop Hardware",
        priority="P2",
        sla="8 hours",
    )

    facilities_subcategory = Subcategory.objects.create(
        category=facilities_category,
        name="Broken Window",
        priority="P3",
        sla="24 hours",
    )

    user_incidents = []

    for number in range(12):
        status_value = "OPEN" if number % 2 == 0 else "RESOLVED"

        category = (
            ict_category
            if number % 2 == 0
            else facilities_category
        )

        subcategory = (
            ict_subcategory
            if category == ict_category
            else facilities_subcategory
        )

        incident = Incident.objects.create(
            requester=user,
            reporter_name="History User",
            reporter_email="history@example.com",
            category=category,
            subcategory=subcategory,
            campus=campus,
            title=f"History incident {number}",
            location="Block A",
            description="Testing incident history.",
            priority=subcategory.priority,
            sla=subcategory.sla,
            ticket_number=f"INC-HISTORY-{number:04d}",
            status=status_value,
        )

        user_incidents.append(incident)

    other_incident = Incident.objects.create(
        requester=other_user,
        reporter_name="Other User",
        reporter_email="other@example.com",
        category=ict_category,
        subcategory=ict_subcategory,
        campus=campus,
        title="Another user's incident",
        location="Block B",
        description="This incident must not appear in the user's history.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-HISTORY-OTHER",
        status="OPEN",
    )

    # An anonymous incident should be visible to an administrator,
    # but not included in a requester's personal history.
    anonymous_incident = Incident.objects.create(
        requester=None,
        reporter_name="Anonymous Reporter",
        reporter_email="anonymous@example.com",
        category=facilities_category,
        subcategory=facilities_subcategory,
        campus=campus,
        title="Anonymous incident",
        location="Block C",
        description="Testing an anonymous incident.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-HISTORY-ANON",
        status="OPEN",
    )

    return {
        "user": user,
        "other_user": other_user,
        "campus": campus,
        "ict_category": ict_category,
        "facilities_category": facilities_category,
        "user_incidents": user_incidents,
        "other_incident": other_incident,
        "anonymous_incident": anonymous_incident,
    }


@pytest.mark.django_db
def test_anonymous_user_cannot_access_incident_history(history_data):
    client = APIClient()

    response = client.get(HISTORY_URL)

    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_user_sees_only_their_own_incident_history(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(HISTORY_URL)

    assert response.status_code == 200
    assert response.data["count"] == 12

    returned_ticket_numbers = {
        incident["ticket_number"]
        for incident in response.data["results"]
    }

    assert "INC-HISTORY-OTHER" not in returned_ticket_numbers
    assert "INC-HISTORY-ANON" not in returned_ticket_numbers


@pytest.mark.django_db
def test_incident_history_can_filter_by_status(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(
        HISTORY_URL,
        {"status": "RESOLVED"},
    )

    assert response.status_code == 200
    assert response.data["count"] == 6

    assert all(
        incident["status"] == "RESOLVED"
        for incident in response.data["results"]
    )


@pytest.mark.django_db
def test_incident_history_can_filter_by_category(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    category_id = history_data["ict_category"].id

    response = client.get(
        HISTORY_URL,
        {"category": category_id},
    )

    assert response.status_code == 200
    assert response.data["count"] == 6

    assert all(
        incident["category"] == category_id
        for incident in response.data["results"]
    )


@pytest.mark.django_db
def test_incident_history_supports_pagination(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(
        HISTORY_URL,
        {"page": 1, "page_size": 5},
    )

    assert response.status_code == 200
    assert response.data["count"] == 12
    assert response.data["next"] is not None
    assert len(response.data["results"]) == 5


@pytest.mark.django_db
def test_incident_history_returns_latest_status(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    incident = history_data["user_incidents"][0]
    incident.status = "IN_PROGRESS"
    incident.save()

    response = client.get(
        HISTORY_URL,
        {"page_size": 20},
    )

    assert response.status_code == 200

    matching_incident = next(
        item
        for item in response.data["results"]
        if item["ticket_number"] == incident.ticket_number
    )

    assert matching_incident["status"] == "IN_PROGRESS"


@pytest.mark.django_db
def test_incident_history_rejects_invalid_status(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(
        HISTORY_URL,
        {"status": "NOT_A_STATUS"},
    )

    assert response.status_code == 400


@pytest.mark.django_db
def test_administrator_can_see_all_incidents(history_data):
    admin_user = User.objects.create_superuser(
        username="historyadmin",
        email="admin@example.com",
        password="testpassword",
    )

    client = APIClient()
    client.force_authenticate(user=admin_user)

    response = client.get(
        HISTORY_URL,
        {"page_size": 100, "scope": "all"},
    )

    assert response.status_code == 200
    assert response.data["count"] == 14

    returned_ticket_numbers = {
        incident["ticket_number"]
        for incident in response.data["results"]
    }

    assert "INC-HISTORY-OTHER" in returned_ticket_numbers
    assert "INC-HISTORY-ANON" in returned_ticket_numbers


# Edge case tests for category filtering in incident history view.
@pytest.mark.django_db
def test_incident_history_rejects_non_numeric_category(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(
        HISTORY_URL,
        {"category": "abc"},
    )

    assert response.status_code == 400
    assert response.data["detail"] == "Category must be a valid category ID."


@pytest.mark.django_db
def test_incident_history_rejects_nonexistent_category(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])

    response = client.get(
        HISTORY_URL,
        {"category": 999999},
    )

    assert response.status_code == 400
    assert response.data["detail"] == "Category not found."

@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_administrator_role_sees_every_incident(history_data):
    admin_user = User.objects.create_user(username="history-role-admin")
    UserProfile.objects.create(user=admin_user, role="Administrator")

    client = APIClient()
    client.force_authenticate(user=admin_user, token="admin-token")
    response = client.get(HISTORY_URL, {"page_size": 100, "scope": "all"})

    assert response.status_code == 200
    assert response.data["count"] == 14


@pytest.mark.parametrize(
    "flags",
    (
        {"is_staff": True},
        {"is_superuser": True},
        {"is_staff": True, "is_superuser": True},
    ),
)
@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_django_flags_alone_do_not_widen_the_history(
    history_data,
    flags,
):
    flag_holder = User.objects.create_user(
        username="history-flags-" + "-".join(sorted(flags)),
        **flags,
    )
    UserProfile.objects.create(user=flag_holder, role="Staff")

    client = APIClient()
    client.force_authenticate(user=flag_holder, token="flag-token")
    response = client.get(HISTORY_URL, {"page_size": 100, "scope": "all"})

    assert response.status_code == 200
    assert response.data["count"] == 0


@override_settings(ISMP_AUTH_ENFORCED=False)
@pytest.mark.django_db
def test_without_enforcement_a_superuser_still_sees_every_incident(
    history_data,
):
    flag_holder = User.objects.create_user(
        username="history-local-superuser",
        is_superuser=True,
    )

    client = APIClient()
    client.force_authenticate(user=flag_holder)
    response = client.get(HISTORY_URL, {"page_size": 100, "scope": "all"})

    assert response.status_code == 200
    assert response.data["count"] == 14


SERVICE_HISTORY_URL = "/api/v1/service-requests/"


def _row(response, ticket_number, key="ticket_number"):
    return next(
        item for item in response.data["results"] if item[key] == ticket_number
    )


@pytest.mark.django_db
def test_incident_history_names_the_officer_who_accepted_the_ticket(history_data):
    officer = User.objects.create_user(username="accepting.officer", password="x")
    incident = history_data["user_incidents"][0]
    incident.assigned_to = officer
    incident.auto_assigned = True
    incident.accepted_at = timezone.now()
    incident.save()

    client = APIClient()
    client.force_authenticate(user=history_data["user"])
    response = client.get(HISTORY_URL, {"page_size": 20})

    row = _row(response, incident.ticket_number)
    assert row["is_assigned"] is True
    assert row["assigned_to_name"] == "accepting.officer"


@pytest.mark.django_db
def test_incident_history_hides_an_auto_assignment_nobody_accepted(history_data):
    officer = User.objects.create_user(username="suggested.officer", password="x")
    incident = history_data["user_incidents"][1]
    incident.assigned_to = officer
    incident.auto_assigned = True
    incident.accepted_at = None
    incident.save()

    client = APIClient()
    client.force_authenticate(user=history_data["user"])
    response = client.get(HISTORY_URL, {"page_size": 20})

    row = _row(response, incident.ticket_number)
    assert row["is_assigned"] is False
    assert row["assigned_to_name"] is None


@pytest.mark.django_db
def test_incident_history_marks_an_unassigned_ticket_as_unassigned(history_data):
    client = APIClient()
    client.force_authenticate(user=history_data["user"])
    response = client.get(HISTORY_URL, {"page_size": 20})

    assert response.data["results"]
    for row in response.data["results"]:
        assert row["is_assigned"] is False
        assert row["assigned_to_name"] is None


@pytest.mark.django_db
def test_incident_history_does_not_query_per_row_for_the_officer(
    history_data, django_assert_max_num_queries
):
    officer = User.objects.create_user(username="busy.officer", password="x")
    for incident in history_data["user_incidents"]:
        incident.assigned_to = officer
        incident.accepted_at = timezone.now()
        incident.save()

    client = APIClient()
    client.force_authenticate(user=history_data["user"])
    # The cost must not grow with the number of tickets on the page.
    with django_assert_max_num_queries(25):
        response = client.get(HISTORY_URL, {"page_size": 20})

    assert response.status_code == 200
    assert all(row["assigned_to_name"] == "busy.officer" for row in response.data["results"])


@pytest.mark.django_db
def test_service_request_history_names_the_officer_who_accepted_it(history_data):
    requester = history_data["user"]
    officer = User.objects.create_user(username="service.officer", password="x")
    accepted = ServiceRequest.objects.create(
        ticketNumber="REQ-HISTORY-0001",
        ticket_type="SERVICE",
        requester=requester,
        campus=history_data["campus"],
        category="Transport",
        title="Book a bus",
        service_location="Main reception",
        description="Please book a bus.",
        urgency="HIGH",
        status="IN_PROGRESS",
        reportedBy="History User",
        assigned_to=officer,
        auto_assigned=False,
        accepted_at=timezone.now(),
    )
    waiting = ServiceRequest.objects.create(
        ticketNumber="REQ-HISTORY-0002",
        ticket_type="SERVICE",
        requester=requester,
        campus=history_data["campus"],
        category="Transport",
        title="Book a minibus",
        service_location="Main reception",
        description="Please book a minibus.",
        urgency="HIGH",
        status="SUBMITTED",
        reportedBy="History User",
    )

    client = APIClient()
    client.force_authenticate(user=requester)
    response = client.get(SERVICE_HISTORY_URL, {"page_size": 20})

    assert response.status_code == 200
    taken = _row(response, accepted.ticketNumber, key="ticketNumber")
    assert taken["is_assigned"] is True
    assert taken["assigned_to_name"] == "service.officer"
    open_row = _row(response, waiting.ticketNumber, key="ticketNumber")
    assert open_row["is_assigned"] is False
    assert open_row["assigned_to_name"] is None
