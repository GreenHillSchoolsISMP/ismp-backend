"""Show whether this server can send email, and optionally send a test message.

    python manage.py check_email_setup
    python manage.py check_email_setup --to someone@example.com

It prints what is set, never the password. Without ``EMAIL_HOST`` Django only
prints emails in the log instead of sending them, so no one receives anything.
"""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError

DEFAULT_FROM = "GreenHill ISMP <no-reply@example.com>"


def _flag(value):
    return "yes" if value else "NO"


class Command(BaseCommand):
    help = "Report the email settings and optionally send a test message."

    def add_arguments(self, parser):
        parser.add_argument("--to", help="Send a short test email to this address.")

    def handle(self, *args, **options):
        host = settings.EMAIL_HOST
        sends = bool(host) and "console" not in settings.EMAIL_BACKEND
        self.stdout.write("Email setup")
        self.stdout.write(f"  Sends real email (EMAIL_HOST set): {_flag(sends)}")
        if not sends:
            self.stdout.write(
                "  WARNING: no EMAIL_HOST, so emails are only printed in the log."
            )
        self.stdout.write(f"  Login set (EMAIL_HOST_USER and password): "
                          f"{_flag(settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD)}")
        self.stdout.write(f"  From address: {settings.DEFAULT_FROM_EMAIL}")
        if settings.DEFAULT_FROM_EMAIL == DEFAULT_FROM:
            self.stdout.write(
                "  WARNING: DEFAULT_FROM_EMAIL is still the placeholder; many "
                "providers reject or spam it."
            )
        self.stdout.write(f"  Status emails switched on: {_flag(settings.ISMP_STATUS_EMAILS)}")
        url = settings.ISMP_PUBLIC_URL
        self.stdout.write(f"  Links in emails point to: {url}")
        if "localhost" in url or "127.0.0.1" in url:
            self.stdout.write(
                "  WARNING: ISMP_PUBLIC_URL points at this computer, so the buttons "
                "in emails will not work for anyone else."
            )

        to = (options.get("to") or "").strip()
        if to:
            try:
                sent = send_mail(
                    "GreenHill ISMP test email",
                    "If you can read this, ISMP can send email.",
                    settings.DEFAULT_FROM_EMAIL,
                    [to],
                    fail_silently=False,
                )
            except Exception as error:  # noqa: BLE001 - say what went wrong
                raise CommandError(
                    f"The test email was not sent: {type(error).__name__}: {error}"
                ) from error
            self.stdout.write(f"Test email to {to}: {'handed to the mail server' if sent else 'not sent'}.")
