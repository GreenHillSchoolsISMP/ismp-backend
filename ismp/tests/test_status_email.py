import pytest
from django.db import transaction
from django.utils import timezone

from ismp.audit import record_status_change
from ismp.models import (
    Campus,
    Category,
    Incident,
    StatusEmailLog,
    Subcategory,
)
from ismp.status_email import deliver

CODE = "K7M2-9QXA"


@pytest.fixture(autouse=True)
def send_in_the_same_thread(monkeypatch):
    """Tests run the send directly instead of starting a background thread."""
    monkeypatch.setattr(
        "ismp.status_email._dispatch",
        lambda incident_id, entry_id: deliver(incident_id, entry_id),
    )


@pytest.fixture
def make_incident(db):
    campus = Campus.objects.create(name="Mail Campus", location="Kampala")
    category = Category.objects.create(name="Mail Category")
    subcategory = Subcategory.objects.create(
        category=category, name="Mail Sub", priority="P3", sla="24 hours"
    )
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "category": category,
            "subcategory": subcategory,
            "campus": campus,
            "title": "Mail test",
            "location": "Library",
            "description": "UNIQUE-DESCRIPTION-TEXT",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": f"INC-20261109-{counter['n']:04d}",
        }
        data.update(extra)
        return Incident.objects.create(**data)

    return _make


@pytest.fixture
def public_incident(make_incident):
    return make_incident(
        source="public",
        reporter_name="Jane Secretname",
        reporter_email="jane@example.com",
        consent_given=True,
        tracking_code=CODE,
    )


def change(incident, old, new, reason="Waiting for the replacement part."):
    incident.status = new
    incident.save(update_fields=["status"])
    return record_status_change(
        "incident", incident, None, old, new, timezone.now(), reason
    )


@pytest.mark.parametrize(
    "status,label",
    [
        ("IN_PROGRESS", "In progress"),
        ("PENDING", "On hold"),
        ("PENDING_PARTS", "On hold"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
    ],
)
def test_each_agreed_status_sends_one_update(
    status, label, public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "OPEN", status)

    assert len(mailoutbox) == 1
    mail = mailoutbox[0]
    assert mail.to == ["jane@example.com"]
    assert public_incident.ticket_number in mail.subject
    assert label in mail.subject


def test_the_hold_reason_is_in_the_email(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "OPEN", "PENDING_PARTS")

    assert "Waiting for the replacement part." in mailoutbox[0].body


def test_the_email_never_contains_the_code_the_name_or_the_report_text(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "OPEN", "RESOLVED")

    body = mailoutbox[0].body
    assert CODE not in body
    assert "Secretname" not in body
    assert "UNIQUE-DESCRIPTION-TEXT" not in body
    assert (
        f"/report?ticket={public_incident.ticket_number}" in body
    )


def test_statuses_outside_the_agreed_four_send_nothing(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "IN_PROGRESS", "OPEN")

    assert len(mailoutbox) == 0


def test_moving_between_two_holds_is_not_a_second_email(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "OPEN", "PENDING")
    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "PENDING", "PENDING_PARTS")

    assert len(mailoutbox) == 1


def test_an_anonymous_report_is_never_emailed(
    make_incident, mailoutbox, django_capture_on_commit_callbacks
):
    incident = make_incident(
        source="public",
        is_anonymous=True,
        reporter_email="jane@example.com",
        consent_given=True,
    )

    with django_capture_on_commit_callbacks(execute=True):
        change(incident, "OPEN", "RESOLVED")

    assert len(mailoutbox) == 0


def test_no_consent_means_no_email(
    make_incident, mailoutbox, django_capture_on_commit_callbacks
):
    incident = make_incident(
        source="public",
        reporter_email="jane@example.com",
        consent_given=False,
    )

    with django_capture_on_commit_callbacks(execute=True):
        change(incident, "OPEN", "RESOLVED")

    assert len(mailoutbox) == 0


def test_a_logged_in_report_is_never_emailed(
    make_incident, mailoutbox, django_capture_on_commit_callbacks
):
    incident = make_incident(
        source="portal",
        reporter_email="jane@example.com",
        consent_given=True,
    )

    with django_capture_on_commit_callbacks(execute=True):
        change(incident, "OPEN", "RESOLVED")

    assert len(mailoutbox) == 0


def test_a_report_without_an_email_sends_nothing(
    make_incident, mailoutbox, django_capture_on_commit_callbacks
):
    incident = make_incident(source="public", consent_given=True)

    with django_capture_on_commit_callbacks(execute=True):
        change(incident, "OPEN", "RESOLVED")

    assert len(mailoutbox) == 0


def test_the_same_change_is_never_emailed_twice(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        entry = change(public_incident, "OPEN", "RESOLVED")
    assert len(mailoutbox) == 1

    assert deliver(public_incident.pk, entry.pk) is False

    assert len(mailoutbox) == 1
    assert StatusEmailLog.objects.filter(audit_entry=entry).count() == 1


def test_a_failing_mail_server_never_breaks_a_status_change(
    public_incident, monkeypatch, django_capture_on_commit_callbacks
):
    import smtplib

    def broken(*args, **kwargs):
        raise smtplib.SMTPException("mail server down for jane@example.com")

    monkeypatch.setattr("ismp.status_email.send_mail", broken)

    with django_capture_on_commit_callbacks(execute=True):
        entry = change(public_incident, "OPEN", "RESOLVED")

    public_incident.refresh_from_db()
    assert public_incident.status == "RESOLVED"
    assert StatusEmailLog.objects.get(audit_entry=entry).sent is False


def test_the_kill_switch_stops_every_email(
    public_incident, mailoutbox, settings, django_capture_on_commit_callbacks
):
    settings.ISMP_STATUS_EMAILS = False

    with django_capture_on_commit_callbacks(execute=True):
        change(public_incident, "OPEN", "RESOLVED")

    assert len(mailoutbox) == 0


def test_a_rolled_back_change_is_never_announced(
    public_incident, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        try:
            with transaction.atomic():
                change(public_incident, "OPEN", "RESOLVED")
                raise RuntimeError("something went wrong")
        except RuntimeError:
            pass

    assert len(mailoutbox) == 0