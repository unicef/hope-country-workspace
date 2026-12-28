from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("country_workspace", "0077_program_is_social_worker_program"),
    ]

    operations = [
        migrations.AddField(
            model_name="batch",
            name="system_fields",
            field=models.JSONField(blank=True, default=dict, editable=False),
        ),
    ]
