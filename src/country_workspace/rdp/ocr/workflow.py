import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import batched
from typing import TYPE_CHECKING
from uuid import UUID, uuid4, uuid5

from django.db import transaction
from django.utils import timezone

from country_workspace.models import RdpOperation
from country_workspace.rdp.exceptions import RdpWorkflowError
from country_workspace.rdp.operations.completion import complete_rdp_operation, finalize_rdp_operation_from_units
from country_workspace.rdp.operations.errors import handle_rdp_operation_error
from country_workspace.rdp.operations.repository import (
    fail_rdp_operation_units,
    has_rdp_operation_units,
    lock_current_rdp_operation,
    pending_rdp_operation_units,
    prepare_rdp_operation_units_for_retry,
)
from country_workspace.rdp.repository import qs_individuals_for_rdp
from country_workspace.services.hope_blob import RECORD_SELECT_RELATED
from country_workspace.stream import OCR_REQUEST_ROUTING_KEY, PublishOutcome, publish
from country_workspace.utils.flex_files import prefetch_flex_files

from .constants import OCR_BATCH_SIZE, OCR_UNIT_BULK_CREATE_BATCH_SIZE
from .processor import build_ocr_document_request, iter_ocr_unit_configs
from .repository import (
    apply_ocr_document_results,
    create_ocr_units,
    expire_stale_ocr_units,
    init_ocr_progress,
    lock_ocr_operation_for_update,
    qs_running_ocr_operations_started_before,
    record_ocr_batches_published,
)
from .validation import validate_ocr_result

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from country_workspace.models import RdpOperationUnit
    from .types import OcrDocumentRequest, OcrRequestMessage

logger = logging.getLogger(__name__)


def _ocr_correlation_id(operation: RdpOperation) -> UUID:
    return uuid5(operation.id, f"ocr:{operation.attempt}")


def _prepare_ocr_units(operation: RdpOperation) -> bool:
    """Create or reset OCR units only while the execution attempt is current."""
    if has_rdp_operation_units(operation_id=operation.id):
        return prepare_rdp_operation_units_for_retry(operation_id=operation.id, expected_attempt=operation.attempt)

    individuals = (
        qs_individuals_for_rdp(rdp=operation.rdp)
        .only("id", "flex_fields")
        .iterator(chunk_size=OCR_UNIT_BULK_CREATE_BATCH_SIZE)
    )
    return create_ocr_units(operation=operation, unit_configs=list(iter_ocr_unit_configs(individuals)))


def _prepare_ocr_batch(
    operation: RdpOperation,
    units: Iterable["RdpOperationUnit"],
) -> list["OcrDocumentRequest"]:
    """Build OCR documents and fail units whose documents are unavailable."""
    documents: list[OcrDocumentRequest] = []
    unavailable_unit_ids: list[int] = []

    for unit in units:
        if document := build_ocr_document_request(unit):
            documents.append(document)
        else:
            unavailable_unit_ids.append(unit.pk)

    if unavailable_unit_ids:
        fail_rdp_operation_units(
            operation_id=operation.id,
            expected_attempt=operation.attempt,
            unit_ids=unavailable_unit_ids,
            error={"message": "OCR document is no longer available."},
        )

    return documents


def _build_ocr_documents(
    operation: RdpOperation,
    units: "QuerySet[RdpOperationUnit]",
) -> tuple[list["OcrDocumentRequest"], dict[int, int]]:
    """Build every available OCR document and map Individual IDs to unit IDs."""
    documents: list[OcrDocumentRequest] = []
    unit_ids: dict[int, int] = {}
    for chunk in batched(units.iterator(chunk_size=OCR_BATCH_SIZE), OCR_BATCH_SIZE):
        unit_ids.update((unit.individual_id, unit.pk) for unit in chunk)
        documents.extend(_prepare_ocr_batch(operation, chunk))
    return documents, unit_ids


def _publish_ocr_batches(
    operation: RdpOperation,
    *,
    correlation_id: str,
    batches: list[tuple[str, list["OcrDocumentRequest"]]],
    unit_ids: dict[int, int],
    outcomes: dict[str, tuple[datetime, str]],
) -> bool | None:
    """Publish planned batches. Return whether any publish failed, or None when the attempt is stale."""
    batch_total = len(batches)
    publish_failed = False

    for batch_index, (batch_id, documents) in enumerate(batches, start=1):
        payload: OcrRequestMessage = {
            "correlation_id": correlation_id,
            "rdp_id": operation.rdp_id,
            "batch_id": batch_id,
            "batch_index": batch_index,
            "batch_total": batch_total,
            "documents": documents,
        }

        with transaction.atomic():
            if lock_current_rdp_operation(operation_id=operation.id, expected_attempt=operation.attempt) is None:
                return None

        outcome = publish(OCR_REQUEST_ROUTING_KEY, payload)
        outcomes[batch_id] = (timezone.now(), outcome.value)
        if outcome is PublishOutcome.SUCCESS:
            continue

        publish_failed = True
        if outcome is PublishOutcome.NOT_SENT:
            fail_rdp_operation_units(
                operation_id=operation.id,
                expected_attempt=operation.attempt,
                unit_ids=[unit_ids[document["individual_id"]] for document in documents],
                error={"message": "OCR request was not sent."},
            )

        logger.error(
            "%s: publish failed operation=%s attempt=%s batch=%s/%s outcome=%s",
            OCR_REQUEST_ROUTING_KEY,
            operation.id,
            operation.attempt,
            batch_index,
            batch_total,
            outcome,
        )

    return publish_failed


def run_ocr(operation: RdpOperation) -> None:
    """Start OCR processing for an RDP operation.

    All documents are prepared before the first publish, so ``batch_total`` counts only
    batches that are actually sent, and every batch is recorded in ``operation.progress``.
    """
    if not _prepare_ocr_units(operation):
        return

    if not has_rdp_operation_units(operation_id=operation.id):
        complete_rdp_operation(operation=operation)
        return

    units = prefetch_flex_files(
        pending_rdp_operation_units(operation_id=operation.id).select_related(f"individual__{RECORD_SELECT_RELATED}"),
        prefix="individual",
        with_content=False,
    )
    if not units.count():
        finalize_rdp_operation_from_units(operation=operation)
        return

    documents, unit_ids = _build_ocr_documents(operation, units)
    if not documents:
        finalize_rdp_operation_from_units(operation=operation)
        return

    correlation_id = str(_ocr_correlation_id(operation))
    batches = [(str(uuid4()), list(chunk)) for chunk in batched(documents, OCR_BATCH_SIZE)]
    if not init_ocr_progress(
        operation=operation,
        correlation_id=correlation_id,
        batches=[(batch_id, [document["individual_id"] for document in chunk]) for batch_id, chunk in batches],
    ):
        return

    outcomes: dict[str, tuple[datetime, str]] = {}
    try:
        publish_failed = _publish_ocr_batches(
            operation,
            correlation_id=correlation_id,
            batches=batches,
            unit_ids=unit_ids,
            outcomes=outcomes,
        )
    finally:
        record_ocr_batches_published(operation=operation, outcomes=outcomes)

    if publish_failed is None:
        return
    if publish_failed:
        raise RdpWorkflowError({"errors": ["OCR: failed to publish one or more batches."]})

    finalize_rdp_operation_from_units(operation=operation)


def handle_ocr_result(payload: object) -> None:
    """Apply an OCR result to the current operation attempt."""
    result = validate_ocr_result(payload)
    current_operation: RdpOperation | None = None

    try:
        with transaction.atomic():
            operation = lock_ocr_operation_for_update(rdp_id=result["rdp_id"])
            if (
                operation is None
                or operation.status != RdpOperation.Status.RUNNING
                or result["correlation_id"] != str(_ocr_correlation_id(operation))
            ):
                return

            current_operation = operation
            apply_ocr_document_results(
                operation=operation,
                batch_id=result["batch_id"],
                documents=result["documents"],
            )
            finalize_rdp_operation_from_units(operation=operation)
    except Exception as exc:
        if current_operation is not None:
            handle_rdp_operation_error(operation=current_operation, exc=exc)
        raise


def expire_stale_ocr_results(*, timeout: timedelta) -> int:
    """Fail OCR work whose results did not arrive within the timeout and finalize affected operations.

    Returns the number of failed units.
    """
    deadline = timezone.now() - timeout
    failed_total = 0
    for operation in qs_running_ocr_operations_started_before(deadline=deadline):
        try:
            if failed := expire_stale_ocr_units(operation=operation, deadline=deadline):
                failed_total += failed
                logger.warning(
                    "OCR results not received operation=%s attempt=%s failed_units=%s",
                    operation.id,
                    operation.attempt,
                    failed,
                )
            finalize_rdp_operation_from_units(operation=operation)
        except Exception:
            logger.exception("Could not expire OCR results operation=%s", operation.id)
    return failed_total
