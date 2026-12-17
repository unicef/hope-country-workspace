import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from itertools import batched
from typing import cast
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Max, Q
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone

from country_workspace.models import Rdp, RdpOperation, RdpOperationFinding, RdpOperationUnit
from country_workspace.rdp.operations.repository import lock_current_rdp_operation
from country_workspace.stream import PublishOutcome

from .constants import (
    OCR_AFFECTING_FINDING_TYPES,
    OCR_NOT_PUBLISHED_MESSAGE,
    OCR_RESULT_NOT_RECEIVED_MESSAGE,
    OCR_UNIT_BULK_CREATE_BATCH_SIZE,
)
from .types import (
    OcrBatchProgress,
    OcrBatchRow,
    OcrBatchStats,
    OcrBatchStatus,
    OcrDocumentResult,
    OcrFindingType,
    OcrProgress,
    OcrUnitConfig,
    OcrUnitResult,
)

logger = logging.getLogger(__name__)


def ocr_operation_for_rdp(*, rdp: Rdp) -> RdpOperation | None:
    """Return the OCR operation for an RDP."""
    return rdp.operations.filter(operation_type=RdpOperation.Type.OCR).first()


def ocr_affected_individuals_count(*, operation: RdpOperation) -> int:
    """Return the number of individuals affected by OCR findings."""
    return (
        operation.findings.filter(finding_type__in=OCR_AFFECTING_FINDING_TYPES)
        .values("individual_id")
        .distinct()
        .count()
    )


def lock_ocr_operation_for_update(*, rdp_id: int) -> RdpOperation | None:
    """Return the OCR operation locked for update."""
    try:
        return RdpOperation.objects.select_for_update().get(
            rdp_id=rdp_id,
            operation_type=RdpOperation.Type.OCR,
        )
    except RdpOperation.DoesNotExist:
        return None


def lock_ocr_units_for_update(
    *,
    operation_id: UUID,
    individual_ids: set[int],
) -> dict[int, RdpOperationUnit]:
    """Return OCR operation units locked by individual ID."""
    return {
        unit.individual_id: unit
        for unit in (
            RdpOperationUnit.objects.select_for_update()
            .filter(operation_id=operation_id, individual_id__in=individual_ids)
            .order_by("pk")
        )
    }


def create_ocr_units(
    *,
    operation: RdpOperation,
    unit_configs: list[tuple[int, OcrUnitConfig]],
) -> bool:
    """Persist OCR units only for the expected running attempt."""
    units = (
        RdpOperationUnit(operation=operation, individual_id=individual_id, config=config)
        for individual_id, config in unit_configs
    )
    with transaction.atomic():
        if lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt) is None:
            return False
        for batch in batched(units, OCR_UNIT_BULK_CREATE_BATCH_SIZE):
            RdpOperationUnit.objects.bulk_create(batch)
    return True


def _build_ocr_finding(
    *,
    operation: RdpOperation,
    unit: RdpOperationUnit,
    result: OcrDocumentResult,
) -> RdpOperationFinding | None:
    """Build an adverse OCR finding."""
    if result["found"]:
        return None

    details = {"document_type": unit.config["document_type"]}
    if result["error"] is not None:
        details["error"] = result["error"]

    return RdpOperationFinding(
        operation=operation,
        individual_id=unit.individual_id,
        finding_type=(OcrFindingType.OCR_ERROR.value if result["status"] == "error" else OcrFindingType.NO_MATCH.value),
        details=details,
    )


def ocr_progress(operation: RdpOperation) -> OcrProgress | None:
    """Return the OCR progress of the current attempt, if batches were planned."""
    progress = operation.progress or {}
    if not isinstance(progress.get("batches"), dict):
        return None
    return cast("OcrProgress", progress)


def init_ocr_progress(
    *,
    operation: RdpOperation,
    correlation_id: str,
    batches: Sequence[tuple[str, Sequence[int]]],
) -> bool:
    """Persist planned OCR batches and assign their units before anything is published.

    ``batches`` holds ``(batch_id, individual_ids)`` pairs in publish order.
    """
    batch_by_individual = {
        individual_id: batch_id for batch_id, individual_ids in batches for individual_id in individual_ids
    }
    progress: OcrProgress = {
        "attempt": operation.attempt,
        "correlation_id": correlation_id,
        "batch_total": len(batches),
        "batches": {
            batch_id: {
                "index": index,
                "size": len(individual_ids),
                "published_at": None,
                "publish_outcome": None,
                "expired_at": None,
            }
            for index, (batch_id, individual_ids) in enumerate(batches, start=1)
        },
    }

    with transaction.atomic():
        if (
            current := lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt)
        ) is None:
            return False

        units = list(
            RdpOperationUnit.objects.filter(
                operation_id=operation.id,
                individual_id__in=batch_by_individual,
                status=RdpOperationUnit.Status.PENDING,
            ).only("pk", "individual_id", "config")
        )
        for unit in units:
            unit.config = {**unit.config, "batch_id": batch_by_individual[unit.individual_id]}
        RdpOperationUnit.objects.bulk_update(units, ["config"], batch_size=OCR_UNIT_BULK_CREATE_BATCH_SIZE)

        current.progress = dict(progress)
        current.save(update_fields=["progress"])
    operation.progress = current.progress
    return True


def record_ocr_batches_published(
    *,
    operation: RdpOperation,
    outcomes: Mapping[str, tuple[datetime, str]],
) -> bool:
    """Record when and how each OCR batch was published, in a single write."""
    if not outcomes:
        return True

    with transaction.atomic():
        current = lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt)
        if current is None or (progress := ocr_progress(current)) is None:
            return False

        for batch_id, (published_at, outcome) in outcomes.items():
            if batch := progress["batches"].get(batch_id):
                batch["published_at"] = published_at.isoformat()
                batch["publish_outcome"] = outcome
        current.save(update_fields=["progress"])
    operation.progress = current.progress
    return True


def _check_ocr_batch(
    *,
    progress: OcrProgress | None,
    batch_id: str,
    units: Mapping[int, RdpOperationUnit],
) -> bool:
    """Return whether results of a batch can be applied; raise for results that do not belong to it."""
    if progress is None:
        # Attempt started before batch tracking existed.
        return True

    if (batch := progress["batches"].get(batch_id)) is None:
        raise ValueError(f"OCR result belongs to an unknown batch {batch_id}")

    if batch["expired_at"] is not None:
        logger.warning("OCR result for expired batch %s ignored", batch_id)
        return False

    if foreign := sorted(
        individual_id for individual_id, unit in units.items() if unit.config.get("batch_id") != batch_id
    ):
        raise ValueError(
            f"OCR result for batch {batch_id} contains Individuals from another batch: {', '.join(map(str, foreign))}"
        )
    return True


def apply_ocr_document_results(
    *,
    operation: RdpOperation,
    batch_id: str,
    documents: list[OcrDocumentResult],
) -> None:
    """Apply validated OCR document results of one batch."""
    individual_ids = {result["individual_id"] for result in documents}

    with transaction.atomic():
        units = lock_ocr_units_for_update(operation_id=operation.id, individual_ids=individual_ids)

        if missing := individual_ids.difference(units):
            raise ValueError(f"OCR result contains unknown Individual IDs: {', '.join(map(str, sorted(missing)))}")

        if not _check_ocr_batch(progress=ocr_progress(operation), batch_id=batch_id, units=units):
            return

        now = timezone.now()
        processed_units: list[RdpOperationUnit] = []
        findings: list[RdpOperationFinding] = []

        for result in documents:
            unit = units[result["individual_id"]]
            if unit.status == RdpOperationUnit.Status.SUCCESS:
                continue
            if unit.status != RdpOperationUnit.Status.PENDING:
                raise ValueError(
                    f"OCR unit for Individual {unit.individual_id} can not accept a result in status={unit.status}"
                )

            unit_result: OcrUnitResult = {
                "batch_id": batch_id,
                "received_at": now.isoformat(),
                "status": result["status"],
                "found": result["found"],
                "match": result["match"],
                "error": result["error"],
            }
            unit.status = RdpOperationUnit.Status.SUCCESS
            unit.error = {}
            unit.result = dict(unit_result)
            unit.last_modified = now
            processed_units.append(unit)
            if finding := _build_ocr_finding(operation=operation, unit=unit, result=result):
                findings.append(finding)

        if findings:
            RdpOperationFinding.objects.bulk_create(findings)
        if processed_units:
            RdpOperationUnit.objects.bulk_update(processed_units, ["status", "error", "result", "last_modified"])


def qs_running_ocr_operations_started_before(*, deadline: datetime) -> list[RdpOperation]:
    """Return running OCR operations whose current attempt started before the deadline."""
    return list(
        RdpOperation.objects.filter(
            operation_type=RdpOperation.Type.OCR,
            status=RdpOperation.Status.RUNNING,
            started_at__lt=deadline,
            rdp__status=Rdp.PushStatus.PENDING,
        ).order_by("started_at")
    )


def _is_stale_batch(batch: OcrBatchProgress, *, started_at: datetime, deadline: datetime) -> bool:
    if batch["expired_at"] is not None:
        return False
    published_at = datetime.fromisoformat(batch["published_at"]) if batch["published_at"] else started_at
    return published_at < deadline


def expire_stale_ocr_units(*, operation: RdpOperation, deadline: datetime) -> int:
    """Fail pending OCR units whose results did not arrive before the deadline.

    A unit is stale when its batch was published before the deadline, or when it was never assigned
    to a batch of the current attempt. Stale batches are marked expired so late results are ignored.
    Returns the number of failed units.
    """
    with transaction.atomic():
        current = lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt)
        if current is None or current.started_at is None or current.started_at >= deadline:
            return 0

        progress = ocr_progress(current)
        batches = progress["batches"] if progress else {}
        stale_batch_ids = {
            batch_id
            for batch_id, batch in batches.items()
            if _is_stale_batch(batch, started_at=current.started_at, deadline=deadline)
        }

        failed: dict[str | None, list[int]] = {}
        for unit in RdpOperationUnit.objects.filter(
            operation_id=current.id,
            status=RdpOperationUnit.Status.PENDING,
        ).only("pk", "config"):
            batch_id = unit.config.get("batch_id")
            if batch_id in stale_batch_ids:
                failed.setdefault(batch_id, []).append(unit.pk)
            elif batch_id not in batches:
                failed.setdefault(None, []).append(unit.pk)

        now = timezone.now()
        for batch_id, unit_ids in failed.items():
            error = (
                {"message": OCR_RESULT_NOT_RECEIVED_MESSAGE, "batch_id": batch_id}
                if batch_id
                else {"message": OCR_NOT_PUBLISHED_MESSAGE}
            )
            RdpOperationUnit.objects.filter(pk__in=unit_ids).update(
                status=RdpOperationUnit.Status.FAILURE,
                error=error,
                last_modified=now,
            )

        if progress and (expired := stale_batch_ids.intersection(failed)):
            for batch_id in expired:
                progress["batches"][batch_id]["expired_at"] = now.isoformat()
            current.save(update_fields=["progress"])

    return sum(map(len, failed.values()))


def _parse_datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _ocr_batch_status(batch: OcrBatchProgress, *, returned: int, pending: int) -> OcrBatchStatus:
    if batch["expired_at"] is not None:
        return OcrBatchStatus.EXPIRED
    if batch["publish_outcome"] == PublishOutcome.NOT_SENT:
        return OcrBatchStatus.NOT_SENT
    if not pending:
        return OcrBatchStatus.RETURNED
    if returned:
        return OcrBatchStatus.PARTIAL
    if batch["publish_outcome"] is None:
        return OcrBatchStatus.NOT_PUBLISHED
    return OcrBatchStatus.AWAITING


def ocr_batches(*, operation: RdpOperation) -> list[OcrBatchRow] | None:
    """Return the batches of the current OCR attempt with unit counts, ordered by batch index.

    Whether a batch has returned is derived from its units: a unit is assigned to a batch in
    ``config.batch_id`` and becomes ``SUCCESS`` when its result arrives.
    """
    if (progress := ocr_progress(operation)) is None:
        return None

    batches = progress["batches"]
    counts = {
        row["batch_key"]: row
        for row in (
            RdpOperationUnit.objects.filter(operation_id=operation.id)
            .annotate(batch_key=KeyTextTransform("batch_id", "config"))
            .filter(batch_key__in=list(batches))
            .values("batch_key")
            .annotate(
                returned=Count("pk", filter=Q(status=RdpOperationUnit.Status.SUCCESS)),
                pending=Count("pk", filter=Q(status=RdpOperationUnit.Status.PENDING)),
                failed=Count("pk", filter=Q(status=RdpOperationUnit.Status.FAILURE)),
                last_result_at=Max(KeyTextTransform("received_at", "result")),
            )
        )
    }

    rows: list[OcrBatchRow] = []
    for batch_id, batch in batches.items():
        unit_counts = counts.get(batch_id, {})
        returned = unit_counts.get("returned", 0)
        pending = unit_counts.get("pending", 0)
        rows.append(
            {
                "batch_id": batch_id,
                "index": batch["index"],
                "size": batch["size"],
                "returned": returned,
                "pending": pending,
                "failed": unit_counts.get("failed", 0),
                "status": _ocr_batch_status(batch, returned=returned, pending=pending),
                "publish_outcome": batch["publish_outcome"],
                "published_at": _parse_datetime(batch["published_at"]),
                "last_result_at": _parse_datetime(unit_counts.get("last_result_at")),
                "expired_at": _parse_datetime(batch["expired_at"]),
            }
        )
    return sorted(rows, key=lambda row: row["index"])


def ocr_batch_stats(*, batches: list[OcrBatchRow]) -> OcrBatchStats:
    """Summarize batch delivery of the current OCR attempt."""
    statuses = [row["status"] for row in batches]
    returned = statuses.count(OcrBatchStatus.RETURNED)
    expired = statuses.count(OcrBatchStatus.EXPIRED)
    not_sent = statuses.count(OcrBatchStatus.NOT_SENT)
    return {
        "total": len(batches),
        "returned": returned,
        "awaiting": len(batches) - returned - expired - not_sent,
        "expired": expired,
        "not_sent": not_sent,
    }
