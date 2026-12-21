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


@pytest.mark.parametrize("action", [import_from_rdi, reprocess_batch])
def test_import_blocks_defaults_and_validation_but_allows_columns(action, django_assert_num_queries) -> None:
    job = AsyncJobFactory(action=fqn(action), curr_async_result_id="queued")
    policy = ProgramConfigurationPolicy(job.program)

    with django_assert_num_queries(0):
        assert policy.check({ChangeKind.COLUMNS}).allowed
    with django_assert_num_queries(1):
        check = policy.check({ChangeKind.COLUMNS, ChangeKind.DEFAULTS})
    assert not check.allowed
    assert check.blocking_job_id == job.pk
    assert not policy.check({ChangeKind.VALIDATION}).allowed


def test_validation_job_only_blocks_validation_for_the_current_run() -> None:
    job = AsyncJobFactory(action=fqn(validate_queryset), curr_async_result_id="first")
    policy = ProgramConfigurationPolicy(job.program)
    TaskResult.objects.create(task_id="first", status="SUCCESS")
    assert policy.check({ChangeKind.VALIDATION}).allowed

    job.curr_async_result_id = "second"
    job.save(update_fields=["curr_async_result_id"])

    assert policy.check({ChangeKind.DEFAULTS}).allowed
    assert not policy.check({ChangeKind.VALIDATION}).allowed


def test_rdp_creation_and_unfinished_rdp_block_mixed_changes() -> None:
    job = AsyncJobFactory(action=fqn(create_rdp_core), curr_async_result_id="creating")
    policy = ProgramConfigurationPolicy(job.program)
    kinds = {ChangeKind.DEFAULTS, ChangeKind.VALIDATION}
    assert policy.check(kinds).blocking_job_id == job.pk

    rdp = RdpFactory(program=job.program, status=Rdp.PushStatus.FAILURE)
    TaskResult.objects.create(task_id=job.curr_async_result_id, status="SUCCESS")

    assert policy.check({ChangeKind.COLUMNS, ChangeKind.DEFAULTS}).allowed
    check = policy.check(kinds)
    assert not check.allowed
    assert "RDP" in (check.reason or "")

    rdp.status = Rdp.PushStatus.SUCCESS
    rdp.save(update_fields=["status"])
    assert policy.check(kinds).allowed


def test_unrelated_jobs_do_not_block_changes() -> None:
    export = AsyncJobFactory(action=fqn(export_bulk_update_template), curr_async_result_id="export")
    AsyncJobFactory(action=fqn(import_from_rdi), curr_async_result_id="other-program")

    assert ProgramConfigurationPolicy(export.program).check(set(ChangeKind)).allowed
