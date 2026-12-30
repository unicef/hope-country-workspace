import pytest
from django_celery_results.models import TaskResult
from strategy_field.utils import fqn
from testutils.factories import AsyncJobFactory, ProgramFactory, RdpFactory

from country_workspace.datasources.rdi import import_from_rdi
from country_workspace.models import Rdp
from country_workspace.rdp import create_rdp_core
from country_workspace.workspaces.admin.batch.reprocessing import reprocess_batch
from country_workspace.workspaces.admin.cleaners.bulk_update import export_bulk_update_template
from country_workspace.workspaces.admin.cleaners.validate import validate_queryset
from country_workspace.workspaces.admin.program.policy import ChangeKind, ProgramConfigurationPolicy

pytestmark = pytest.mark.django_db


def test_cleanup_blocks_even_columns() -> None:
    policy = ProgramConfigurationPolicy(ProgramFactory(cleanup_in_progress=True))

    check = policy.check({ChangeKind.COLUMNS})

    assert not check.allowed
    assert "cleanup" in (check.reason or "")


@pytest.mark.parametrize("action", [import_from_rdi, reprocess_batch, export_bulk_update_template])
def test_pending_job_allows_only_columns(action, django_assert_num_queries) -> None:
    job = AsyncJobFactory(action=fqn(action), curr_async_result_id="queued")
    policy = ProgramConfigurationPolicy(job.program)

    with django_assert_num_queries(0):
        assert policy.check({ChangeKind.COLUMNS}).allowed
    with django_assert_num_queries(1):
        check = policy.check({ChangeKind.COLUMNS, ChangeKind.FIELD_SETTINGS})
    assert not check.allowed
    assert check.blocking_job_id == job.pk
    assert not policy.check({ChangeKind.FIELD_SETTINGS}).allowed
    assert not policy.check({ChangeKind.VALIDATION}).allowed


def test_only_the_current_job_run_blocks_changes() -> None:
    job = AsyncJobFactory(action=fqn(validate_queryset), curr_async_result_id="first")
    policy = ProgramConfigurationPolicy(job.program)
    TaskResult.objects.create(task_id="first", status="SUCCESS")
    assert policy.check({ChangeKind.VALIDATION}).allowed

    job.curr_async_result_id = "second"
    job.save(update_fields=["curr_async_result_id"])

    assert not policy.check({ChangeKind.FIELD_SETTINGS}).allowed
    assert not policy.check({ChangeKind.VALIDATION}).allowed


def test_rdp_creation_and_unfinished_rdp_block_mixed_changes() -> None:
    job = AsyncJobFactory(action=fqn(create_rdp_core), curr_async_result_id="creating")
    policy = ProgramConfigurationPolicy(job.program)
    kinds = {ChangeKind.FIELD_SETTINGS, ChangeKind.VALIDATION}
    assert policy.check(kinds).blocking_job_id == job.pk

    rdp = RdpFactory(program=job.program, status=Rdp.PushStatus.FAILURE)
    TaskResult.objects.create(task_id=job.curr_async_result_id, status="SUCCESS")

    assert policy.check({ChangeKind.COLUMNS, ChangeKind.FIELD_SETTINGS}).allowed
    check = policy.check(kinds)
    assert not check.allowed
    assert "RDP" in (check.reason or "")

    rdp.status = Rdp.PushStatus.SUCCESS
    rdp.save(update_fields=["status"])
    assert policy.check(kinds).allowed


def test_job_in_another_programme_does_not_block_changes() -> None:
    program = ProgramFactory()
    AsyncJobFactory(program__country_office=program.country_office, curr_async_result_id="other-program")

    assert ProgramConfigurationPolicy(program).check(set(ChangeKind)).allowed
