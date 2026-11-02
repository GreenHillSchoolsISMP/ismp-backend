from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ismp", "0050_slatarget_at_risk_minutes"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="auth_subject",
            field=models.CharField(
                blank=True,
                max_length=255,
                null=True,
                unique=True,
            ),
        ),
    ]
