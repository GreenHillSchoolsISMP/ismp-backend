"""Tests for the profile, settings, notification, bin and app-content APIs.

These endpoints give the backend ownership of the data the frontend used to
keep in `localStorage` (profile, settings, notifications, the bin) and of the
content that used to be hard-coded dummy data (popular FAQs, popular
departments, version facts).
"""

import pytest
from rest_framework.test import APIClient

from ismp.models import (
    AppInfo,
    Campus,
    Category,
    Department,
    GeneralFaq,
    Notification,
    PopularDepartment,
    Subcategory,
    ServiceRequest,
    UserProfile,
    UserSession,
)


@pytest.fixture
def client():
    return APIClient()


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_profile_endpoint_returns_identity_and_auth_facts(client):
    response = client.get("/api/v1/profile/")

    assert response.status_code == 200

    body = response.json()

    for field in (
        "full_name",
        "username",
        "email",
        "phone",
        "role",
        "bio",
        "avatar",
        "two_factor",
        "login_alerts",
        "last_login_at",
        "password_changed_at",
        "initials",
    ):
        assert field in body

    assert body["username"] == "okello.john"


@pytest.mark.django_db
def test_profile_endpoint_persists_updates(client):
    response = client.patch(
        "/api/v1/profile/",
        {
            "full_name": "Nabwire Grace",
            "phone": "+256 70 123 4567",
            "role": "Teacher",
            "bio": "Science teacher.",
        },
        format="json",
    )

    assert response.status_code == 200

    body = response.json()

    assert body["full_name"] == "Nabwire Grace"
    assert body["role"] == "Teacher"
    assert body["initials"] == "NG"

    profile = UserProfile.objects.get(user__username="okello.john")

    assert profile.full_name == "Nabwire Grace"
    assert profile.phone == "+256 70 123 4567"


@pytest.mark.django_db
def test_profile_endpoint_links_campus_and_department(client):
    campus = Campus.objects.create(name="Greenhill Buwaate", location="Buwaate")
    department = Department.objects.create(name="ICT")

    response = client.patch(
        "/api/v1/profile/",
        {"campus": campus.id, "department": department.id},
        format="json",
    )

    assert response.status_code == 200

    body = response.json()

    assert body["campus"] == campus.id
    assert body["campus_name"] == "Greenhill Buwaate"
    assert body["department"] == department.id
    assert body["department_name"] == "ICT"


@pytest.mark.django_db
def test_profile_endpoint_updates_email_and_rejects_taken_username(client):
    from django.contrib.auth.models import User

    User.objects.create_user(username="taken", password="x")

    response = client.patch(
        "/api/v1/profile/",
        {"username": "taken"},
        format="json",
    )

    assert response.status_code == 400
    assert "username" in response.json()

    response = client.patch(
        "/api/v1/profile/",
        {"email": "new.address@greenhill.edu"},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["email"] == "new.address@greenhill.edu"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_settings_endpoint_returns_defaults(client):
    response = client.get("/api/v1/profile/settings/")

    assert response.status_code == 200

    body = response.json()

    assert body["notify_ticket_updates"] is True
    assert body["notify_reminders"] is True
    assert body["notify_announcements"] is True
    assert body["notify_email_digest"] is False
    assert body["two_factor"] is False
    assert body["login_alerts"] is True
    assert body["reduce_motion"] is False
    assert body["theme"] == "light"


@pytest.mark.django_db
def test_settings_endpoint_persists_toggles(client):
    response = client.patch(
        "/api/v1/profile/settings/",
        {
            "notify_email_digest": True,
            "two_factor": True,
            "reduce_motion": True,
            "theme": "dark",
        },
        format="json",
    )

    assert response.status_code == 200

    profile = UserProfile.objects.get(user__username="okello.john")

    assert profile.notify_email_digest is True
    assert profile.two_factor is True
    assert profile.reduce_motion is True
    assert profile.theme == "dark"


@pytest.mark.django_db
def test_settings_endpoint_rejects_unknown_theme(client):
    response = client.patch(
        "/api/v1/profile/settings/",
        {"theme": "neon"},
        format="json",
    )

    assert response.status_code == 400
    assert "theme" in response.json()


# ---------------------------------------------------------------------------
# Sessions and password
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_profile_sessions_are_seeded_and_listed(client):
    response = client.get("/api/v1/profile/sessions/")

    assert response.status_code == 200

    body = response.json()

    assert len(body) >= 1
    assert any(session["is_current"] for session in body)
    assert body[0]["device"]


@pytest.mark.django_db
def test_current_device_cannot_be_revoked(client):
    sessions = client.get("/api/v1/profile/sessions/").json()
    current = next(session for session in sessions if session["is_current"])

    response = client.delete(f"/api/v1/profile/sessions/{current['id']}/")

    assert response.status_code == 400


@pytest.mark.django_db
def test_other_device_can_be_revoked(client):
    sessions = client.get("/api/v1/profile/sessions/").json()
    other = next(
        (session for session in sessions if not session["is_current"]),
        None,
    )

    if other is None:
        pytest.skip("no secondary seeded session")

    response = client.delete(f"/api/v1/profile/sessions/{other['id']}/")

    assert response.status_code == 204
    assert not UserSession.objects.filter(pk=other["id"]).exists()


@pytest.mark.django_db
def test_password_change_updates_timestamp(client):
    response = client.post(
        "/api/v1/profile/password/",
        {
            "current_password": "",
            "new_password": "brand-new-secret",
            "confirm_password": "brand-new-secret",
        },
        format="json",
    )

    assert response.status_code == 200

    profile = UserProfile.objects.get(user__username="okello.john")

    assert profile.user.check_password("brand-new-secret")
    assert profile.password_changed_at is not None


@pytest.mark.django_db
def test_password_change_rejects_short_or_mismatched(client):
    response = client.post(
        "/api/v1/profile/password/",
        {"new_password": "short"},
        format="json",
    )

    assert response.status_code == 400
    assert "new_password" in response.json()

    response = client.post(
        "/api/v1/profile/password/",
        {
            "new_password": "long-enough-password",
            "confirm_password": "different-password",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "confirm_password" in response.json()


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_notifications_are_seeded_and_listed(client):
    response = client.get("/api/v1/notifications/")

    assert response.status_code == 200

    body = response.json()

    assert len(body) == 3
    assert {item["kind"] for item in body} == {
        "ticket",
        "reminder",
        "announcement",
    }


@pytest.mark.django_db
def test_notification_can_be_marked_read(client):
    notifications = client.get("/api/v1/notifications/").json()
    notification = next(
        (item for item in notifications if item["read"] is False),
        None,
    )

    assert notification is not None

    response = client.post(f"/api/v1/notifications/{notification['id']}/read/")

    assert response.status_code == 200
    assert response.json()["read"] is True


@pytest.mark.django_db
def test_notifications_can_all_be_marked_read(client):
    response = client.post("/api/v1/notifications/read-all/")

    assert response.status_code == 200

    remaining = Notification.objects.filter(user__username="okello.john", read=False)

    assert not remaining.exists()


@pytest.mark.django_db
def test_notifications_can_be_cleared(client):
    response = client.post("/api/v1/notifications/clear/")

    assert response.status_code == 204
    assert client.get("/api/v1/notifications/").json() == []


@pytest.mark.django_db
def test_submitting_an_incident_creates_a_notification(client):
    from ismp.accounts import get_default_user

    # Resolve the acting user first so the seeded notifications already exist
    # and the count delta below is exactly the new ticket notification.
    get_default_user()

    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )
    campus = Campus.objects.create(name="Greenhill Kibuli", location="Kibuli")

    before = Notification.objects.count()

    response = client.post(
        "/api/v1/incidents/",
        {
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Projector not working",
            "location": "Science Block",
            "description": "The projector shows no signal.",
        },
        format="json",
    )

    assert response.status_code == 201

    ticket_number = response.json()["ticket_number"]

    assert Notification.objects.count() == before + 1

    notification = Notification.objects.latest("created_at")

    assert notification.ticket_number == ticket_number
    assert ticket_number in notification.title
    assert notification.kind == "ticket"


# ---------------------------------------------------------------------------
# App info and migrated dummy content
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_app_info_endpoint_returns_version_and_legal_links(client):
    response = client.get("/api/v1/app-info/")

    assert response.status_code == 200

    body = response.json()

    assert body["application"] == "GreenHill ISMP"
    assert body["version"] == "1.4.0"
    assert body["build"] == "2026.10.12"
    assert body["support_email"] == "support@greenhill.edu"
    assert len(AppInfo.objects.get(key="default").links.all()) == 3

    labels = [link["label"] for link in body["links"]]

    assert labels == [
        "Terms of use",
        "Privacy notice",
        "Open-source licences",
    ]


@pytest.mark.django_db
def test_general_faq_endpoint_returns_seeded_dummy_faqs(client):
    GeneralFaq.objects.all().delete()

    from django.core.management import call_command

    call_command("seed_app_content", verbosity=0)

    response = client.get("/api/v1/faqs/popular/")

    assert response.status_code == 200

    body = response.json()

    assert len(body) == 4
    assert body[0]["question"] == "How do I report an incident?"
    assert "ticket number" in body[3]["answer"]


@pytest.mark.django_db
def test_popular_departments_endpoint(client):
    Department.objects.create(name="ICT", short_name="ICT")
    Department.objects.create(
        name="Facilities Management",
        short_name="Facilities",
    )

    from django.core.management import call_command

    call_command("seed_app_content", verbosity=0)

    response = client.get("/api/v1/departments/popular/")

    assert response.status_code == 200

    body = response.json()

    assert [item["name"] for item in body] == [
        "ICT",
        "Facilities Management",
    ]
    assert body[0]["short_name"] == "ICT"


@pytest.mark.django_db
def test_popular_departments_endpoint_creates_entry_for_staff(client):
    from django.contrib.auth.models import User

    department = Department.objects.create(
        name="ICT",
        short_name="ICT",
        tagline="Technology support",
        description="ICT services",
    )
    staff_user = User.objects.create_user(
        username="popular-departments-admin",
        is_staff=True,
    )
    client.force_authenticate(user=staff_user)

    response = client.post(
        "/api/v1/departments/popular/",
        {"department": department.pk, "position": 1},
        format="json",
    )

    assert response.status_code == 201
    assert response.json() == {
        "id": department.pk,
        "name": "ICT",
        "short_name": "ICT",
        "tagline": "Technology support",
        "description": "ICT services",
    }
    assert PopularDepartment.objects.get(department=department).position == 1


@pytest.mark.django_db
def test_popular_departments_post_requires_staff_access(client):
    department = Department.objects.create(name="ICT")

    response = client.post(
        "/api/v1/departments/popular/",
        {"department": department.pk},
        format="json",
    )

    assert response.status_code in (401, 403)
    assert not PopularDepartment.objects.filter(department=department).exists()


@pytest.mark.django_db
def test_popular_departments_post_rejects_duplicate_department(client):
    from django.contrib.auth.models import User

    department = Department.objects.create(name="ICT")
    PopularDepartment.objects.create(department=department)
    staff_user = User.objects.create_user(
        username="popular-departments-duplicate-admin",
        is_staff=True,
    )
    client.force_authenticate(user=staff_user)

    response = client.post(
        "/api/v1/departments/popular/",
        {"department": department.pk},
        format="json",
    )

    assert response.status_code == 400
    assert "department" in response.json()


@pytest.mark.django_db
def test_department_subcategories_endpoint_flattens_categories(client):
    department = Department.objects.create(name="ICT")
    other = Department.objects.create(name="Security")

    category = Category.objects.create(name="Hardware", department=department)
    Category.objects.create(name="Access", department=department)
    other_category = Category.objects.create(name="Patrols", department=other)

    Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
    )
    Subcategory.objects.create(
        category=category,
        name="Printer",
        priority="P3",
        sla="24 hours",
    )
    Subcategory.objects.create(
        category=other_category,
        name="Gate lock",
        priority="P2",
        sla="4 hours",
    )

    response = client.get(
        f"/api/v1/departments/{department.id}/subcategories/",
    )

    assert response.status_code == 200

    body = response.json()

    assert [item["name"] for item in body] == ["Laptop", "Printer"]
    assert all(item["category"] == category.id for item in body)
    assert all(item["department"] == department.id for item in body)


# ---------------------------------------------------------------------------
# The bin
# ---------------------------------------------------------------------------


def create_binned_incident():
    """Create an incident owned by the demo user so the bin can find it."""

    from ismp.accounts import get_default_user

    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )
    campus = Campus.objects.create(name="Greenhill Kibuli", location="Kibuli")

    from ismp.models import Incident

    incident = Incident.objects.create(
        requester=get_default_user(),
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Laptop problem",
        location="Science Block",
        description="The laptop is not working.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-TEST-BIN-1",
    )

    return incident.ticket_number


@pytest.mark.django_db
def test_ticket_can_be_moved_to_the_bin_and_restored(client):
    ticket_number = create_binned_incident()

    response = client.post(f"/api/v1/tickets/{ticket_number}/delete/")

    assert response.status_code == 200
    assert response.json()["deletedAt"] is not None

    binned = client.get("/api/v1/tickets/bin/").json()

    assert binned["count"] == 1
    assert binned["results"][0]["id"] == ticket_number

    response = client.post(f"/api/v1/tickets/{ticket_number}/restore/")

    assert response.status_code == 200
    assert response.json()["deletedAt"] is None
    assert client.get("/api/v1/tickets/bin/").json()["count"] == 0


@pytest.mark.django_db
def test_my_tickets_hides_binned_by_default(client):
    ticket_number = create_binned_incident()

    assert client.get("/api/v1/tickets/").json()["count"] == 1

    client.post(f"/api/v1/tickets/{ticket_number}/delete/")

    assert client.get("/api/v1/tickets/").json()["count"] == 0
    assert client.get("/api/v1/tickets/?bin=1").json()["count"] == 1


@pytest.mark.django_db
def test_bin_actions_reject_unsupported_action(client):
    ticket_number = create_binned_incident()

    response = client.post(f"/api/v1/tickets/{ticket_number}/purge/")

    assert response.status_code == 400


@pytest.mark.django_db
def test_bin_actions_return_404_for_unknown_ticket(client):
    response = client.post("/api/v1/tickets/INC-UNKNOWN/delete/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_service_ticket_can_be_moved_to_the_bin(client):
    from ismp.accounts import get_default_user

    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE",
        category="New staff hardware provisioning",
        description="Please set up a laptop.",
        reportedBy="Okello John",
        requester=get_default_user(),
    )

    response = client.post(f"/api/v1/tickets/{ticket.ticketNumber}/delete/")

    assert response.status_code == 200

    binned = client.get("/api/v1/tickets/bin/").json()

    assert binned["count"] == 1
    assert binned["results"][0]["kind"] == "service"


@pytest.mark.django_db
def test_service_ticket_in_bin_can_be_restored(client):
    from ismp.accounts import get_default_user

    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE",
        category="New staff hardware provisioning",
        description="Please set up a laptop.",
        reportedBy="Okello John",
        requester=get_default_user(),
    )

    client.post(f"/api/v1/tickets/{ticket.ticketNumber}/delete/")

    response = client.post(f"/api/v1/tickets/{ticket.ticketNumber}/restore/")

    assert response.status_code == 200
    assert response.json()["deletedAt"] is None
    assert client.get("/api/v1/tickets/bin/").json()["count"] == 0
    assert client.get("/api/v1/tickets/").json()["count"] == 1


@pytest.mark.django_db
def test_no_permanent_delete_endpoint_exists(client):
    """The bin is restore-only; nothing may permanently destroy a ticket."""

    ticket_number = create_binned_incident()

    # Move it to the bin first: the bin is the only place a ticket can sit
    # before being restored again.
    assert client.post(
        f"/api/v1/tickets/{ticket_number}/delete/"
    ).status_code == 200

    for path in (
        f"/api/v1/tickets/{ticket_number}/purge/",
        f"/api/v1/tickets/{ticket_number}/destroy/",
    ):
        response = client.post(path)
        assert response.status_code in {400, 404}

    # The ticket is still there and still restorable.
    assert client.get("/api/v1/tickets/bin/").json()["count"] == 1
    assert client.post(
        f"/api/v1/tickets/{ticket_number}/restore/"
    ).status_code == 200


@pytest.mark.django_db
def test_incident_submitted_by_the_form_reaches_requests_and_the_bin(client):
    """A submission made without a signed-in user is not lost.

    The app has no sign-in screen, so `/api/v1/incidents/` stores the report
    with `requester=None` yet still hands it back on the Requests page and in
    the bin. Otherwise everything a user just submitted would disappear.
    """

    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )
    campus = Campus.objects.create(name="Greenhill Kibuli", location="Kibuli")

    created = client.post(
        "/api/v1/incidents/",
        {
            "title": "Projector will not switch on",
            "description": "The projector in Room 12 stays black.",
            "subcategory": subcategory.id,
            "campus": campus.id,
            "location": "Room 12",
        },
        format="json",
    )

    assert created.status_code == 201
    ticket_number = created.json()["ticket_number"]

    mine = client.get("/api/v1/tickets/").json()

    assert mine["count"] == 1
    assert mine["results"][0]["id"] == ticket_number

    assert client.post(
        f"/api/v1/tickets/{ticket_number}/delete/"
    ).status_code == 200

    binned = client.get("/api/v1/tickets/bin/").json()

    assert binned["count"] == 1
    assert binned["results"][0]["id"] == ticket_number

    assert client.post(
        f"/api/v1/tickets/{ticket_number}/restore/"
    ).status_code == 200
    assert client.get("/api/v1/tickets/").json()["count"] == 1


@pytest.mark.django_db
def test_a_notification_problem_never_loses_or_fails_a_submitted_ticket(
    client, monkeypatch
):
    from ismp.models import Incident

    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )
    campus = Campus.objects.create(name="Greenhill Kibuli", location="Kibuli")

    def broken(*args, **kwargs):
        raise RuntimeError("notification table unavailable")

    monkeypatch.setattr("ismp.accounts.Notification.objects.create", broken)

    response = client.post(
        "/api/v1/incidents/",
        {
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Projector not working",
            "location": "Science Block",
            "description": "The projector shows no signal.",
        },
        format="json",
    )

    # The person still gets their ticket number, and the ticket is stored.
    assert response.status_code == 201
    ticket_number = response.json()["ticket_number"]
    assert Incident.objects.filter(ticket_number=ticket_number).exists()


@pytest.mark.django_db
def test_a_ticket_notification_carries_the_ticket_number_to_the_frontend(client):
    from ismp.accounts import create_ticket_notification, get_default_user

    user = get_default_user()
    create_ticket_notification(
        user=user,
        ticket_number="INC-20261112-0099",
        title="Projector",
        category_name="ICT",
    )

    items = client.get("/api/v1/notifications/").json()

    assert any(item["ticket_number"] == "INC-20261112-0099" for item in items)
