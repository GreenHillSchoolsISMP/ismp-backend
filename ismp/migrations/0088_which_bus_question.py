from django.db import migrations

SERVICES = [
    "School bus booking for field trip or sport fixture",
    "Overnight or multi-day tour transport",
    "Sports fixture transport with equipment",
    "Transport for a school concert or competition",
]
QUESTION = {
    "key": "which_bus",
    "label": "Which bus",
    "type": "select",
    "required": True,
    "options": ["Large bus", "Mini bus", "Coaster"],
}


def add_question(apps, schema_editor):
    Service = apps.get_model("ismp", "Service")
    for service in Service.objects.filter(name__in=SERVICES):
        fields = list(service.form_fields or [])
        if any(field.get("key") == "which_bus" for field in fields):
            continue
        service.form_fields = [dict(QUESTION), *fields]
        service.save(update_fields=["form_fields"])


def remove_question(apps, schema_editor):
    Service = apps.get_model("ismp", "Service")
    for service in Service.objects.filter(name__in=SERVICES):
        service.form_fields = [f for f in (service.form_fields or []) if f.get("key") != "which_bus"]
        service.save(update_fields=["form_fields"])


class Migration(migrations.Migration):
    dependencies = [("ismp", "0087_work_orders")]
    operations = [migrations.RunPython(add_question, remove_question)]
