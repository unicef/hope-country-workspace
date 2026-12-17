from datetime import timedelta

import pytest
from django.utils import timezone
from pytest_mock import MockerFixture

from country_workspace.models import RdpOperation, RdpOperationUnit
from country_workspace.rdp.ocr import repository, workflow
from country_workspace.rdp.ocr.constants import OCR_NOT_PUBLISHED_MESSAGE, OCR_RESULT_NOT_RECEIVED_MESSAGE
from country_workspace.rdp.ocr.types import OcrBatchStatus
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


def _plan(operation: RdpOperation, batches: dict[str, list[RdpOperationUnit]]) -> None:
    assert repository.init_ocr_progress(
        operation=operation,
        correlation_id=str(workflow._ocr_correlation_id(operation)),
        batches=[(batch_id, [unit.individual_id for unit in units]) for batch_id, units in batches.items()],
    )


@pytest.fixture
def started_ocr_operation(running_ocr_operation: RdpOperation) -> RdpOperation:
    running_ocr_operation.started_at = timezone.now() - timedelta(hours=2)
    running_ocr_operation.save(update_fields=["started_at"])
    return running_ocr_operation


def test_init_ocr_progress_stores_batches_and_assigns_units(running_ocr_operation: RdpOperation) -> None:
    first, second, other = _units(running_ocr_operation, 3)

    _plan(running_ocr_operation, {"b1": [first, second], "b2": [other]})

    running_ocr_operation.refresh_from_db()
    assert running_ocr_operation.progress == {
        "attempt": running_ocr_operation.attempt,
        "correlation_id": str(workflow._ocr_correlation_id(running_ocr_operation)),
        "batch_total": 2,
        "batches": {
            "b1": {"index": 1, "size": 2, "published_at": None, "publish_outcome": None, "expired_at": None},
            "b2": {"index": 2, "size": 1, "published_at": None, "publish_outcome": None, "expired_at": None},
        },
    }
    for unit, batch_id in ((first, "b1"), (second, "b1"), (other, "b2")):
        unit.refresh_from_db()
        assert unit.config["batch_id"] == batch_id
        assert "document_type" in unit.config


def test_init_ocr_progress_ignores_stale_attempt(running_ocr_operation: RdpOperation, mocker: MockerFixture) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    mocker.patch.object(repository, "lock_current_rdp_operation", return_value=None)

    assert not repository.init_ocr_progress(
        operation=running_ocr_operation,
        correlation_id="c",
        batches=[("b1", [unit.individual_id])],
    )

    running_ocr_operation.refresh_from_db()
    unit.refresh_from_db()
    assert running_ocr_operation.progress == {}
    assert "batch_id" not in unit.config


def test_record_ocr_batches_published(running_ocr_operation: RdpOperation) -> None:
    first, second = _units(running_ocr_operation, 2)
    _plan(running_ocr_operation, {"b1": [first], "b2": [second]})
    published_at = timezone.now()

    assert repository.record_ocr_batches_published(
        operation=running_ocr_operation,
        outcomes={"b1": (published_at, PublishOutcome.SUCCESS.value), "unknown": (published_at, "success")},
    )

    running_ocr_operation.refresh_from_db()
    batches = running_ocr_operation.progress["batches"]
    assert batches["b1"]["published_at"] == published_at.isoformat()
    assert batches["b1"]["publish_outcome"] == PublishOutcome.SUCCESS.value
    assert batches["b2"]["published_at"] is None
    assert "unknown" not in batches


def test_record_ocr_batches_published_without_progress(running_ocr_operation: RdpOperation) -> None:
    assert repository.record_ocr_batches_published(operation=running_ocr_operation, outcomes={})
    assert not repository.record_ocr_batches_published(
        operation=running_ocr_operation,
        outcomes={"b1": (timezone.now(), "success")},
    )


def test_apply_ocr_document_results_rejects_unknown_batch(running_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    _plan(running_ocr_operation, {"b1": [unit]})

    with pytest.raises(ValueError, match="unknown batch"):
        repository.apply_ocr_document_results(
            operation=running_ocr_operation,
            batch_id="other",
            documents=[_document(unit)],
        )

    unit.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING


def test_apply_ocr_document_results_rejects_individual_from_another_batch(
    running_ocr_operation: RdpOperation,
) -> None:
    first, second = _units(running_ocr_operation, 2)
    _plan(running_ocr_operation, {"b1": [first], "b2": [second]})

    with pytest.raises(ValueError, match="another batch"):
        repository.apply_ocr_document_results(
            operation=running_ocr_operation,
            batch_id="b1",
            documents=[_document(first), _document(second)],
        )

    assert not running_ocr_operation.units.filter(status=RdpOperationUnit.Status.SUCCESS).exists()


def test_apply_ocr_document_results_ignores_expired_batch(running_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(running_ocr_operation, 1)
    _plan(running_ocr_operation, {"b1": [unit]})
    running_ocr_operation.progress["batches"]["b1"]["expired_at"] = timezone.now().isoformat()
    running_ocr_operation.save(update_fields=["progress"])

    repository.apply_ocr_document_results(operation=running_ocr_operation, batch_id="b1", documents=[_document(unit)])

    unit.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING
    assert unit.result == {}
    assert not running_ocr_operation.findings.exists()


def test_expire_stale_ocr_units(started_ocr_operation: RdpOperation) -> None:
    stale, stale_done, fresh, unassigned = _units(started_ocr_operation, 4)
    _plan(started_ocr_operation, {"stale": [stale, stale_done], "fresh": [fresh]})
    now = timezone.now()
    assert repository.record_ocr_batches_published(
        operation=started_ocr_operation,
        outcomes={"stale": (now - timedelta(hours=1), "success"), "fresh": (now, "success")},
    )
    repository.apply_ocr_document_results(
        operation=started_ocr_operation,
        batch_id="stale",
        documents=[_document(stale_done, found=True)],
    )

    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=now - timedelta(minutes=30)) == 2

    for unit in (stale, stale_done, fresh, unassigned):
        unit.refresh_from_db()
    assert stale.status == RdpOperationUnit.Status.FAILURE
    assert stale.error == {"message": OCR_RESULT_NOT_RECEIVED_MESSAGE, "batch_id": "stale"}
    assert stale_done.status == RdpOperationUnit.Status.SUCCESS
    assert fresh.status == RdpOperationUnit.Status.PENDING
    assert unassigned.status == RdpOperationUnit.Status.FAILURE
    assert unassigned.error == {"message": OCR_NOT_PUBLISHED_MESSAGE}

    started_ocr_operation.refresh_from_db()
    batches = started_ocr_operation.progress["batches"]
    assert batches["stale"]["expired_at"] is not None
    assert batches["fresh"]["expired_at"] is None


def test_expire_stale_ocr_units_skips_recent_attempt(started_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(started_ocr_operation, 1)

    deadline = started_ocr_operation.started_at - timedelta(minutes=1)
    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=deadline) == 0

    unit.refresh_from_db()
    assert unit.status == RdpOperationUnit.Status.PENDING


def test_expire_stale_ocr_units_without_progress(started_ocr_operation: RdpOperation) -> None:
    (unit,) = _units(started_ocr_operation, 1)

    assert repository.expire_stale_ocr_units(operation=started_ocr_operation, deadline=timezone.now()) == 1

    unit.refresh_from_db()
    started_ocr_operation.refresh_from_db()
    assert unit.error == {"message": OCR_NOT_PUBLISHED_MESSAGE}
    assert started_ocr_operation.progress == {}


def test_ocr_batches(running_ocr_operation: RdpOperation) -> None:
    assert repository.ocr_batches(operation=running_ocr_operation) is None

    returned, awaiting, partial_done, partial_wait, expired, not_sent, unpublished = _units(running_ocr_operation, 7)
    _plan(
        running_ocr_operation,
        {
            "r": [returned],
            "a": [awaiting],
            "p": [partial_done, partial_wait],
            "e": [expired],
            "n": [not_sent],
            "u": [unpublished],
        },
    )
    now = timezone.now()
    repository.record_ocr_batches_published(
        operation=running_ocr_operation,
        outcomes={
            "r": (now, PublishOutcome.SUCCESS.value),
            "a": (now, PublishOutcome.UNKNOWN.value),
            "p": (now, PublishOutcome.SUCCESS.value),
            "e": (now, PublishOutcome.SUCCESS.value),
            "n": (now, PublishOutcome.NOT_SENT.value),
        },
    )
    repository.apply_ocr_document_results(
        operation=running_ocr_operation, batch_id="r", documents=[_document(returned)]
    )
    repository.apply_ocr_document_results(
        operation=running_ocr_operation,
        batch_id="p",
        documents=[_document(partial_done)],
    )
    running_ocr_operation.progress["batches"]["e"]["expired_at"] = now.isoformat()
    running_ocr_operation.save(update_fields=["progress"])
    RdpOperationUnit.objects.filter(pk__in=[expired.pk, not_sent.pk]).update(status=RdpOperationUnit.Status.FAILURE)

    rows = repository.ocr_batches(operation=running_ocr_operation)

    assert [(row["batch_id"], row["index"], row["status"]) for row in rows] == [
        ("r", 1, OcrBatchStatus.RETURNED),
        ("a", 2, OcrBatchStatus.AWAITING),
        ("p", 3, OcrBatchStatus.PARTIAL),
        ("e", 4, OcrBatchStatus.EXPIRED),
        ("n", 5, OcrBatchStatus.NOT_SENT),
        ("u", 6, OcrBatchStatus.NOT_PUBLISHED),
    ]
    by_id = {row["batch_id"]: row for row in rows}
    assert (by_id["p"]["size"], by_id["p"]["returned"], by_id["p"]["pending"], by_id["p"]["failed"]) == (2, 1, 1, 0)
    assert by_id["r"]["last_result_at"] is not None
    assert by_id["a"]["last_result_at"] is None
    assert by_id["r"]["published_at"] == now
    assert by_id["u"]["published_at"] is None
    assert by_id["e"]["expired_at"] == now
    assert by_id["e"]["failed"] == 1

    assert repository.ocr_batch_stats(batches=rows) == {
        "total": 6,
        "returned": 1,
        "awaiting": 3,
        "expired": 1,
        "not_sent": 1,
    }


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

    running_ocr_operation.refresh_from_db()
    progress = running_ocr_operation.progress
    assert progress["batch_total"] == 1
    assert progress["batches"][payload["batch_id"]]["publish_outcome"] == PublishOutcome.SUCCESS.value
    assert progress["batches"][payload["batch_id"]]["published_at"] is not None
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


def test_run_ocr_records_publish_outcomes_when_publish_raises(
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

    running_ocr_operation.refresh_from_db()
    outcomes = sorted(
        (batch["index"], batch["publish_outcome"]) for batch in running_ocr_operation.progress["batches"].values()
    )
    assert outcomes == [(1, PublishOutcome.SUCCESS.value), (2, None)]


def test_expire_stale_ocr_results_fails_operation(started_ocr_operation: RdpOperation) -> None:
    done, lost = _units(started_ocr_operation, 2)
    _plan(started_ocr_operation, {"b1": [done], "b2": [lost]})
    published_at = timezone.now() - timedelta(hours=1)
    repository.record_ocr_batches_published(
        operation=started_ocr_operation,
        outcomes={"b1": (published_at, "success"), "b2": (published_at, "success")},
    )
    repository.apply_ocr_document_results(operation=started_ocr_operation, batch_id="b1", documents=[_document(done)])

    assert workflow.expire_stale_ocr_results(timeout=timedelta(minutes=30)) == 1

    started_ocr_operation.refresh_from_db()
    assert started_ocr_operation.status == RdpOperation.Status.FAILURE

    # A late result for the expired batch is ignored because the operation is no longer running.
    workflow.handle_ocr_result(
        {
            "correlation_id": str(workflow._ocr_correlation_id(started_ocr_operation)),
            "rdp_id": started_ocr_operation.rdp_id,
            "batch_id": "b2",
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
    _plan(started_ocr_operation, {"b1": [lost], "b2": [fresh]})
    now = timezone.now()
    repository.record_ocr_batches_published(
        operation=started_ocr_operation,
        outcomes={"b1": (now - timedelta(hours=1), "success"), "b2": (now, "success")},
    )

    assert workflow.expire_stale_ocr_results(timeout=timedelta(minutes=30)) == 1

    started_ocr_operation.refresh_from_db()
    assert started_ocr_operation.status == RdpOperation.Status.RUNNING

    # The expired batch stays expired while the operation runs.
    repository.apply_ocr_document_results(operation=started_ocr_operation, batch_id="b1", documents=[_document(lost)])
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
