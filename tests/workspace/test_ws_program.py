import json
from typing import TYPE_CHECKING

import pytest
from django import forms
from django.urls import reverse
from django.conf import LazySettings
from strategy_field.utils import fqn

from testutils.factories import AsyncJobFactory, DataCheckerFactory, RdpFactory
from testutils.utils import select_office

from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.datasources.rdi import import_from_rdi
from country_workspace.models import Rdp
from country_workspace.state import state

if TYPE_CHECKING:
    from django_webtest import DjangoTestApp
    from django_webtest.pytest_plugin import MixinWithInstanceVariables
    from responses import RequestsMock

    from country_workspace.workspaces.models import CountryHousehold, CountryProgram


pytestmark = [pytest.mark.admin, pytest.mark.smoke, pytest.mark.django_db]


@pytest.fixture
def office():
    from testutils.factories import OfficeFactory

    co = OfficeFactory()
    state.tenant = co
    return co


@pytest.fixture
def program(office):
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        country_office=office,
        household_checker=DataCheckerFactory(fields=[("consent", forms.CharField)]),
        individual_checker=DataCheckerFactory(fields=["gender", "national_passport_document_number"]),
        household_columns="__str__\nid\nxx",
        individual_columns="__str__\nid\nxx",
    )


@pytest.fixture
def household(program):
    from testutils.factories import CountryHouseholdFactory

    return CountryHouseholdFactory(batch__program=program, batch__country_office=program.country_office)


@pytest.fixture
def app(
    django_app_factory: "MixinWithInstanceVariables",
    mocked_responses: "RequestsMock",
    settings: LazySettings,
) -> "DjangoTestApp":
    from testutils.factories import SuperUserFactory

    django_app = django_app_factory(csrf_checks=False)
    admin_user = SuperUserFactory(username="superuser")
    django_app.set_user(admin_user)
    django_app._user = admin_user
    return django_app


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("household_checker", ""),
        ("individual_checker", ""),
        ("beneficiary_validator", fqn(FullHouseholdValidator)),
    ],
)
def test_unfinished_rdp_blocks_entire_programme_edit(app, program, field, value):
    form_version = program.version
    with select_office(app, program.country_office, program):
        form = app.get(program.get_change_url()).forms["countryprogram_form"]
        form[field] = value
        form["alien_validation_enabled"] = False
        form["serializer"] = ""
        RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
        response = form.submit()

    assert "unfinished RDP" in response.text
    program.refresh_from_db()
    assert program.alien_validation_enabled
    assert program.serializer_id is not None
    assert program.version == form_version


@pytest.mark.parametrize("social", [False, True])
def test_unfinished_rdp_allows_serializer_and_alien_validation_changes(app, program, social):
    program.is_social_worker_program = social
    program.save(update_fields=["is_social_worker_program"])
    with select_office(app, program.country_office, program):
        RdpFactory(program=program)
        form = app.get(program.get_change_url()).forms["countryprogram_form"]
        form["alien_validation_enabled"] = False
        form["serializer"] = ""
        assert form.submit().status_code == 302

    program.refresh_from_db()
    assert not program.alien_validation_enabled
    assert program.serializer_id is None


@pytest.mark.parametrize("social", [False, True])
def test_programme_form_rejects_a_change_of_programme_type(app, program, social):
    program.is_social_worker_program = social
    program.save(update_fields=["is_social_worker_program"])
    with select_office(app, program.country_office, program):
        form = app.get(program.get_change_url()).forms["countryprogram_form"]
        form["serializer"] = ""
        program.is_social_worker_program = not social
        program.household_checker = program.individual_checker = None
        program.save()
        response = form.submit().follow()

    assert "programme type is missing or has changed" in response.text
    assert response.forms["countryprogram_form"]["_program_type"].value == ("household" if social else "social")
    program.refresh_from_db()
    assert program.individual_checker_id is None
    assert program.serializer_id is not None


def test_programme_form_rejects_missing_programme_type(app, program):
    with select_office(app, program.country_office, program):
        response = app.post(program.get_change_url(), {"household_checker": "", "serializer": ""}).follow()

    assert "programme type is missing or has changed" in response.text
    program.refresh_from_db()
    assert program.household_checker_id is not None


def test_stale_programme_form_cannot_restore_previous_checker(app, program) -> None:
    with select_office(app, program.country_office, program):
        form = app.get(program.get_change_url()).forms["countryprogram_form"]
        program.individual_checker = DataCheckerFactory()
        program.save(update_fields=["individual_checker", "version"])
        form["serializer"] = ""
        response = form.submit().follow()

    assert "This form is out of date" in response.text
    assert response.forms["countryprogram_form"]["individual_checker"].value == str(program.individual_checker_id)
    program.refresh_from_db()
    assert program.serializer_id is not None


@pytest.mark.parametrize(
    ("action", "form_id"),
    [("household_columns", "configure-columns"), ("household_defaults", "set-defaults-form")],
)
def test_stale_settings_form_cannot_overwrite_new_values(app, program, action: str, form_id: str) -> None:
    url = reverse(f"workspace:workspaces_countryprogram_{action}", args=[program.pk])
    with select_office(app, program.country_office, program):
        old = app.get(url).forms[form_id]
        current = app.get(url).forms[form_id]
        if action == "household_columns":
            current["columns"] = ["name"]
        else:
            current["fields"] = True
            current["consent"] = "yes"
        current.submit()
        response = old.submit().follow()

    assert "This form is out of date" in response.text
    program.refresh_from_db()
    if action == "household_columns":
        assert program.household_columns == "name"
    else:
        assert program.system_fields["default_fields"]["household"] == {"consent": "yes"}


def test_unfinished_rdp_allows_alien_fields_and_columns(app, program):
    RdpFactory(program=program)
    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])
        app.post(url, {"new_columns": ["source"]})
        url = reverse("workspace:workspaces_countryprogram_household_columns", args=[program.pk])
        app.post(url, {"columns": ["id", "name"], "_program_version": program.version})

    program.refresh_from_db()
    assert program.hh_alien_columns_to_ignore == "source"
    assert program.household_columns == "id\nname"


def test_pending_job_blocks_alien_validation_and_ignored_fields(app, program):
    with select_office(app, program.country_office, program):
        form = app.get(program.get_change_url()).forms["countryprogram_form"]
        form["alien_validation_enabled"] = False
        AsyncJobFactory(program=program, action=fqn(import_from_rdi), curr_async_result_id="queued")
        assert "conflicting background job" in form.submit().text
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])
        assert "conflicting background job" in app.post(url, {"new_columns": ["source"]}).follow().text

    program.refresh_from_db()
    assert program.alien_validation_enabled
    assert program.hh_alien_columns_to_ignore is None


@pytest.mark.parametrize(("before", "after"), [(0, False), (1, True), (False, 0), (True, 1)])
def test_set_defaults_preserves_json_types(app, program, before, after) -> None:
    program.individual_checker = DataCheckerFactory(fields=[("bank_data", forms.JSONField)])
    program.system_fields = {"default_fields": {"individual": {"bank_data": {"verified": before}}}}
    program.save()
    url = reverse("workspace:workspaces_countryprogram_individual_defaults", args=[program.pk])
    with select_office(app, program.country_office, program):
        form = app.get(url).forms["set-defaults-form"]
        form["bank_data"] = json.dumps({"verified": after})
        assert form.submit().status_code == 302

    program.refresh_from_db()
    saved = program.system_fields["default_fields"]["individual"]["bank_data"]["verified"]
    assert type(saved) is type(after)
    assert saved == after


def test_set_defaults_ignores_json_key_order(app, program) -> None:
    program.household_checker = DataCheckerFactory(fields=[("data", forms.JSONField)])
    program.system_fields = {"default_fields": {"household": {"data": {"a": 1, "b": True}}}}
    program.save()
    version = program.version
    url = reverse("workspace:workspaces_countryprogram_household_defaults", args=[program.pk])
    with select_office(app, program.country_office, program):
        form = app.get(url).forms["set-defaults-form"]
        form["data"] = '{"b": true, "a": 1}'
        assert form.submit().status_code == 302

    program.refresh_from_db()
    assert program.version == version


def test_defaults_recheck_import_and_preserve_other_settings(app, program):
    program.system_fields = {"other": 1, "default_fields": {"individual": {"gender": "F"}}}
    program.save(update_fields=["system_fields"])
    url = reverse("workspace:workspaces_countryprogram_household_defaults", args=[program.pk])
    with select_office(app, program.country_office, program):
        form = app.get(url).forms["set-defaults-form"]
        form["fields"] = True
        form["consent"] = "yes"
        job = AsyncJobFactory(program=program, action=fqn(import_from_rdi), curr_async_result_id="queued")
        assert "conflicting background job" in form.submit().follow().text
        program.refresh_from_db()
        assert "household" not in program.system_fields["default_fields"]

        job.delete()
        RdpFactory(program=program)
        assert form.submit().status_code == 302

    program.refresh_from_db()
    assert program.system_fields == {
        "other": 1,
        "default_fields": {"individual": {"gender": "F"}, "household": {"consent": "yes"}},
    }


@pytest.mark.parametrize(
    ("master_detail", "should_be_visible"),
    [
        (True, True),
        (False, False),
    ],
    ids=["visible", "hidden"],
)
def test_configure_hh_columns(app, household: "CountryHousehold", master_detail: bool, should_be_visible: bool):
    program: "CountryProgram" = household.program
    program.is_social_worker_program = not master_detail
    program.save(update_fields=["is_social_worker_program"])

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        doc = res.pyquery

        # Menu rendered by @choice household_group
        menu_el = doc("details[name='household_group']")

        if should_be_visible:
            # 1) Menu must be present when master_detail=True
            assert menu_el, "household_group choice menu must be rendered when master_detail=True"

            options = list(menu_el.find(".choice-menu-list a").items())
            assert options, "household_group menu must have items"

            # 2) The menu button must display group_label
            assert menu_el.find("summary").text().strip() == program.beneficiary_group.group_label

            # 3) Collect links of all items
            option_values: set[str] = set()
            for opt in options:
                value = opt.attr("href")
                if value:
                    option_values.add(value)

            # 4) Ensure options contain links to *_columns and *_defaults views
            assert reverse("workspace:workspaces_countryprogram_household_columns", args=[program.pk]) in option_values
            assert reverse("workspace:workspaces_countryprogram_household_defaults", args=[program.pk]) in option_values

            # 5) Configure columns via household_columns view
            url = reverse("workspace:workspaces_countryprogram_household_columns", args=[program.pk])
            res = app.get(url)
            form = res.forms["configure-columns"]
            form["columns"] = ["name", "flex_fields__consent"]
            form.submit().follow()

            program.refresh_from_db()
            assert program.household_columns == "name\nflex_fields__consent"

            # 6) Verify household changelist rendering
            hh_list = reverse("workspace:workspaces_countryhousehold_changelist")
            res = app.get(hh_list)
            # Internal field name must not be visible
            assert not res.pyquery("div.text a:contains('flex_fields__consent')")
            # Human-readable label from checker must be visible
            assert res.pyquery("div.text a:contains('Consent')")
        else:
            # When master_detail=False, the menu must not be rendered
            assert not menu_el, "household_group choice menu must NOT be rendered when master_detail=False"


def test_configure_ind_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        doc = res.pyquery

        # Menu rendered by @choice individual_group
        menu_el = doc("details[name='individual_group']")
        assert menu_el, "individual_group choice menu must be rendered"

        options = list(menu_el.find(".choice-menu-list a").items())
        assert options, "individual_group menu must have items"

        # 1) The menu button must display member_label
        assert menu_el.find("summary").text().strip() == program.beneficiary_group.member_label

        # 2) Collect links of all items
        option_values: set[str] = set()
        for opt in options:
            value = opt.attr("href")
            if value:
                option_values.add(value)

        # 3) Ensure options contain links to *_columns and *_defaults views
        assert reverse("workspace:workspaces_countryprogram_individual_columns", args=[program.pk]) in option_values
        assert reverse("workspace:workspaces_countryprogram_individual_defaults", args=[program.pk]) in option_values

        # 4) Configure columns via individual_columns view
        url = reverse("workspace:workspaces_countryprogram_individual_columns", args=[program.pk])
        res = app.get(url)
        form = res.forms["configure-columns"]
        form["columns"] = ["name", "flex_fields__gender", "flex_fields__national_passport_document_number"]
        form.submit().follow()

        program.refresh_from_db()
        lines = program.individual_columns.splitlines()
        assert len(lines) == 3
        assert set(lines) == {
            "name",
            "flex_fields__gender",
            "flex_fields__national_passport_document_number",
        }

        # 5) Individual changelist must display configured columns
        ind_list = reverse("workspace:workspaces_countryindividual_changelist")
        res = app.get(ind_list)
        assert "gender" in res.text
        assert "national_passport_document_number" in res.text


def test_household_alien_fields_to_ignore_in_choice_dropdown(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        doc = res.pyquery

        menu_el = doc("details[name='household_group']")
        assert menu_el

        option_values = {a.attr("href") for a in menu_el.find(".choice-menu-list a").items()}
        expected_url = reverse(
            "workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk]
        )
        assert expected_url in option_values


def test_individual_alien_fields_to_ignore_in_choice_dropdown(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        doc = res.pyquery

        menu_el = doc("details[name='individual_group']")
        assert menu_el

        option_values = {a.attr("href") for a in menu_el.find(".choice-menu-list a").items()}
        expected_url = reverse(
            "workspace:workspaces_countryprogram_individual_alien_fields_to_ignore", args=[program.pk]
        )
        assert expected_url in option_values


def test_configure_household_alien_fields_to_ignore_add_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.hh_alien_columns_to_ignore = None
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])
        res = app.get(url)
        assert res.status_code == 200

        res = app.post(url, {"new_columns": ["alien_field_1", "alien_field_2"]})
        assert res.status_code == 302

        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore is not None
        columns = program.hh_alien_columns_to_ignore.splitlines()
        assert set(columns) == {"alien_field_1", "alien_field_2"}


def test_configure_household_alien_fields_to_ignore_remove_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.hh_alien_columns_to_ignore = "existing_field_1\nexisting_field_2\nexisting_field_3"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])
        res = app.get(url)
        assert res.status_code == 200

        res = app.post(url, {"remove_columns": ["existing_field_2"]})
        assert res.status_code == 302

        program.refresh_from_db()
        columns = program.hh_alien_columns_to_ignore.splitlines()
        assert set(columns) == {"existing_field_1", "existing_field_3"}


def test_configure_household_alien_fields_to_ignore_add_and_remove(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.hh_alien_columns_to_ignore = "keep_this\nremove_this"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])

        res = app.post(
            url,
            {
                "remove_columns": ["remove_this"],
                "new_columns": ["new_field"],
            },
        )
        assert res.status_code == 302

        program.refresh_from_db()
        columns = program.hh_alien_columns_to_ignore.splitlines()
        assert set(columns) == {"keep_this", "new_field"}


def test_configure_individual_alien_fields_to_ignore_add_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.ind_alien_columns_to_ignore = None
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_individual_alien_fields_to_ignore", args=[program.pk])
        res = app.get(url)
        assert res.status_code == 200

        res = app.post(url, {"new_columns": ["ind_alien_1", "ind_alien_2"]})
        assert res.status_code == 302

        program.refresh_from_db()
        assert program.ind_alien_columns_to_ignore is not None
        columns = program.ind_alien_columns_to_ignore.splitlines()
        assert set(columns) == {"ind_alien_1", "ind_alien_2"}


def test_configure_individual_alien_fields_to_ignore_remove_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.ind_alien_columns_to_ignore = "ind_existing_1\nind_existing_2\nind_existing_3"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_individual_alien_fields_to_ignore", args=[program.pk])

        res = app.post(url, {"remove_columns": ["ind_existing_1", "ind_existing_3"]})
        assert res.status_code == 302

        program.refresh_from_db()
        columns = program.ind_alien_columns_to_ignore.splitlines()
        assert columns == ["ind_existing_2"]


def test_configure_individual_alien_fields_to_ignore_add_and_remove(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.ind_alien_columns_to_ignore = "keep_ind\nremove_ind"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_individual_alien_fields_to_ignore", args=[program.pk])

        res = app.post(
            url,
            {
                "remove_columns": ["remove_ind"],
                "new_columns": ["new_ind_field"],
            },
        )
        assert res.status_code == 302

        program.refresh_from_db()
        columns = program.ind_alien_columns_to_ignore.splitlines()
        assert set(columns) == {"keep_ind", "new_ind_field"}


def test_configure_alien_fields_removes_all_columns(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.hh_alien_columns_to_ignore = "only_field"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])

        res = app.post(url, {"remove_columns": ["only_field"]})
        assert res.status_code == 302

        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore is None


def test_configure_alien_fields_no_duplicates(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.hh_alien_columns_to_ignore = "existing_field"
    program.save()

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_household_alien_fields_to_ignore", args=[program.pk])

        res = app.post(url, {"new_columns": ["existing_field", "new_field"]})
        assert res.status_code == 302

        program.refresh_from_db()
        columns = program.hh_alien_columns_to_ignore.splitlines()
        assert len(columns) == 2
        assert set(columns) == {"existing_field", "new_field"}


def test_household_alien_fields_not_visible_when_master_detail_false(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program
    program.is_social_worker_program = True
    program.save(update_fields=["is_social_worker_program"])

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        doc = res.pyquery

        menu_el = doc("details[name='household_group']")
        assert not menu_el


def test_user_menu_links_office_and_programme_admin(app, household: "CountryHousehold"):
    program: "CountryProgram" = household.program

    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())

    links = {a.text.strip(): a.attrib["href"] for a in res.pyquery("#user-menu .user-menu-list a")}
    assert links["Office in Admin"] == reverse(
        "admin:country_workspace_office_change", args=[program.country_office.pk]
    )
    assert links["Programme in Admin"] == reverse("admin:country_workspace_program_change", args=[program.pk])


@pytest.mark.parametrize("view", ["household_columns", "household_alien_fields_to_ignore", "household_defaults"])
def test_program_action_pages_have_no_header_actions(app, household: "CountryHousehold", view: str):
    program: "CountryProgram" = household.program

    with select_office(app, program.country_office, program):
        res = app.get(reverse(f"workspace:workspaces_countryprogram_{view}", args=[program.pk]))

    assert res.status_code == 200
    assert not res.pyquery(".title-actions .object-tools")
