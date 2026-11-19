import logging
from io import StringIO

import pytest
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from ismp.audit import record_status_change
from ismp.models import Campus, Category, Incident, Subcategory, UserProfile

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def inline(monkeypatch, settings):
    monkeypatch.setattr("ismp.requester_email._dispatch", lambda job, *a: job(*a))
    settings.ISMP_PUBLIC_URL = "https://app.example.test"


@pytest.fixture
def ticket(django_user_model):
    user = django_user_model.objects.create_user("u", email="u@example.com", password="x")
    campus = Campus.objects.create(name="C")
    category = Category.objects.create(name="Cat")
    sub = Subcategory.objects.create(category=category, name="S", priority="P3", sla="24 hours")
    incident = Incident.objects.create(
        requester=user, category=category, subcategory=sub, campus=campus,
        title="T", location="L", description="d", priority="P3", sla="24 hours",
        ticket_number="INC-9", status="OPEN",
    )
    return user, incident


def move(incident, commit):
    incident.status = "IN_PROGRESS"
    incident.save(update_fields=["status"])
    with commit(execute=True):
        record_status_change("incident", incident, None, "OPEN", "IN_PROGRESS", timezone.now())


def test_a_signed_in_requester_is_emailed_and_the_log_says_so(
    ticket, django_capture_on_commit_callbacks, caplog
):
    caplog.set_level(logging.INFO, logger="ismp.requester_email")
    _user, incident = ticket
    move(incident, django_capture_on_commit_callbacks)
    assert mail.outbox and mail.outbox[0].to == ["u@example.com"]
    assert "Status email for INC-9 was sent" in caplog.text


def test_a_requester_with_no_email_is_logged_not_ignored(
    ticket, django_capture_on_commit_callbacks, caplog
):
    user, incident = ticket
    user.email = ""
    user.save()
    move(incident, django_capture_on_commit_callbacks)
    assert not mail.outbox
    assert "no usable email address" in caplog.text
    assert "u@example.com" not in caplog.text


def test_a_requester_who_turned_updates_off_is_logged(
    ticket, django_capture_on_commit_callbacks, caplog
):
    caplog.set_level(logging.INFO, logger="ismp.requester_email")
    user, incident = ticket
    UserProfile.objects.update_or_create(user=user, defaults={"notify_ticket_updates": False})
    move(incident, django_capture_on_commit_callbacks)
    assert not mail.outbox
    assert "turned ticket updates off" in caplog.text


def test_the_switch_being_off_is_logged(ticket, django_capture_on_commit_callbacks, caplog, settings):
    caplog.set_level(logging.INFO, logger="ismp.requester_email")
    settings.ISMP_STATUS_EMAILS = False
    _user, incident = ticket
    move(incident, django_capture_on_commit_callbacks)
    assert not mail.outbox
    assert "switched off" in caplog.text


# ---- the setup check ------------------------------------------------------


def run(*args):
    out = StringIO()
    call_command("check_email_setup", *args, stdout=out)
    return out.getvalue()


def test_the_setup_check_warns_when_nothing_is_really_sent(settings):
    settings.EMAIL_HOST = ""
    settings.EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    out = run()
    assert "Sends real email (EMAIL_HOST set): NO" in out
    assert "only printed in the log" in out


def test_the_setup_check_warns_about_the_placeholder_sender_and_localhost(settings):
    settings.EMAIL_HOST = "smtp.example.com"
    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    settings.DEFAULT_FROM_EMAIL = "GreenHill ISMP <no-reply@example.com>"
    settings.ISMP_PUBLIC_URL = "http://localhost:5173"
    out = run()
    assert "Sends real email (EMAIL_HOST set): yes" in out
    assert "placeholder" in out
    assert "points at this computer" in out


def test_the_setup_check_never_prints_the_password(settings):
    settings.EMAIL_HOST_PASSWORD = "super-secret-pass"
    assert "super-secret-pass" not in run()


def test_a_test_email_is_sent_to_the_address_given(settings):
    out = run("--to", "me@example.com")
    assert mail.outbox[-1].to == ["me@example.com"]
    assert "handed to the mail server" in out


def test_a_failed_test_email_says_why(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr("ismp.management.commands.check_email_setup.send_mail", boom)
    with pytest.raises(CommandError, match="connection refused"):
        run("--to", "me@example.com")
