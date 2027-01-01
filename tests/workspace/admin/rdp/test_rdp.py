from datetime import timedelta

import pytest
from django.test import RequestFactory
from django.urls import NoReverseMatch
from django.utils import timezone
from pytest_mock import MockerFixture

from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import AsyncJob, RdpOperation, RdpOperationUnit
from country_workspace.models.rdp import RdpLogEntryType
from country_workspace.rdp.policy import ActionCheck
from country_workspace.state import state
from country_workspace.workspaces.admin import rdp as rdp_admin_mod
from country_workspace.workspaces.models import CountryRdp


pytestmark = pytest.mark.django_db


@pytest.fixture
def biometric_operation(rdp: CountryRdp) -> RdpOperation:
    from testutils.factories import BiometricRdpOperationFactory

    return BiometricRdpOperationFactory(rdp=rdp)


@pytest.fixture
def successful_biometric_operation(rdp: CountryRdp) -> RdpOperation:
    from testutils.factories import BiometricRdpOperationFactory, BiometricRdpOperationFindingFactory

    operation = BiometricRdpOperationFactory(
        rdp=rdp,
        status=RdpOperation.Status.SUCCESS,
        attempt=2,
        config={"threshold_type": "count", "threshold_value": "3"},
        log=[
            {
                "action": "APPROVE_DEDUPLICATION_SET",
                "timestamp": "2026-01-02T03:04:05+00:00",
                "result": {"success": True},
            }
        ],
    )
    BiometricRdpOperationFindingFactory(operation=operation)
    return operation


@pytest.fixture
def successful_ocr_operation(rdp: CountryRdp) -> RdpOperation:
    from testutils.factories import OcrRdpOperationFactory

    return OcrRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)


@pytest.fixture
def failed_biometric_operation(rdp: CountryRdp) -> RdpOperation:
    from testutils.factories import BiometricRdpOperationFactory

    return BiometricRdpOperationFactory(
        rdp=rdp,
        status=RdpOperation.Status.FAILURE,
        error={"code": "remote_error", "message": "Something failed"},
    )


@pytest.fixture
def async_job(rdp: CountryRdp) -> AsyncJob:
    from testutils.factories import AsyncJobFactory

    return AsyncJobFactory(rdp=rdp, program=rdp.program, description="Test job", datetime_queued=None)


def test_get_fieldsets_without_operations(admin_instance, mock_request, rdp: CountryRdp) -> None:
    fields = [field for _, options in admin_instance.get_fieldsets(mock_request, rdp) for field in options["fields"]]

    assert "operations_display" not in fields
    assert "rdp_log_display" in fields


def test_get_fieldsets_with_operations(
    admin_instance,
    mock_request,
    rdp: CountryRdp,
    biometric_operation: RdpOperation,
) -> None:
    fields = [field for _, options in admin_instance.get_fieldsets(mock_request, rdp) for field in options["fields"]]

    assert "operations_display" in fields


def test_permissions(admin_instance, mock_request, rdp: CountryRdp) -> None:
    assert admin_instance.has_add_permission(mock_request) is False
    assert admin_instance.has_change_permission(mock_request, rdp) is False
    assert admin_instance.has_delete_permission(mock_request, rdp) is False


def test_get_queryset(admin_instance, mock_request, mocker: MockerFixture) -> None:
    queryset = mocker.MagicMock()
    base = mocker.patch.object(rdp_admin_mod.WorkspaceModelAdmin, "get_queryset", return_value=queryset)

    result = admin_instance.get_queryset(mock_request)

    assert result is queryset.select_related.return_value.filter.return_value
    base.assert_called_once_with(mock_request)
    queryset.select_related.assert_called_once_with("program__beneficiary_group")
    queryset.select_related.return_value.filter.assert_called_once_with(program=state.program)


@pytest.mark.parametrize(
    ("is_social_worker_program", "household_permission", "include_household"),
    [(False, True, True), (False, False, False), (True, True, False)],
)
def test_findings_view_household_filter(
    admin_instance,
    rf: RequestFactory,
    rdp: CountryRdp,
    biometric_operation: RdpOperation,
    mocker: MockerFixture,
    is_social_worker_program: bool,
    household_permission: bool,
    include_household: bool,
) -> None:
    rdp.program.is_social_worker_program = is_social_worker_program
    rdp.program.beneficiary_group = None
    rdp.program.save(update_fields=["is_social_worker_program", "beneficiary_group"])
    mocker.patch.object(admin_instance, "get_queryset", return_value=CountryRdp.objects.filter(pk=rdp.pk))
    mocker.patch.object(admin_instance, "has_view_permission", return_value=True)
    mocker.patch.object(admin_instance, "get_common_context", return_value={})
    admin_instance.admin_site.get_model_admin.side_effect = [
        mocker.Mock(has_view_permission=mocker.Mock(return_value=True)),
        mocker.Mock(has_view_permission=mocker.Mock(return_value=household_permission)),
    ]
    form = mocker.patch.object(rdp_admin_mod, "RdpFindingsFilterForm", wraps=rdp_admin_mod.RdpFindingsFilterForm)

    response = admin_instance.findings_view(rf.get("/"), rdp.pk, biometric_operation.pk)

    assert response.status_code == 200
    assert form.call_args.kwargs["include_household"] is include_household


def test_operations_display_empty(admin_instance, rdp: CountryRdp) -> None:
    assert admin_instance.operations_display(rdp) == "-"


def test_operations_display_successful_biometric(
    admin_instance,
    successful_biometric_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    affected = mocker.patch.object(rdp_admin_mod, "qs_biometric_affected_individuals")
    affected.return_value.count.return_value = 2
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    assert admin_instance.operations_display(successful_biometric_operation.rdp) == "rendered"

    row = render.call_args.args[1]["rows"][0]
    assert row["operation_id"] == str(successful_biometric_operation.rdp.deduplication_id)
    assert row["status"] == successful_biometric_operation.get_status_display()
    assert row["attempts"] == 2
    assert row["findings"] == 1
    assert row["affected_individuals"] == 2
    assert '"threshold_type": "count"' in row["config"]
    assert '"success": true' in row["log"][0]["result"]
    affected.assert_called_once_with(operation=successful_biometric_operation)


def test_operations_display_successful_ocr(
    admin_instance,
    successful_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    affected = mocker.patch.object(rdp_admin_mod, "ocr_affected_individuals_count", return_value=2)
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    assert admin_instance.operations_display(successful_ocr_operation.rdp) == "rendered"

    row = render.call_args.args[1]["rows"][0]
    assert row["operation_id"] == str(successful_ocr_operation.id)
    assert row["findings"] == 0
    assert row["affected_individuals"] == 2
    assert row["processed"] == ""
    assert row["last_result"] is None
    assert row["show_last_result"] is False
    affected.assert_called_once_with(operation=successful_ocr_operation)


def test_operations_display_running_ocr_progress(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import OcrRdpOperationFactory, OcrRdpOperationUnitFactory

    started_at = timezone.now() - timedelta(minutes=10)
    old_result_at = started_at - timedelta(minutes=1)
    last_result_at = started_at + timedelta(minutes=1)
    operation = OcrRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.RUNNING, started_at=started_at)
    old_success = OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.SUCCESS)
    last_success = OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.SUCCESS)
    OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.PENDING)
    OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.FAILURE)
    RdpOperationUnit.objects.filter(pk=old_success.pk).update(last_modified=old_result_at)
    RdpOperationUnit.objects.filter(pk=last_success.pk).update(last_modified=last_result_at)
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    assert admin_instance.operations_display(rdp) == "rendered"

    row = render.call_args.args[1]["rows"][0]
    assert row["processed"] == "2 / 4"
    assert row["last_result"] == last_result_at
    assert row["show_last_result"] is True
    assert row["batches"] is None


@pytest.mark.parametrize("status", [RdpOperation.Status.RUNNING, RdpOperation.Status.SUCCESS])
def test_operations_display_ocr_batches(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
    status: RdpOperation.Status,
) -> None:
    from testutils.factories import OcrRdpOperationFactory

    from country_workspace.rdp.ocr.types import OcrBatchStatus

    operation = OcrRdpOperationFactory(rdp=rdp, status=status, started_at=timezone.now())
    published_at = timezone.now()

    def batch(index: int, batch_status: OcrBatchStatus, returned: int) -> dict[str, object]:
        return {
            "batch_id": f"batch-{index}",
            "index": index,
            "size": 10,
            "returned": returned,
            "pending": 10 - returned,
            "failed": 0,
            "status": batch_status,
            "publish_outcome": "success",
            "published_at": published_at,
            "received_at": None,
            "last_result_at": None,
            "expired_at": None,
        }

    rows = [
        batch(1, OcrBatchStatus.RETURNED, 10),
        batch(2, OcrBatchStatus.AWAITING, 4),
        batch(3, OcrBatchStatus.EXPIRED, 0),
    ]
    ocr_batches = mocker.patch.object(rdp_admin_mod, "ocr_batches", return_value=rows)

    html = admin_instance.operations_display(rdp)

    ocr_batches.assert_called_once_with(operation=operation)
    assert "Batches returned" in html
    assert "1 / 3" in html
    assert "1 awaiting" in html
    assert "1 expired" in html
    assert "not sent" not in html
    assert "Show batches" in html
    assert "batch-2" in html
    assert "4 / 10" in html
    assert "Awaiting results" in html
    assert "status-box--success" in html
    assert "status-box--error" in html


def test_operations_display_ocr_without_batches(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import OcrRdpOperationFactory

    OcrRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.RUNNING, started_at=timezone.now())
    mocker.patch.object(rdp_admin_mod, "ocr_batches", return_value=None)

    html = admin_instance.operations_display(rdp)

    assert "Batches returned" not in html
    assert "Show batches" not in html


def test_operations_display_running_ocr_without_result_in_current_attempt(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import OcrRdpOperationFactory, OcrRdpOperationUnitFactory

    started_at = timezone.now()
    operation = OcrRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.RUNNING, started_at=started_at)
    success = OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.SUCCESS)
    OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.PENDING)
    RdpOperationUnit.objects.filter(pk=success.pk).update(last_modified=started_at - timedelta(minutes=1))
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    admin_instance.operations_display(rdp)

    row = render.call_args.args[1]["rows"][0]
    assert row["processed"] == "1 / 2"
    assert row["last_result"] is None
    assert row["show_last_result"] is True


def test_operations_display_failed_ocr_progress(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import OcrRdpOperationFactory, OcrRdpOperationUnitFactory

    operation = OcrRdpOperationFactory(
        rdp=rdp,
        status=RdpOperation.Status.FAILURE,
        started_at=timezone.now() - timedelta(minutes=10),
    )
    OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.SUCCESS)
    OcrRdpOperationUnitFactory(operation=operation, status=RdpOperationUnit.Status.FAILURE)
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    admin_instance.operations_display(rdp)

    row = render.call_args.args[1]["rows"][0]
    assert row["processed"] == "1 / 2"
    assert row["last_result"] is None
    assert row["show_last_result"] is False


def test_operations_display_failed_biometric(
    admin_instance,
    failed_biometric_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    affected = mocker.patch.object(rdp_admin_mod, "qs_biometric_affected_individuals")
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    admin_instance.operations_display(failed_biometric_operation.rdp)

    row = render.call_args.args[1]["rows"][0]
    assert '"code": "remote_error"' in row["error"]
    assert row["findings"] == 0
    assert row["affected_individuals"] is None
    affected.assert_not_called()


def test_processing_history_empty(admin_instance, rdp: CountryRdp) -> None:
    assert admin_instance.processing_history(rdp) == "-"


def test_processing_history(
    admin_instance,
    async_job: AsyncJob,
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(rdp_admin_mod, "reverse", return_value="/job-url")
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    assert admin_instance.processing_history(async_job.rdp) == "rendered"

    row = render.call_args.args[1]["rows"][0]
    assert row["url"] == "/job-url"
    assert row["step"] == async_job.description
    assert row["status"] == (async_job.task_status or "-")
    assert row["scheduled_at"] == "-"


def test_rdp_log_display_empty(admin_instance, rdp: CountryRdp) -> None:
    assert admin_instance.rdp_log_display(rdp) == "-"


def test_rdp_log_display(
    admin_instance,
    rdp: CountryRdp,
    mocker: MockerFixture,
) -> None:
    rdp.operation_log = [
        {
            "action": RdpLogEntryType.REVIEW_REQUIRED.value,
            "timestamp": "2026-01-02T03:04:05+00:00",
            "result": {"count": 3},
        }
    ]
    mocker.patch.object(rdp_admin_mod, "date_format", return_value="formatted")
    render = mocker.patch.object(rdp_admin_mod, "render_to_string", return_value="rendered")

    assert admin_instance.rdp_log_display(rdp) == "rendered"

    row = render.call_args.args[1]["rows"][0]
    assert row["action"] == RdpLogEntryType.REVIEW_REQUIRED.label
    assert row["timestamp"] == "formatted"
    assert '"count": 3' in row["result"]


def test_is_visible(mocker: MockerFixture) -> None:
    obj = mocker.MagicMock()
    policy = mocker.MagicMock()
    policy.is_cancel_visible.return_value = True
    get_policy = mocker.Mock(return_value=policy)

    assert rdp_admin_mod._is_visible(mocker.MagicMock(original=obj), get_policy, "is_cancel_visible") is True
    assert rdp_admin_mod._is_visible(mocker.MagicMock(original=None), get_policy, "is_cancel_visible") is False

    get_policy.assert_called_once_with(obj)


@pytest.mark.parametrize(
    ("check", "expected", "captures"),
    [
        (ActionCheck(True), True, False),
        (ActionCheck(False), False, False),
        (RemoteUnavailableError("unavailable"), False, True),
        (RemoteError("remote"), False, False),
    ],
    ids=["allowed", "denied", "unavailable", "remote_error"],
)
def test_is_allowed(
    mocker: MockerFixture,
    check: ActionCheck | Exception,
    expected: bool,
    captures: bool,
) -> None:
    policy = mocker.MagicMock()
    if isinstance(check, Exception):
        policy.cancel_check.side_effect = check
    else:
        policy.cancel_check.return_value = check

    get_policy = mocker.Mock(return_value=policy)
    capture = mocker.patch.object(rdp_admin_mod.sentry_sdk, "capture_exception")

    result = rdp_admin_mod._is_allowed(
        mocker.MagicMock(original=mocker.MagicMock()),
        get_policy,
        "cancel_check",
    )

    assert result is expected
    assert capture.called is captures


def test_change_url(admin_instance, rdp: CountryRdp, mocker: MockerFixture) -> None:
    reverse = mocker.patch.object(rdp_admin_mod, "reverse", side_effect=["/change", NoReverseMatch(), "/list"])

    assert admin_instance._change_url(rdp) == "/change"
    assert admin_instance._change_url(rdp) == "/list"
    assert reverse.call_args_list == [
        mocker.call("workspace:workspaces_countryrdp_change", args=[rdp.pk]),
        mocker.call("workspace:workspaces_countryrdp_change", args=[rdp.pk]),
        mocker.call("workspace:workspaces_countryrdp_changelist"),
    ]


@pytest.mark.parametrize(
    ("check", "message_fragment", "captures"),
    [
        (ActionCheck(True), None, False),
        (ActionCheck(False, "blocked"), "blocked", False),
        (ActionCheck(False), "not allowed", False),
        (RemoteUnavailableError("unavailable"), "unavailable", True),
        (RemoteError("remote"), "remote", False),
    ],
    ids=["allowed", "denied", "denied_without_reason", "unavailable", "remote_error"],
)
def test_deny_if_not_allowed(
    admin_instance,
    mock_request,
    rdp: CountryRdp,
    mocker: MockerFixture,
    check: ActionCheck | Exception,
    message_fragment: str | None,
    captures: bool,
) -> None:
    policy = mocker.MagicMock()
    if isinstance(check, Exception):
        policy.cancel_check.side_effect = check
    else:
        policy.cancel_check.return_value = check

    get_policy = mocker.Mock(return_value=policy)
    mocker.patch.object(admin_instance, "_change_url", return_value="/change")
    error = mocker.patch.object(rdp_admin_mod.messages, "error")
    redirect = mocker.patch.object(rdp_admin_mod, "redirect", return_value="response")
    capture = mocker.patch.object(rdp_admin_mod.sentry_sdk, "capture_exception")

    result = admin_instance._deny_if_not_allowed(mock_request, rdp, get_policy, "cancel_check")

    assert capture.called is captures

    if message_fragment is None:
        assert result is None
        error.assert_not_called()
        redirect.assert_not_called()
    else:
        assert result == "response"
        assert message_fragment in error.call_args.args[1]
        redirect.assert_called_once_with("/change")


@pytest.mark.parametrize(
    ("status", "retryable", "expected", "called"),
    [
        (None, True, False, False),
        (CountryRdp.PushStatus.SUCCESS, True, False, False),
        (CountryRdp.PushStatus.PENDING, False, False, True),
        (CountryRdp.PushStatus.PENDING, True, True, True),
    ],
    ids=["no_object", "not_pending", "no_retryable_operations", "retryable_operations"],
)
def test_has_retryable_operations(
    rdp: CountryRdp,
    mocker: MockerFixture,
    status: str | None,
    retryable: bool,
    expected: bool,
    called: bool,
) -> None:
    obj = None if status is None else rdp
    if obj:
        obj.status = status

    has_retryable = mocker.patch.object(
        rdp_admin_mod,
        "has_retryable_rdp_operations",
        return_value=retryable,
    )

    result = rdp_admin_mod._has_retryable_operations(mocker.MagicMock(original=obj))

    assert result is expected
    if called:
        has_retryable.assert_called_once_with(rdp_id=rdp.pk)
    else:
        has_retryable.assert_not_called()
