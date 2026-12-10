from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID

from country_workspace.contrib.dedup_engine import DeduplicationSetState, make_dedup_client
from country_workspace.contrib.dedup_engine.client import Client
from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import Program
from country_workspace.rdp.operations.repository import append_rdp_operation_log
from country_workspace.tasks import approve_deduplication_set_task

from .repository import qs_operations_pending_approval
from .types import DeduplicationLogAction

if TYPE_CHECKING:
    from country_workspace.rdp.types import OperationLogResult


class ApprovalOutcome(StrEnum):
    """Result of an attempt to approve a DedupEngine set."""

    APPROVED = "APPROVED"
    RETRY = "RETRY"
    ABANDONED = "ABANDONED"


def _approval_failure_outcome(client: Client) -> tuple[ApprovalOutcome, str | None]:
    """Classify a failed approval by looking at the set DedupEngine actually holds.

    An approval request can fail after DedupEngine applied it (lost response, timeout), and only a set
    in the `Deduplicated` state can still be approved. Any other state, or a missing set, is final.
    """
    try:
        payload = client.retrieve_deduplication_set_or_none()
        state = None if payload is None else DeduplicationSetState(payload["state"])
    except (RemoteError, RemoteUnavailableError, KeyError, TypeError, ValueError):
        return ApprovalOutcome.RETRY, None

    if state is None:
        return ApprovalOutcome.ABANDONED, "DedupEngine: deduplication set does not exist."
    if state == DeduplicationSetState.APPROVED:
        return ApprovalOutcome.APPROVED, None
    if state == DeduplicationSetState.DEDUPLICATED:
        return ApprovalOutcome.RETRY, None
    return ApprovalOutcome.ABANDONED, f"DedupEngine: deduplication set in state {state.value!r} can not be approved."


def approve_deduplication_set(*, operation_id: UUID, group_reference_id: str) -> ApprovalOutcome:
    """Approve a DedupEngine set after a successful HOPE push and record the outcome.

    Safe to repeat: a set that is already approved counts as approved.
    """
    result: OperationLogResult
    try:
        with make_dedup_client(group_reference_id, deduplication_set_id=str(operation_id)) as client:
            try:
                client.approve()
            except (RemoteError, RemoteUnavailableError):
                outcome, reason = _approval_failure_outcome(client)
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
        operation_id=operation_id,
        action=DeduplicationLogAction.APPROVE_SET,
        result=result,
    )
    return outcome


def approve_deduplication_set_after_successful_push(
    *,
    operation_id: UUID | None,
    group_reference_id: str,
) -> None:
    """Queue approval of the biometric set once HOPE has accepted the RDP push.

    The approval runs in its own task, which retries on failure, so a DedupEngine outage
    never blocks the push or leaves the program without a way to deduplicate again.
    """
    if operation_id is None:
        return

    approve_deduplication_set_task.delay(str(operation_id), group_reference_id)


def recover_pending_deduplication_approvals(*, program: Program) -> bool:
    """Approve sets left unapproved after successful pushes and return whether any was approved."""
    approved = False
    for operation in qs_operations_pending_approval(program=program):
        outcome = approve_deduplication_set(operation_id=operation.id, group_reference_id=program.unicef_id)
        approved |= outcome == ApprovalOutcome.APPROVED
    return approved


def reject_deduplication_set(
    *,
    operation_id: UUID,
    group_reference_id: str,
) -> None:
    """Reject and record a DedupEngine deduplication set."""
    try:
        with make_dedup_client(group_reference_id, deduplication_set_id=str(operation_id)) as client:
            client.reject()
    except (RemoteError, RemoteUnavailableError) as exc:
        append_rdp_operation_log(
            operation_id=operation_id,
            action=DeduplicationLogAction.REJECT_SET,
            result={"success": False, "error": str(exc)},
        )
        raise

    append_rdp_operation_log(
        operation_id=operation_id,
        action=DeduplicationLogAction.REJECT_SET,
        result={"success": True},
    )
