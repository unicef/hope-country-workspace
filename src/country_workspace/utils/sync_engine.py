"""HCW side of the `hope-sync` library: last-sync bookkeeping in `SyncLog` and engine defaults."""

from datetime import datetime

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model
from hope_sync import DEFAULT_RECORD_ERRORS, Client, SyncEngine

from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.exceptions import RemoteError
from country_workspace.models import SyncLog


class SyncLogStore:
    """Keep the last sync time of each model in its global `SyncLog` row (no name, no object)."""

    def last_sync(self, model: type[Model]) -> datetime | None:
        return (
            SyncLog.objects.filter(
                content_type=ContentType.objects.get_for_model(model),
                name__isnull=True,
                object_id__isnull=True,
                last_update_date__isnull=False,
            )
            .order_by("-last_update_date")
            .values_list("last_update_date", flat=True)
            .first()
        )

    def register_sync(self, model: type[Model], at: datetime) -> None:
        SyncLog.objects.register_sync(model, at=at)


def make_engine(client: Client, source: str) -> SyncEngine:
    """Build an engine that records syncs in `SyncLog` and fails with `HopeSyncError`, like the HCW sync always has.

    A `HopeSyncError` raised for one record (e.g. a program type mismatch) fails that record only; the other
    records are still processed and the sync fails at the end.
    """
    return SyncEngine(
        client,
        SyncLogStore(),
        source=source,
        remote_errors=(RemoteError,),
        record_errors=(*DEFAULT_RECORD_ERRORS, HopeSyncError),
        error_class=HopeSyncError,
    )
