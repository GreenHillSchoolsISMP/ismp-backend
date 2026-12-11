from django.db import migrations
from django.db.models import Q
from django.utils import timezone


def forwards(apps, schema_editor):
    # Open service requests nobody has picked up start their 24-hour clock
    # at deploy time, so old requests do not all escalate at once.
    ServiceRequest = apps.get_model("ismp", "ServiceRequest")
    ServiceRequest.objects.filter(
        ticket_type="SERVICE",
        unpicked_since__isnull=True,
    ).exclude(
        status__in=["RESOLVED", "CLOSED"],
    ).filter(
        Q(assigned_to__isnull=True) | Q(accepted_at__isnull=True)
    ).update(unpicked_since=timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        ('ismp', '0099_service_escalations'),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
