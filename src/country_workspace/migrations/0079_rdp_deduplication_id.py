import uuid

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# The DedupEngine sets of an RDP created before this migration have the id of their operation.
OPERATION_TYPES_BY_PRIORITY = ("BIOMETRIC_DEDUPLICATION", "BIOGRAPHIC_DEDUPLICATION")


def set_deduplication_id(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Give every RDP the id of its existing DedupEngine set, so HOPE and DedupEngine still find it."""
    Rdp = apps.get_model("country_workspace", "Rdp")
    RdpOperation = apps.get_model("country_workspace", "RdpOperation")
    db_alias = schema_editor.connection.alias

    operation_ids: dict[int, uuid.UUID] = {}
    for operation_type in reversed(OPERATION_TYPES_BY_PRIORITY):
        operations = RdpOperation.objects.using(db_alias).filter(operation_type=operation_type)
        operation_ids.update(operations.values_list("rdp_id", "id"))

    for rdp in Rdp.objects.using(db_alias).only("pk").iterator():
        rdp.deduplication_id = operation_ids.get(rdp.pk) or uuid.uuid4()
        rdp.save(update_fields=["deduplication_id"])


class Migration(migrations.Migration):
    dependencies = [
        ("country_workspace", "0078_rdp_operation_request_unit_result"),
    ]

    operations = [
        migrations.AddField(
            model_name="rdp",
            name="deduplication_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.RunPython(set_deduplication_id, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="rdp",
            name="deduplication_id",
            field=models.UUIDField(
                default=uuid.uuid4,
                editable=False,
                help_text=(
                    "Id of this RDP's DedupEngine sets, biometric and biographic alike. "
                    "Sent to HOPE as the RDI's country_workspace_id."
                ),
                unique=True,
            ),
        ),
    ]
