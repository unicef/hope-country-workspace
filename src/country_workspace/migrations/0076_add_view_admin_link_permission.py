from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("country_workspace", "0075_alter_program_start_date"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="program",
            options={
                "permissions": (
                    ("import_program_data", "Can Import beneficiaries"),
                    ("export_import_template", "Can Export import template"),
                    ("view_admin_link", "Can see admin links"),
                ),
                "verbose_name": "Programme",
                "verbose_name_plural": "Programmes",
            },
        ),
    ]
