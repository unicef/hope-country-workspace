from io import BytesIO

import pytest
from django.contrib.admin import AdminSite
from django.urls import reverse
from openpyxl import load_workbook
from pytest_mock import MockerFixture

from country_workspace.models import User
from country_workspace.workspaces.admin.program.admin import XLSX_CONTENT_TYPE, CountryProgramAdmin
from country_workspace.workspaces.models import CountryProgram
from testutils.factories import CountryProgramFactory
from testutils.perms import user_grant_permissions

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_site() -> AdminSite:
    return AdminSite()


@pytest.fixture
def country_program_admin_instance(admin_site: AdminSite) -> CountryProgramAdmin:
    return CountryProgramAdmin(CountryProgram, admin_site)


@pytest.fixture
def country_program(country_office):
    program = CountryProgramFactory(country_office=country_office)
    program.biometric_deduplication_enabled = True
    program.save(update_fields=["biometric_deduplication_enabled"])
    return program


@pytest.mark.parametrize(
    "case",
    [
        ("workspace:workspaces_countryprogram_import_data", "country_workspace.import_program_data"),
        ("workspace:workspaces_countryprogram_import_file_updates", "country_workspace.import_program_data"),
        ("workspace:workspaces_countryprogram_export_import_template", "country_workspace.export_import_template"),
    ],
    ids=["import_data", "import_file_updates", "export_import_template"],
)
def test_program_action_permissions(user: User, client, country_program, case) -> None:
    url_name, permission = case
    url = reverse(url_name, args=[country_program.pk])

    client.force_login(user)
    client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
    assert client.get(url).status_code == 403

    with user_grant_permissions(user, permission, country_program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
        assert client.get(url).status_code == 200


def test_setup_wizard_requires_change_permission_on_the_target(user: User, client, country_program) -> None:
    office = country_program.country_office
    other = CountryProgramFactory(country_office=office)
    url = reverse("workspace:workspaces_countryprogram_setup_wizard", args=[country_program.pk])
    client.force_login(user)
    with (
        user_grant_permissions(user, "workspaces.change_countryprogram", other),
        user_grant_permissions(user, "workspaces.view_countryprogram", country_program),
    ):
        client.post(reverse("workspace:select_tenant"), {"tenant": office.pk})
        assert url not in client.get(country_program.get_change_url()).content.decode()
        assert client.get(url).status_code == 403
        assert client.post(f"{url}?step=review", {"action": "save"}).status_code == 403


def test_setup_wizard_without_assigned_checkers(user: User, client, program) -> None:
    url = reverse("workspace:workspaces_countryprogram_setup_wizard", args=[program.pk])
    client.force_login(user)
    with user_grant_permissions(user, "workspaces.change_countryprogram", program):
        client.post(reverse("workspace:select_tenant"), {"tenant": program.country_office_id})
        assert url in client.get(program.get_change_url()).content.decode()
        response = client.get(url)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        assert f"programme_setup:{program.pk}" in client.session
        CountryProgram.objects.filter(pk=program.pk).update(cleanup_in_progress=True)
        assert client.get(url).url == program.get_change_url()


def test_setup_wizard_rejects_unavailable_programmes(user: User, client, country_program) -> None:
    office = country_program.country_office
    unassigned = CountryProgramFactory(country_office=office)
    disabled = CountryProgramFactory(country_office=office, enabled=False)
    foreign = CountryProgramFactory()
    client.force_login(user)
    with (
        user_grant_permissions(user, "workspaces.change_countryprogram", office),
        user_grant_permissions(user, "workspaces.change_countryprogram", country_program),
    ):
        client.post(reverse("workspace:select_tenant"), {"tenant": office.pk})
        for target in (unassigned, disabled, foreign):
            url = reverse("workspace:workspaces_countryprogram_setup_wizard", args=[target.pk])
            assert client.get(url).status_code == 404
            assert f"programme_setup:{target.pk}" not in client.session


def test_read_only_user_cannot_submit_a_stale_programme_form(user: User, client, country_program) -> None:
    client.force_login(user)
    with user_grant_permissions(user, "workspaces.view_countryprogram", country_program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
        response = client.post(country_program.get_change_url(), {"_program_type": "social"})

    assert response.status_code == 403


def test_export_import_template_downloads_workbook_matching_the_program(user: User, client, country_program) -> None:
    program = country_program
    url = reverse("workspace:workspaces_countryprogram_export_import_template", args=[program.pk])
    client.force_login(user)

    with user_grant_permissions(user, "country_workspace.export_import_template", program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": program.country_office.pk})
        response = client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == XLSX_CONTENT_TYPE
    assert response["Content-Disposition"].startswith("attachment; filename=")
    assert response["Content-Disposition"].endswith('_import_template.xlsx"')
    workbook = load_workbook(BytesIO(b"".join(response.streaming_content)))
    assert [ws.title for ws in workbook.worksheets if ws.title != "Choices"] == ["Households", "Individuals"]


@pytest.mark.parametrize("missing", ["household_checker", "individual_checker"])
def test_export_import_template_needs_both_checkers_of_a_master_detail_program(
    user: User, client, country_program, missing: str
) -> None:
    program = country_program
    setattr(program, missing, None)
    program.save(update_fields=[missing])
    export_url = reverse("workspace:workspaces_countryprogram_export_import_template", args=[program.pk])
    change_url = reverse("workspace:workspaces_countryprogram_change", args=[program.pk])
    client.force_login(user)

    with user_grant_permissions(
        user, ["workspaces.change_countryprogram", "country_workspace.export_import_template"], program
    ):
        client.post(reverse("workspace:select_tenant"), data={"tenant": program.country_office.pk})
        page = client.get(change_url)
        response = client.get(export_url)

    assert export_url not in page.content.decode()
    assert response.status_code == 302
    assert response.url == change_url


@pytest.mark.parametrize("permission_granted", [True, False], ids=["with_permission", "without_permission"])
def test_export_import_template_button_needs_the_dedicated_permission(
    user: User, client, country_program, permission_granted: bool
) -> None:
    export_url = reverse("workspace:workspaces_countryprogram_export_import_template", args=[country_program.pk])
    permissions = ["workspaces.change_countryprogram"]
    if permission_granted:
        permissions.append("country_workspace.export_import_template")
    client.force_login(user)

    with user_grant_permissions(user, permissions, country_program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
        response = client.get(reverse("workspace:workspaces_countryprogram_change", args=[country_program.pk]))

    assert response.status_code == 200
    assert (export_url in response.content.decode()) is permission_granted


@pytest.mark.parametrize(
    "case",
    [
        ("workspace:workspaces_countryprogram_household_columns", "country_program"),
        ("workspace:workspaces_countryprogram_individual_columns", "country_program"),
        ("workspace:workspaces_countryprogram_household_defaults", "country_program"),
        ("workspace:workspaces_countryprogram_individual_defaults", "country_program"),
    ],
    ids=["hh_columns", "ind_columns", "hh_defaults", "ind_defaults"],
)
def test_columns_and_defaults_permissions(user: User, client, request: pytest.FixtureRequest, case) -> None:
    url_name, fixture_name = case
    program = request.getfixturevalue(fixture_name)
    url = reverse(url_name, args=[program.pk])

    client.force_login(user)
    client.post(reverse("workspace:select_tenant"), data={"tenant": program.country_office.pk})
    assert client.get(url).status_code == 403

    with user_grant_permissions(user, "workspaces.change_countryprogram", program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": program.country_office.pk})
        assert client.get(url).status_code == 200


@pytest.mark.parametrize(
    "case",
    [
        ("household_group", "household_columns", "household_defaults", "household_alien_fields_to_ignore"),
        ("individual_group", "individual_columns", "individual_defaults", "individual_alien_fields_to_ignore"),
    ],
    ids=["household", "individual"],
)
def test_group_choice_buttons(country_program_admin_instance: CountryProgramAdmin, mocker: MockerFixture, case) -> None:
    group_method, columns_method, defaults_method, ignore_method = case
    button = mocker.MagicMock()

    getattr(CountryProgramAdmin, group_method).func(country_program_admin_instance, button)

    assert button.choices == [
        getattr(country_program_admin_instance, columns_method),
        getattr(country_program_admin_instance, defaults_method),
        getattr(country_program_admin_instance, ignore_method),
    ]


def test_update_dedup_settings_permissions(
    user: User,
    client,
    country_program,
    mock_dedup_settings_policy,
    mocker: MockerFixture,
) -> None:
    url = reverse("workspace:workspaces_countryprogram_update_dedup_settings", args=[country_program.pk])

    mock_dedup_settings_policy()
    mocker.patch.object(CountryProgramAdmin, "_get_dedup_settings", return_value={})
    client.force_login(user)

    client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
    assert client.get(url).status_code == 403

    with user_grant_permissions(user, "workspaces.change_countryprogram", country_program):
        client.post(reverse("workspace:select_tenant"), data={"tenant": country_program.country_office.pk})
        assert client.get(url).status_code == 200
