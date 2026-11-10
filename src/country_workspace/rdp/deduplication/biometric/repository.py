from django.db.models import Q, QuerySet

from country_workspace.models import Individual, Program, Rdp, RdpOperation
from country_workspace.rdp.repository import qs_individuals_for_rdp

from .constants import BIOMETRIC_AFFECTING_FINDING_TYPES
from .types import DeduplicationLogAction


def rdp_for_dedup(*, pk: int) -> Rdp:
    """Return RDP with related Program loaded for dedup workflow."""
    return Rdp.objects.select_related("program").get(pk=pk)


def biometric_operation_for_rdp(*, rdp: Rdp) -> RdpOperation | None:
    """Return the biometric deduplication operation for an RDP."""
    return rdp.operations.filter(operation_type=RdpOperation.Type.BIOMETRIC_DEDUPLICATION).first()


def qs_operations_pending_approval(*, program: Program) -> QuerySet[RdpOperation]:
    """Return biometric operations of pushed RDPs whose DedupEngine set was never approved.

    Operations whose set can no longer be approved are recorded as abandoned and excluded.
    """
    return (
        RdpOperation.objects.filter(
            rdp__program=program,
            rdp__status=Rdp.PushStatus.SUCCESS,
            operation_type=RdpOperation.Type.BIOMETRIC_DEDUPLICATION,
        )
        .exclude(log__contains=[{"action": DeduplicationLogAction.APPROVE_SET, "result": {"success": True}}])
        .exclude(log__contains=[{"action": DeduplicationLogAction.APPROVE_SET, "result": {"abandoned": True}}])
        .order_by("rdp__push_date", "rdp_id")
    )


def qs_biometric_affected_individuals(*, operation: RdpOperation) -> QuerySet[Individual]:
    """Return RDP individuals affected by biometric findings."""
    return (
        qs_individuals_for_rdp(rdp=operation.rdp)
        .filter(
            Q(
                rdp_operation_findings__operation=operation,
                rdp_operation_findings__finding_type__in=BIOMETRIC_AFFECTING_FINDING_TYPES,
            )
            | Q(
                related_rdp_operation_findings__operation=operation,
                related_rdp_operation_findings__finding_type__in=BIOMETRIC_AFFECTING_FINDING_TYPES,
            )
        )
        .distinct()
    )
