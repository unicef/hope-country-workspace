import pytest
from celery.exceptions import Ignore
from constance.test import override_config
from pytest_mock import MockerFixture

from country_workspace.cache.manager import cache_manager
from country_workspace.config.celery import app, init_sentry
from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.exceptions import RemoteError
from country_workspace.contrib.hope.sync.runner import SyncResult
from country_workspace.models import Household, Individual, Batch, Rdp, Rdi, AsyncJob
from country_workspace.models.jobs import GracefulJobCancellationError
from country_workspace.tasks import (
    batch_cleanup,
    clean_program_data,
    removed_expired_jobs,
    sync_hope_data,
    sync_job_task,
)
from tests.extras.testutils.factories import (
    ProgramFactory,
    BatchFactory,
    HouseholdFactory,
    IndividualFactory,
    AsyncJobFactory,
    RdpFactory,
)


pytestmark = pytest.mark.django_db


def test_celery_app(**kwargs):
    app.autodiscover_tasks()
    assert True


def test_celery_init_sentry(**kwargs):
    init_sentry()
    assert True


def test_removed_expired_jobs(**kwargs):
    removed_expired_jobs()


@pytest.fixture
def program():
    return ProgramFactory.create()


@pytest.fixture
def batch(program):
    return BatchFactory.create(program=program)


@pytest.fixture
def job(program):
    return AsyncJobFactory.create(program=program)


@pytest.fixture
def cleanup_job(job):
    job.program.cleanup_in_progress = True
    job.program.save(update_fields=["cleanup_in_progress"])
    with override_config(DEDUP_API_URL="", DEDUP_API_TOKEN=""):
        yield job


@pytest.fixture
def households(batch):
    HouseholdFactory.create_batch(10, individuals=[], batch=batch, errors={}, removed=False)
    HouseholdFactory.create_batch(10, individuals=[], batch=batch, removed=True)


@pytest.fixture
def individuals(batch):
    hh = HouseholdFactory.create(batch=batch, individuals=[])
    IndividualFactory.create_batch(10, household=hh, errors={}, removed=False)
    IndividualFactory.create_batch(10, household=hh, removed=True)


@pytest.fixture
def rdps(program):
    return [
        RdpFactory.create(program=program, status=Rdp.PushStatus.PENDING),
        RdpFactory.create(program=program, status=Rdp.PushStatus.SUCCESS),
        RdpFactory.create(program=program, status=Rdp.PushStatus.CANCELLED),
    ]


@pytest.fixture
def rdis(program):
    return [Rdi.objects.create(name=f"RDI {i}", program=program, hhs=[], inds=[]) for i in range(2)]


@pytest.fixture
def other_jobs(program):
    return AsyncJobFactory.create_batch(4, program=program)


def test_clean_program_data(cleanup_job, batch, households, individuals):
    program = cleanup_job.program

    initial_households = Household.objects.filter(batch__program=program).count()
    initial_individuals = Individual.objects.filter(batch__program=program).count()

    assert initial_households > 0
    assert initial_individuals > 0
    assert Batch.objects.filter(program=program).count() > 0

    result = clean_program_data(cleanup_job, batch_size=5)

    assert result is not None
    assert result["batches"] > 0
    assert result["households"] == initial_households
    assert result["individuals"] == initial_individuals

    assert Household.objects.filter(batch__program=program).count() == 0
    assert Individual.objects.filter(batch__program=program).count() == 0
    assert Batch.objects.filter(program=program).count() == 0
    program.refresh_from_db()
    assert program.cleanup_in_progress is False


def test_clean_program_data_requires_cleanup_fence(cleanup_job) -> None:
    cleanup_job.program.cleanup_in_progress = False
    cleanup_job.program.save(update_fields=["cleanup_in_progress"])

    with pytest.raises(ValueError, match="not in progress"):
        clean_program_data(cleanup_job)


def test_clean_program_data_rejects_pending_push(cleanup_job, batch) -> None:
    RdpFactory.create(program=cleanup_job.program, status=Rdp.PushStatus.PUSH_PENDING)

    with pytest.raises(ValueError, match="push is pending"):
        clean_program_data(cleanup_job)

    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True
    assert Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_rejects_running_job(cleanup_job, batch, mocker: MockerFixture) -> None:
    AsyncJobFactory.create(program=cleanup_job.program, curr_async_result_id="task-id")
    mocker.patch.object(AsyncJob, "task_status", new_callable=mocker.PropertyMock, return_value="STARTED")

    with pytest.raises(ValueError, match="another job is running"):
        clean_program_data(cleanup_job)

    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True
    assert Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_with_rdps_and_rdis(cleanup_job, batch, households, individuals, rdps, rdis):
    program = cleanup_job.program

    assert Batch.objects.filter(program=program).count() > 0
    assert Rdp.objects.filter(program=program).count() == 3
    assert Rdi.objects.filter(program=program).count() == 2

    result = clean_program_data(cleanup_job, batch_size=5)

    assert result is not None
    assert result["batches"] > 0
    assert result["households"] > 0
    assert result["individuals"] > 0
    assert result["rdps"] == 3
    assert result["rdis"] == 2

    assert Batch.objects.filter(program=program).count() == 0
    assert Rdp.objects.filter(program=program).count() == 0
    assert Rdi.objects.filter(program=program).count() == 0


def test_clean_program_data_with_jobs(cleanup_job, batch, households, other_jobs):
    program = cleanup_job.program

    assert AsyncJob.objects.filter(program=program).count() == 5

    result = clean_program_data(cleanup_job, batch_size=5)

    assert result["jobs"] == 4
    assert result["households"] > 0
    assert AsyncJob.objects.filter(program=program).count() == 1
    assert AsyncJob.objects.filter(id=cleanup_job.pk).exists()


def test_clean_program_data_multiple_batches(cleanup_job):
    program = cleanup_job.program
    batch1 = BatchFactory.create(program=program)
    batch2 = BatchFactory.create(program=program)

    HouseholdFactory.create_batch(5, individuals=[], batch=batch1, removed=False)
    HouseholdFactory.create_batch(5, individuals=[], batch=batch2, removed=True)

    initial_households = Household.objects.filter(batch__program=program).count()

    assert Batch.objects.filter(program=program).count() >= 2
    assert initial_households >= 10

    result = clean_program_data(cleanup_job, batch_size=1)

    assert result is not None
    assert result["batches"] >= 2
    assert result["households"] == initial_households

    assert Batch.objects.filter(program=program).count() == 0
    assert Household.objects.filter(batch__program=program).count() == 0


def test_clean_program_data_does_not_affect_other_programs(cleanup_job, batch, households):
    other_program = ProgramFactory.create()
    other_batch = BatchFactory.create(program=other_program)
    HouseholdFactory.create_batch(5, individuals=[], batch=other_batch, removed=False)
    RdpFactory.create(program=other_program, status=Rdp.PushStatus.SUCCESS)
    RdpFactory.create(program=other_program, status=Rdp.PushStatus.CANCELLED)
    Rdi.objects.create(name="Other RDI 1", program=other_program, hhs=[], inds=[])
    Rdi.objects.create(name="Other RDI 2", program=other_program, hhs=[], inds=[])
    AsyncJobFactory.create_batch(3, program=other_program)

    other_program_batch_count = Batch.objects.filter(program=other_program).count()
    other_program_household_count = Household.objects.filter(batch__program=other_program).count()

    result = clean_program_data(cleanup_job, batch_size=5)

    assert result is not None
    assert Household.objects.filter(batch__program=other_program).count() == other_program_household_count
    assert Batch.objects.filter(program=other_program).count() == other_program_batch_count
    assert Rdp.objects.filter(program=other_program).count() == 2
    assert Rdi.objects.filter(program=other_program).count() == 2
    assert AsyncJob.objects.filter(program=other_program).count() == 3


def test_clean_program_data_stops_when_cancellation_requested(
    mocker: MockerFixture,
    cleanup_job,
    batch,
    households,
) -> None:
    initial_batches = Batch.objects.filter(program=cleanup_job.program).count()
    requested = mocker.patch(
        "country_workspace.models.AsyncJob.is_termination_requested",
        new_callable=mocker.PropertyMock,
    )
    requested.return_value = True

    with pytest.raises(GracefulJobCancellationError):
        clean_program_data(cleanup_job, batch_size=1)

    assert Batch.objects.filter(program=cleanup_job.program).count() == initial_batches
    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True


def test_clean_program_data_bumps_cache_version_exactly_once(cleanup_job, batch, households, individuals):
    program = cleanup_job.program
    version_before = cache_manager.get_cache_version(program=program)

    result = clean_program_data(cleanup_job, batch_size=5)

    assert result is not None
    assert result["households"] > 0
    assert result["individuals"] > 0

    version_after = cache_manager.get_cache_version(program=program)
    assert version_after == version_before + 1, (
        "cache version must be bumped exactly once: per-row post_save/post_delete "
        "updates are suppressed during the bulk delete and a single bump is issued "
        "at the end"
    )


def test_sync_job_task_handles_graceful_cancellation(mocker, job):
    initial_batches = Batch.objects.filter(program=job.program).count()

    mocker.patch.object(AsyncJob, "ensure_not_cancelled")
    mocker.patch.object(AsyncJob, "execute", side_effect=GracefulJobCancellationError("cancel requested"))
    cancel_mock = mocker.patch.object(AsyncJob, "cancel")
    update_state_mock = mocker.patch.object(sync_job_task, "update_state")

    with pytest.raises(Ignore):
        sync_job_task.run(job.pk, job.version)

    cancel_mock.assert_called_once()
    update_state_mock.assert_called_once_with(
        state="REVOKED",
        meta={
            "exc_type": "GracefulJobCancellationError",
            "exc_module": "country_workspace.models.jobs",
            "exc_message": "cancel requested",
        },
    )

    assert Batch.objects.filter(program=job.program).count() == initial_batches


def test_sync_job_task_cancels_when_ensure_not_cancelled_raises(mocker, job):
    reason = "cancel requested"
    ensure_not_cancelled_mock = mocker.patch.object(
        AsyncJob,
        "ensure_not_cancelled",
        side_effect=GracefulJobCancellationError(reason),
    )
    execute_mock = mocker.patch.object(AsyncJob, "execute")
    cancel_mock = mocker.patch.object(AsyncJob, "cancel")
    update_state_mock = mocker.patch.object(sync_job_task, "update_state")

    with pytest.raises(Ignore):
        sync_job_task.run(job.pk, job.version)

    ensure_not_cancelled_mock.assert_called_once_with(refresh=True)
    execute_mock.assert_not_called()
    cancel_mock.assert_called_once()
    update_state_mock.assert_called_once_with(
        state="REVOKED",
        meta={
            "exc_type": "GracefulJobCancellationError",
            "exc_module": "country_workspace.models.jobs",
            "exc_message": reason,
        },
    )


@pytest.fixture
def batch_cleanup_job(program, batch):
    return AsyncJobFactory.create(program=program, batch=batch)


def test_batch_cleanup_no_batch_raises(job):
    with pytest.raises(ValueError, match="batch is required"):
        batch_cleanup(job)


def test_batch_cleanup_empty_batch(batch_cleanup_job, batch):
    result = batch_cleanup(batch_cleanup_job)

    assert result == {"batches": 1, "households": 0, "individuals": 0}
    assert not Batch.objects.filter(pk=batch.pk).exists()


def test_batch_cleanup_with_records(batch_cleanup_job, batch, households, individuals):
    initial_households = Household.objects.filter(batch=batch).count()
    initial_individuals = Individual.objects.filter(batch=batch).count()

    assert initial_households > 0
    assert initial_individuals > 0

    result = batch_cleanup(batch_cleanup_job)

    assert result["batches"] == 1
    assert result["households"] == initial_households
    assert result["individuals"] == initial_individuals
    assert not Batch.objects.filter(pk=batch.pk).exists()
    assert Household.objects.filter(batch_id=batch.pk).count() == 0
    assert Individual.objects.filter(batch_id=batch.pk).count() == 0


def test_batch_cleanup_does_not_affect_other_batches(batch_cleanup_job, batch, households):
    other_program = ProgramFactory.create()
    other_batch = BatchFactory.create(program=other_program)
    HouseholdFactory.create_batch(3, individuals=[], batch=other_batch, removed=False)

    other_household_count = Household.objects.filter(batch=other_batch).count()

    batch_cleanup(batch_cleanup_job)

    assert Batch.objects.filter(pk=other_batch.pk).exists()
    assert Household.objects.filter(batch=other_batch).count() == other_household_count


def test_batch_cleanup_stops_when_cancellation_requested(
    mocker: MockerFixture,
    batch_cleanup_job,
    households,
) -> None:
    initial_batches = Batch.objects.count()
    requested = mocker.patch(
        "country_workspace.models.AsyncJob.is_termination_requested",
        new_callable=mocker.PropertyMock,
    )
    requested.return_value = True

    with pytest.raises(GracefulJobCancellationError):
        batch_cleanup(batch_cleanup_job)

    assert Batch.objects.count() == initial_batches


def test_batch_cleanup_bumps_cache_version_exactly_once(batch_cleanup_job, batch, households, individuals):
    program = batch_cleanup_job.program
    version_before = cache_manager.get_cache_version(program=program)

    batch_cleanup(batch_cleanup_job)

    version_after = cache_manager.get_cache_version(program=program)
    assert version_after == version_before + 1


def _add_household_role_ref(household: Household, field: str, individual: Individual) -> None:
    household.flex_fields = {**household.flex_fields, field: individual.pk}
    household.save(update_fields=["flex_fields"])


def test_batch_cleanup_preserves_collector_referenced_by_other_batch(program, batch, batch_cleanup_job):
    other_batch = BatchFactory.create(program=program)
    collector = IndividualFactory.create(batch=batch, household=None)
    other_household = HouseholdFactory.create(batch=other_batch, individuals=[])
    _add_household_role_ref(other_household, HOUSEHOLD_ROLE_REF_FIELDS.primary_collector, collector)

    result = batch_cleanup(batch_cleanup_job)

    assert not Batch.objects.filter(pk=batch.pk).exists()
    assert Individual.objects.filter(pk=collector.pk).exists()
    assert result["individuals"] == 0

    collector.refresh_from_db()
    assert collector.flex_fields
    assert Batch.objects.filter(pk=other_batch.pk).exists()
    assert collector.batch_id == other_batch.pk


def test_batch_cleanup_preserves_collector_referenced_via_alternate_collector(program, batch, batch_cleanup_job):
    other_batch = BatchFactory.create(program=program)
    collector = IndividualFactory.create(batch=batch, household=None)
    other_household = HouseholdFactory.create(batch=other_batch, individuals=[])
    _add_household_role_ref(other_household, HOUSEHOLD_ROLE_REF_FIELDS.alternate_collector, collector)

    batch_cleanup(batch_cleanup_job)

    assert Individual.objects.filter(pk=collector.pk).exists()
    collector.refresh_from_db()
    assert collector.batch_id == other_batch.pk


def test_batch_cleanup_deletes_unreferenced_collector(batch_cleanup_job, batch):
    collector = IndividualFactory.create(batch=batch, household=None)

    result = batch_cleanup(batch_cleanup_job)

    assert result["individuals"] == 1
    assert not Individual.objects.filter(pk=collector.pk).exists()


def test_batch_cleanup_ignores_collector_reference_from_other_program(batch, batch_cleanup_job):
    collector = IndividualFactory.create(batch=batch, household=None)

    other_program = ProgramFactory.create()
    other_batch = BatchFactory.create(program=other_program)
    other_household = HouseholdFactory.create(batch=other_batch, individuals=[])
    _add_household_role_ref(other_household, HOUSEHOLD_ROLE_REF_FIELDS.primary_collector, collector)

    result = batch_cleanup(batch_cleanup_job)

    assert result["individuals"] == 1
    assert not Individual.objects.filter(pk=collector.pk).exists()


def test_clean_program_data_deletes_collector_referenced_within_deleted_program(cleanup_job):
    program = cleanup_job.program
    batch1 = BatchFactory.create(program=program)
    batch2 = BatchFactory.create(program=program)
    collector = IndividualFactory.create(batch=batch1, household=None)
    household = HouseholdFactory.create(batch=batch2, individuals=[])
    _add_household_role_ref(household, HOUSEHOLD_ROLE_REF_FIELDS.primary_collector, collector)

    result = clean_program_data(cleanup_job, batch_size=1)

    assert result is not None
    assert not Individual.objects.filter(pk=collector.pk).exists()
    assert Batch.objects.filter(program=program).count() == 0


def test_sync_hope_data_runs_delta_and_flex_fields(mocker):
    stats = {"add": 1, "upd": 0, "skip": 0, "errors": []}
    hope_runner = mocker.patch(
        "country_workspace.tasks.run_hope_sync", return_value={"countries": SyncResult(stats=stats)}
    )
    flex_runner = mocker.patch("country_workspace.tasks.run_flex_fields_sync", return_value={"refreshed": 5})

    result = sync_hope_data.run()

    hope_runner.assert_called_once_with(delta_sync=True)
    flex_runner.assert_called_once_with()
    assert result == {
        "countries": {"status": "ok", "details": stats},
        "flex_fields": {"status": "ok", "details": {"refreshed": 5}},
    }


def test_sync_hope_data_reports_failures(mocker):
    hope_error, flex_error = RuntimeError("boom"), RuntimeError("bang")
    mocker.patch(
        "country_workspace.tasks.run_hope_sync",
        return_value={"offices": SyncResult(error=hope_error), "programs": SyncResult(blocked_by=("offices",))},
    )
    mocker.patch("country_workspace.tasks.run_flex_fields_sync", side_effect=flex_error)
    capture = mocker.patch("country_workspace.tasks.sentry_sdk.capture_exception")

    result = sync_hope_data.run()

    assert capture.call_args_list == [mocker.call(hope_error), mocker.call(flex_error)]
    assert result == {
        "offices": {"status": "error", "error": "boom"},
        "programs": {"status": "blocked", "blocked_by": ["offices"]},
        "flex_fields": {"status": "error", "error": "bang"},
    }


def test_sync_hope_data_isolates_start_failure(mocker):
    mocker.patch("country_workspace.tasks.run_hope_sync", side_effect=RuntimeError("boom"))
    mocker.patch("country_workspace.tasks.run_flex_fields_sync", return_value={"refreshed": 0})
    capture = mocker.patch("country_workspace.tasks.sentry_sdk.capture_exception")

    result = sync_hope_data.run()

    capture.assert_called_once()
    assert result["hope"] == {"status": "error", "error": "boom"}
    assert result["flex_fields"]["status"] == "ok"


def test_clean_program_data_allows_missing_job(cleanup_job, mocker: MockerFixture) -> None:
    other_job = AsyncJobFactory.create(program=cleanup_job.program, curr_async_result_id="task-id")
    mocker.patch.object(AsyncJob, "task_status", new_callable=mocker.PropertyMock, return_value=AsyncJob.MISSING)

    result = clean_program_data(cleanup_job)

    assert result["jobs"] == 1
    assert not AsyncJob.objects.filter(pk=other_job.pk).exists()


def test_clean_program_data_without_dedup_engine(
    cleanup_job,
    batch,
    mocker: MockerFixture,
) -> None:
    make_client = mocker.patch("country_workspace.tasks.make_biometric_client")
    make_biographic = mocker.patch("country_workspace.tasks.make_biographic_client")

    clean_program_data(cleanup_job)

    make_client.assert_not_called()
    make_biographic.assert_not_called()
    assert not Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_deletes_stored_and_current_dedup_groups(
    cleanup_job,
    mocker: MockerFixture,
) -> None:
    cleanup_job.config = {"deduplication_set_group_reference_id": "old-reference"}
    cleanup_job.save(update_fields=["config"])
    current_reference = cleanup_job.program.unicef_id
    make_client = mocker.patch("country_workspace.tasks.make_biometric_client")
    make_biographic = mocker.patch("country_workspace.tasks.make_biographic_client")
    client = make_client.return_value.__enter__.return_value
    biographic_client = make_biographic.return_value.__enter__.return_value

    with override_config(DEDUP_API_URL="https://dedup.example.org", DEDUP_API_TOKEN="token"):
        clean_program_data(cleanup_job)

    assert make_client.call_args_list == [
        mocker.call("old-reference"),
        mocker.call(current_reference),
    ]
    assert client.delete_deduplication_set_group.call_count == 2
    make_biographic.assert_called_once_with(
        business_area_slug=cleanup_job.program.country_office.slug,
        program_code=cleanup_job.program.code,
    )
    biographic_client.delete_program.assert_called_once_with()


def test_clean_program_data_rejects_missing_dedup_config(
    cleanup_job,
    batch,
    mocker: MockerFixture,
) -> None:
    cleanup_job.config = {"deduplication_set_group_reference_id": "stored-reference"}
    cleanup_job.save(update_fields=["config"])
    make_client = mocker.patch("country_workspace.tasks.make_biometric_client")

    with (
        override_config(DEDUP_API_URL="", DEDUP_API_TOKEN=""),
        pytest.raises(ValueError, match="not configured"),
    ):
        clean_program_data(cleanup_job)

    make_client.assert_not_called()
    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True
    assert Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_stops_on_dedup_error(
    cleanup_job,
    batch,
    mocker: MockerFixture,
) -> None:
    cleanup_job.config = {"deduplication_set_group_reference_id": cleanup_job.program.unicef_id}
    cleanup_job.save(update_fields=["config"])
    make_client = mocker.patch("country_workspace.tasks.make_biometric_client")
    make_client.return_value.__enter__.return_value.delete_deduplication_set_group.side_effect = RemoteError("failed")

    with (
        override_config(DEDUP_API_URL="https://dedup.example.org", DEDUP_API_TOKEN="token"),
        pytest.raises(RemoteError),
    ):
        clean_program_data(cleanup_job)

    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True
    assert Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_stops_on_biographic_dedup_error(
    cleanup_job,
    batch,
    mocker: MockerFixture,
) -> None:
    mocker.patch("country_workspace.tasks.make_biometric_client")
    make_biographic = mocker.patch("country_workspace.tasks.make_biographic_client")
    make_biographic.return_value.__enter__.return_value.delete_program.side_effect = RemoteError("busy")

    with (
        override_config(DEDUP_API_URL="https://dedup.example.org", DEDUP_API_TOKEN="token"),
        pytest.raises(RemoteError),
    ):
        clean_program_data(cleanup_job)

    cleanup_job.program.refresh_from_db()
    assert cleanup_job.program.cleanup_in_progress is True
    assert Batch.objects.filter(pk=batch.pk).exists()


def test_clean_program_data_skips_biographic_dedup_for_program_without_route(
    cleanup_job,
    batch,
    mocker: MockerFixture,
) -> None:
    mocker.patch("country_workspace.tasks.make_biometric_client")
    make_biographic = mocker.patch("country_workspace.tasks.make_biographic_client")
    mocker.patch(
        "country_workspace.rdp.deduplication.biographic.remote.program_route",
        side_effect=RemoteError("no route"),
    )

    with override_config(DEDUP_API_URL="https://dedup.example.org", DEDUP_API_TOKEN="token"):
        clean_program_data(cleanup_job)

    make_biographic.assert_not_called()
    assert not Batch.objects.filter(pk=batch.pk).exists()
