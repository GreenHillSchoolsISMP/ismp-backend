from django.db import migrations

# Each campus is found by a word in its name, so the schools attach to the
# campuses as they are named in this database.
SCHOOLS = (
    ("Kibuli", (
        "Greenhill Academy Nursery - Kibuli",
        "Greenhill Academy Primary - Kibuli",
        "Greenhill Academy Secondary - Kibuli",
    )),
    ("Buwaate", (
        "Greenhill Academy Nursery - Buwaate",
        "Greenhill Academy Primary - Buwaate",
    )),
    ("International", ("Greenhill International School",)),
)


def forwards(apps, schema_editor):
    Campus = apps.get_model("ismp", "Campus")
    School = apps.get_model("ismp", "School")
    for key, names in SCHOOLS:
        found = list(Campus.objects.filter(name__icontains=key))
        if len(found) != 1:
            print(f"  load_schools: no single campus matches {key!r}; skipped")
            continue
        for name in names:
            School.objects.get_or_create(campus=found[0], name=name)


def backwards(apps, schema_editor):
    School = apps.get_model("ismp", "School")
    names = [name for _key, group in SCHOOLS for name in group]
    School.objects.filter(name__in=names).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ismp', '0097_schools'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
