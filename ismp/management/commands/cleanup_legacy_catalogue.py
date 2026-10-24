from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import ProtectedError

from ismp.models import (
    Category,
    Department,
    Incident,
    Service,
    ServiceCategory,
    Subcategory,
)


class Command(BaseCommand):
    help = (
        "Remove the legacy sub-groupings left under each department. "
        "Dry run unless --apply is given."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        apply = options["apply"]
        dept_names = set(Department.objects.values_list("name", flat=True))
        counts = {
            "categories": 0,
            "subcategories": 0,
            "incidents_moved": 0,
            "service_categories": 0,
            "services_moved": 0,
            "blocked": 0,
        }

        # Incident side: parents are categories named after their department.
        legacy = Category.objects.filter(department__isnull=False).exclude(
            name__in=dept_names
        )
        for old in legacy:
            parent = Category.objects.filter(
                department=old.department, name=old.department.name
            ).first()
            if parent is None:
                self.stdout.write(f"SKIP {old.name}: no parent category")
                counts["blocked"] += 1
                continue

            for sub in Subcategory.objects.filter(category=old):
                target = Subcategory.objects.filter(
                    category=parent, name=sub.name
                ).first()
                if target is None:
                    sub.category = parent
                    sub.save(update_fields=["category"])
                    continue
                counts["incidents_moved"] += Incident.objects.filter(
                    subcategory=sub
                ).update(subcategory=target, category=parent)
                sub.delete()
                counts["subcategories"] += 1

            counts["incidents_moved"] += Incident.objects.filter(
                category=old
            ).update(category=parent)

            try:
                old.delete()
                counts["categories"] += 1
            except ProtectedError:
                self.stdout.write(f"BLOCKED {old.name}: still referenced")
                counts["blocked"] += 1

        # Service side: parents are service categories named after departments.
        for old in ServiceCategory.objects.exclude(name__in=dept_names):
            for service in Service.objects.filter(category=old):
                parent, _ = ServiceCategory.objects.get_or_create(
                    name=service.department.name
                )
                service.category = parent
                service.save(update_fields=["category"])
                counts["services_moved"] += 1
            try:
                old.delete()
                counts["service_categories"] += 1
            except ProtectedError:
                self.stdout.write(f"BLOCKED service category {old.name}")
                counts["blocked"] += 1

        mode = "APPLIED" if apply else "DRY RUN (nothing saved)"
        self.stdout.write(self.style.SUCCESS(f"{mode}: {counts}"))
        if not apply:
            transaction.set_rollback(True)