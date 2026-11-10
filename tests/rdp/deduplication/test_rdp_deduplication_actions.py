from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from country_workspace.contrib.dedup_engine import DeduplicationSetState
from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import Program, Rdp, RdpOperation
from country_workspace.rdp.deduplication.biometric import actions
from country_workspace.rdp.deduplication.biometric.actions import ApprovalOutcome
from country_workspace.rdp.deduplication.types import DeduplicationLogAction


@pytest.fixture
def client(mocker: MockerFixture):
    make_client = mocker.patch.object(actions, "make_biometric_client")
    return make_client.return_value.__enter__.return_value


@pytest.fixture
def append_log(mocker: MockerFixture):
    return mocker.patch.object(actions, "append_rdp_operation_log")


def test_approve_after_successful_push_without_operation_is_noop(mocker: MockerFixture) -> None:
    task = mocker.patch.object(actions, "approve_deduplication_set_task")

    actions.approve_deduplication_set_after_successful_push(operation_id=None, group_reference_id="PROGRAM")

    task.delay.assert_not_called()


def test_approve_after_successful_push_queues_task(mocker: MockerFixture) -> None:
    operation_id = uuid4()
    task = mocker.patch.object(actions, "approve_deduplication_set_task")

    actions.approve_deduplication_set_after_successful_push(operation_id=operation_id, group_reference_id="PROGRAM")

    task.delay.assert_called_once_with(str(operation_id), "PROGRAM")


def test_approve_deduplication_set(mocker: MockerFixture, client, append_log) -> None:
    operation_id = uuid4()
    make_client = actions.make_biometric_client

    assert (
        actions.approve_deduplication_set(operation_id=operation_id, group_reference_id="PROGRAM")
        == ApprovalOutcome.APPROVED
    )

    make_client.assert_called_once_with("PROGRAM", deduplication_set_id=str(operation_id))
    client.approve.assert_called_once_with()
    client.retrieve_deduplication_set_or_none.assert_not_called()
    append_log.assert_called_once_with(
        operation_id=operation_id,
        action=DeduplicationLogAction.APPROVE_SET,
        result={"success": True},
    )


@pytest.mark.parametrize(
    "error",
    [RemoteError("remote"), RemoteUnavailableError("unavailable")],
    ids=["remote_error", "unavailable"],
)
def test_approve_deduplication_set_retries_on_failure(
    client,
    append_log,
    error: Exception,
) -> None:
    client.approve.side_effect = error
    client.retrieve_deduplication_set_or_none.return_value = {"state": DeduplicationSetState.DEDUPLICATED.value}

    outcome = actions.approve_deduplication_set(operation_id=uuid4(), group_reference_id="PROGRAM")

    assert outcome == ApprovalOutcome.RETRY
    result = append_log.call_args.kwargs["result"]
    assert result["success"] is False
    assert str(error) in result["error"]


def test_approve_deduplication_set_retries_when_state_is_unavailable(client, append_log) -> None:
    client.approve.side_effect = RemoteUnavailableError("down")
    client.retrieve_deduplication_set_or_none.side_effect = RemoteUnavailableError("still down")

    outcome = actions.approve_deduplication_set(operation_id=uuid4(), group_reference_id="PROGRAM")

    assert outcome == ApprovalOutcome.RETRY
    assert append_log.call_args.kwargs["result"] == {"success": False, "error": "down"}


@pytest.mark.parametrize("payload", [{}, {"state": "unknown"}, "invalid"], ids=["no_state", "bad_state", "bad_payload"])
def test_approve_deduplication_set_retries_on_malformed_state(client, append_log, payload: object) -> None:
    client.approve.side_effect = RemoteError("remote")
    client.retrieve_deduplication_set_or_none.return_value = payload

    assert (
        actions.approve_deduplication_set(operation_id=uuid4(), group_reference_id="PROGRAM") == ApprovalOutcome.RETRY
    )


def test_approve_deduplication_set_is_idempotent(client, append_log) -> None:
    operation_id = uuid4()
    client.approve.side_effect = RemoteUnavailableError("response lost")
    client.retrieve_deduplication_set_or_none.return_value = {"state": DeduplicationSetState.APPROVED.value}

    assert (
        actions.approve_deduplication_set(operation_id=operation_id, group_reference_id="PROGRAM")
        == ApprovalOutcome.APPROVED
    )

    append_log.assert_called_once_with(
        operation_id=operation_id,
        action=DeduplicationLogAction.APPROVE_SET,
        result={"success": True},
    )


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (None, "does not exist"),
        *[
            ({"state": state.value}, f"in state {state.value!r} can not be approved")
            for state in DeduplicationSetState
            if state not in {DeduplicationSetState.DEDUPLICATED, DeduplicationSetState.APPROVED}
        ],
    ],
    ids=lambda value: value["state"] if isinstance(value, dict) else None,
)
def test_approve_deduplication_set_abandons_unapprovable_set(
    client,
    append_log,
    payload: dict | None,
    reason: str,
) -> None:
    client.approve.side_effect = RemoteError("remote")
    client.retrieve_deduplication_set_or_none.return_value = payload

    outcome = actions.approve_deduplication_set(operation_id=uuid4(), group_reference_id="PROGRAM")

    assert outcome == ApprovalOutcome.ABANDONED
    result = append_log.call_args.kwargs["result"]
    assert result["success"] is False
    assert result["abandoned"] is True
    assert reason in result["error"]


@pytest.mark.django_db
def test_failed_approval_stays_pending_until_it_succeeds(client, successful_rdp: Rdp) -> None:
    from testutils.factories import BiometricRdpOperationFactory

    program = successful_rdp.program
    operation = BiometricRdpOperationFactory(rdp=successful_rdp, status=RdpOperation.Status.SUCCESS)
    client.approve.side_effect = [RemoteUnavailableError("down"), None]
    client.retrieve_deduplication_set_or_none.return_value = {"state": DeduplicationSetState.DEDUPLICATED.value}

    assert actions.recover_pending_deduplication_approvals(program=program) is False
    assert list(actions.qs_operations_pending_approval(program=program)) == [operation]

    assert actions.recover_pending_deduplication_approvals(program=program) is True
    assert not actions.qs_operations_pending_approval(program=program).exists()

    operation.refresh_from_db()
    assert [entry["result"]["success"] for entry in operation.log] == [False, True]

    assert actions.recover_pending_deduplication_approvals(program=program) is False
    assert client.approve.call_count == 2


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        ([], False),
        ([ApprovalOutcome.APPROVED], True),
        ([ApprovalOutcome.RETRY, ApprovalOutcome.ABANDONED], False),
        ([ApprovalOutcome.RETRY, ApprovalOutcome.APPROVED], True),
    ],
)
def test_recover_pending_deduplication_approvals(
    mocker: MockerFixture,
    outcomes: list[ApprovalOutcome],
    expected: bool,
) -> None:
    program = mocker.MagicMock(spec=Program, unicef_id="PROGRAM")
    operations = [mocker.MagicMock(spec=RdpOperation, id=uuid4()) for _ in outcomes]
    mocker.patch.object(actions, "qs_operations_pending_approval", return_value=operations)
    approve = mocker.patch.object(actions, "approve_deduplication_set", side_effect=outcomes)

    assert actions.recover_pending_deduplication_approvals(program=program) is expected

    assert approve.call_args_list == [
        mocker.call(operation_id=operation.id, group_reference_id="PROGRAM") for operation in operations
    ]


@pytest.mark.parametrize(
    "error",
    [None, RemoteError("remote"), RemoteUnavailableError("unavailable")],
    ids=["success", "remote_error", "unavailable"],
)
def test_reject_deduplication_set(
    mocker: MockerFixture,
    error: Exception | None,
) -> None:
    operation_id = uuid4()
    make_client = mocker.patch.object(actions, "make_biometric_client")
    client = make_client.return_value.__enter__.return_value
    append_log = mocker.patch.object(actions, "append_rdp_operation_log")
    if error:
        client.reject.side_effect = error

    if error:
        with pytest.raises(type(error)):
            actions.reject_deduplication_set(operation_id=operation_id, group_reference_id="PROGRAM")
    else:
        actions.reject_deduplication_set(operation_id=operation_id, group_reference_id="PROGRAM")

    assert append_log.call_args.kwargs["action"] == DeduplicationLogAction.REJECT_SET
    assert append_log.call_args.kwargs["result"]["success"] is (error is None)
    make_client.assert_called_once_with("PROGRAM", deduplication_set_id=str(operation_id))
    client.reject.assert_called_once_with()
