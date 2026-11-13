"""Seed every department FAQ as a database row.

Safe to run again: a FAQ is created only if that department does not already
have that question, so an admin's edits are never overwritten.
"""

from django.core.management.base import BaseCommand

from ismp.department_faq_content import NEW_DEPARTMENT_FAQS
from ismp.help_content import DEPARTMENT_FAQS
from ismp.models import Department, DepartmentFaq


def find_department(key):
    """Match a FAQ key to a department: exact, then prefix, then contains."""
    departments = Department.objects.all()
    return (
        departments.filter(name__iexact=key).first()
        or departments.filter(name__istartswith=key).first()
        or departments.filter(name__icontains=key).first()
    )


class Command(BaseCommand):
    help = "Seed the department FAQs (existing and new) as database rows."

    def handle(self, *args, **options):
        created = 0
        unmatched = []
        content = {**DEPARTMENT_FAQS, **NEW_DEPARTMENT_FAQS}

        for key, faqs in content.items():
            department = find_department(key)
            if department is None:
                unmatched.append(key)
                continue
            for position, faq in enumerate(faqs, start=1):
                _, was_created = DepartmentFaq.objects.get_or_create(
                    department=department,
                    question=faq["question"],
                    defaults={"answer": faq["answer"], "position": position},
                )
                created += 1 if was_created else 0

        self.stdout.write(
            self.style.SUCCESS(f"Department FAQs ready: {created} created.")
        )
        for key in unmatched:
            self.stdout.write(
                self.style.WARNING(f"No department matches '{key}'; skipped.")
            )