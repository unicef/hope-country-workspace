from uuid import uuid4

import pytest
from celery.exceptions import Retry
from pytest_mock import MockerFixture

from country_workspace import tasks
from country_workspace.rdp.deduplication import actions
from country_workspace.rdp.deduplication.actions import ApprovalOutcome


@pytest.fixture
def approve(mocker: MockerFixture):
    return mocker.patch.object(actions, "approve_deduplication_set")


@pytest.mark.parametrize("outcome", [ApprovalOutcome.APPROVED, ApprovalOutcome.ABANDONED])
def test_approval_task_finishes_without_retry(approve, mocker: MockerFixture, outcome: ApprovalOutcome) -> None:
    operation_id = uuid4()
    approve.return_value = outcome
    retry = mocker.patch.object(tasks.approve_deduplication_set_task, "retry")

    assert tasks.approve_deduplication_set_task.run(str(operation_id), "PROGRAM") == outcome.value

    approve.assert_called_once_with(operation_id=operation_id, group_reference_id="PROGRAM")
    retry.assert_not_called()


@pytest.mark.parametrize(
    ("retries", "countdown"),
    [(0, 60), (1, 120), (3, 480), (7, 3600)],
)
def test_approval_task_retries_with_backoff(
    approve,
    mocker: MockerFixture,
    retries: int,
    countdown: int,
) -> None:
    approve.return_value = ApprovalOutcome.RETRY
    mocker.patch.object(tasks.approve_deduplication_set_task.request, "retries", retries, create=True)
    retry = mocker.patch.object(tasks.approve_deduplication_set_task, "retry", return_value=Retry())

    with pytest.raises(Retry):
        tasks.approve_deduplication_set_task.run(str(uuid4()), "PROGRAM")

    retry.assert_called_once_with(countdown=countdown, max_retries=tasks.DEDUP_APPROVAL_MAX_RETRIES)


def test_approval_task_gives_up_after_max_retries(approve, mocker: MockerFixture) -> None:
    approve.return_value = ApprovalOutcome.RETRY
    mocker.patch.object(
        tasks.approve_deduplication_set_task.request, "retries", tasks.DEDUP_APPROVAL_MAX_RETRIES, create=True
    )
    retry = mocker.patch.object(tasks.approve_deduplication_set_task, "retry")
    capture = mocker.patch.object(tasks.sentry_sdk, "capture_message")

    assert tasks.approve_deduplication_set_task.run(str(uuid4()), "PROGRAM") == ApprovalOutcome.RETRY.value

    retry.assert_not_called()
    capture.assert_called_once()
