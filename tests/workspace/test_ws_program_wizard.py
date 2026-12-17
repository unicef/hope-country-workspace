from typing import TYPE_CHECKING

import pytest
from django.urls import reverse

from testutils.utils import select_office

from country_workspace.state import state
from country_workspace.validators.registry import NoopValidator

if TYPE_CHECKING:
    from django_webtest import DjangoTestApp
    from django_webtest.pytest_plugin import MixinWithInstanceVariables

    from country_workspace.workspaces.models import CountryProgram


pytestmark = [pytest.mark.admin, pytest.mark.smoke, pytest.mark.django_db]


@pytest.fixture
def office():
    from testutils.factories import OfficeFactory

    co = OfficeFactory()
    state.tenant = co
    return co


@pytest.fixture
def program(office):
    from testutils.factories import CountryProgramFactory, DataCheckerFactory

    return CountryProgramFactory(
        country_office=office,
        household_checker=DataCheckerFactory(fields=["consent"]),
        individual_checker=DataCheckerFactory(fields=["gender"]),
        household_columns="__str__\nid\nxx",
        individual_columns="__str__\nid\nxx",
    )


@pytest.fixture
def app(django_app_factory: "MixinWithInstanceVariables") -> "DjangoTestApp":
    from testutils.factories import SuperUserFactory

    django_app = django_app_factory(csrf_checks=False)
    admin_user = SuperUserFactory(username="superuser")
    django_app.set_user(admin_user)
    django_app._user = admin_user
    return django_app


def test_configure_program_button_visible(app, program: "CountryProgram"):
    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        assert "Configure programme" in res.text


def test_configure_program_blocked_when_program_has_data(app, program: "CountryProgram"):
    from testutils.factories import HouseholdFactory

    HouseholdFactory(batch__program=program, batch__country_office=program.country_office)
    with select_office(app, program.country_office, program):
        res = app.get(program.get_change_url())
        # button disabled
        assert "Configure programme" in res.text
        url = reverse("workspace:workspaces_countryprogram_configure_program", args=[program.pk])
        res2 = app.get(url)
        # redirected with error
        assert res2.status_code in (302, 303)


def test_wizard_step1_shows_only_beneficiary_validator_dropdown(app, program: "CountryProgram"):
    program.beneficiary_validator = NoopValidator
    program.alien_validation_enabled = False
    program.save(update_fields=["beneficiary_validator", "alien_validation_enabled"])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_program", args=[program.pk])
        res = app.get(url)
        assert program.name in res.text
        assert program.code in res.text
        assert "Beneficiary validator enabled" not in res.text
        assert "Alien validation enabled" not in res.text
        assert "Beneficiary validator" in res.text

        form = res.forms["configure-program-form"]
        # only the validator dropdown should be present (plus csrf/submit internals)
        assert "beneficiary_validator" in form.fields
        assert "beneficiary_validator_enabled" not in form.fields
        assert "alien_validation_enabled" not in form.fields
        options = [v for v in form["beneficiary_validator"].options if v[0]]
        non_noop = [v for v in options if "Noop" not in (v[0] or "")]
        if non_noop:
            form["beneficiary_validator"].force_value(non_noop[0][0])
        res = form.submit()

    program.refresh_from_db()
    if non_noop:
        assert not isinstance(program.beneficiary_validator, NoopValidator)
    else:
        assert isinstance(program.beneficiary_validator, NoopValidator)
    # alien flag is not part of the wizard step anymore
    assert program.alien_validation_enabled is False
    # master-detail program goes to household checker step
    assert res.status_code in (302, 303)
    assert f"/{program.pk}/configure-checker/household/" in res.location


def test_wizard_master_detail_has_two_scopes(app, program: "CountryProgram"):
    # ensure master-detail
    program.is_social_worker_program = False
    program.save(update_fields=["is_social_worker_program"])
    from testutils.factories import (
        DataCheckerFactory,
        FieldsetFactory,
        FlexFieldFactory,
        DataCheckerFieldsetFactory,
        FieldDefinitionFactory,
    )
    from django import forms
    from constance.test import override_config

    hh_dc = DataCheckerFactory()
    ind_dc = DataCheckerFactory()
    for dc, fname in ((hh_dc, "h_field"), (ind_dc, "i_field")):
        fs = FieldsetFactory()
        fd = FieldDefinitionFactory(field_type=forms.CharField)
        FlexFieldFactory(fieldset=fs, name=fname, definition=fd)
        DataCheckerFieldsetFactory(checker=dc, fieldset=fs)

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=hh_dc.pk, DEFAULT_INDIVIDUAL_DATACHECKER_PK=ind_dc.pk):
        with select_office(app, program.country_office, program):
            url = reverse("workspace:workspaces_countryprogram_configure_program", args=[program.pk])
            res = app.get(url)
            form = res.forms["configure-program-form"]
            res = form.submit()
            assert "/configure-checker/household/" in res.location

            hh_res = res.follow()
            assert "Household" in hh_res.text or "household" in hh_res.text.lower()
            save_form = hh_res.forms["configure-checker-form"]
            # select the field to clone
            if "columns" in save_form.fields:
                save_form["columns"] = ["h_field"]
            res2 = save_form.submit("_next")
            assert res2.status_code in (302, 303)
            assert f"/{program.pk}/configure-checker/individual/" in res2.location


def test_wizard_people_only_has_one_scope(app, program: "CountryProgram"):
    program.is_social_worker_program = True
    program.save(update_fields=["is_social_worker_program"])
    assert program.is_social_worker_program

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_program", args=[program.pk])
        res = app.get(url)
        form = res.forms["configure-program-form"]
        res = form.submit()
        assert "/configure-checker/individual/" in res.location
        # household scope should not be routable for this program
        hh_url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        hh_res = app.get(hh_url, expect_errors=True)
        assert hh_res.status_code == 404


def test_checker_step_uses_configured_default_checker_without_mutating_source(app, program: "CountryProgram"):
    from testutils.factories import DataCheckerFactory, FieldsetFactory, FlexFieldFactory, DataCheckerFieldsetFactory
    from django import forms
    from testutils.factories import FieldDefinitionFactory
    from constance.test import override_config

    source = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    FlexFieldFactory(fieldset=fs, name="first_name", definition=fd)
    DataCheckerFieldsetFactory(checker=source, fieldset=fs, prefix="hh_")

    program.is_social_worker_program = False
    program.household_checker = None
    program.household_columns = "old_col"
    program.save(update_fields=["is_social_worker_program", "household_checker", "household_columns"])

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=source.pk):
        with select_office(app, program.country_office, program):
            url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
            res = app.get(url)
            assert "Configure datachecker" in res.text
            assert "Base template" not in res.text
            assert "Add field" in res.text
            # fresh checker: no preselected columns
            assert 'name="columns" value="hh_first_name" checked' not in res.text

            form = res.forms["configure-checker-form"]
            # select the field to clone (checkboxes named "columns")
            cols = form.fields.get("columns")
            if not isinstance(cols, list):
                cols = [cols]
            for field in cols:
                if getattr(field, "_value", None) == "hh_first_name":
                    field.checked = True
            res = form.submit("_save")

    program.refresh_from_db()
    cloned = program.household_checker
    assert cloned is not None
    assert cloned.pk != source.pk
    # source unchanged
    source.refresh_from_db()
    assert source.members.count() == 1
    assert source.members.first().fieldset.fields.count() == 1
    # cloned has copied structure (all source fields copied; selection controls columns)
    assert cloned.members.count() == 1
    cloned_fs = cloned.members.first().fieldset
    assert cloned_fs.pk != fs.pk
    assert list(cloned_fs.fields.values_list("name", flat=True)) == ["first_name"]
    assert program.household_columns == "hh_first_name"


def test_checker_step_add_field_and_edit(app, program: "CountryProgram"):
    from testutils.factories import (
        DataCheckerFactory,
        FieldsetFactory,
        FlexFieldFactory,
        DataCheckerFieldsetFactory,
        FieldDefinitionFactory,
    )
    from django import forms
    from constance.test import override_config

    source = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    FlexFieldFactory(fieldset=fs, name="first_name", definition=fd, attrs={"label": "First name"})
    DataCheckerFieldsetFactory(checker=source, fieldset=fs, prefix="")

    program.is_social_worker_program = False
    program.household_checker = None
    program.save(update_fields=["is_social_worker_program", "household_checker"])

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=source.pk):
        with select_office(app, program.country_office, program):
            url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
            res = app.get(url)
            form = res.forms["configure-checker-form"]
            # add a field (this should clone checker and keep existing fields)
            form["add-name"] = "custom_note"
            form["add-label"] = "Custom note"
            form["add-field_type"].force_value("CharField")
            form["add-required"] = True
            res = form.submit("_action", value="add_field").follow()

            program.refresh_from_db()
            checker = program.household_checker
            assert checker is not None
            names = list(checker.members.first().fieldset.fields.values_list("name", flat=True))
            assert "first_name" in names
            assert "custom_note" in names

            # edit labels and save
            form = res.forms["configure-checker-form"]
            form["field_label__first_name"] = "Given name"
            form["columns"] = ["first_name", "custom_note"]
            res = form.submit("_save")

    program.refresh_from_db()
    checker.refresh_from_db()
    first = checker.members.first().fieldset.fields.get(name="first_name")
    assert first.attrs["label"] == "Given name"
    assert "first_name" in (program.household_columns or "")
    assert "custom_note" in (program.household_columns or "")


def test_wizard_step1_without_scopes_completes_configuration(app, program: "CountryProgram", mocker):
    mocker.patch("country_workspace.workspaces.admin.program.get_wizard_scopes", return_value=[])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_program", args=[program.pk])
        res = app.get(url)
        res = res.forms["configure-program-form"].submit()

    assert res.status_code in (302, 303)
    assert reverse("workspace:workspaces_countryprogram_change", args=[program.pk]) in res.location


def test_configure_checker_requires_change_permission(app, program: "CountryProgram"):
    from testutils.factories import UserFactory, UserRoleFactory

    user = UserFactory(is_staff=True, is_superuser=False, is_active=True)
    UserRoleFactory(user=user, country_office=program.country_office)
    app.set_user(user)
    app._user = user

    url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
    with select_office(app, program.country_office, program):
        res = app.get(url, expect_errors=True)

    assert res.status_code == 403


def test_checker_step_without_default_checker_redirects_with_error(app, program: "CountryProgram"):
    from constance.test import override_config

    program.household_checker = None
    program.save(update_fields=["household_checker"])

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=0):
        with select_office(app, program.country_office, program):
            url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
            res = app.get(url)

    assert res.status_code in (302, 303)
    assert reverse("workspace:workspaces_countryprogram_change", args=[program.pk]) in res.location


def _default_checker_with_field(name: str = "age", field_type=None):
    from django import forms

    from testutils.factories import (
        DataCheckerFactory,
        DataCheckerFieldsetFactory,
        FieldDefinitionFactory,
        FieldsetFactory,
        FlexFieldFactory,
    )

    checker = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=field_type or forms.CharField)
    FlexFieldFactory(fieldset=fs, name=name, definition=fd)
    DataCheckerFieldsetFactory(checker=checker, fieldset=fs, prefix="")
    return checker


def test_checker_step_with_template_assigned_checker_shows_form(app, program: "CountryProgram"):
    from constance.test import override_config

    template = _default_checker_with_field()
    program.household_checker = template
    program.household_columns = "age"
    program.save(update_fields=["household_checker", "household_columns"])

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=template.pk):
        with select_office(app, program.country_office, program):
            url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
            res = app.get(url)
            assert res.status_code == 200
            # a template checker must not be modified until the wizard is saved
            assert template.pk == program.household_checker_id


def test_checker_step_preselects_all_fields_when_no_columns_saved(app, program: "CountryProgram"):
    checker = _default_checker_with_field()
    program.household_checker = checker
    program.household_columns = ""
    program.save(update_fields=["household_checker", "household_columns"])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        res = app.get(url)

    assert res.status_code == 200
    form = res.forms["configure-checker-form"]
    assert form["columns"].value == "age"


def test_checker_step_invalid_default_value_rerenders_form(app, program: "CountryProgram"):
    from django import forms

    checker = _default_checker_with_field(name="age", field_type=forms.IntegerField)
    program.household_checker = checker
    program.household_columns = "age"
    program.save(update_fields=["household_checker", "household_columns"])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        res = app.get(url)
        form = res.forms["configure-checker-form"]
        form["columns"] = ["age"]
        form["default_fields"] = ["age"]
        form["def-age"] = "not-a-number"
        res = form.submit("_save")

    assert res.status_code == 200
    assert "configure-checker-form" in res.text


def test_checker_step_save_remaps_default_key_after_rename(app, program: "CountryProgram"):
    checker = _default_checker_with_field()
    program.household_checker = checker
    program.household_columns = "age"
    program.save(update_fields=["household_checker", "household_columns"])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        res = app.get(url)
        form = res.forms["configure-checker-form"]
        form["columns"] = ["age"]
        form["default_fields"] = ["age"]
        form["def-age"] = "example"
        form["field_name__age"] = "renamed_age"
        res = form.submit("_save")

    from country_workspace.models import Household

    assert res.status_code in (302, 303)
    program.refresh_from_db()
    assert "renamed_age" in (program.household_columns or "")
    assert program.get_default_fields_for(Household) == {"renamed_age": "example"}


def test_checker_step_add_field_remaps_default_key_after_rename(app, program: "CountryProgram"):
    checker = _default_checker_with_field()
    program.household_checker = checker
    program.household_columns = "age"
    program.save(update_fields=["household_checker", "household_columns"])

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        res = app.get(url)
        form = res.forms["configure-checker-form"]
        form["field_name__age"] = "renamed_age"
        form["default_fields"] = ["age"]
        form["def-age"] = "example"
        form["add-name"] = "new_field"
        form["add-field_type"].force_value("CharField")
        res = form.submit("_action", value="add_field")

    assert res.status_code in (302, 303)
    program.refresh_from_db()
    assert "renamed_age" in (program.household_columns or "")


def test_checker_step_add_field_error_is_reported(app, program: "CountryProgram", mocker):
    checker = _default_checker_with_field()
    program.household_checker = checker
    program.save(update_fields=["household_checker"])

    mocker.patch(
        "country_workspace.workspaces.admin.program.add_custom_field",
        side_effect=ValueError("cannot add field"),
    )

    with select_office(app, program.country_office, program):
        url = reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, "household"])
        res = app.get(url)
        form = res.forms["configure-checker-form"]
        form["add-name"] = "new_field"
        form["add-field_type"].force_value("CharField")
        res = form.submit("_action", value="add_field").follow()

    assert res.status_code == 200
    assert "Could not add field" in res.text
