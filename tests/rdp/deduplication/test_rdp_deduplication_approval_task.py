from uuid import uuid4

import pytest
from celery.exceptions import Retry
from pytest_mock import MockerFixture

from country_workspace import tasks
from country_workspace.exceptions import RemoteUnavailableError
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
    [(0, 60), (1, 120), (3, 480), (4, 900), (7, 900)],
)
def test_approval_task_retries_with_backoff_capped_by_visibility_timeout(
    approve,
    mocker: MockerFixture,
    settings,
    retries: int,
    countdown: int,
) -> None:
    settings.CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 1800}
    approve.return_value = ApprovalOutcome.RETRY
    mocker.patch.object(tasks.approve_deduplication_set_task.request, "retries", retries, create=True)
    retry = mocker.patch.object(tasks.approve_deduplication_set_task, "retry", return_value=Retry())

    with pytest.raises(Retry):
        tasks.approve_deduplication_set_task.run(str(uuid4()), "PROGRAM")

    retry.assert_called_once_with(countdown=countdown, max_retries=tasks.DEDUP_APPROVAL_MAX_RETRIES)


@pytest.mark.parametrize(
    ("transport_options", "expected"),
    [
        ({"visibility_timeout": 1800}, 900),
        ({"visibility_timeout": 300}, 150),
        ({"visibility_timeout": 86400}, tasks.DEDUP_APPROVAL_RETRY_MAX_DELAY),
        ({}, tasks.DEDUP_APPROVAL_RETRY_MAX_DELAY),
    ],
)
def test_retry_countdown_is_capped_by_half_of_visibility_timeout(
    settings, transport_options: dict, expected: int
) -> None:
    settings.CELERY_BROKER_TRANSPORT_OPTIONS = transport_options

    assert tasks._dedup_approval_retry_countdown(retries=20) == expected


def test_approval_task_fails_after_max_retries(approve, mocker: MockerFixture) -> None:
    approve.return_value = ApprovalOutcome.RETRY
    mocker.patch.object(
        tasks.approve_deduplication_set_task.request, "retries", tasks.DEDUP_APPROVAL_MAX_RETRIES, create=True
    )
    retry = mocker.patch.object(tasks.approve_deduplication_set_task, "retry")

    with pytest.raises(RemoteUnavailableError, match="was not approved"):
        tasks.approve_deduplication_set_task.run(str(uuid4()), "PROGRAM")

    retry.assert_not_called()
