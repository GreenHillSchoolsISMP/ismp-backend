from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import override_settings
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentAttachment,
    ServiceRequest,
    ServiceRequestAttachment,
    Subcategory,
    UserProfile,
)

User = get_user_model()


@pytest.fixture(autouse=True)
def temporary_media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def attachment_world(db):
    department = Department.objects.create(name="Facilities")
    campus = Campus.objects.create(name="Main Campus", location="Kampala")
    category = Category.objects.create(
        name="Electrical",
        department=department,
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Lighting",
        priority="P3",
        sla="24 hours",
    )
    requester = User.objects.create_user(username="attachment_requester")
    officer = User.objects.create_user(username="attachment_officer")
    former_officer = User.objects.create_user(username="attachment_former")
    supervisor = User.objects.create_user(username="attachment_supervisor")
    UserProfile.objects.create(user=requester, role="Staff")
    UserProfile.objects.create(user=officer, role="Campus Action Officer")
    UserProfile.objects.create(
        user=former_officer,
        role="Campus Action Officer",
    )
    UserProfile.objects.create(user=supervisor, role="Department Supervisor")
    incident = Incident.objects.create(
        requester=requester,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken light",
        location="Block A",
        description="The light is not working.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-ATTACH-0001",
        assigned_to=officer,
    )
    service = ServiceRequest.objects.create(
        ticketNumber="REQ-ATTACH-0001",
        ticket_type="SERVICE",
        requester=requester,
        department=department,
        campus=campus,
        category="Electrical",
        description="Fit a socket.",
        reportedBy="Attachment requester",
        title="Fit a socket",
        assigned_to=officer,
    )
    return {
        "requester": requester,
        "officer": officer,
        "former_officer": former_officer,
        "supervisor": supervisor,
        "incident": incident,
        "service": service,
    }


def make_pdf(name="evidence.pdf"):
    return SimpleUploadedFile(
        name,
        b"%PDF-1.7\nTest attachment",
        content_type="application/pdf",
    )


def client_for(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def create_incident_attachment(ticket):
    attachment = IncidentAttachment(
        incident=ticket,
        original_name="test.pdf",
        content_type="application/pdf",
        size=len(b"%PDF-1.7\nTest attachment"),
    )
    attachment.file.save("test.pdf", make_pdf(), save=True)
    return attachment


@pytest.mark.django_db
def test_requester_can_upload_and_list_attachments_for_both_ticket_types(
    attachment_world,
):
    client = client_for(attachment_world["requester"])
    for number, model in (
        ("INC-ATTACH-0001", IncidentAttachment),
        ("REQ-ATTACH-0001", ServiceRequestAttachment),
    ):
        response = client.post(
            f"/api/v1/tickets/{number}/attachments/",
            {"attachments": [make_pdf()]},
            format="multipart",
        )
        assert response.status_code == 201, response.data
        assert model.objects.count() == 1
        assert "download_link_url" in response.data["attachments"][0]
        assert "file" not in response.data["attachments"][0]
        assert "url" not in response.data["attachments"][0]

        listed = client.get(f"/api/v1/tickets/{number}/attachments/")
        assert listed.status_code == 200
        assert len(listed.data["attachments"]) == 1


@pytest.mark.django_db
def test_five_attachment_limit_is_cumulative_across_uploads(attachment_world):
    client = client_for(attachment_world["requester"])
    for number, model in (
        ("INC-ATTACH-0001", IncidentAttachment),
        ("REQ-ATTACH-0001", ServiceRequestAttachment),
    ):
        url = f"/api/v1/tickets/{number}/attachments/"
        for count in (3, 2):
            response = client.post(
                url,
                {
                    "attachments": [
                        make_pdf(f"{number}-{index}.pdf")
                        for index in range(count)
                    ]
                },
                format="multipart",
            )
            assert response.status_code == 201, response.data

        rejected = client.post(
            url,
            {"attachments": [make_pdf(f"{number}-sixth.pdf")]},
            format="multipart",
        )
        assert rejected.status_code == 400
        assert model.objects.count() == 5


@pytest.mark.django_db
def test_current_assignee_can_access_but_former_assignee_cannot(
    attachment_world,
):
    ticket = attachment_world["incident"]
    attachment = create_incident_attachment(ticket)
    current = client_for(attachment_world["officer"])
    assert current.get(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/"
    ).status_code == 200

    ticket.assigned_to = attachment_world["former_officer"]
    ticket.save(update_fields=["assigned_to"])

    former = client_for(attachment_world["officer"])
    assert former.get(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/"
    ).status_code == 404
    assert former.get(
        f"/api/v1/incident-attachments/{attachment.pk}/download/"
    ).status_code == 404


@pytest.mark.django_db
def test_assigned_supervisor_does_not_gain_attachment_access(attachment_world):
    ticket = attachment_world["incident"]
    ticket.assigned_to = attachment_world["supervisor"]
    ticket.save(update_fields=["assigned_to"])

    response = client_for(attachment_world["supervisor"]).get(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/"
    )
    assert response.status_code == 404


@pytest.mark.django_db
def test_nonparticipant_cannot_list_upload_or_download(attachment_world):
    attachment = create_incident_attachment(attachment_world["incident"])
    outsider = User.objects.create_user(username="attachment_outsider")
    client = client_for(outsider)

    assert client.get(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/"
    ).status_code == 404
    assert client.post(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/",
        {"attachments": [make_pdf("unauthorized.pdf")]},
        format="multipart",
    ).status_code == 404
    assert client.get(
        f"/api/v1/incident-attachments/{attachment.pk}/download/"
    ).status_code == 404
    assert client.get(
        f"/api/v1/tickets/INC-ATTACH-0001/attachments/{attachment.pk}/download-link/"
    ).status_code == 404


@pytest.mark.django_db
def test_current_assignee_can_upload_to_service_request(attachment_world):
    officer = client_for(attachment_world["officer"])
    response = officer.post(
        "/api/v1/tickets/REQ-ATTACH-0001/attachments/",
        {"attachments": [make_pdf()]},
        format="multipart",
    )

    assert response.status_code == 201, response.data
    assert ServiceRequestAttachment.objects.filter(
        ticket=attachment_world["service"]
    ).count() == 1


@pytest.mark.django_db
def test_download_links_are_bound_to_user_and_rechecked_after_reassignment(
    attachment_world,
):
    ticket = attachment_world["incident"]
    attachment = create_incident_attachment(ticket)
    owner_client = client_for(attachment_world["requester"])
    issue = owner_client.get(
        f"/api/v1/tickets/INC-ATTACH-0001/attachments/{attachment.pk}/download-link/"
    )
    assert issue.status_code == 200
    assert issue.data["expires_in_seconds"] == 300

    download_url = issue.data["url"].replace("http://testserver", "")
    downloaded = owner_client.get(download_url)
    assert downloaded.status_code == 200
    assert b"".join(downloaded.streaming_content) == b"%PDF-1.7\nTest attachment"

    another_user = client_for(attachment_world["officer"])
    assert another_user.get(download_url).status_code == 404

    officer_client = client_for(attachment_world["officer"])
    officer_link = officer_client.get(
        f"/api/v1/tickets/INC-ATTACH-0001/attachments/{attachment.pk}/download-link/"
    )
    assert officer_link.status_code == 200
    ticket.assigned_to = attachment_world["former_officer"]
    ticket.save(update_fields=["assigned_to"])
    officer_download = officer_link.data["url"].replace(
        "http://testserver",
        "",
    )
    assert officer_client.get(officer_download).status_code == 404


@pytest.mark.django_db
def test_administrator_can_access_attachments(attachment_world):
    attachment = create_incident_attachment(attachment_world["incident"])
    admin = User.objects.create_superuser(
        username="attachment_admin",
        email="admin@example.com",
        password="test-password",
    )
    client = client_for(admin)

    assert client.get(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/"
    ).status_code == 200
    assert client.get(
        f"/api/v1/incident-attachments/{attachment.pk}/download/"
    ).status_code == 200


@pytest.mark.django_db
def test_download_link_expires(monkeypatch, attachment_world):
    attachment = create_incident_attachment(attachment_world["incident"])
    client = client_for(attachment_world["requester"])
    issue = client.get(
        f"/api/v1/tickets/INC-ATTACH-0001/attachments/{attachment.pk}/download-link/"
    )
    assert issue.status_code == 200
    monkeypatch.setattr("ismp.ticket_attachments.DOWNLOAD_LINK_MAX_AGE", -1)

    expired = client.get(
        issue.data["url"].replace("http://testserver", "")
    )
    assert expired.status_code == 410


@pytest.mark.django_db
def test_database_failure_removes_stored_file(
    attachment_world,
    monkeypatch,
    tmp_path,
):
    def fail_save(_self, *args, **kwargs):
        raise DatabaseError("test database failure")

    monkeypatch.setattr(IncidentAttachment, "save", fail_save)
    client = client_for(attachment_world["requester"])
    client.raise_request_exception = False
    response = client.post(
        "/api/v1/tickets/INC-ATTACH-0001/attachments/",
        {"attachments": [make_pdf()]},
        format="multipart",
    )

    assert response.status_code == 500
    assert IncidentAttachment.objects.count() == 0
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]


@pytest.mark.django_db(transaction=True)
def test_concurrent_uploads_cannot_exceed_ticket_limit(attachment_world):
    if connection.vendor != "postgresql":
        pytest.skip("SELECT FOR UPDATE is not supported by this database.")

    ticket_number = "INC-ATTACH-0001"
    barrier = Barrier(2)
    requester_id = attachment_world["requester"].pk

    def upload_batch(batch):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.get(pk=requester_id)
        client = client_for(user)
        barrier.wait()
        return client.post(
            f"/api/v1/tickets/{ticket_number}/attachments/",
            {
                "attachments": [
                    make_pdf(f"{batch}-{index}.pdf") for index in range(3)
                ]
            },
            format="multipart",
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload_batch, ("first", "second")))

    assert sorted(results) == [201, 400]
    assert IncidentAttachment.objects.filter(
        incident=attachment_world["incident"]
    ).count() == 3


def scope_profile(user, role, *, campus=None, department=None):
    """Give a user the ISMP role and queue scope GreenHill Auth would sync."""

    profile, _created = UserProfile.objects.get_or_create(user=user)
    profile.role = role
    profile.campus = campus
    profile.department = department
    profile.save(update_fields=["role", "campus", "department"])
    # The fixture may have cached the old profile on the user instance.
    user.refresh_from_db()
    return user


def list_url(number="INC-ATTACH-0001"):
    return f"/api/v1/tickets/{number}/attachments/"


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_requester_and_assignee_still_reach_attachments(
    attachment_world,
):
    assert (
        client_for(attachment_world["requester"]).get(list_url()).status_code
        == 200
    )
    assert (
        client_for(attachment_world["officer"]).get(list_url()).status_code
        == 200
    )


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_officer_reaches_the_queue_of_their_own_campus(
    attachment_world,
):
    incident = attachment_world["incident"]
    peer = scope_profile(
        User.objects.create_user(username="peer_officer"),
        "Campus Action Officer",
        campus=incident.campus,
        department=incident.department,
    )
    outsider = scope_profile(
        User.objects.create_user(username="other_campus_officer"),
        "Campus Action Officer",
        campus=Campus.objects.create(name="Other Campus", location="Gulu"),
        department=incident.department,
    )

    assert client_for(peer).get(list_url()).status_code == 200
    assert client_for(outsider).get(list_url()).status_code == 404


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_supervisor_and_head_reach_their_own_department(
    attachment_world,
):
    incident = attachment_world["incident"]
    other_department = Department.objects.create(name="Estates")

    supervisor = scope_profile(
        attachment_world["supervisor"],
        "Department Supervisor",
        campus=incident.campus,
        department=incident.department,
    )
    head = scope_profile(
        User.objects.create_user(username="department_head"),
        "Department Head",
        department=incident.department,
    )

    assert client_for(supervisor).get(list_url()).status_code == 200
    assert client_for(head).get(list_url()).status_code == 200

    # The same roles outside the ticket's department see nothing.
    scope_profile(
        supervisor,
        "Department Supervisor",
        campus=incident.campus,
        department=other_department,
    )
    scope_profile(
        head,
        "Department Head",
        department=other_department,
    )

    assert client_for(supervisor).get(list_url()).status_code == 404
    assert client_for(head).get(list_url()).status_code == 404


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_administrator_role_reaches_any_ticket(attachment_world):
    administrator = scope_profile(
        User.objects.create_user(username="role_administrator"),
        "Administrator",
    )

    assert client_for(administrator).get(list_url()).status_code == 200


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_django_flags_alone_cannot_read_attachments(
    attachment_world,
):
    for number, flags in enumerate(
        ({"is_staff": True}, {"is_superuser": True, "is_staff": True})
    ):
        flag_holder = scope_profile(
            User.objects.create_user(
                username=f"flag_only_{number}", **flags
            ),
            "Staff",
        )
        assert client_for(flag_holder).get(list_url()).status_code == 404


@override_settings(ISMP_AUTH_ENFORCED=False)
@pytest.mark.django_db
def test_without_enforcement_django_staff_keeps_attachment_access(
    attachment_world,
):
    staffer = scope_profile(
        User.objects.create_user(username="local_staff", is_staff=True),
        "Staff",
    )

    assert client_for(staffer).get(list_url()).status_code == 200
