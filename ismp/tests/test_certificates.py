"""Service Completion Certificates: made, signed, approved, locked, published.

Where a test signs in it does so as a real account, because nothing about a
certificate is anonymous except its public link.
"""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp import certificates as rules
from ismp.models import (
    Campus,
    CertificateSignature,
    Department,
    Notification,
    ServiceCertificate,
    ServiceRequest,
    ServiceRequestAttachment,
    TicketAuditEntry,
    UserProfile,
)
from ismp.ticket_closure import close_ticket
from ismp.ticket_status import KIND_SERVICE, apply_status_transition

User = get_user_model()
pytestmark = pytest.mark.django_db

NOT_AVAILABLE = "This certificate link is not available."


@pytest.fixture(autouse=True)
def quiet(settings, tmp_path, monkeypatch):
    """Keep file writes and mail out of the real places."""

    settings.MEDIA_ROOT = str(tmp_path)
    settings.ISMP_PUBLIC_URL = "https://app.example.test"
    settings.ISMP_CERTIFICATE_EMAILS = False
    monkeypatch.setattr(
        "ismp.certificate_email._in_background", lambda job, *args: job(*args)
    )


@pytest.fixture
def world():
    facilities = Department.objects.create(name="Facilities")
    campus = Campus.objects.create(name="Main Campus")
    other_campus = Campus.objects.create(name="Hill Campus")

    def person(username, role, campus_obj=campus, department=facilities):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.test",
            password="test-password",
        )
        UserProfile.objects.create(
            user=user,
            role=role,
            campus=campus_obj,
            department=department,
            full_name=username.replace(".", " ").title(),
        )
        return user

    requester = User.objects.create_user(
        username="requester", email="requester@example.test", password="test-password"
    )
    UserProfile.objects.create(user=requester, role="Staff")

    return type(
        "World",
        (),
        {
            "department": facilities,
            "campus": campus,
            "other_campus": other_campus,
            "officer": person("ada.officer", "Campus Action Officer"),
            "other_officer": person(
                "bole.officer", "Campus Action Officer", campus_obj=other_campus
            ),
            "supervisor": person("sue.supervisor", "Department Supervisor"),
            "head": person("hank.head", "Department Head"),
            "admin": person("ann.admin", "Administrator"),
            "requester": requester,
        },
    )


def make_ticket(world, number="REQ-CC-0001", status="IN_PROGRESS", **overrides):
    fields = {
        "ticket_type": "SERVICE",
        "status": status,
        "ticketNumber": number,
        "requester": world.requester,
        "department": world.department,
        "campus": world.campus,
        "category": "Plumbing",
        "title": "Repair the leaking tap",
        "description": "The tap in Block A leaks.",
        "reportedBy": "Requester",
        "service_location": "Block A",
        "urgency": "HIGH",
        "assigned_to": world.officer,
        "accepted_at": timezone.now(),
        "approved_at": timezone.now(),
        "approved_by": world.officer,
    }
    fields.update(overrides)
    return ServiceRequest.objects.create(**fields)


def resolve(world, ticket, summary="Replaced the washer and tested the tap."):
    from ismp.certificates import TRIGGER_RESOLVED

    conflict = apply_status_transition(
        world.officer,
        KIND_SERVICE,
        ticket,
        ticket.status,
        "RESOLVED",
        summary,
        certificate_trigger=TRIGGER_RESOLVED,
    )
    assert conflict is None
    return ServiceCertificate.objects.get(service_request=ticket)


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def sign_url(certificate):
    return reverse("certificate-sign", args=[certificate.certificate_no])


def detail_url(certificate):
    return reverse("certificate-detail", args=[certificate.certificate_no])


def sign_as(certificate, user, **payload):
    body = {"confirm": True, "method": "typed", "typed_name": "A. Officer"}
    body.update(payload)
    return client_for(user).post(sign_url(certificate), body, format="json")


def approve(world, certificate):
    """Officer signs if they have not already, then the supervisor approves."""

    if not certificate.signatures.filter(
        role=CertificateSignature.ROLE_OFFICER
    ).exists():
        assert sign_as(certificate, world.officer).status_code == 200
    response = sign_as(
        certificate,
        world.supervisor,
        typed_name="S. Supervisor",
        comment="Checked on site. Satisfactory.",
    )
    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    return certificate


# ---------------------------------------------------------------------------
# It is made by the system, once
# ---------------------------------------------------------------------------


def test_resolving_a_service_request_makes_one_certificate(world):
    ticket = make_ticket(world)

    certificate = resolve(world, ticket)

    year = timezone.localdate().year
    assert certificate.certificate_no == f"CC-{year}-0001"
    assert certificate.status == ServiceCertificate.STATUS_AWAITING_OFFICER
    assert certificate.officer == world.officer
    assert certificate.request_number == "REQ-CC-0001"
    assert certificate.department_name == "Facilities"
    assert certificate.campus_name == "Main Campus"
    assert certificate.location == "Block A"
    assert certificate.nature_of_work == "Repair the leaking tap"
    assert certificate.requested_by == "Requester"
    # The starting point is what the officer wrote; system notices are not work.
    assert certificate.work_done == [
        {"description": "Replaced the washer and tested the tap.", "quantity": ""}
    ]
    assert certificate.public_token
    assert certificate.content_hash

    assert Notification.objects.filter(
        user=world.officer, ticket_number="REQ-CC-0001"
    ).exists()
    assert TicketAuditEntry.objects.filter(
        service_request=ticket,
        action=TicketAuditEntry.ACTION_CERTIFICATE_CREATED,
    ).count() == 1


def test_a_second_resolved_changes_nothing(world):
    ticket = make_ticket(world)
    first = resolve(world, ticket)

    again = rules.ensure_certificate(
        ticket, world.officer, trigger=rules.TRIGGER_RESOLVED
    )

    assert again.pk == first.pk
    assert ServiceCertificate.objects.count() == 1


def test_the_status_endpoint_resolve_makes_the_certificate(world):
    ticket = make_ticket(world)

    response = client_for(world.officer).patch(
        reverse("ticket-status-update", args=[ticket.ticketNumber]),
        {"status": "RESOLVED", "resolution_summary": "Fixed the tap."},
        format="json",
    )

    assert response.status_code == 200, response.data
    assert ServiceCertificate.objects.filter(service_request=ticket).count() == 1


def test_providing_the_work_makes_the_certificate(world):
    ticket = make_ticket(world)
    response = client_for(world.officer).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
        {"action": "provide"},
        format="json",
    )

    assert response.status_code == 200, response.data
    certificate = ServiceCertificate.objects.get(service_request=ticket)
    assert certificate.status == ServiceCertificate.STATUS_AWAITING_OFFICER


def test_an_incident_never_gets_a_certificate(world):
    ticket = make_ticket(world, ticket_type="INCIDENT", status="IN_PROGRESS")

    rules.ensure_certificate(ticket, world.officer)

    assert ServiceCertificate.objects.count() == 0


def test_only_the_two_completion_triggers_make_a_certificate(world):
    resolved = make_ticket(world, number="REQ-CC-0101", status="RESOLVED")
    provided = make_ticket(
        world, number="REQ-CC-0102", status="RESOLVED", provided_at=timezone.now()
    )

    assert rules.certificate_applies_to(resolved, rules.TRIGGER_RESOLVED)
    assert rules.certificate_applies_to(provided, rules.TRIGGER_PROVIDED)
    assert not rules.certificate_applies_to(resolved, rules.TRIGGER_PROVIDED)


def test_cancelled_duplicate_rejected_or_untouched_closures_make_no_certificate(world):
    for status in ("CLOSED", "RESOLVED"):
        ticket = make_ticket(
            world, number=f"REQ-NOCC-{status}", status=status
        )
        for trigger in (None, "", "forwarded", "declined", "cancelled", "duplicate"):
            assert (
                rules.ensure_certificate(ticket, world.officer, trigger=trigger)
                is None
            )

    assert ServiceCertificate.objects.count() == 0


def test_a_closure_on_a_request_that_never_completed_makes_no_certificate(world):
    # Closing a request -- a cancel, or a duplicate ticket folded into one --
    # is not ISMP doing the work, so it never makes a certificate.
    ticket = make_ticket(world, status="RESOLVED")

    close_ticket(KIND_SERVICE, ticket.pk, actor=world.officer)

    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ServiceCertificate.objects.count() == 0


def test_closing_after_the_work_keeps_the_one_certificate(world):
    ticket = make_ticket(world)
    certificate = resolve(world, ticket)

    close_ticket(
        KIND_SERVICE, ticket.pk, actor=world.requester, requester_confirmed=True
    )

    assert ServiceCertificate.objects.count() == 1
    assert ServiceCertificate.objects.get().pk == certificate.pk


def test_completing_after_providing_keeps_one_certificate(world):
    ticket = make_ticket(world)
    assert (
        client_for(world.officer)
        .post(
            reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
            {"action": "provide"},
            format="json",
        )
        .status_code
        == 200
    )

    completed = client_for(world.officer).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
        {"action": "complete", "summary": "Fixed the tap."},
        format="json",
    )

    assert completed.status_code == 200, completed.data
    assert ServiceCertificate.objects.filter(service_request=ticket).count() == 1


def test_certificate_numbers_count_up_within_the_year(world):
    first = resolve(world, make_ticket(world, number="REQ-CC-0001"))
    second = resolve(world, make_ticket(world, number="REQ-CC-0002"))

    year = timezone.localdate().year
    assert first.certificate_no == f"CC-{year}-0001"
    assert second.certificate_no == f"CC-{year}-0002"


def test_the_officers_own_work_notes_become_the_rows(world):
    from ismp.models import WorkNote

    ticket = make_ticket(world)
    WorkNote.objects.create(
        service_request=ticket,
        author=world.officer,
        body="Fitted a new washer",
    )
    WorkNote.objects.create(
        service_request=ticket,
        author=world.officer,
        body="Tested for leaks",
    )

    certificate = resolve(world, ticket, summary="")

    assert certificate.work_done == [
        {"description": "Fitted a new washer", "quantity": ""},
        {"description": "Tested for leaks", "quantity": ""},
    ]


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


def test_the_officer_edits_the_work_done_before_signing_only(world):
    ticket = make_ticket(world)
    certificate = resolve(world, ticket)
    url = reverse("certificate-work-done", args=[certificate.certificate_no])

    response = client_for(world.officer).patch(
        url,
        {"work_done": [{"description": "Replaced the washer", "quantity": "1"}]},
        format="json",
    )
    assert response.status_code == 200, response.data
    assert response.data["work_done"] == [
        {"description": "Replaced the washer", "quantity": "1"}
    ]

    assert sign_as(certificate, world.officer).status_code == 200
    response = client_for(world.officer).patch(
        url, {"work_done": [{"description": "Something else"}]}, format="json"
    )
    assert response.status_code == 403


def test_signing_needs_the_confirmation_tick_and_a_method(world):
    certificate = resolve(world, make_ticket(world))

    unticked = client_for(world.officer).post(
        sign_url(certificate), {"method": "typed", "typed_name": "A"}, format="json"
    )
    assert unticked.status_code == 400
    assert "confirm" in unticked.data["detail"].lower()

    no_method = client_for(world.officer).post(
        sign_url(certificate), {"confirm": True}, format="json"
    )
    assert no_method.status_code == 400


def test_the_officer_signs_then_the_supervisor_approves(world):
    certificate = resolve(world, make_ticket(world))

    response = sign_as(certificate, world.officer)
    assert response.status_code == 200, response.data
    assert response.data["status"] == ServiceCertificate.STATUS_AWAITING_SUPERVISOR
    officer_signature = certificate.signatures.get(role="officer")
    # The typed text is only what is drawn; the name is the real account name.
    assert officer_signature.signed_name == "Ada Officer"
    assert officer_signature.typed_name == "A. Officer"
    assert officer_signature.signer_role == "Campus Action Officer"
    assert officer_signature.method == CertificateSignature.METHOD_TYPED
    assert Notification.objects.filter(
        user=world.supervisor, ticket_number="REQ-CC-0001"
    ).exists()

    # The officer cannot sign it again once it is with the supervisor.
    assert sign_as(certificate, world.officer).status_code == 403

    response = sign_as(
        certificate,
        world.supervisor,
        typed_name="S. Supervisor",
        comment="Checked on site.",
    )
    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    assert certificate.status == ServiceCertificate.STATUS_APPROVED
    assert certificate.approved_at is not None
    assert certificate.review_comment == "Checked on site."
    assert certificate.review_result == ServiceCertificate.REVIEW_SATISFACTORY
    assert certificate.signatures.count() == 2
    assert certificate.content_hash


def test_the_payload_names_the_signer_and_the_role_they_really_hold(world):
    certificate = resolve(world, make_ticket(world))
    assert sign_as(certificate, world.officer).status_code == 200

    # An Administrator signs in place of the supervisor.
    response = sign_as(
        certificate,
        world.admin,
        typed_name="Ann A.",
        comment="Stepped in for the supervisor.",
    )
    assert response.status_code == 200, response.data

    supervisor_signature = certificate.signatures.get(role="supervisor")
    assert supervisor_signature.signer_role == "Administrator"
    assert supervisor_signature.signed_name == "Ann Admin"
    assert supervisor_signature.typed_name == "Ann A."

    # Staff payload: the typed text is drawn, the name and role are real.
    staff = client_for(world.admin).get(detail_url(certificate))
    assert staff.status_code == 200, staff.data
    officer = next(item for item in staff.data["signatures"] if item["role"] == "officer")
    supervisor = next(
        item for item in staff.data["signatures"] if item["role"] == "supervisor"
    )
    assert officer["signer_name"] == "Ada Officer"
    assert officer["typed_text"] == "A. Officer"
    assert officer["signed_as"] == "Campus Action Officer"
    assert supervisor["signer_name"] == "Ann Admin"
    assert supervisor["signed_as"] == "Administrator"
    assert "typed_name" not in supervisor

    # The public link says the same thing to a stranger.
    certificate.refresh_from_db()
    public = public_client().get(public_url(certificate))
    assert public.status_code == 200, public.data
    shown = next(
        item for item in public.data["signatures"] if item["role"] == "supervisor"
    )
    assert shown["signer_name"] == "Ann Admin"
    assert shown["signed_as"] == "Administrator"
    assert shown["typed_text"] == "Ann A."


def test_only_the_supervisor_or_head_of_the_department_can_approve(world):
    certificate = resolve(world, make_ticket(world))
    assert sign_as(certificate, world.officer).status_code == 200
    # Outside their own campus the officer cannot even see it, so it is a 404.
    assert sign_as(certificate, world.other_officer).status_code == 404

    response = sign_as(certificate, world.head, typed_name="H. Head")
    assert response.status_code == 200, response.data


def test_returning_it_needs_a_comment_and_goes_back_unsigned(world):
    certificate = resolve(world, make_ticket(world))
    assert sign_as(certificate, world.officer).status_code == 200

    refused = sign_as(certificate, world.supervisor, satisfactory=False)
    assert refused.status_code == 400
    assert "follow" in refused.data["detail"].lower()

    response = sign_as(
        certificate,
        world.supervisor,
        satisfactory=False,
        comment="The tap still drips.",
    )
    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    assert certificate.status == ServiceCertificate.STATUS_RETURNED_FOR_CHANGES
    assert certificate.review_comment == "The tap still drips."
    assert certificate.signatures.filter(role="supervisor").count() == 0
    assert Notification.objects.filter(
        user=world.officer, ticket_number="REQ-CC-0001"
    ).count() >= 2

    # The officer can pick it up again from there.
    assert sign_as(certificate, world.officer).status_code == 200
    certificate.refresh_from_db()
    assert certificate.status == ServiceCertificate.STATUS_AWAITING_SUPERVISOR


# ---------------------------------------------------------------------------
# Approved means locked
# ---------------------------------------------------------------------------


def test_an_approved_certificate_is_locked_and_noticed_when_altered(world):
    certificate = approve(world, resolve(world, make_ticket(world)))
    assert rules.is_altered(certificate) is False

    ServiceCertificate.objects.filter(pk=certificate.pk).update(
        nature_of_work="Something that was never done"
    )
    certificate.refresh_from_db()

    assert rules.is_altered(certificate) is True
    response = client_for(world.officer).get(detail_url(certificate))
    assert response.status_code == 200
    assert response.data["is_altered"] is True
    assert response.data["altered_notice"]


def test_the_work_done_cannot_be_edited_after_approval(world):
    certificate = approve(world, resolve(world, make_ticket(world)))

    response = client_for(world.officer).patch(
        reverse("certificate-work-done", args=[certificate.certificate_no]),
        {"work_done": [{"description": "Rewritten history"}]},
        format="json",
    )

    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Reopening
# ---------------------------------------------------------------------------


def reopen(ticket, user):
    return client_for(user).post(
        reverse("ticket-reopen", args=[ticket.ticketNumber]),
        {"reason": "The tap is leaking again."},
        format="json",
    )


def test_reopening_before_approval_sends_it_back_to_the_officer(world):
    ticket = make_ticket(world)
    certificate = resolve(world, ticket)
    assert sign_as(certificate, world.officer).status_code == 200

    response = reopen(ticket, world.requester)

    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    assert certificate.status == ServiceCertificate.STATUS_AWAITING_OFFICER
    assert certificate.signatures.count() == 0
    assert certificate.review_comment == ""
    assert certificate.content_hash == ""
    assert certificate.reopened_after_approval is False


def test_reopening_after_approval_keeps_it_and_flags_it(world):
    ticket = make_ticket(world)
    certificate = approve(world, resolve(world, ticket))
    hash_before = certificate.content_hash

    response = reopen(ticket, world.requester)

    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    assert certificate.status == ServiceCertificate.STATUS_APPROVED
    assert certificate.reopened_after_approval is True
    assert certificate.reopened_at is not None
    assert certificate.content_hash == hash_before
    assert certificate.signatures.count() == 2
    assert TicketAuditEntry.objects.filter(
        service_request=ticket,
        action=TicketAuditEntry.ACTION_CERTIFICATE_REOPENED,
    ).exists()


# ---------------------------------------------------------------------------
# Who sees what
# ---------------------------------------------------------------------------


def test_the_list_shows_only_a_persons_own_certificates(world):
    mine = resolve(world, make_ticket(world, number="REQ-CC-0001"))
    theirs = resolve(
        world,
        make_ticket(
            world,
            number="REQ-CC-0002",
            assigned_to=world.other_officer,
            campus=world.other_campus,
        ),
    )
    url = reverse("certificate-list")

    officer_list = client_for(world.officer).get(url)
    assert officer_list.status_code == 200
    assert [row["certificate_no"] for row in officer_list.data["results"]] == [
        mine.certificate_no
    ]

    supervisor_list = client_for(world.supervisor).get(url)
    assert [row["certificate_no"] for row in supervisor_list.data["results"]] == [
        mine.certificate_no
    ]

    admin_list = client_for(world.admin).get(url)
    assert {
        row["certificate_no"] for row in admin_list.data["results"]
    } == {mine.certificate_no, theirs.certificate_no}

    assert client_for(world.requester).get(url).status_code == 403


def test_a_ticket_from_another_department_is_not_readable(world):
    certificate = resolve(world, make_ticket(world))

    other = User.objects.create_user(username="outsider", password="test-password")
    UserProfile.objects.create(
        user=other,
        role="Campus Action Officer",
        campus=world.campus,
        department=Department.objects.create(name="Catering"),
    )

    assert client_for(other).get(detail_url(certificate)).status_code == 404


def test_only_an_administrator_switches_the_public_link_off(world):
    certificate = approve(world, resolve(world, make_ticket(world)))
    url = reverse("certificate-public", args=[certificate.certificate_no])

    refused = client_for(world.officer).patch(
        url, {"public_enabled": False}, format="json"
    )
    assert refused.status_code == 403

    response = client_for(world.admin).patch(
        url, {"public_enabled": False}, format="json"
    )
    assert response.status_code == 200, response.data
    certificate.refresh_from_db()
    assert certificate.public_enabled is False


# ---------------------------------------------------------------------------
# Signature images
# ---------------------------------------------------------------------------


def png_bytes(size=(40, 20), colour=(11, 31, 92)):
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


def jpeg_bytes(size=(2400, 800)):
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", size, (250, 250, 250)).save(buffer, format="JPEG")
    return buffer.getvalue()


def upload_signature(user, certificate, name, content, content_type):
    return client_for(user).post(
        sign_url(certificate),
        {
            "confirm": True,
            "method": CertificateSignature.METHOD_UPLOADED,
            "image": SimpleUploadedFile(name, content, content_type=content_type),
        },
        format="multipart",
    )


def test_a_signature_must_be_a_png_or_jpeg_image(world):
    certificate = resolve(world, make_ticket(world))

    response = upload_signature(
        world.officer, certificate, "signature.txt", b"not an image", "text/plain"
    )

    assert response.status_code == 400
    assert "png" in response.data["detail"].lower()
    assert certificate.signatures.count() == 0


def test_an_uploaded_signature_is_re_encoded_to_png(world):
    certificate = resolve(world, make_ticket(world))

    response = upload_signature(
        world.officer, certificate, "photo.jpg", jpeg_bytes(), "image/jpeg"
    )

    assert response.status_code == 200, response.data
    signature = certificate.signatures.get(role="officer")
    assert signature.image.name.endswith(".png")
    assert signature.image.size < 1024 * 1024

    from PIL import Image

    with Image.open(signature.image.path) as stored:
        assert stored.format == "PNG"
        assert max(stored.size) <= rules.MAX_SIGNATURE_PIXELS

    image_response = client_for(world.officer).get(
        reverse(
            "certificate-signature-image",
            args=[certificate.certificate_no, "officer"],
        )
    )
    assert image_response.status_code == 200
    assert image_response["Content-Type"] == "image/png"


# ---------------------------------------------------------------------------
# The public link
# ---------------------------------------------------------------------------


def public_client():
    return APIClient()


def public_url(certificate, suffix=""):
    return reverse("public-certificate", args=[certificate.public_token]) + suffix


def test_the_public_link_shows_only_an_approved_certificate(world, settings):
    ticket = make_ticket(world)
    certificate = resolve(world, ticket)

    # This is the link a parent opens: no sign-in, enforcement switched on.
    settings.ISMP_AUTH_ENFORCED = True

    not_yet = public_client().get(public_url(certificate))
    assert not_yet.status_code == 404
    assert not_yet.data["detail"] == NOT_AVAILABLE

    # Staff work needs a session, so enforcement goes back off for it.
    settings.ISMP_AUTH_ENFORCED = False
    assert sign_as(certificate, world.officer).status_code == 200

    settings.ISMP_AUTH_ENFORCED = True
    awaiting = public_client().get(public_url(certificate))
    assert awaiting.status_code == 404
    assert awaiting.data["detail"] == NOT_AVAILABLE

    settings.ISMP_AUTH_ENFORCED = False
    approve_response = sign_as(
        certificate,
        world.supervisor,
        typed_name="S. Supervisor",
        comment="Checked on site.",
    )
    assert approve_response.status_code == 200

    # No sign-in at all, and enforcement switched on: it still reads.
    settings.ISMP_AUTH_ENFORCED = True
    shown = public_client().get(public_url(certificate))
    assert shown.status_code == 200, shown.data
    assert shown.data["certificate_no"] == certificate.certificate_no
    assert shown.data["request_number"] == "REQ-CC-0001"
    assert shown.data["service_details"]["department"] == "Facilities"
    assert shown.data["supervisor_review"]["comment"] == "Checked on site."
    assert [item["role"] for item in shown.data["signatures"]] == [
        "officer",
        "supervisor",
    ]
    assert shown.data["is_altered"] is False
    assert "no-store" in shown["Cache-Control"]
    assert shown["X-Robots-Tag"] == "noindex, nofollow"


def test_an_unknown_or_switched_off_link_answers_the_same_way(world):
    certificate = approve(world, resolve(world, make_ticket(world)))
    ServiceCertificate.objects.filter(pk=certificate.pk).update(public_enabled=False)

    switched_off = public_client().get(public_url(certificate))
    unknown = public_client().get(
        reverse("public-certificate", args=["not-a-real-token"])
    )

    assert switched_off.status_code == 404
    assert unknown.status_code == 404
    assert switched_off.data == unknown.data == {"detail": NOT_AVAILABLE}


def test_evidence_photos_are_listed_and_streamed_publicly(world):
    ticket = make_ticket(world)
    attachment = ServiceRequestAttachment.objects.create(
        ticket=ticket,
        file=SimpleUploadedFile("before.png", png_bytes(), content_type="image/png"),
        original_name="before.png",
        content_type="image/png",
        size=len(png_bytes()),
    )
    ServiceRequestAttachment.objects.create(
        ticket=ticket,
        file=SimpleUploadedFile(
            "report.pdf", b"%PDF-1.7\nreport", content_type="application/pdf"
        ),
        original_name="report.pdf",
        content_type="application/pdf",
        size=15,
    )
    certificate = approve(world, resolve(world, ticket))

    listing = public_client().get(
        reverse("public-certificate-photos", args=[certificate.public_token])
    )
    assert listing.status_code == 200, listing.data
    assert listing.data["count"] == 1
    assert listing.data["photos"][0]["name"] == attachment.original_name

    streamed = public_client().get(
        reverse("public-certificate-photo", args=[certificate.public_token, 0])
    )
    assert streamed.status_code == 200
    assert streamed["Content-Type"] == "image/png"
    assert streamed["X-Content-Type-Options"] == "nosniff"

    beyond = public_client().get(
        reverse("public-certificate-photo", args=[certificate.public_token, 1])
    )
    assert beyond.status_code == 404
    assert beyond.data["detail"] == NOT_AVAILABLE


def test_a_public_signature_image_needs_an_approved_link(world):
    certificate = resolve(world, make_ticket(world))
    signed = upload_signature(
        world.officer, certificate, "sig.png", png_bytes(), "image/png"
    )
    assert signed.status_code == 200

    url = reverse(
        "public-certificate-signature-image",
        args=[certificate.public_token, "officer"],
    )
    assert public_client().get(url).status_code == 404

    approve(world, certificate)
    response = public_client().get(url)
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"


# ---------------------------------------------------------------------------
# The emails never break the workflow
# ---------------------------------------------------------------------------


def test_the_officer_is_emailed_when_the_certificate_is_ready(world, settings):
    settings.ISMP_CERTIFICATE_EMAILS = True
    ticket = make_ticket(world)

    certificate = resolve(world, ticket)

    from django.core import mail

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [world.officer.email]
    assert certificate.certificate_no in message.subject
    assert rules.staff_link(certificate) in message.body


def test_a_broken_email_does_not_stop_the_work(world, settings, monkeypatch):
    settings.ISMP_CERTIFICATE_EMAILS = True

    def explode(*args, **kwargs):
        raise RuntimeError("no mail host")

    monkeypatch.setattr("ismp.certificate_email._send", explode)

    certificate = resolve(world, make_ticket(world))

    assert certificate.status == ServiceCertificate.STATUS_AWAITING_OFFICER


def test_work_started_and_completed_come_from_the_ticket(world):
    started = timezone.now() - timedelta(days=2)
    completed = timezone.now()
    ticket = make_ticket(world, accepted_at=started, provided_at=completed)

    certificate = resolve(world, ticket)

    assert certificate.work_started_at == started
    assert certificate.work_completed_at == completed
