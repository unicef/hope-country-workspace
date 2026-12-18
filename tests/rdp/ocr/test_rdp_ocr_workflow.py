from uuid import UUID

import pytest
from flags.state import disable_flag, enable_flag
from pytest_mock import MockerFixture
from streaming.backends.console import ConsoleBackend

from country_workspace.contrib.hope.constants import DOCUMENT_TYPES
from country_workspace.models import RdpOperation, RdpOperationUnit
from country_workspace.rdp.exceptions import RdpWorkflowError
from country_workspace.rdp.ocr import workflow
from country_workspace.rdp.operations.workflow import run_rdp_operation_core
from country_workspace.stream import PublishOutcome


pytestmark = pytest.mark.django_db


def test_ocr_correlation_id_is_attempt_specific(running_ocr_operation: RdpOperation) -> None:
    first = workflow._ocr_correlation_id(running_ocr_operation)
    assert workflow._ocr_correlation_id(running_ocr_operation) == first

    running_ocr_operation.attempt += 1

    assert workflow._ocr_correlation_id(running_ocr_operation) != first


@pytest.mark.parametrize("has_units", [True, False])
def test_prepare_ocr_units(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
    has_units: bool,
) -> None:
    has = mocker.patch.object(workflow, "has_rdp_operation_units", return_value=has_units)
    prepare = mocker.patch.object(workflow, "prepare_rdp_operation_units_for_retry", return_value=True)
    create = mocker.patch.object(workflow, "create_ocr_units", return_value=True)
    individuals = mocker.patch.object(workflow, "qs_individuals_for_rdp")
    iterator = individuals.return_value.only.return_value.iterator
    iterator.return_value = ["individual"]
    configs = mocker.patch.object(
        workflow,
        "iter_ocr_unit_configs",
        return_value=[(1, {"document_type": DOCUMENT_TYPES[0]})],
    )

    assert workflow._prepare_ocr_units(running_ocr_operation) is True
    has.assert_called_once_with(operation_id=running_ocr_operation.id)

    if has_units:
        prepare.assert_called_once_with(
            operation_id=running_ocr_operation.id,
            expected_attempt=running_ocr_operation.attempt,
        )
        create.assert_not_called()
        individuals.assert_not_called()
    else:
        prepare.assert_not_called()
        configs.assert_called_once_with(["individual"])
        create.assert_called_once_with(
            operation=running_ocr_operation,
            unit_configs=[(1, {"document_type": DOCUMENT_TYPES[0]})],
        )


def test_prepare_ocr_batch_with_available_units(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    unit = mocker.MagicMock()
    document = {"individual_id": 1, "filename": "IMAGE.png", "pattern": "ID-1"}
    mocker.patch.object(workflow, "build_ocr_document_request", return_value=document)
    fail = mocker.patch.object(workflow, "fail_rdp_operation_units")

    assert workflow._prepare_ocr_batch(running_ocr_operation, [unit]) == [document]
    fail.assert_not_called()


def test_prepare_ocr_batch_marks_unavailable_units_failed(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    available = mocker.MagicMock(pk=1)
    unavailable = mocker.MagicMock(pk=2)
    document = {"individual_id": 1, "filename": "IMAGE.png", "pattern": "ID-1"}
    build = mocker.patch.object(workflow, "build_ocr_document_request", side_effect=[document, None])
    fail = mocker.patch.object(workflow, "fail_rdp_operation_units")

    assert workflow._prepare_ocr_batch(running_ocr_operation, [available, unavailable]) == [document]

    assert build.call_count == 2
    fail.assert_called_once_with(
        operation_id=running_ocr_operation.id,
        expected_attempt=running_ocr_operation.attempt,
        unit_ids=[2],
        error=mocker.ANY,
    )
    assert "document" in fail.call_args.kwargs["error"]["message"].lower()


def test_run_ocr_stops_when_units_are_not_prepared(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=False)
    has_units = mocker.patch.object(workflow, "has_rdp_operation_units")

    workflow.run_ocr(running_ocr_operation)

    has_units.assert_not_called()


def test_run_ocr_zero_eligible_documents(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=False)
    complete = mocker.patch.object(workflow, "complete_rdp_operation")
    publish = mocker.patch.object(workflow, "publish")

    workflow.run_ocr(running_ocr_operation)

    complete.assert_called_once_with(operation=running_ocr_operation)
    publish.assert_not_called()


def test_run_ocr_without_pending_units(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    units = mocker.patch.object(workflow, "pending_rdp_operation_units")
    units.return_value.count.return_value = 0
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=units.return_value)
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.run_ocr(running_ocr_operation)

    finalize.assert_called_once_with(operation=running_ocr_operation)


def test_run_ocr_skips_batch_without_documents(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    unit = mocker.MagicMock()
    units = mocker.patch.object(workflow, "pending_rdp_operation_units").return_value
    units.count.return_value = 1
    units.iterator.return_value = iter([unit])
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=units)
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    mocker.patch.object(workflow, "_prepare_ocr_batch", return_value=[])
    publish = mocker.patch.object(workflow, "publish")
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.run_ocr(running_ocr_operation)

    publish.assert_not_called()
    finalize.assert_called_once_with(operation=running_ocr_operation)


def test_run_ocr_batches_and_publishes(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    units = [mocker.MagicMock(pk=index) for index in range(1, 4)]
    queryset = mocker.patch.object(workflow, "pending_rdp_operation_units").return_value
    queryset.count.return_value = len(units)
    queryset.iterator.return_value = iter(units)
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=queryset)
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 2)
    mocker.patch.object(
        workflow,
        "_prepare_ocr_batch",
        side_effect=[
            [
                {"individual_id": 1, "filename": "A.png", "pattern": "P1"},
                {"individual_id": 2, "filename": "B.png", "pattern": "P2"},
            ],
            [{"individual_id": 3, "filename": "C.png", "pattern": "P3"}],
        ],
    )
    mocker.patch.object(workflow, "lock_current_rdp_operation", return_value=running_ocr_operation)
    publish = mocker.patch.object(workflow, "publish", return_value=PublishOutcome.SUCCESS)
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.run_ocr(running_ocr_operation)

    assert publish.call_count == 2
    first, second = [call.args for call in publish.call_args_list]
    assert first[0] == workflow.OCR_REQUEST_ROUTING_KEY
    assert second[0] == workflow.OCR_REQUEST_ROUTING_KEY
    assert (
        first[1]["correlation_id"]
        == second[1]["correlation_id"]
        == str(workflow._ocr_correlation_id(running_ocr_operation))
    )
    assert first[1]["rdp_id"] == running_ocr_operation.rdp_id
    assert (first[1]["batch_index"], first[1]["batch_total"]) == (1, 2)
    assert (second[1]["batch_index"], second[1]["batch_total"]) == (2, 2)
    assert first[1]["documents"] == [
        {"individual_id": 1, "filename": "A.png", "pattern": "P1"},
        {"individual_id": 2, "filename": "B.png", "pattern": "P2"},
    ]
    assert second[1]["documents"] == [{"individual_id": 3, "filename": "C.png", "pattern": "P3"}]
    assert all(UUID(call.args[1]["batch_id"]) for call in publish.call_args_list)
    finalize.assert_called_once_with(operation=running_ocr_operation)


def test_run_ocr_continues_after_unknown_publish_outcome(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    units = [mocker.MagicMock(pk=1), mocker.MagicMock(pk=2)]
    queryset = mocker.patch.object(workflow, "pending_rdp_operation_units").return_value
    queryset.count.return_value = 2
    queryset.iterator.return_value = iter(units)
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=queryset)
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 1)
    mocker.patch.object(
        workflow,
        "_prepare_ocr_batch",
        side_effect=[
            [{"individual_id": 1, "filename": "A.png", "pattern": "P1"}],
            [{"individual_id": 2, "filename": "B.png", "pattern": "P2"}],
        ],
    )
    mocker.patch.object(workflow, "lock_current_rdp_operation", return_value=running_ocr_operation)
    publish = mocker.patch.object(
        workflow,
        "publish",
        side_effect=[PublishOutcome.UNKNOWN, PublishOutcome.SUCCESS],
    )
    fail = mocker.patch.object(workflow, "fail_rdp_operation_units")
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    with pytest.raises(RdpWorkflowError, match="publish"):
        workflow.run_ocr(running_ocr_operation)

    assert publish.call_count == 2
    fail.assert_not_called()
    finalize.assert_not_called()


def test_run_ocr_marks_not_sent_batch_failed(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    unit = mocker.MagicMock(pk=1)
    queryset = mocker.patch.object(workflow, "pending_rdp_operation_units").return_value
    queryset.count.return_value = 1
    queryset.iterator.return_value = iter([unit])
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=queryset)
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    mocker.patch.object(
        workflow,
        "_prepare_ocr_batch",
        return_value=[{"individual_id": 1, "filename": "A.png", "pattern": "P1"}],
    )
    mocker.patch.object(workflow, "lock_current_rdp_operation", return_value=running_ocr_operation)
    mocker.patch.object(workflow, "publish", return_value=PublishOutcome.NOT_SENT)
    fail = mocker.patch.object(workflow, "fail_rdp_operation_units")

    with pytest.raises(RdpWorkflowError, match="publish"):
        workflow.run_ocr(running_ocr_operation)

    fail.assert_called_once_with(
        operation_id=running_ocr_operation.id,
        expected_attempt=running_ocr_operation.attempt,
        unit_ids=[1],
        error=mocker.ANY,
    )


def test_run_ocr_fails_without_rabbitmq(ocr_unit: RdpOperationUnit, mocker: MockerFixture) -> None:
    enable_flag("OCR")
    mocker.patch(
        "country_workspace.stream.publish.initialize_engine",
        return_value=mocker.Mock(backend=ConsoleBackend("console://")),
    )
    operation = ocr_unit.operation
    operation.status = RdpOperation.Status.FAILURE
    operation.save(update_fields=["status"])
    job = mocker.Mock(config={"operation_id": str(operation.pk)})
    mocker.patch.object(
        workflow,
        "build_ocr_document_request",
        return_value={"individual_id": ocr_unit.individual_id, "filename": "A.png", "pattern": "P1"},
    )

    with pytest.raises(RdpWorkflowError, match="failed to publish"):
        run_rdp_operation_core(job)

    operation.refresh_from_db()
    ocr_unit.refresh_from_db()
    assert operation.status == RdpOperation.Status.FAILURE
    assert ocr_unit.status == RdpOperationUnit.Status.FAILURE
    assert ocr_unit.error == {"message": "OCR request was not sent."}


def test_run_ocr_stops_when_attempt_is_no_longer_current(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    unit = mocker.MagicMock(pk=1)
    queryset = mocker.patch.object(workflow, "pending_rdp_operation_units").return_value
    queryset.count.return_value = 1
    queryset.iterator.return_value = iter([unit])
    mocker.patch.object(workflow, "prefetch_flex_files", return_value=queryset)
    mocker.patch.object(workflow, "_prepare_ocr_units", return_value=True)
    mocker.patch.object(workflow, "has_rdp_operation_units", return_value=True)
    mocker.patch.object(
        workflow,
        "_prepare_ocr_batch",
        return_value=[{"individual_id": 1, "filename": "A.png", "pattern": "P1"}],
    )
    mocker.patch.object(workflow, "lock_current_rdp_operation", return_value=None)
    publish = mocker.patch.object(workflow, "publish")
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.run_ocr(running_ocr_operation)

    publish.assert_not_called()
    finalize.assert_not_called()


def _result_payload(
    operation: RdpOperation, *, correlation_id: str | None = None, individual_id: int = 1
) -> dict[str, object]:
    return {
        "correlation_id": correlation_id or str(workflow._ocr_correlation_id(operation)),
        "rdp_id": operation.rdp_id,
        "batch_id": "batch",
        "batch_index": 1,
        "batch_total": 1,
        "documents": [
            {
                "individual_id": individual_id,
                "status": "ok",
                "found": False,
                "match": None,
                "error": None,
            }
        ],
        "issues": [],
    }


def test_handle_ocr_result(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    payload = _result_payload(running_ocr_operation)
    mocker.patch.object(workflow, "validate_ocr_result", return_value=payload)
    mocker.patch.object(workflow, "lock_ocr_operation_for_update", return_value=running_ocr_operation)
    apply = mocker.patch.object(workflow, "apply_ocr_document_results")
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.handle_ocr_result(payload)

    apply.assert_called_once_with(
        operation=running_ocr_operation,
        documents=payload["documents"],
        issues=[],
    )
    finalize.assert_called_once_with(operation=running_ocr_operation)


def test_handle_ocr_result_completes_when_ocr_disabled(
    ocr_unit: RdpOperationUnit,
    mocker: MockerFixture,
) -> None:
    enable_flag("OCR")
    operation = ocr_unit.operation
    payload = _result_payload(operation, individual_id=ocr_unit.individual_id)
    schedule = mocker.patch("country_workspace.rdp.operations.completion.schedule_rdp_push_evaluation")

    disable_flag("OCR")
    workflow.handle_ocr_result(payload)

    operation.refresh_from_db()
    ocr_unit.refresh_from_db()
    assert operation.status == RdpOperation.Status.SUCCESS
    assert ocr_unit.status == RdpOperationUnit.Status.SUCCESS
    assert operation.findings.filter(individual_id=ocr_unit.individual_id).exists()
    schedule.assert_called_once_with(rdp=operation.rdp)


@pytest.mark.parametrize("case", ["missing_operation", "not_running", "stale_attempt"])
def test_handle_ocr_result_ignores_stale_result(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
    case: str,
) -> None:
    payload = _result_payload(running_ocr_operation)
    if case == "stale_attempt":
        payload["correlation_id"] = "stale"

    mocker.patch.object(workflow, "validate_ocr_result", return_value=payload)
    if case == "missing_operation":
        operation = None
    else:
        operation = running_ocr_operation
        if case == "not_running":
            operation.status = RdpOperation.Status.SUCCESS

    mocker.patch.object(workflow, "lock_ocr_operation_for_update", return_value=operation)
    apply = mocker.patch.object(workflow, "apply_ocr_document_results")
    finalize = mocker.patch.object(workflow, "finalize_rdp_operation_from_units")

    workflow.handle_ocr_result(payload)

    apply.assert_not_called()
    finalize.assert_not_called()


def test_handle_ocr_result_records_processing_error(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    payload = _result_payload(running_ocr_operation)
    mocker.patch.object(workflow, "validate_ocr_result", return_value=payload)
    mocker.patch.object(workflow, "lock_ocr_operation_for_update", return_value=running_ocr_operation)
    error = ValueError("failed")
    mocker.patch.object(workflow, "apply_ocr_document_results", side_effect=error)
    handle_error = mocker.patch.object(workflow, "handle_rdp_operation_error")

    with pytest.raises(ValueError, match="failed"):
        workflow.handle_ocr_result(payload)

    handle_error.assert_called_once_with(operation=running_ocr_operation, exc=error)


def test_handle_ocr_result_does_not_record_error_before_operation_is_locked(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    payload = _result_payload(running_ocr_operation)
    mocker.patch.object(workflow, "validate_ocr_result", return_value=payload)
    mocker.patch.object(workflow, "lock_ocr_operation_for_update", side_effect=RuntimeError("failed"))
    handle_error = mocker.patch.object(workflow, "handle_rdp_operation_error")

    with pytest.raises(RuntimeError, match="failed"):
        workflow.handle_ocr_result(payload)

    handle_error.assert_not_called()


def test_handle_ocr_result_isolates_invalid_items(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import OcrRdpOperationUnitFactory

    valid = OcrRdpOperationUnitFactory(operation=running_ocr_operation)
    invalid = OcrRdpOperationUnitFactory(operation=running_ocr_operation)
    untouched = OcrRdpOperationUnitFactory(operation=running_ocr_operation)
    payload = _result_payload(running_ocr_operation)
    payload["documents"] = [
        {
            "individual_id": valid.individual_id,
            "status": "ok",
            "found": False,
            "match": None,
            "error": None,
        },
        {
            "individual_id": invalid.individual_id,
            "status": "ok",
            "found": True,
            "match": None,
            "error": None,
        },
        {"status": "ok", "found": False, "match": None, "error": None},
        {
            "individual_id": 999999,
            "status": "ok",
            "found": False,
            "match": None,
            "error": None,
        },
    ]
    handle_error = mocker.patch.object(workflow, "handle_rdp_operation_error")

    workflow.handle_ocr_result(payload)

    handle_error.assert_not_called()
    valid.refresh_from_db()
    invalid.refresh_from_db()
    untouched.refresh_from_db()
    running_ocr_operation.refresh_from_db()
    assert valid.status == RdpOperationUnit.Status.SUCCESS
    assert invalid.status == RdpOperationUnit.Status.FAILURE
    assert invalid.error["message"] == "OCR result is invalid."
    assert untouched.status == RdpOperationUnit.Status.PENDING
    assert running_ocr_operation.status == RdpOperation.Status.RUNNING
