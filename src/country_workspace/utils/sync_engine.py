"""Defaults of the `hope-sync` engine in HCW."""

from hope_sync import DEFAULT_RECORD_ERRORS, Client, SyncEngine

from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.exceptions import RemoteError
from country_workspace.models import SyncLog


def make_engine(client: Client, source: str) -> SyncEngine:
    """Build an engine that records syncs in `SyncLog` and fails with `HopeSyncError`, like the HCW sync always has.

    A `HopeSyncError` raised for one record (e.g. a program type mismatch) fails that record only; the other
    records are still processed and the sync fails at the end.
    """
    return SyncEngine(
        client,
        SyncLog.objects,
        source=source,
        remote_errors=(RemoteError,),
        record_errors=(*DEFAULT_RECORD_ERRORS, HopeSyncError),
        error_class=HopeSyncError,
    )
