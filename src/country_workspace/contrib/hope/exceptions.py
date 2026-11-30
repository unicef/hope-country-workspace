import hope_sync
from requests import Response

from country_workspace.exceptions import RemoteError


class HopeResponseError(RemoteError):
    """Exception raised for a non-successful HOPE HTTP response."""

    def __init__(self, message: str, *, response: Response) -> None:
        super().__init__(message)
        self.response: Response = response

    @property
    def error_code(self) -> str | None:
        try:
            payload = self.response.json()
        except ValueError:
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        return error if isinstance(error, str) else None


class HopeSyncError(hope_sync.SyncError):
    """Exception raised for errors during the synchronization process."""


class SkipRecordError(hope_sync.SkipRecordError):
    """Exception raised when a record should be skipped during synchronization process."""
