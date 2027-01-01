from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import RdpOperation
from country_workspace.rdp.operations.repository import append_rdp_operation_log

from .types import DeduplicationLogAction


if TYPE_CHECKING:
    from country_workspace.rdp.types import OperationLogResult


class ApprovalOutcome(StrEnum):
    """Result of an attempt to approve a DedupEngine set."""

    APPROVED = "APPROVED"
    RETRY = "RETRY"
    ABANDONED = "ABANDONED"


def approve_remote_set(
    operation: RdpOperation,
    approve: Callable[[RdpOperation], None],
    classify_failure: Callable[[RdpOperation], tuple[ApprovalOutcome, str | None]],
) -> ApprovalOutcome:
    """Approve the remote set of an operation after a successful HOPE push and record the outcome.

    Safe to repeat: a set that is already approved counts as approved. A failure is only recorded: the push already
    succeeded, so it must not be reported as failed.
    """
    result: OperationLogResult
    try:
        try:
            approve(operation)
        except (RemoteError, RemoteUnavailableError):
            outcome, reason = classify_failure(operation)
            if outcome == ApprovalOutcome.RETRY:
                raise
            result = {"success": outcome == ApprovalOutcome.APPROVED}
            if outcome == ApprovalOutcome.ABANDONED:
                result |= {"abandoned": True, "error": reason}
        else:
            outcome = ApprovalOutcome.APPROVED
            result = {"success": True}
    except (RemoteError, RemoteUnavailableError) as exc:
        outcome = ApprovalOutcome.RETRY
        result = {"success": False, "error": str(exc)}

    append_rdp_operation_log(
        operation_id=operation.id,
        action=DeduplicationLogAction.APPROVE_SET,
        result=result,
    )
    return outcome


def reject_remote_set(operation: RdpOperation, reject: Callable[[RdpOperation], None]) -> None:
    """Reject the remote set of an operation and record the outcome. A failure is recorded and re-raised."""
    try:
        reject(operation)
    except (RemoteError, RemoteUnavailableError) as exc:
        append_rdp_operation_log(
            operation_id=operation.id,
            action=DeduplicationLogAction.REJECT_SET,
            result={"success": False, "error": str(exc)},
        )
        raise

    append_rdp_operation_log(
        operation_id=operation.id,
        action=DeduplicationLogAction.REJECT_SET,
        result={"success": True},
    )
