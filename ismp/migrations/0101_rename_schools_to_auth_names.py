from django.db import migrations

# (old name, campus keyword, name used by the Auth system)
RENAMES = (
    ("Greenhill Academy Nursery - Kibuli", "Kibuli", "Greenhill Nursery School"),
    ("Greenhill Academy Primary - Kibuli", "Kibuli", "Greenhill Primary School"),
    ("Greenhill Academy Secondary - Kibuli", "Kibuli", "Greenhill Secondary School"),
    ("Greenhill Academy Nursery - Buwaate", "Buwaate", "Greenhill Nursery School"),
    ("Greenhill Academy Primary - Buwaate", "Buwaate", "Greenhill Primary School"),
)


def forwards(apps, schema_editor):
    School = apps.get_model("ismp", "School")
    for old, _campus, new in RENAMES:
        School.objects.filter(name=old).update(name=new)


def backwards(apps, schema_editor):
    School = apps.get_model("ismp", "School")
    for old, campus, new in RENAMES:
        School.objects.filter(campus__name__icontains=campus, name=new).update(name=old)


class Migration(migrations.Migration):

    dependencies = [
        ('ismp', '0100_start_service_unpicked_clock'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
