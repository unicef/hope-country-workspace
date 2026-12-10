import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import resolve, reverse
from django_celery_results.models import TaskResult
from pytest_mock import MockerFixture
from testutils.factories import AsyncJobFactory, IndividualFactory, ProgramFactory

from country_workspace.models.flex_file import FlexFieldFile
from country_workspace.utils.flex_files import write_flex_file
from country_workspace.state import state
from country_workspace.workspaces.cleanup import ProgramCleanupSiteMixin
from country_workspace.workspaces.sites import workspace


@pytest.fixture
def rf() -> RequestFactory:
    return RequestFactory()


@pytest.mark.parametrize(
    ("url_name", "expected_admin"),
    [
        ("workspace:workspaces_countryprogram_changelist", "CountryProgramAdmin"),
        ("workspace:workspaces_countryhousehold_changelist", "CountryHouseholdAdmin"),
        ("workspace:workspaces_countryindividual_changelist", "CountryIndividualAdmin"),
        ("workspace:workspaces_countrybatch_changelist", "CountryBatchAdmin"),
        ("workspace:workspaces_countrymappingimporter_changelist", "CountryMappingImporterAdmin"),
        ("workspace:workspaces_countryrdp_changelist", "CountryRdpAdmin"),
        ("workspace:workspaces_countryasyncjob_changelist", "CountryJobAdmin"),
    ],
    ids=[
        "program",
        "household",
        "individual",
        "batch",
        "mapping_importer",
        "rdp",
        "async_job",
    ],
)
def test_current_modeladmin_for_known_changelist(rf, url_name, expected_admin):
    request = rf.get(reverse(url_name))
    assert workspace._current_modeladmin(request) == expected_admin


def test_current_modeladmin_returns_none_when_path_does_not_resolve(rf):
    """``Resolver404`` is swallowed and the function returns ``None``."""
    request = rf.get("/this/path/definitely/does/not/exist/")
    assert workspace._current_modeladmin(request) is None


def test_current_modeladmin_returns_none_for_unmapped_resolved_url(rf):
    """A URL that resolves but isn't in the lookup table returns ``None``."""
    request = rf.get(reverse("workspace:index"))
    assert workspace._current_modeladmin(request) is None


@pytest.mark.django_db
@pytest.mark.parametrize("is_social_worker_program", [False, True])
@pytest.mark.parametrize("has_beneficiary_group", [True, False])
def test_get_menu_items_uses_program_type(
    rf: RequestFactory, mocker: MockerFixture, is_social_worker_program: bool, has_beneficiary_group: bool
) -> None:
    program = ProgramFactory(
        is_social_worker_program=is_social_worker_program,
        beneficiary_group__group_label_plural="Families",
        beneficiary_group__member_label_plural="Members",
    )
    if not has_beneficiary_group:
        program.beneficiary_group = None
    mocker.patch("country_workspace.workspaces.sites.get_selected_program", return_value=program)
    individuals_url = reverse("workspace:workspaces_countryindividual_changelist")
    request = rf.get(individuals_url)
    request.user = AnonymousUser()

    items = [item for item in workspace.get_menu_items(request) if item["icon"] in {"households", "individuals"}]
    expected = [("Members" if has_beneficiary_group else "Individuals", individuals_url)]
    if not is_social_worker_program:
        expected.insert(
            0,
            (
                "Families" if has_beneficiary_group else "Households",
                reverse("workspace:workspaces_countryhousehold_changelist"),
            ),
        )

    assert [(str(item["name"]), item["url"]) for item in items] == expected
    assert items[-1]["selected"] is True
    assert items[-1].get("indent", False) is (not is_social_worker_program)


@pytest.mark.django_db
def test_flex_file_denies_a_user_without_view_permission(rf):
    """A real admin is found for the owning model, but the caller has no perm on it."""
    individual = IndividualFactory()
    reference = write_flex_file(individual, "photo", b"content", "image/png")
    flex_file_id = FlexFieldFile.parse_reference(reference)

    request = rf.get("/+ff/%s/" % flex_file_id)
    request.user = AnonymousUser()

    with pytest.raises(PermissionDenied):
        workspace.flex_file(request, str(flex_file_id))


@pytest.mark.parametrize("model", [None, ContentType], ids=["stale_content_type", "unregistered_model"])
def test_get_model_admin_returns_none_without_a_registered_admin(model) -> None:
    assert workspace._get_model_admin(model) is None


@pytest.mark.django_db
def test_get_pending_jobs_count_no_program():
    assert workspace.get_pending_jobs_count(None) == 0


@pytest.mark.django_db
def test_get_pending_jobs_count_ignores_other_programs():
    program = ProgramFactory()
    other_program = ProgramFactory()
    AsyncJobFactory(program=other_program, curr_async_result_id="other-task-id")

    assert workspace.get_pending_jobs_count(program) == 0


@pytest.mark.django_db
def test_get_pending_jobs_count_ignores_not_queued_jobs():
    program = ProgramFactory()
    AsyncJobFactory(program=program, curr_async_result_id=None)

    assert workspace.get_pending_jobs_count(program) == 0


@pytest.mark.django_db
def test_get_pending_jobs_count_counts_queued_without_task_result():
    program = ProgramFactory()
    AsyncJobFactory(program=program, curr_async_result_id="queued-task-id")

    assert workspace.get_pending_jobs_count(program) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["PENDING", "RECEIVED", "STARTED", "RETRY"])
def test_get_pending_jobs_count_counts_active_task_result_statuses(status):
    program = ProgramFactory()
    job = AsyncJobFactory(program=program, curr_async_result_id="active-task-id")
    TaskResult.objects.create(task_id=job.curr_async_result_id, status=status)

    assert workspace.get_pending_jobs_count(program) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["SUCCESS", "FAILURE", "REVOKED"])
def test_get_pending_jobs_count_excludes_terminal_task_result_statuses(status):
    program = ProgramFactory()
    job = AsyncJobFactory(program=program, curr_async_result_id="done-task-id")
    TaskResult.objects.create(task_id=job.curr_async_result_id, status=status)

    assert workspace.get_pending_jobs_count(program) == 0


@pytest.mark.parametrize(
    ("url_name", "allowed"),
    [
        ("workspace:index", True),
        ("workspace:select_tenant", True),
        ("workspace:select_program", True),
        ("workspace:workspaces_countryprogram_changelist", True),
        ("workspace:workspaces_countryasyncjob_changelist", True),
        ("workspace:workspaces_countryrdp_changelist", True),
        ("workspace:workspaces_countrybatch_changelist", False),
    ],
)
def test_cleanup_allowed_urls(rf: RequestFactory, url_name: str, allowed: bool) -> None:
    request = rf.get(reverse(url_name))
    request.resolver_match = resolve(request.path)

    assert ProgramCleanupSiteMixin._is_allowed_during_cleanup(request) is allowed


@pytest.mark.parametrize(("method", "allowed"), [("get", True), ("post", False)])
def test_cleanup_program_change_is_read_only(
    rf: RequestFactory,
    method: str,
    allowed: bool,
) -> None:
    url = reverse("workspace:workspaces_countryprogram_change", args=[1])
    request = getattr(rf, method)(url)
    request.resolver_match = resolve(request.path)

    assert ProgramCleanupSiteMixin._is_allowed_during_cleanup(request) is allowed


@pytest.mark.django_db
def test_cleanup_program_uses_program_from_url(rf: RequestFactory, mocker: MockerFixture) -> None:
    program = ProgramFactory()
    request = rf.get(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
    request.resolver_match = resolve(request.path)
    mocker.patch.object(state, "tenant", program.country_office)

    assert ProgramCleanupSiteMixin._cleanup_program(request) == program
