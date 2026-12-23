from datetime import datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_mock import MockerFixture

from country_workspace.models import RdpOperation, RdpOperationRequest, RdpOperationUnit
from country_workspace.rdp.ocr import repository, workflow
from country_workspace.rdp.ocr.constants import OCR_NOT_PUBLISHED_MESSAGE, OCR_RESULT_NOT_RECEIVED_MESSAGE
from country_workspace.rdp.ocr.types import OcrBatchStatus
from country_workspace.rdp.operations.repository import prepare_rdp_operation_units_for_retry
from country_workspace.stream import PublishOutcome
from country_workspace.tasks import expire_stale_ocr_results as expire_stale_ocr_results_task


pytestmark = pytest.mark.django_db


def _document(unit: RdpOperationUnit, *, found: bool = False) -> dict[str, object]:
    return {
        "individual_id": unit.individual_id,
        "status": "ok",
        "found": found,
        "match": ["ID-1", 0.0] if found else None,
        "error": None,
    }


def _units(operation: RdpOperation, count: int) -> list[RdpOperationUnit]:
    from testutils.factories import OcrRdpOperationUnitFactory

    return [OcrRdpOperationUnitFactory(operation=operation) for _ in range(count)]


def _plan(operation: RdpOperation, batches: dict[str, list[RdpOperationUnit]]) -> dict[str, RdpOperationRequest]:
    requests = repository.create_ocr_requests(
        operation=operation,
        batches=[[unit.individual_id for unit in units] for units in batches.values()],
    )
    assert requests is not None
    return dict(zip(batches, requests, strict=True))


def _publish(
    requests: dict[str, RdpOperationRequest],
    outcomes: dict[str, tuple[datetime, PublishOutcome]],
) -> None:
    for name, (published_at, outcome) in outcomes.items():
        RdpOperationRequest.objects.filter(pk=requests[name].pk).update(
            published_at=published_at,
            publish_outcome=outcome.value,
        )


def _apply(operation: RdpOperation, request: RdpOperationRequest | str, *units: RdpOperationUnit) -> None:
    repository.apply_ocr_document_results(
        operation=operation,
        batch_id=str(request.pk) if isinstance(request, RdpOperationRequest) else request,
        documents=[_document(unit) for unit in units],
    )


@pytest.fixture
def started_ocr_operation(running_ocr_operation: RdpOperation) -> RdpOperation:
    running_ocr_operation.started_at = timezone.now() - timedelta(hours=2)
    running_ocr_operation.save(update_fields=["started_at"])
    return running_ocr_operation


def test_create_ocr_requests_links_units(running_ocr_operation: RdpOperation) -> None:
    first, second, other = _units(running_ocr_operation, 3)

    requests = _plan(running_ocr_operation, {"b1": [first, second], "b2": [other]})

    assert [
        (request.attempt, request.index, request.size, request.publish_outcome, request.published_at)
        for request in RdpOperationRequest.objects.filter(operation=running_ocr_operation).order_by("index")
    ] == [
        (running_ocr_operation.attempt, 1, 2, None, None),
        (running_ocr_operation.attempt, 2, 1, None, None),
    ]
    for unit, name in ((first, "b1"), (second, "b1"), (other, "b2")):
        unit.refresh_from_db()
        assert unit.request_id == requests[name].pk


def test_create_ocr_requests_ignores_stale_attempt(running_ocr_operation: RdpOperation, mocker: MockerFixture) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    mocker.patch.object(repository, "lock_current_rdp_operation", return_value=None)

    assert repository.create_ocr_requests(operation=running_ocr_operation, batches=[[unit.individual_id]]) is None

    unit.refresh_from_db()
    assert not running_ocr_operation.requests.exists()
    assert unit.request_id is None


def test_record_ocr_request_published(running_ocr_operation: RdpOperation) -> None:
    first, second = _units(running_ocr_operation, 2)
    requests = _plan(running_ocr_operation, {"b1": [first], "b2": [second]})

    repository.record_ocr_request_published(request_id=requests["b1"].pk, outcome=PublishOutcome.SUCCESS.value)

    for request in requests.values():
        request.refresh_from_db()
    assert requests["b1"].publish_outcome == PublishOutcome.SUCCESS.value
    assert requests["b1"].published_at is not None
    assert requests["b2"].published_at is None


def test_apply_ocr_document_results_ignores_duplicate_message(running_ocr_operation: RdpOperation) -> None:
    first, second = _units(running_ocr_operation, 2)
    request = _plan(running_ocr_operation, {"b1": [first, second]})["b1"]

    _apply(running_ocr_operation, request, first, second)
    request.refresh_from_db()
    first.refresh_from_db()
    received_at, result = request.received_at, first.result
    assert received_at is not None

    _apply(running_ocr_operation, request, first, second)  # HD published the same result twice

    request.refresh_from_db()
    first.refresh_from_db()
    assert request.received_at == received_at
    assert first.result == result
    assert running_ocr_operation.units.filter(status=RdpOperationUnit.Status.SUCCESS).count() == 2


@pytest.mark.parametrize("batch_id", ["not-a-uuid", "00000000-0000-4000-8000-000000000000"], ids=["invalid", "unknown"])
def test_apply_ocr_document_results_rejects_unknown_batch(running_ocr_operation: RdpOperation, batch_id: str) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    _plan(running_ocr_operation, {"b1": [unit]})

    with pytest.raises(ValueError, match="unknown batch"):
        _apply(running_ocr_operation, batch_id, unit)

    unit.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING


def test_apply_ocr_document_results_rejects_batch_of_previous_attempt(running_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    old = _plan(running_ocr_operation, {"b1": [unit]})["b1"]
    running_ocr_operation.attempt += 1
    running_ocr_operation.save(update_fields=["attempt"])
    _plan(running_ocr_operation, {"b1": [unit]})

    with pytest.raises(ValueError, match="unknown batch"):
        _apply(running_ocr_operation, old, unit)


def test_apply_ocr_document_results_rejects_individual_from_another_batch(
    running_ocr_operation: RdpOperation,
) -> None:
    first, second = _units(running_ocr_operation, 2)
    requests = _plan(running_ocr_operation, {"b1": [first], "b2": [second]})

    with pytest.raises(ValueError, match="another batch"):
        _apply(running_ocr_operation, requests["b1"], first, second)

    assert not running_ocr_operation.units.filter(status=RdpOperationUnit.Status.SUCCESS).exists()


def test_apply_ocr_document_results_ignores_expired_batch(running_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    request = _plan(running_ocr_operation, {"b1": [unit]})["b1"]
    RdpOperationRequest.objects.filter(pk=request.pk).update(expired_at=timezone.now())

    _apply(running_ocr_operation, request, unit)

    unit.refresh_from_db()
    request.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING
    assert unit.result == {}
    assert not running_ocr_operation.findings.exists()
    assert request.received_at is None


def test_apply_ocr_document_results_without_requests(ocr_unit: RdpOperationUnit) -> None:
    """Attempts started before requests were tracked skip batch checks."""
    _apply(ocr_unit.operation, "legacy", ocr_unit)

    ocr_unit.refresh_from_db()
    assert ocr_unit.status == RdpOperationUnit.Status.SUCCESS
    assert ocr_unit.result["batch_id"] == "legacy"


def test_expire_stale_ocr_units(started_ocr_operation: RdpOperation) -> None:
    stale, stale_done, unpublished, fresh, unassigned = _units(started_ocr_operation, 5)
    requests = _plan(
        started_ocr_operation,
        {"stale": [stale, stale_done], "unpublished": [unpublished], "fresh": [fresh]},
    )
    now = timezone.now()
    _publish(
        requests,
        {"stale": (now - timedelta(hours=1), PublishOutcome.SUCCESS), "fresh": (now, PublishOutcome.SUCCESS)},
    )
    _apply(started_ocr_operation, requests["stale"], stale_done)

    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=now - timedelta(minutes=30)) == 3

    for unit in (stale, stale_done, unpublished, fresh, unassigned):
        unit.refresh_from_db()
    assert stale.status == RdpOperationUnit.Status.FAILURE
    assert stale.error == {"message": OCR_RESULT_NOT_RECEIVED_MESSAGE, "batch_id": str(requests["stale"].pk)}
    assert stale_done.status == RdpOperationUnit.Status.SUCCESS
    assert unpublished.error == {
        "message": OCR_NOT_PUBLISHED_MESSAGE,
        "batch_id": str(requests["unpublished"].pk),
    }
    assert fresh.status == RdpOperationUnit.Status.PENDING
    assert unassigned.status == RdpOperationUnit.Status.FAILURE
    assert unassigned.error == {"message": OCR_NOT_PUBLISHED_MESSAGE}

    for request in requests.values():
        request.refresh_from_db()
    assert requests["stale"].expired_at is not None
    assert requests["unpublished"].expired_at is not None
    assert requests["fresh"].expired_at is None


def test_expire_stale_ocr_units_waits_for_active_publisher(started_ocr_operation: RdpOperation) -> None:
    stale, unpublished, unassigned = _units(started_ocr_operation, 3)
    requests = _plan(started_ocr_operation, {"stale": [stale], "unpublished": [unpublished]})
    now = timezone.now()
    _publish(requests, {"stale": (now - timedelta(hours=1), PublishOutcome.SUCCESS)})
    RdpOperation.objects.filter(pk=started_ocr_operation.pk).update(heartbeat_at=now)

    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=now - timedelta(minutes=30)) == 1

    for unit in (stale, unpublished, unassigned):
        unit.refresh_from_db()
    assert stale.status == RdpOperationUnit.Status.FAILURE
    assert unpublished.status == RdpOperationUnit.Status.PENDING
    assert unassigned.status == RdpOperationUnit.Status.PENDING
    requests["unpublished"].refresh_from_db()
    assert requests["unpublished"].expired_at is None


def test_expire_stale_ocr_units_ignores_heartbeat_of_previous_attempt(started_ocr_operation: RdpOperation) -> None:
    (unassigned,) = _units(started_ocr_operation, 1)
    RdpOperation.objects.filter(pk=started_ocr_operation.pk).update(
        heartbeat_at=started_ocr_operation.started_at - timedelta(hours=1)
    )

    deadline = timezone.now() - timedelta(minutes=30)
    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=deadline) == 1

    unassigned.refresh_from_db()
    assert unassigned.error == {"message": OCR_NOT_PUBLISHED_MESSAGE}


def test_expire_stale_ocr_units_updates_units_in_bulk(started_ocr_operation: RdpOperation) -> None:
    units = _units(started_ocr_operation, 6)
    requests = _plan(started_ocr_operation, {str(index): [unit] for index, unit in enumerate(units)})
    published_at = timezone.now() - timedelta(hours=1)
    _publish(requests, dict.fromkeys(list(requests)[:4], (published_at, PublishOutcome.SUCCESS)))

    with CaptureQueriesContext(connection) as queries:
        failed = repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=timezone.now())

    assert failed == 6
    unit_table = RdpOperationUnit._meta.db_table
    unit_updates = [query for query in queries if query["sql"].startswith(f'UPDATE "{unit_table}"')]
    assert len(unit_updates) == 3  # not received, not published, and units in no request
    for name, unit in zip(requests, units, strict=True):
        unit.refresh_from_db()
        assert unit.error["batch_id"] == str(requests[name].pk)


def test_expire_stale_ocr_units_fails_units_of_previous_attempt(started_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(started_ocr_operation, 1)
    _plan(started_ocr_operation, {"b1": [unit]})
    started_ocr_operation.attempt += 1
    started_ocr_operation.save(update_fields=["attempt"])

    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=timezone.now()) == 1

    unit.refresh_from_db()
    assert unit.error == {"message": OCR_NOT_PUBLISHED_MESSAGE}


def test_expire_stale_ocr_units_skips_recent_attempt(started_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(started_ocr_operation, 1)

    deadline = started_ocr_operation.started_at - timedelta(minutes=1)
    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=deadline) == 0

    unit.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING


def test_retry_unlinks_unresolved_units(running_ocr_operation: RdpOperation) -> None:
    done, lost = _units(running_ocr_operation, 2)
    request = _plan(running_ocr_operation, {"b1": [done, lost]})["b1"]
    _apply(running_ocr_operation, request, done)
    RdpOperationUnit.objects.filter(pk=lost.pk).update(status=RdpOperationUnit.Status.FAILURE)

    assert prepare_rdp_operation_units_for_retry(
        operation_id=running_ocr_operation.id,
        expected_attempt=running_ocr_operation.attempt,
    )

    done.refresh_from_db()
    lost.refresh_from_db()
    assert done.request_id == request.pk
    assert lost.request_id is None
    assert RdpOperationRequest.objects.filter(pk=request.pk).exists()


def test_ocr_batches(running_ocr_operation: RdpOperation) -> None:
    assert repository.ocr_batches(operation=running_ocr_operation) is None

    returned, awaiting, expired, not_sent, unpublished = _units(running_ocr_operation, 5)
    requests = _plan(
        running_ocr_operation,
        {
            "r": [returned],
            "a": [awaiting],
            "e": [expired],
            "n": [not_sent],
            "u": [unpublished],
        },
    )
    now = timezone.now()
    _publish(
        requests,
        {
            "r": (now, PublishOutcome.SUCCESS),
            "a": (now, PublishOutcome.UNKNOWN),
            "e": (now, PublishOutcome.SUCCESS),
            "n": (now, PublishOutcome.NOT_SENT),
        },
    )
    _apply(running_ocr_operation, requests["r"], returned)
    RdpOperationRequest.objects.filter(pk=requests["e"].pk).update(expired_at=now)
    RdpOperationUnit.objects.filter(pk__in=[expired.pk, not_sent.pk]).update(status=RdpOperationUnit.Status.FAILURE)

    rows = repository.ocr_batches(operation=running_ocr_operation)

    assert [(row["batch_id"], row["index"], row["status"]) for row in rows] == [
        (str(requests["r"].pk), 1, OcrBatchStatus.RETURNED),
        (str(requests["a"].pk), 2, OcrBatchStatus.AWAITING),
        (str(requests["e"].pk), 3, OcrBatchStatus.EXPIRED),
        (str(requests["n"].pk), 4, OcrBatchStatus.NOT_SENT),
        (str(requests["u"].pk), 5, OcrBatchStatus.NOT_PUBLISHED),
    ]
    by_index = {row["index"]: row for row in rows}
    assert (by_index[1]["size"], by_index[1]["returned"], by_index[1]["pending"], by_index[1]["failed"]) == (1, 1, 0, 0)
    assert by_index[1]["received_at"] is not None
    assert by_index[1]["last_result_at"] is not None
    assert by_index[2]["last_result_at"] is None
    assert by_index[1]["published_at"] == now
    assert by_index[5]["published_at"] is None
    assert by_index[3]["expired_at"] == now
    assert by_index[3]["failed"] == 1

    assert repository.ocr_batch_stats(batches=rows) == {
        "total": 5,
        "returned": 1,
        "awaiting": 2,
        "expired": 1,
        "not_sent": 1,
    }


def test_ocr_batches_shows_current_attempt_only(running_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    _plan(running_ocr_operation, {"b1": [unit]})
    running_ocr_operation.attempt += 1
    running_ocr_operation.save(update_fields=["attempt"])

    assert repository.ocr_batches(operation=running_ocr_operation) is None


def test_run_ocr_counts_only_published_batches(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    units = _units(running_ocr_operation, 3)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 2)
    mocker.patch.object(
        workflow,
        "build_ocr_document_request",
        side_effect=lambda unit: (
            None
            if unit.pk == units[0].pk
            else {"individual_id": unit.individual_id, "filename": "A.png", "pattern": "P"}
        ),
    )
    publish = mocker.patch.object(workflow, "publish", return_value=PublishOutcome.SUCCESS)

    workflow.run_ocr(running_ocr_operation)

    publish.assert_called_once()
    payload = publish.call_args.args[1]
    assert (payload["batch_index"], payload["batch_total"]) == (1, 1)
    assert {document["individual_id"] for document in payload["documents"]} == {
        units[1].individual_id,
        units[2].individual_id,
    }

    (request,) = running_ocr_operation.requests.all()
    assert str(request.pk) == payload["batch_id"]
    assert (request.index, request.size, request.publish_outcome) == (1, 2, PublishOutcome.SUCCESS.value)
    assert request.published_at is not None
    running_ocr_operation.refresh_from_db()
    assert running_ocr_operation.status == RdpOperation.Status.RUNNING

    workflow.handle_ocr_result(
        {
            "correlation_id": payload["correlation_id"],
            "rdp_id": payload["rdp_id"],
            "batch_id": payload["batch_id"],
            "batch_index": 1,
            "batch_total": 1,
            "documents": [_document(units[1], found=True), _document(units[2])],
        }
    )

    running_ocr_operation.refresh_from_db()
    assert running_ocr_operation.status == RdpOperation.Status.FAILURE  # units[0] had no document
    matched = RdpOperationUnit.objects.get(pk=units[1].pk)
    assert matched.result["found"] is True
    assert matched.result["batch_id"] == payload["batch_id"]


def test_run_ocr_records_each_publish_before_the_next(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    _units(running_ocr_operation, 2)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 1)
    mocker.patch.object(
        workflow,
        "build_ocr_document_request",
        side_effect=lambda unit: {"individual_id": unit.individual_id, "filename": "A.png", "pattern": "P"},
    )
    mocker.patch.object(workflow, "publish", side_effect=[PublishOutcome.SUCCESS, RuntimeError("boom")])

    with pytest.raises(RuntimeError, match="boom"):
        workflow.run_ocr(running_ocr_operation)

    assert list(running_ocr_operation.requests.order_by("index").values_list("index", "publish_outcome")) == [
        (1, PublishOutcome.SUCCESS.value),
        (2, None),
    ]


def _build_document(unit: RdpOperationUnit) -> dict[str, object]:
    return {"individual_id": unit.individual_id, "filename": "A.png", "pattern": "P"}


def test_run_ocr_records_heartbeat(running_ocr_operation: RdpOperation, mocker: MockerFixture) -> None:
    _units(running_ocr_operation, 1)
    mocker.patch.object(workflow, "build_ocr_document_request", side_effect=_build_document)
    mocker.patch.object(workflow, "publish", return_value=PublishOutcome.SUCCESS)

    workflow.run_ocr(running_ocr_operation)

    running_ocr_operation.refresh_from_db()
    assert running_ocr_operation.heartbeat_at is not None


def test_run_ocr_stops_preparing_when_attempt_is_restarted(
    running_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    _units(running_ocr_operation, 3)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 1)

    def build_and_restart(unit: RdpOperationUnit) -> dict[str, object]:
        RdpOperation.objects.filter(pk=running_ocr_operation.pk).update(attempt=running_ocr_operation.attempt + 1)
        return _build_document(unit)

    build = mocker.patch.object(workflow, "build_ocr_document_request", side_effect=build_and_restart)
    publish = mocker.patch.object(workflow, "publish")

    workflow.run_ocr(running_ocr_operation)

    build.assert_called_once()
    publish.assert_not_called()
    assert not running_ocr_operation.requests.exists()


def test_run_ocr_skips_expired_batch(running_ocr_operation: RdpOperation, mocker: MockerFixture) -> None:
    _units(running_ocr_operation, 2)
    mocker.patch.object(workflow, "OCR_BATCH_SIZE", 1)
    mocker.patch.object(workflow, "build_ocr_document_request", side_effect=_build_document)

    def publish_and_expire_next(_routing_key: str, payload: dict[str, object]) -> PublishOutcome:
        running_ocr_operation.requests.exclude(pk=payload["batch_id"]).update(expired_at=timezone.now())
        return PublishOutcome.SUCCESS

    publish = mocker.patch.object(workflow, "publish", side_effect=publish_and_expire_next)

    workflow.run_ocr(running_ocr_operation)

    publish.assert_called_once()
    assert list(running_ocr_operation.requests.order_by("index").values_list("index", "publish_outcome")) == [
        (1, PublishOutcome.SUCCESS.value),
        (2, None),
    ]


def test_expire_stale_ocr_results_fails_operation(started_ocr_operation: RdpOperation) -> None:
    done, lost = _units(started_ocr_operation, 2)
    requests = _plan(started_ocr_operation, {"b1": [done], "b2": [lost]})
    published_at = timezone.now() - timedelta(hours=1)
    _publish(requests, {"b1": (published_at, PublishOutcome.SUCCESS), "b2": (published_at, PublishOutcome.SUCCESS)})
    _apply(started_ocr_operation, requests["b1"], done)

    assert workflow.expire_stale_ocr_results(timeout=timedelta(minutes=30)) == 1

    started_ocr_operation.refresh_from_db()
    assert started_ocr_operation.status == RdpOperation.Status.FAILURE

    # A late result for the expired batch is ignored because the operation is no longer running.
    workflow.handle_ocr_result(
        {
            "correlation_id": str(workflow._ocr_correlation_id(started_ocr_operation)),
            "rdp_id": started_ocr_operation.rdp_id,
            "batch_id": str(requests["b2"].pk),
            "batch_index": 2,
            "batch_total": 2,
            "documents": [_document(lost)],
        }
    )
    lost.refresh_from_db()
    assert lost.status == RdpOperationUnit.Status.FAILURE


def test_expire_stale_ocr_results_keeps_operation_running_with_fresh_batches(
    started_ocr_operation: RdpOperation,
) -> None:
    lost, fresh = _units(started_ocr_operation, 2)
    requests = _plan(started_ocr_operation, {"b1": [lost], "b2": [fresh]})
    now = timezone.now()
    _publish(
        requests,
        {"b1": (now - timedelta(hours=1), PublishOutcome.SUCCESS), "b2": (now, PublishOutcome.SUCCESS)},
    )

    assert workflow.expire_stale_ocr_results(timeout=timedelta(minutes=30)) == 1

    started_ocr_operation.refresh_from_db()
    assert started_ocr_operation.status == RdpOperation.Status.RUNNING

    # The expired batch stays expired while the operation runs.
    _apply(started_ocr_operation, requests["b1"], lost)
    lost.refresh_from_db()
    assert lost.status == RdpOperationUnit.Status.FAILURE


def test_expire_stale_ocr_results_continues_after_error(
    started_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(workflow, "expire_stale_ocr_units", side_effect=RuntimeError("boom"))

    assert workflow.expire_stale_ocr_results(timeout=timedelta(minutes=30)) == 0


@pytest.mark.parametrize(("minutes", "called"), [(0, False), (15, True)])
def test_expire_stale_ocr_results_task(mocker: MockerFixture, minutes: int, called: bool) -> None:
    mocker.patch("country_workspace.tasks.constance_config", OCR_RESULT_TIMEOUT_MINUTES=minutes)
    expire = mocker.patch.object(workflow, "expire_stale_ocr_results", return_value=3)

    result = expire_stale_ocr_results_task.run()

    if called:
        expire.assert_called_once_with(timeout=timedelta(minutes=15))
        assert result == {"failed_units": 3}
    else:
        expire.assert_not_called()
        assert result == {"failed_units": 0}
