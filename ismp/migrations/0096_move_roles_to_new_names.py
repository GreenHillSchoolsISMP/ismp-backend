from django.db import migrations

OFFICER_OLD, OFFICER_NEW = "Campus Action Officer", "Action Officer"
REPORTER_OLD = ["Student", "Parent"]
REPORTER_NEW = "Public Reporter"


def forwards(apps, schema_editor):
    profile = apps.get_model("ismp", "UserProfile")
    profile.objects.filter(role=OFFICER_OLD).update(role=OFFICER_NEW)
    profile.objects.filter(role__in=REPORTER_OLD).update(role=REPORTER_NEW)


def backwards(apps, schema_editor):
    # Student and Parent cannot be told apart again, so everyone goes back to Student.
    profile = apps.get_model("ismp", "UserProfile")
    profile.objects.filter(role=OFFICER_NEW).update(role=OFFICER_OLD)
    profile.objects.filter(role=REPORTER_NEW).update(role="Student")


class Migration(migrations.Migration):

    dependencies = [
        ('ismp', '0095_role_choices'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
