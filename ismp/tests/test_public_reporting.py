import re
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Department, Incident, Subcategory
from ismp.throttles import PublicIncidentThrottle

URL = "/api/v1/public/incidents/"
OLD_URL = "/api/v1/incidents/"


@pytest.fixture
def payload(db):
    department = Department.objects.create(name="ICT Department")
    campus = Campus.objects.create(name="Main Campus")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category, name="Laptop", priority="P3", sla="24 hours"
    )
    return {
        "department": department.pk,
        "category": category.pk,
        "subcategory": subcategory.pk,
        "campus": campus.pk,
        "title": "Laptop problem",
        "location": "Library",
        "description": "The laptop will not start.",
    }


def test_anonymous_report_discards_contact_details(payload):
    payload.update(
        is_anonymous=True,
        reporter_name="Jane",
        reporter_email="jane@example.com",
        reporter_phone="0700000000",
    )
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.is_anonymous is True
    assert incident.reporter_name == ""
    assert incident.reporter_email == ""
    assert incident.reporter_phone == ""


def test_report_with_contact_details_keeps_them(payload):
    payload.update(
        reporter_name="Jane",
        reporter_email="jane@example.com",
        consent_given=True,
    )

def test_report_can_include_a_map_pin(payload):
    payload.update(latitude="0.347596", longitude="32.582520")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.latitude == Decimal("0.347596")
    assert incident.longitude == Decimal("32.582520")


def test_report_rejects_a_single_coordinate(payload):
    payload.update(latitude="0.347596")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400
    assert "latitude" in response.data


def test_report_rejects_out_of_range_coordinates(payload):
    payload.update(latitude="500", longitude="32.58")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400

def test_public_report_is_marked_as_public_source(payload):
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.source == "public"


@override_settings(ISMP_AUTH_ENFORCED=True)
def test_public_report_stays_open_without_creating_a_demo_user(payload):
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    assert not get_user_model().objects.filter(username="okello.john").exists()


def test_client_cannot_choose_the_source(payload):
    payload["source"] = "portal"
    response = APIClient().post(URL, payload, format="json")

    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.source == "public"


def test_consent_time_is_recorded_by_the_server(payload):
    payload.update(
        reporter_email="jane@example.com",
        consent_given=True,
        consent_at="2000-01-01T00:00:00Z",
    )
    response = APIClient().post(URL, payload, format="json")

    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.consent_given is True
    assert incident.consent_at is not None
    assert incident.consent_at.year != 2000


def test_anonymous_report_stores_no_consent(payload):
    payload.update(is_anonymous=True, consent_given=True)
    response = APIClient().post(URL, payload, format="json")

    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.consent_given is False
    assert incident.consent_at is None

def test_public_report_with_email_needs_consent(payload):
    payload.update(reporter_email="jane@example.com")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400
    assert "consent_given" in response.data


def test_public_report_with_only_a_name_needs_consent(payload):
    payload.update(reporter_name="Jane")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400
    assert "consent_given" in response.data


def test_public_report_with_no_details_needs_no_consent(payload):
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201


def test_anonymous_report_needs_no_consent(payload):
    payload.update(is_anonymous=True, reporter_email="jane@example.com")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201

def test_logged_in_user_needs_no_consent(payload, django_user_model):
    user = django_user_model.objects.create_user(
        username="staff1", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user)
    payload.update(reporter_email="jane@example.com")

    response = client.post(OLD_URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.source == "portal"
    assert incident.requester == user

def test_public_report_with_honeypot_filled_is_rejected(payload):
    payload["website"] = "http://spam.example.com"
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400
    assert Incident.objects.count() == 0


def test_public_report_with_empty_honeypot_is_accepted(payload):
    payload["website"] = ""
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201


def test_logged_in_user_is_not_blocked_by_the_honeypot(
    payload, django_user_model
):
    user = django_user_model.objects.create_user(
        username="staff2", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user)
    payload["website"] = "autofilled by the browser"

    response = client.post(OLD_URL, payload, format="json")

    assert response.status_code == 201

def test_public_reports_are_rate_limited(payload, monkeypatch):
    monkeypatch.setattr(
        PublicIncidentThrottle, "THROTTLE_RATES", {"public_incident": "2/hour"}
    )
    client = APIClient()

    assert client.post(URL, payload, format="json").status_code == 201
    assert client.post(URL, payload, format="json").status_code == 201
    response = client.post(URL, payload, format="json")

    assert response.status_code == 429
    assert Incident.objects.count() == 2


def test_different_addresses_are_counted_separately(payload, monkeypatch):
    monkeypatch.setattr(
        PublicIncidentThrottle, "THROTTLE_RATES", {"public_incident": "1/hour"}
    )
    client = APIClient()

    first = client.post(URL, payload, format="json", REMOTE_ADDR="10.0.0.1")
    second = client.post(URL, payload, format="json", REMOTE_ADDR="10.0.0.2")

    assert first.status_code == 201
    assert second.status_code == 201


def test_logged_in_users_are_not_rate_limited(
    payload, django_user_model, monkeypatch
):
    monkeypatch.setattr(
        PublicIncidentThrottle, "THROTTLE_RATES", {"public_incident": "1/hour"}
    )
    user = django_user_model.objects.create_user(
        username="staff3", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user)

    for _ in range(3):
        assert client.post(OLD_URL, payload, format="json").status_code == 201

def test_public_reports_return_no_tracking_code(payload):
    client = APIClient()
    anonymous = client.post(
        URL, {**payload, "is_anonymous": True}, format="json"
    )
    named = client.post(
        URL,
        {**payload, "reporter_email": "jane@example.com", "consent_given": True},
        format="json",
    )

    for response in (anonymous, named):
        assert response.status_code == 201
        assert response.data["ticket_number"]
        assert "tracking_code" not in response.data


def test_logged_in_report_gets_no_tracking_code(payload, django_user_model):
    user = django_user_model.objects.create_user(
        username="staff4", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user)
    response = client.post(OLD_URL, payload, format="json")

    assert response.status_code == 201
    assert "tracking_code" not in response.data

def test_old_route_needs_no_consent_for_contact_details(payload):
    payload.update(reporter_email="jane@example.com")
    response = APIClient().post(OLD_URL, payload, format="json")

    assert response.status_code == 201
    assert "tracking_code" not in response.data
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.source == "portal"


def test_old_route_ignores_the_honeypot(payload):
    payload["website"] = "autofilled"
    response = APIClient().post(OLD_URL, payload, format="json")

    assert response.status_code == 201


def test_old_route_is_not_rate_limited(payload, monkeypatch):
    monkeypatch.setattr(
        PublicIncidentThrottle, "THROTTLE_RATES", {"public_incident": "1/hour"}
    )
    client = APIClient()

    for _ in range(3):
        assert client.post(OLD_URL, payload, format="json").status_code == 201


def test_tickets_from_the_old_route_stay_open_to_tracking_by_number(payload):
    response = APIClient().post(OLD_URL, payload, format="json")
    number = response.data["ticket_number"]

    tracked = APIClient().get(f"/api/v1/tickets/track/{number}/")

    assert tracked.status_code == 200


def test_public_route_only_accepts_post(db):
    assert APIClient().get(URL).status_code == 405

def test_named_reporter_gets_a_confirmation_email(payload, mailoutbox, settings):
    settings.ISMP_PUBLIC_URL = "https://ismp.example.com"
    payload.update(
        reporter_name="Jane Secretname",
        reporter_email="jane@example.com",
        consent_given=True,
        description="UNIQUE-DESCRIPTION-TEXT",
    )

    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    assert response.data["email_sent"] is True
    assert len(mailoutbox) == 1
    mail = mailoutbox[0]
    assert mail.to == ["jane@example.com"]
    assert response.data["ticket_number"] in mail.subject
    assert response.data["ticket_number"] in mail.body
    assert "racking code" not in mail.body
    assert (
        "https://ismp.example.com/report?ticket="
        + response.data["ticket_number"]
    ) in mail.body


def test_the_email_never_contains_the_report_text_or_the_name(
    payload, mailoutbox
):
    payload.update(
        reporter_name="Jane Secretname",
        reporter_email="jane@example.com",
        consent_given=True,
        description="UNIQUE-DESCRIPTION-TEXT",
    )

    APIClient().post(URL, payload, format="json")

    body = mailoutbox[0].body
    assert "UNIQUE-DESCRIPTION-TEXT" not in body
    assert "Secretname" not in body


def test_the_confirmation_email_also_has_a_styled_html_version(
    payload, mailoutbox, settings
):
    settings.ISMP_PUBLIC_URL = "https://ismp.example.com"
    payload.update(
        reporter_name="Jane Secretname",
        reporter_email="jane@example.com",
        consent_given=True,
        description="UNIQUE-DESCRIPTION-TEXT",
    )

    response = APIClient().post(URL, payload, format="json")

    html, mimetype = mailoutbox[0].alternatives[0]
    assert mimetype == "text/html"
    assert response.data["ticket_number"] in html
    assert "racking code" not in html
    assert (
        "https://ismp.example.com/report?ticket="
        + response.data["ticket_number"]
    ) in html
    assert "UNIQUE-DESCRIPTION-TEXT" not in html
    assert "Secretname" not in html
    assert "{{" not in html


def test_an_anonymous_report_is_never_emailed(payload, mailoutbox):
    payload.update(is_anonymous=True, reporter_email="jane@example.com")

    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    assert response.data["email_sent"] is False
    assert len(mailoutbox) == 0


def test_a_report_without_an_email_sends_nothing(payload, mailoutbox):
    payload.update(reporter_name="Jane", consent_given=True)

    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    assert response.data["email_sent"] is False
    assert len(mailoutbox) == 0


def test_a_failing_mail_server_never_fails_the_report(payload, monkeypatch):
    import smtplib

    from ismp.models import Incident

    def broken(*args, **kwargs):
        raise smtplib.SMTPException("mail server down for jane@example.com")

    monkeypatch.setattr("ismp.report_email.EmailMultiAlternatives.send", broken)
    payload.update(reporter_email="jane@example.com", consent_given=True)

    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    assert response.data["email_sent"] is False
    assert Incident.objects.filter(
        ticket_number=response.data["ticket_number"]
    ).exists()


def test_the_logged_in_route_sends_no_email(
    payload, mailoutbox, django_user_model
):
    user = django_user_model.objects.create_user(
        username="staff.reporter", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user=user)
    payload.update(reporter_email="jane@example.com")

    response = client.post(OLD_URL, payload, format="json")

    assert response.status_code == 201
    assert "email_sent" not in response.data
    assert len(mailoutbox) == 0

def test_the_confirmation_email_carries_the_logo_inline(payload, mailoutbox):
    payload.update(reporter_email="jane@example.com", consent_given=True)

    APIClient().post(URL, payload, format="json")

    message = mailoutbox[0]
    html, _ = message.alternatives[0]
    assert "cid:ismp-logo" in html
    logos = [
        part
        for part in message.attachments
        if getattr(part, "get", None) and part.get("Content-ID") == "<ismp-logo>"
    ]
    assert len(logos) == 1
    assert logos[0].get_content_type() == "image/png"


# ---- photos only on the public report ------------------------------------

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF_BYTES = b"%PDF-1.7\n" + b"\x00" * 32


def _upload(name, content, content_type):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(name, content, content_type=content_type)


def test_public_report_accepts_a_photo(payload):
    payload["attachments"] = [_upload("leak.png", PNG_BYTES, "image/png")]

    response = APIClient().post(URL, payload, format="multipart")

    assert response.status_code == 201


def test_public_report_refuses_a_document(payload):
    payload["attachments"] = [_upload("notes.pdf", PDF_BYTES, "application/pdf")]

    response = APIClient().post(URL, payload, format="multipart")

    assert response.status_code == 400
    assert "Only photos can be attached" in str(response.data)
    assert not Incident.objects.filter(title="Laptop problem").exists()


def test_signed_in_incident_report_takes_photos_only_too(payload, django_user_model):
    user = django_user_model.objects.create_user(
        username="staff5", password="pass12345"
    )
    client = APIClient()
    client.force_authenticate(user)
    payload["attachments"] = [_upload("notes.pdf", PDF_BYTES, "application/pdf")]

    refused = client.post(OLD_URL, payload, format="multipart")

    assert refused.status_code == 400
    assert "Only photos can be attached" in str(refused.data)

    payload["attachments"] = [_upload("leak.png", PNG_BYTES, "image/png")]
    accepted = client.post(OLD_URL, payload, format="multipart")

    assert accepted.status_code == 201
