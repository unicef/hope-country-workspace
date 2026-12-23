import logging
from collections.abc import Sequence
from datetime import datetime
from itertools import batched
from uuid import UUID

from django.db import transaction
from django.db.models import CharField, Count, Max, Q, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, JSONObject
from django.utils import timezone

from country_workspace.models import Rdp, RdpOperation, RdpOperationFinding, RdpOperationRequest, RdpOperationUnit
from country_workspace.rdp.operations.repository import lock_current_rdp_operation, record_rdp_operation_heartbeat
from country_workspace.stream import PublishOutcome

from .constants import (
    OCR_AFFECTING_FINDING_TYPES,
    OCR_NOT_PUBLISHED_MESSAGE,
    OCR_RESULT_NOT_RECEIVED_MESSAGE,
    OCR_UNIT_BULK_CREATE_BATCH_SIZE,
)
from .types import (
    OcrBatchRow,
    OcrBatchStats,
    OcrBatchStatus,
    OcrDocumentResult,
    OcrFindingType,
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


def create_ocr_requests(
    *,
    operation: RdpOperation,
    batches: Sequence[Sequence[int]],
) -> list[RdpOperationRequest] | None:
    """Create one request per planned batch and assign its units, before anything is published.

    ``batches`` holds the Individual IDs of each batch in publish order. Returns ``None`` when the
    attempt is no longer current.
    """
    with transaction.atomic():
        if lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt) is None:
            return None

        requests = RdpOperationRequest.objects.bulk_create(
            RdpOperationRequest(
                operation_id=operation.id,
                attempt=operation.attempt,
                index=index,
                size=len(individual_ids),
            )
            for index, individual_ids in enumerate(batches, start=1)
        )
        request_by_individual = {
            individual_id: request.pk
            for request, individual_ids in zip(requests, batches, strict=True)
            for individual_id in individual_ids
        }
        units = list(
            RdpOperationUnit.objects.filter(
                operation_id=operation.id,
                individual_id__in=request_by_individual,
                status=RdpOperationUnit.Status.PENDING,
            ).only("pk", "individual_id")
        )
        for unit in units:
            unit.request_id = request_by_individual[unit.individual_id]
        RdpOperationUnit.objects.bulk_update(units, ["request"], batch_size=OCR_UNIT_BULK_CREATE_BATCH_SIZE)
    return requests


def claim_ocr_request_for_publish(*, operation: RdpOperation, request_id: UUID) -> bool | None:
    """Record a publisher heartbeat and return whether the request may still be published.

    Returns ``None`` when the attempt is no longer current and ``False`` when the request already
    expired, so its result would be ignored.
    """
    with transaction.atomic():
        if record_rdp_operation_heartbeat(operation_id=operation.id, expected_attempt=operation.attempt) is None:
            return None
        return not RdpOperationRequest.objects.filter(pk=request_id, expired_at__isnull=False).exists()


def record_ocr_request_published(*, request_id: UUID, outcome: str) -> None:
    """Record when and how one OCR request was published."""
    RdpOperationRequest.objects.filter(pk=request_id).update(
        published_at=timezone.now(),
        publish_outcome=outcome,
        last_modified=timezone.now(),
    )


def _lock_ocr_request(*, operation: RdpOperation, batch_id: str) -> RdpOperationRequest | None:
    """Return the locked request of the current attempt that a result belongs to.

    Returns ``None`` for attempts started before requests were tracked; raises for unknown batches.
    """
    try:
        request_id = UUID(batch_id)
    except ValueError:
        request_id = None

    request = (
        RdpOperationRequest.objects.select_for_update()
        .filter(pk=request_id, operation_id=operation.id, attempt=operation.attempt)
        .first()
        if request_id
        else None
    )
    if request is not None:
        return request
    if operation.requests.filter(attempt=operation.attempt).exists():
        raise ValueError(f"OCR result belongs to an unknown batch {batch_id}")
    return None


def _accept_ocr_request_delivery(*, request: RdpOperationRequest, units: dict[int, RdpOperationUnit]) -> bool:
    """Return whether a result of the request can be applied; raise for foreign Individuals."""
    if request.expired_at is not None:
        logger.warning("OCR result for expired batch %s ignored", request.pk)
        return False
    if foreign := sorted(individual_id for individual_id, unit in units.items() if unit.request_id != request.pk):
        raise ValueError(
            f"OCR result for batch {request.pk} contains Individuals from another batch: {', '.join(map(str, foreign))}"
        )
    return True


def _record_ocr_unit_result(
    *,
    unit: RdpOperationUnit,
    batch_id: str,
    result: OcrDocumentResult,
    now: datetime,
) -> bool:
    """Store a result on a pending unit. Return False for units that already have one."""
    if unit.status == RdpOperationUnit.Status.SUCCESS:
        return False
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
        request = _lock_ocr_request(operation=operation, batch_id=batch_id)
        units = lock_ocr_units_for_update(operation_id=operation.id, individual_ids=individual_ids)

        if missing := individual_ids.difference(units):
            raise ValueError(f"OCR result contains unknown Individual IDs: {', '.join(map(str, sorted(missing)))}")

        if request is not None and not _accept_ocr_request_delivery(request=request, units=units):
            return

        now = timezone.now()
        processed_units: list[RdpOperationUnit] = []
        findings: list[RdpOperationFinding] = []

        for result in documents:
            unit = units[result["individual_id"]]
            if not _record_ocr_unit_result(unit=unit, batch_id=batch_id, result=result, now=now):
                continue
            processed_units.append(unit)
            if finding := _build_ocr_finding(operation=operation, unit=unit, result=result):
                findings.append(finding)

        if findings:
            RdpOperationFinding.objects.bulk_create(findings)
        if processed_units:
            RdpOperationUnit.objects.bulk_update(processed_units, ["status", "error", "result", "last_modified"])
        if request is not None and request.received_at is None:
            request.received_at = now
            request.save(update_fields=["received_at", "last_modified"])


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


def _request_error(message: str) -> JSONObject:
    """Build each unit's error with the ID of its own request, for use in a bulk update."""
    return JSONObject(message=Value(message), batch_id=Cast("request_id", output_field=CharField()))


def expire_stale_ocr_units(*, operation: RdpOperation, deadline: datetime) -> int:
    """Fail pending OCR units whose results did not arrive before the deadline.

    Pending units of a request published before the deadline fail as not received. Units whose
    request was not published, or that are in no request of the current attempt, fail as not
    published, but only once the publisher has stalled: neither the attempt start nor the last
    publisher heartbeat is after the deadline. Stale requests are marked expired so late results are
    ignored and the publisher skips them. Returns the number of failed units.
    """
    with transaction.atomic():
        current = lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt)
        if current is None or current.started_at is None or current.started_at >= deadline:
            return 0
        last_progress = max(filter(None, (current.started_at, current.heartbeat_at)))
        publisher_stalled = last_progress < deadline

        pending = RdpOperationUnit.objects.filter(operation_id=current.id, status=RdpOperationUnit.Status.PENDING)
        stale = Q(published_at__lt=deadline)
        if publisher_stalled:
            stale |= Q(published_at=None)
        stale_request_ids = list(
            RdpOperationRequest.objects.select_for_update()
            .filter(operation_id=current.id, attempt=current.attempt, expired_at=None)
            .filter(stale, pk__in=pending.values("request_id"))
            .values_list("pk", flat=True)
        )

        now = timezone.now()
        stale_units = pending.filter(request_id__in=stale_request_ids)
        failed = stale_units.filter(request__published_at__isnull=False).update(
            status=RdpOperationUnit.Status.FAILURE,
            error=_request_error(OCR_RESULT_NOT_RECEIVED_MESSAGE),
            last_modified=now,
        )
        failed += stale_units.filter(request__published_at=None).update(
            status=RdpOperationUnit.Status.FAILURE,
            error=_request_error(OCR_NOT_PUBLISHED_MESSAGE),
            last_modified=now,
        )
        RdpOperationRequest.objects.filter(pk__in=stale_request_ids).update(expired_at=now, last_modified=now)

        if publisher_stalled:
            failed += pending.exclude(request__attempt=current.attempt).update(
                status=RdpOperationUnit.Status.FAILURE,
                error={"message": OCR_NOT_PUBLISHED_MESSAGE},
                last_modified=now,
            )

    return failed


def _ocr_batch_status(request: RdpOperationRequest, *, pending: int) -> OcrBatchStatus:
    if request.expired_at is not None:
        return OcrBatchStatus.EXPIRED
    if request.publish_outcome == PublishOutcome.NOT_SENT:
        return OcrBatchStatus.NOT_SENT
    if not pending:
        return OcrBatchStatus.RETURNED
    if request.publish_outcome is None:
        return OcrBatchStatus.NOT_PUBLISHED
    return OcrBatchStatus.AWAITING


def ocr_batches(*, operation: RdpOperation) -> list[OcrBatchRow] | None:
    """Return the requests of the current OCR attempt with unit counts, ordered by index."""
    requests = list(
        operation.requests.filter(attempt=operation.attempt)
        .annotate(
            returned=Count("units", filter=Q(units__status=RdpOperationUnit.Status.SUCCESS)),
            pending=Count("units", filter=Q(units__status=RdpOperationUnit.Status.PENDING)),
            failed=Count("units", filter=Q(units__status=RdpOperationUnit.Status.FAILURE)),
            last_result_at=Max(KeyTextTransform("received_at", "units__result")),
        )
        .order_by("index")
    )
    if not requests:
        return None

    return [
        {
            "batch_id": str(request.pk),
            "index": request.index,
            "size": request.size,
            "returned": request.returned,
            "pending": request.pending,
            "failed": request.failed,
            "status": _ocr_batch_status(request, pending=request.pending),
            "publish_outcome": request.publish_outcome,
            "published_at": request.published_at,
            "received_at": request.received_at,
            "last_result_at": datetime.fromisoformat(request.last_result_at) if request.last_result_at else None,
            "expired_at": request.expired_at,
        }
        for request in requests
    ]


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
