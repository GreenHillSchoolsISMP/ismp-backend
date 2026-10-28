from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ismp", "0014_service_subcategory"),
    ]

    operations = [
        migrations.AddField(
            model_name="servicesubcategory",
            name="priority",
            field=models.CharField(
                choices=[
                    ("P1", "P1 - Critical"),
                    ("P2", "P2 - High"),
                    ("P3", "P3 - Medium"),
                    ("P4", "P4 - Low"),
                ],
                default="P3",
                max_length=2,
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="servicesubcategory",
            name="sla",
            field=models.CharField(
                default="",
                max_length=100,
            ),
            preserve_default=False,
        ),
    ]
