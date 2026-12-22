import pytest
from bs4 import BeautifulSoup
from constance.test.unittest import override_config
from django import forms
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.urls import reverse
from hope_flex_fields.fields import IdentityField
from testutils.factories import (
    CountryProgramFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)

from country_workspace.contrib.hope import constants
from country_workspace.workspaces.admin.program.save import prepare_review
from country_workspace.workspaces.admin.program.wizard import wizard_step

pytestmark = pytest.mark.django_db


@pytest.fixture
def session(client):
    return client.session


@pytest.fixture
def wizard_page(rf, session):
    def page(program, data=None, step="", *, url=None):
        path = url or (f"/?step={step}" if step else "/")
        request = rf.get(path) if data is None else rf.post(path, data)
        request.user = AnonymousUser()
        request.session = session
        request._messages = FallbackStorage(request)
        return wizard_step(request, {"original": program})

    return page


def _form(response):
    assert response.status_code == 200
    return BeautifulSoup(response.content, "html.parser").select_one("#programme-setup")


def _data(form):
    data = {s["name"]: s.select_one("option[selected]")["value"] for s in form.select("select")}
    data.update({c["name"]: c.get("value", "on") for c in form.select("input[checked]")})
    data["version"] = form.select_one('[name="version"]')["value"]
    return data


@pytest.mark.parametrize(("social", "step"), [(False, "household"), (True, "individual")])
def test_settings_navigation_and_stale_cancel(wizard_page, social, step):
    program = CountryProgramFactory(is_social_worker_program=social)
    form = _form(wizard_page(program))
    assert ("People DataChecker" in form.text) is social
    data = _data(form)
    del data["alien_validation_enabled"]
    assert wizard_page(program, {**data, "action": "next"}).url == f"/?step={step}"
    for action in ("cancel", "restart"):
        assert wizard_page(program, {**data, "action": action}).url == "/"
    reopened = _form(wizard_page(program))
    assert "You have unsaved changes" in reopened.text
    assert not reopened.select_one('[name="alien_validation_enabled"]').has_attr("checked")
    assert wizard_page(program, {**_data(reopened), "action": "review"}).url == "/?step=review"
    program.refresh_from_db()
    assert program.alien_validation_enabled


@pytest.mark.parametrize("change", ["checker", "type", "alien_validation"])
def test_settings_conflict_precedes_field_validation(wizard_page, session, change):
    program = CountryProgramFactory(is_social_worker_program=change == "type")
    data = _data(_form(wizard_page(program)))
    if change == "checker":
        program.individual_checker = DataCheckerFactory()
    elif change == "type":
        program.is_social_worker_program = False
    else:
        program.alien_validation_enabled = False

    page = _form(wizard_page(program, {**data, "action": "next"}))
    assert "Configuration changed on step settings." in page.text
    assert page.select_one('[value="restart"]')
    assert not page.select_one('[value="next"]')
    assert session[f"programme_setup:{program.pk}"]["version"] == data["version"]


def test_invalid_post_and_reset_are_scoped_to_the_program(wizard_page):
    program = CountryProgramFactory()
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    page = _form(wizard_page(program))
    data = _data(page)
    invalid = _form(wizard_page(program, {**data, "action": "next", "individual_checker": "bad"}))
    assert invalid.select_one(".errorlist")
    assert wizard_page(program, {**data, "action": "next", "individual_checker": standard.pk}).status_code == 302
    other = CountryProgramFactory()
    other_data = _data(_form(wizard_page(other)))
    edited = _data(_form(wizard_page(program)))
    assert edited["individual_checker"] == str(standard.pk)
    assert wizard_page(program, {"action": "restart", "version": edited["version"]}).url == "/"
    assert _data(_form(wizard_page(program)))["individual_checker"] == str(program.individual_checker_id)
    cancel = wizard_page(other, {"action": "cancel", "version": other_data["version"]})
    assert cancel.url == reverse("workspace:workspaces_countryprogram_change", args=[other.pk])
    assert _data(_form(wizard_page(other)))["version"] != other_data["version"]


def test_confirm_both_checker_changes_across_submissions(wizard_page, session):
    program = CountryProgramFactory()
    household = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    individual = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    data = _data(_form(wizard_page(program)))
    key = f"programme_setup:{program.pk}"
    session[key]["beneficiaries"] = {
        "household": {"columns": {"id": False}},
        "individual": {"clear_defaults": ["email"]},
    }
    data.update(action="next", household_checker=household.pk, individual_checker=individual.pk)
    prompted = _form(wizard_page(program, data))
    data["confirm_household_checker"] = prompted.select_one('[name="confirm_household_checker"]')["value"]
    partial = _form(wizard_page(program, data))
    assert partial.select_one('[name="confirm_household_checker"][checked]')
    assert "columns" in session[key]["beneficiaries"]["household"]
    data = _data(partial)
    data["confirm_individual_checker"] = partial.select_one('[name="confirm_individual_checker"]')["value"]
    assert wizard_page(program, {**data, "action": "next"}).url == "/?step=household"
    assert session[key]["beneficiaries"] == {
        "household": {"checker_id": household.pk},
        "individual": {"checker_id": individual.pk},
    }


def test_missing_checker_and_expired_session(wizard_page):
    program = CountryProgramFactory(individual_checker=None)
    page = _form(wizard_page(program))
    assert "No available DataChecker" in page.text
    assert not page.select_one('[value="next"]')
    data = {"version": page.select_one('[name="version"]')["value"], "action": "cancel"}
    assert wizard_page(program, data).url == reverse("workspace:workspaces_countryprogram_change", args=[program.pk])
    assert wizard_page(program, {**data, "action": "next"}).url == "/"


def test_fields_navigation_and_independent_drafts(wizard_page, session):
    hh = DataCheckerFactory(fields=[("address", forms.CharField)])
    ind = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = CountryProgramFactory(household_checker=hh, individual_checker=ind, alien_validation_enabled=False)
    key = f"programme_setup:{program.pk}"
    form = _form(wizard_page(program, step="household"))
    assert not form.select_one('[name="columns"][value="household"]')
    data = {
        "version": session[key]["version"],
        "scope": "household",
        "action": "next",
        "flex_fields__address_label": "Residence",
        "flex_fields__address_show": "on",
        "alien_fields": " code \n\n code\n  other ",
    }
    assert wizard_page(program, data, "household").url == "/?step=individual"
    individual = _form(wizard_page(program, step="individual"))
    assert individual.select_one('[name="columns"][value="household"]')
    assert not individual.select_one('[value="next"]')
    assert not individual.select_one("textarea").get_text(strip=True)
    data = {
        "version": session[key]["version"],
        "scope": "individual",
        "action": "back",
        "columns": ["id", "household"],
        "flex_fields__email_label": "email",
        "alien_fields": "different",
    }
    assert wizard_page(program, data, "individual").url == "/?step=household"
    reopened = _form(wizard_page(program, step="household"))
    assert reopened.select_one('[name="flex_fields__address_label"]')["value"] == "Residence"
    assert reopened.select_one("textarea").get_text(strip=True) == "code\nother"
    changes = prepare_review(program, session[key]).beneficiaries
    assert changes["household"].columns == ["flex_fields__address"]
    assert changes["individual"].columns == ["id", "household"]
    assert changes["individual"].alien_fields == ["different"]
    program.refresh_from_db()
    assert program.household_columns == program.individual_columns == "name\nid"


def test_people_columns_and_unavailable_steps(wizard_page, session):
    program = CountryProgramFactory(is_social_worker_program=True, individual_columns="household\nid")
    key = f"programme_setup:{program.pk}"
    assert wizard_page(program, step="household").status_code == 400
    assert wizard_page(program, step="unknown").status_code == 400
    assert key not in session
    form = _form(wizard_page(program, step="individual"))
    assert form.select_one('[name="columns"][value="household"][checked]')
    data = {"scope": "individual", "action": "back", "columns": ["id"], "version": session[key]["version"]}
    assert wizard_page(program, data, "individual").url == "/"
    assert session[key]["beneficiaries"]["individual"] == {"columns": {"household": False}}
    other = CountryProgramFactory(is_social_worker_program=True)
    form = _form(wizard_page(other, step="individual"))
    assert not form.select_one('[name="columns"][value="household"]')
    data.update(version=form.select_one('[name="version"]')["value"], columns=["household"])
    assert _form(wizard_page(other, data, "individual")).select_one(".errorlist")


def test_failed_step_and_stale_configuration_leave_draft_unchanged(wizard_page, session):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = CountryProgramFactory(individual_checker=checker)
    key = f"programme_setup:{program.pk}"
    wizard_page(program, step="individual")
    draft = session[key]
    data = {
        "scope": "individual",
        "version": draft["version"],
        "action": "review",
        "flex_fields__email_label": "Contact",
        "alien_fields": "other",
    }
    form = _form(wizard_page(program, data, "individual"))
    assert "Select at least one column" in form.text
    assert form.select_one('[name="flex_fields__email_label"]')["value"] == "Contact"
    assert form.select_one("textarea").get_text(strip=True) == "other"
    assert wizard_page(program, data, "household").status_code == 400
    assert not draft["beneficiaries"]
    checker.fieldsets.get().fields.update(attrs={"required": True})
    data["columns"] = ["name"]
    conflict = _form(wizard_page(program, data, "individual"))
    assert "Configuration changed on step individual" in conflict.text
    assert session[key]["version"] == data["version"]
    assert not session[key]["beneficiaries"]


def test_reset_only_the_conflicting_step(wizard_page, session):
    program = CountryProgramFactory()
    standard = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    data = _data(_form(wizard_page(program)))
    data.update(action="next", household_checker=standard.pk)
    del data["alien_validation_enabled"]
    wizard_page(program, data)
    key = f"programme_setup:{program.pk}"
    for scope in ("household", "individual"):
        wizard_page(program, step=scope)
        data = {"version": session[key]["version"], "scope": scope, "action": "review", "columns": ["id"]}
        wizard_page(program, data, scope)

    draft = session[key]
    prepare_review(program, draft)
    reset = {"version": draft["version"], "action": "reset_step", "scope": "household"}
    assert wizard_page(program, reset, "household").status_code == 400
    program.household_columns = "name"
    conflict = _form(wizard_page(program, step="household"))
    assert conflict.select_one('details button[value="reset_step"]')
    assert conflict.select_one('input[name="scope"]')["value"] == "household"
    assert wizard_page(program, reset, "household").url == "/?step=household"
    current = session[key]
    assert current["version"] != draft["version"]
    assert current["settings"] == {"alien_validation_enabled": False}
    assert current["beneficiaries"] == {
        "household": {"checker_id": standard.pk},
        "individual": {"columns": {"name": False}},
    }
    assert "review" not in current
    assert "household" not in current["checksums"]
    assert current["checksums"]["individual"] == draft["checksums"]["individual"]
    assert wizard_page(program, reset, "household").url == "/"
    assert prepare_review(program, current).beneficiaries["individual"].columns == ["id"]


@pytest.mark.parametrize("value", ["", "local"])
def test_checker_switch_keeps_alien_fields_conflict_until_reset(wizard_page, session, value):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="original")
    standard = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    key = f"programme_setup:{program.pk}"
    wizard_page(program, step="household")
    data = {"version": session[key]["version"], "scope": "household", "action": "back", "columns": ["name", "id"]}
    wizard_page(program, {**data, "alien_fields": value}, "household")
    settings = _data(_form(wizard_page(program)))
    program.hh_alien_columns_to_ignore = "external"
    wizard_page(program, {**settings, "household_checker": standard.pk, "action": "review"})

    with pytest.raises(ValidationError, match="household"):
        prepare_review(program, session[key])
    conflict = _form(wizard_page(program, step="household"))
    assert conflict.select_one('[value="reset_step"]')
    wizard_page(program, {**_data(conflict), "scope": "household", "action": "reset_step"}, "household")
    assert _form(wizard_page(program, step="household")).select_one("textarea").get_text(strip=True) == "external"
    assert session[key]["beneficiaries"] == {"household": {"checker_id": standard.pk}}


def test_previously_open_household_returns_to_settings_after_type_change(wizard_page, session):
    program = CountryProgramFactory()
    wizard_page(program, step="household")
    draft = session[f"programme_setup:{program.pk}"]
    program.is_social_worker_program = True
    data = {"version": draft["version"], "action": "next", "scope": "household"}
    assert wizard_page(program, data, "household").url == "/"
    assert "Configuration changed on step settings." in _form(wizard_page(program)).text
    assert session[f"programme_setup:{program.pk}"] == draft


@pytest.mark.parametrize("ignored", ["email\ncode", "email, code"])
@override_config(KOBO_FIELDS_TO_IGNORE="code", ONA_IND_FIELDS_TO_IGNORE="email")
def test_alien_warnings_and_clearing(wizard_page, session, ignored):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": True})
    program = CountryProgramFactory(
        individual_checker=checker,
        ind_alien_columns_to_ignore=ignored,
        system_fields={"default_fields": {"individual": {"email": False}}},
    )
    key = f"programme_setup:{program.pk}"
    page = _form(wizard_page(program, step="individual"))
    assert "email (Required, Default)" in page.text
    assert "Kobo" in page.text
    assert "ONA" in page.text
    data = {
        "scope": "individual",
        "version": session[key]["version"],
        "action": "review",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "alien_fields": "",
    }
    invalid = {**data, "flex_fields__email_label": "", "alien_fields": "email"}
    del invalid["flex_fields__email_required"]
    assert "email (Default)" in _form(wizard_page(program, invalid, "individual")).text
    assert wizard_page(program, data, "individual").url == "/?step=review"
    assert session[key]["beneficiaries"] == {"individual": {"alien_fields": []}}
    reopened = _form(wizard_page(program, step="individual"))
    assert "Kobo" in reopened.text
    assert "ONA" in reopened.text
    assert "email (Required, Default)" not in reopened.text
    data.update(version=session[key]["version"], alien_fields=ignored)
    assert wizard_page(program, data, "individual").url == "/?step=review"
    assert not session[key]["beneficiaries"]


@override_config(KOBO_FIELDS_TO_IGNORE="code")
def test_alien_warnings_use_the_same_lines_as_the_draft(wizard_page, session, rf):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": True})
    program = CountryProgramFactory(household_checker=checker)
    wizard_page(program, step="household")
    key = f"programme_setup:{program.pk}"
    data = {
        "version": session[key]["version"],
        "scope": "household",
        "action": "next",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "alien_fields": "email\u2028code\u2029email",
    }
    request = rf.post("/?step=household", data)
    request.session = session
    request._messages = FallbackStorage(request)
    assert wizard_step(request, {"original": program}).url == "/?step=individual"
    assert session[key]["beneficiaries"]["household"] == {"alien_fields": ["email", "code"]}
    assert list(map(str, request._messages)) == [
        "email (Required) is a DataChecker field.",
        "Constance will still exclude code from Kobo imports if removed here.",
    ]


def test_required_change_warns_once_without_editing_alien_fields(wizard_page, session, rf):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": False})
    program = CountryProgramFactory(household_checker=checker, hh_alien_columns_to_ignore="email")
    wizard_page(program, step="household")
    data = {
        "scope": "household",
        "action": "next",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "alien_fields": "email",
    }
    for expected in (["email (Required) is a DataChecker field."], []):
        data["version"] = session[f"programme_setup:{program.pk}"]["version"]
        request = rf.post("/?step=household", data)
        request.session = session
        request._messages = FallbackStorage(request)
        assert wizard_step(request, {"original": program}).url == "/?step=individual"
        assert list(map(str, request._messages)) == expected


def test_edit_defaults_keeps_table_edits_and_applies_typed_values(wizard_page, session):
    checker = DataCheckerFactory(
        fields=[("active", forms.BooleanField), ("count", forms.IntegerField), ("date", forms.DateField)]
    )
    program = CountryProgramFactory(individual_checker=checker)
    page = _form(wizard_page(program, step="individual"))
    labels = {f"flex_fields__{name}_label": name.title() for name in ("active", "count", "date")}
    data = _data(page) | labels | {"scope": "individual", "columns": ["id"], "action": "edit_defaults"}
    assert "Select at least one field" in _form(wizard_page(program, data, "individual")).text
    for name in ("active", "count", "date"):
        data[f"flex_fields__{name}_default"] = "on"
    url = wizard_page(program, data, "individual").url
    key = f"programme_setup:{program.pk}"
    step = session[key]["beneficiaries"]["individual"]
    assert step["fields"]["count"]["label"] == "Count"
    assert "set_defaults" not in step
    editor = _form(wizard_page(program, url=url))
    assert editor.select_one("details[open] [name=default-active]")
    data = _data(editor) | labels | {"scope": "individual", "columns": ["id"], "action": "apply_defaults"}
    data.update({"default-active": "False", "default-count": "0", "default-date": "2026-12-01"})
    assert wizard_page(program, data, url=url).url == "/?step=individual"
    saved = session[key]["beneficiaries"]["individual"]["set_defaults"]
    assert saved["active"] is False
    assert saved["count"] == 0
    assert type(saved["count"]) is int
    assert saved["date"] == "2026-12-01"
    program.refresh_from_db()
    assert not program.system_fields.get("default_fields")


@pytest.mark.parametrize("action", ["back", "next", "review", "cancel_defaults"])
def test_open_defaults_follow_navigation_or_local_cancel(wizard_page, session, action):
    program = CountryProgramFactory(
        household_checker=DataCheckerFactory(fields=[("age", forms.IntegerField)]),
        system_fields={"default_fields": {"household": {"age": 12}}},
    )
    url = "/?step=household&default=age"
    data = _data(_form(wizard_page(program, url=url))) | {
        "scope": "household",
        "action": action,
        "columns": ["name"],
        "flex_fields__age_label": "Age",
        "default-age": "invalid",
    }
    key = f"programme_setup:{program.pk}"
    if action != "cancel_defaults":
        invalid = _form(wizard_page(program, data, url=url))
        assert "Enter a whole number" in invalid.select_one("details[open]").text
        assert invalid.select_one("[name=default-age]")["value"] == "invalid"
        assert not session[key]["beneficiaries"]
        data["default-age"] = "15"
    assert wizard_page(program, data, url=url).status_code == 302
    step = session[key]["beneficiaries"]["household"]
    assert step["fields"]["age"]["label"] == "Age"
    assert step.get("set_defaults") == (None if action == "cancel_defaults" else {"age": 15})


def test_explicit_clear_and_invalid_json(wizard_page, session):
    program = CountryProgramFactory(
        individual_checker=DataCheckerFactory(fields=[("data", forms.JSONField), ("active", forms.BooleanField)]),
        system_fields={"default_fields": {"individual": {"data": {"x": 1}, "active": False}}},
    )
    url = "/?step=individual&default=data&default=active"
    page = _form(wizard_page(program, url=url))
    assert page.select_one("[name=default-active] option[selected]")["value"] == "False"
    data = _data(page) | {
        "action": "review",
        "scope": "individual",
        "columns": ["id"],
        "default-active": "",
        "flex_fields__active_label": "active",
        "flex_fields__data_label": "data",
    }
    for value in ("", "null", "NaN", "{"):
        data["default-data"] = value
        assert _form(wizard_page(program, data, url=url)).select_one("details[open] .errorlist")
    data["clear-data"] = "on"
    assert wizard_page(program, data, url=url).url == "/?step=review"
    changes = prepare_review(program, session[f"programme_setup:{program.pk}"])
    assert changes.beneficiaries["individual"].clear_defaults == {"data", "active"}


def test_missing_choice_stays_visible_and_invalid_until_cleared(wizard_page, session):
    checker = DataCheckerFactory(fields=[("codes", forms.MultipleChoiceField)])
    checker.fieldsets.get().fields.update(attrs={"choices": [["A", "First"]]})
    program = CountryProgramFactory(
        individual_checker=checker, system_fields={"default_fields": {"individual": {"codes": ["A", "B"]}}}
    )
    url = "/?step=individual&default=codes"
    page = _form(wizard_page(program, url=url))
    assert [option["value"] for option in page.select("[name=default-codes] option[selected]")] == ["A", "B"]
    data = {
        "action": "review",
        "scope": "individual",
        "version": _data(page)["version"],
        "columns": ["id"],
        "flex_fields__codes_label": "codes",
        "default-codes": ["A", "B"],
    }
    assert "Select a valid choice" in _form(wizard_page(program, data, url=url)).text
    data["clear-codes"] = "on"
    assert wizard_page(program, data, url=url).url == "/?step=review"
    assert session[f"programme_setup:{program.pk}"]["beneficiaries"]["individual"]["clear_defaults"] == ["codes"]


def test_add_field_keeps_table_edits_and_remembers_the_target(wizard_page, session):
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("email", forms.CharField)])
    member = checker.members.get()
    program = CountryProgramFactory(individual_checker=checker)
    definition = FieldDefinitionFactory(field_type=forms.IntegerField)
    page = _form(wizard_page(program, step="individual"))
    assert "copy" in page.select_one(f'[name=add-member_id] option[value="{member.pk}"]').text
    data = _data(page) | {
        "action": "add_field",
        "scope": "individual",
        "columns": ["id"],
        "flex_fields__email_label": "Contact",
        "add-name": "Local Age",
        "add-label": "Age",
        "add-definition": definition.pk,
        "add-required": "on",
        "add-member_id": member.pk,
    }
    assert wizard_page(program, data, "individual").url == "/?step=individual"
    page = _form(wizard_page(program, step="individual"))
    assert page.select_one("[name=flex_fields__local_age_required][checked]")
    assert page.select_one("[name=flex_fields__local_age_default]")
    assert _data(page)["add-member_id"] == str(member.pk)
    draft = session[f"programme_setup:{program.pk}"]
    assert draft["beneficiaries"]["individual"]["fields"]["email"]["label"] == "Contact"
    assert f"individual:definition:{definition.pk}" in draft["checksums"]
    change = prepare_review(program, draft).beneficiaries["individual"]
    assert change.action == change.fieldsets[0].action == "copy"
    assert change.fieldsets[0].new_fields[0].name == "local_age"
    assert member.fieldset.fields.count() == 1


def test_add_field_rejects_invalid_structure_without_changing_draft(wizard_page, session):
    checker = DataCheckerFactory(fields=[("uid", IdentityField)])
    prefixed = DataCheckerFieldsetFactory(checker=checker, prefix="doc_")
    program = CountryProgramFactory(household_checker=checker)
    definition = FieldDefinitionFactory(field_type=IdentityField)
    page = _form(wizard_page(program, step="household"))
    assert not page.select_one(f'[name=add-member_id] option[value="{prefixed.pk}"]')
    data = _data(page) | {
        "action": "add_field",
        "scope": "household",
        "columns": ["id"],
        "flex_fields__uid_label": "ID",
        "add-name": "second",
        "add-label": "Identifier",
        "add-definition": definition.pk,
    }
    key = f"programme_setup:{program.pk}"
    before = session[key]
    for override in ({}, {"add-name": "UID"}, {"add-member_id": prefixed.pk}, {"add-definition": -1}):
        errors = _form(wizard_page(program, data | override, "household"))
        assert errors.select_one("#add-field[open] .errorlist")
        assert session[key] == before


@pytest.fixture
def added_age(wizard_page):
    program = CountryProgramFactory(is_social_worker_program=True)
    definition = FieldDefinitionFactory(field_type=forms.IntegerField)
    page = _form(wizard_page(program, step="individual"))
    data = _data(page) | {
        "scope": "individual",
        "action": "add_field",
        "columns": ["id", "name"],
        "add-name": "Age",
        "add-label": "Age",
        "add-definition": definition.pk,
    }
    assert wizard_page(program, data, "individual").status_code == 302
    return program, definition, data


def test_deleted_definition_allows_step_reset(added_age, wizard_page, session):
    program, definition, _ = added_age
    definition.delete()
    conflict = _form(wizard_page(program, step="individual"))
    assert conflict.select_one('[value="reset_step"]')
    data = _data(conflict) | {"scope": "individual", "action": "reset_step"}
    assert wizard_page(program, data, "individual").url == "/?step=individual"
    assert not session[f"programme_setup:{program.pk}"]["beneficiaries"]


def test_remove_skips_alien_warning_only_after_success(added_age, wizard_page, session, rf):
    program, _, data = added_age
    data.update(
        version=session[f"programme_setup:{program.pk}"]["version"],
        action="remove_field:age",
        alien_fields="age",
        flex_fields__age_label="Age",
    )
    invalid = _form(wizard_page(program, data | {"columns": []}, "individual"))
    assert "age is a DataChecker field." in invalid.text
    request = rf.post("/?step=individual", data)
    request.session = session
    request._messages = FallbackStorage(request)
    assert wizard_step(request, {"original": program}).url == "/?step=individual"
    assert not list(request._messages)


def test_remove_last_new_field_discards_only_its_settings(added_age, wizard_page, session):
    program, definition, data = added_age
    key = f"programme_setup:{program.pk}"
    draft = session[key]
    assert draft["beneficiaries"]["individual"]["new_fields"]["age"]["member_id"] is None
    data.update(version=draft["version"], flex_fields__age_label="Age", flex_fields__age_show="on")
    assert _form(wizard_page(program, data, "individual")).select_one("#add-field[open] .errorlist")
    data.update(action="apply_defaults")
    data["default-age"] = "0"
    assert wizard_page(program, data, url="/?step=individual&default=age").status_code == 302
    page = _form(wizard_page(program, step="individual"))
    data.update(version=_data(page)["version"], action=page.select_one('[value="remove_field:age"]')["value"])
    assert wizard_page(program, data | {"columns": []}, "individual").status_code == 200
    assert wizard_page(program, data, "individual").status_code == 302
    assert not session[key]["beneficiaries"]
    assert f"individual:definition:{definition.pk}" not in session[key]["checksums"]
    assert not prepare_review(program, session[key]).kinds


@pytest.mark.parametrize(
    ("group", "template", "types", "social"),
    [
        ("documents", constants.DOCUMENT_FIELDSET_NAME, constants.DOCUMENT_TYPES, False),
        ("accounts", constants.ACCOUNT_FIELDSET_NAME, constants.ACCOUNT_TYPES, True),
    ],
)
def test_add_and_discard_group(wizard_page, session, group, template, types, social):
    program = CountryProgramFactory(is_social_worker_program=social)
    fieldset = FieldsetFactory(name=template, group=group, validation="return data.number < 10;")
    FlexFieldFactory(fieldset=fieldset, name="number", definition__field_type=forms.IntegerField)
    key = f"programme_setup:{program.pk}"
    page = _form(wizard_page(program, step="individual"))
    section = page.select_one(f"#{group}")
    assert [item["value"] for item in section.select("datalist option")] == [f"{t}_" for t in types]
    assert fieldset.validation in section.text
    data = _data(page) | {"scope": "individual", "columns": ["name", "id"], "action": f"{group}:add"}
    for prefix in ("bad_%s_%s", "x" * 31):
        invalid = _form(wizard_page(program, data | {f"{group}-field_prefix": prefix}, "individual"))
        assert invalid.select_one(f"#{group}[open] .errorlist")
        assert not session[key]["beneficiaries"]

    for prefix in ("local", ""):
        data.update(version=session[key]["version"])
        assert wizard_page(program, data | {f"{group}-field_prefix": prefix}, "individual").status_code == 302
        page = _form(wizard_page(program, step="individual"))
        assert page.select_one(f"[name=flex_fields__{prefix}number_show]")
        assert not page.select_one(f"[name=flex_fields__{prefix}number_required]")
        if not prefix:
            assert "not grouped" in page.select_one(f"#{group}").text
        remove = page.select_one(f'#{group} button[value^="{group}:remove:new-"]')["value"]
        post = data | {"version": session[key]["version"], "action": remove, f"flex_fields__{prefix}number_show": "on"}
        assert wizard_page(program, post, "individual").status_code == 302
        assert not session[key]["beneficiaries"]
        assert f"individual:fieldset:{fieldset.pk}" not in session[key]["checksums"]


def test_deleted_group_template_allows_step_reset(wizard_page, session):
    program = CountryProgramFactory()
    doc = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    FlexFieldFactory(fieldset=doc, name="number", definition__field_type=forms.CharField)
    page = _form(wizard_page(program, step="individual"))
    data = _data(page) | {
        "scope": "individual",
        "columns": ["id"],
        "action": "documents:add",
        "documents-field_prefix": "id_",
    }
    assert wizard_page(program, data, "individual").status_code == 302
    doc.delete()
    conflict = _form(wizard_page(program, step="individual"))
    assert conflict.select_one('[value="reset_step"]')
    reset = _data(conflict) | {"scope": "individual", "action": "reset_step"}
    assert wizard_page(program, reset, "individual").url == "/?step=individual"
    assert not session[f"programme_setup:{program.pk}"]["beneficiaries"]


def test_remove_and_undo_document_preserve_the_other_prefix(wizard_page, session):
    doc = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME, group="documents")
    FlexFieldFactory(fieldset=doc, name="number", definition__field_type=forms.CharField)
    member = DataCheckerFieldsetFactory(fieldset=doc, prefix="id_")
    DataCheckerFieldsetFactory(checker=member.checker, fieldset=doc, prefix="id_alt_")
    program = CountryProgramFactory(
        individual_checker=member.checker,
        individual_columns="flex_fields__id_number\nid",
        system_fields={"default_fields": {"individual": {"id_number": "123"}}},
    )
    key = f"programme_setup:{program.pk}"
    page = _form(wizard_page(program, step="individual"))
    data = _data(page) | {"scope": "individual", "columns": ["id"], "action": f"documents:remove:{member.pk}"}
    assert wizard_page(program, data | {"columns": []}, "individual").status_code == 200
    assert wizard_page(program, data, "individual").status_code == 302
    page = _form(wizard_page(program, step="individual"))
    assert not page.select_one("[name=flex_fields__id_number_show]")
    assert page.select_one("[name=flex_fields__id_alt_number_show]")
    assert page.select_one("#documents del").text == "id_"
    assert prepare_review(program, session[key]).beneficiaries["individual"].clear_defaults == {"id_number"}
    data = _data(page) | {"scope": "individual", "columns": ["id"]}
    duplicate = data | {"action": "documents:add", "documents-field_prefix": "id_"}
    assert "Undo" in _form(wizard_page(program, duplicate, "individual")).select_one("#documents .errorlist").text
    undo = page.select_one('#documents [value^="documents:undo:"]')["value"]
    assert wizard_page(program, data | {"action": undo}, "individual").status_code == 302
    assert not prepare_review(program, session[key]).kinds


def test_group_actions_are_scoped_to_the_step_and_membership(wizard_page, session):
    FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    member = DataCheckerFieldsetFactory(fieldset__name=constants.ACCOUNT_FIELDSET_NAME, prefix="bank_")
    program = CountryProgramFactory(individual_checker=member.checker)
    hh = _form(wizard_page(program, step="household"))
    assert not hh.select_one("#documents, #accounts")
    assert (
        wizard_page(program, _data(hh) | {"scope": "household", "action": "accounts:add"}, "household").status_code
        == 400
    )
    page = _form(wizard_page(program, step="individual"))
    data = _data(page) | {"scope": "individual", "columns": ["id"]}
    key = f"programme_setup:{program.pk}"
    before = session[key]
    for action in (f"documents:remove:{member.pk}", f"accounts:undo:{member.pk}", "accounts:remove:0"):
        invalid = _form(wizard_page(program, data | {"action": action}, "individual"))
        assert "Invalid document or account action" in invalid.text
        assert session[key] == before
