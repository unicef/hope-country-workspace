import pytest
from bs4 import BeautifulSoup
from constance.test.unittest import override_config
from django import forms
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.urls import reverse
from hope_flex_fields.fields import IdentityField
from strategy_field.utils import fqn
from testutils.factories import (
    CountryProgramFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.account_attachments import AccountAttachmentsField
from country_workspace.contrib.hope.beneficiary_reference import BeneficiaryReferenceModelChoiceField
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.validators.registry import NoopValidator
from country_workspace.workspaces.admin.program.wizard import wizard_step
from country_workspace.workspaces.admin.program.wizard.save import prepare_review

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
    data.update({c["name"]: c.get("value", "on") for c in form.select("input[name][checked]")})
    if form.select_one("[name=columns]"):
        for key in ("columns", "alien_fields"):
            data[key] = [c["value"] for c in form.select(f"[name={key}][checked]")]
        data.update({i["name"]: i["value"] for i in form.select("#fields input[type=text][value]")})
    data.update({i["name"]: i["value"] for i in form.select("input[type=hidden][name][value]")})
    return data


@pytest.mark.parametrize("social", [False, True])
def test_step_titles_and_navigation(wizard_page, social):
    program = CountryProgramFactory(
        is_social_worker_program=social,
        beneficiary_group__group_label="School",
        beneficiary_group__member_label="Student",
    )
    DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME if social else constants.INDIVIDUAL_CHECKER_NAME)
    steps = [("", "Programme Settings", ["next", "review", "cancel"])]
    if not social:
        steps.append(("household", "School", ["back", "next", "review", "cancel"]))
    steps.append(("individual", "Student", ["back", "review", "cancel"]))
    steps.append(("review", "Review & Save", ["save", "cancel"]))
    for number, (step, title, actions) in enumerate(steps, 1):
        page = BeautifulSoup(wizard_page(program, step=step).content, "html.parser")
        heading = page.select_one(".page-title-row h2").get_text(" ", strip=True)
        assert " ".join(heading.split()) == f"{title} · Step {number} of {len(steps)}"
        assert [b["value"] for b in page.select("#programme-setup .submit-row button")] == actions
        if step in {"household", "individual"}:
            assert f"in the {title} list" in page.select_one("#help-columns").text
        if not step:
            form = page.select_one("#programme-setup")
            assert "Household Programme" not in form.text
            assert "Social Worker Programme" not in form.text
            checkers = form.select_one("details#data-checkers")
            assert checkers.summary.get_text(strip=True) == "DataCheckers"
            assert not checkers.has_attr("open")
            assert bool(form.select_one("select[name=beneficiary_validator]")) is not social
            assert bool(form.select_one("#help-beneficiary_validator[popover]")) is not social
            assert form.select_one("#help-alien_validation_enabled[popover]")
            assert ("School DataChecker" in checkers.text) is not social
            assert "Student DataChecker" in checkers.text
            data = _data(form)
            del data["alien_validation_enabled"]
            assert wizard_page(program, data | {"action": "review"}).url == "/?step=review"


@pytest.mark.parametrize("validator", [None, fqn(FullHouseholdValidator)])
def test_people_ignore_posted_household_validator(wizard_page, session, validator):
    program = CountryProgramFactory(is_social_worker_program=True, beneficiary_validator=validator)
    page = _form(wizard_page(program))
    assert not page.select_one("[name=beneficiary_validator]")
    data = _data(page) | {"action": "review", "beneficiary_validator": fqn(NoopValidator)}
    del data["alien_validation_enabled"]
    assert wizard_page(program, data).url == "/?step=review"
    draft = session[f"programme_setup:{program.pk}"]
    assert draft["settings"] == {"alien_validation_enabled": False}
    assert "beneficiary_validator" not in prepare_review(program, draft).settings


@pytest.mark.parametrize(("social", "step"), [(False, "household"), (True, "individual")])
def test_settings_navigation_and_stale_cancel(wizard_page, social, step):
    program = CountryProgramFactory(is_social_worker_program=social, beneficiary_group=None)
    form = _form(wizard_page(program))
    assert not form.select_one('#data-checkers, select[name$="_checker"]')
    data = _data(form)
    del data["alien_validation_enabled"]
    assert wizard_page(program, {**data, "action": "next"}).url == f"/?step={step}"
    assert wizard_page(program, {**data, "action": "cancel"}).url == "/"
    reopened = _form(wizard_page(program))
    assert "You have unsaved changes" not in reopened.text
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
    assert [button["value"] for button in page.select('button[name="action"]')] == ["cancel"]
    assert session[f"programme_setup:{program.pk}"]["version"] == data["version"]


def test_invalid_post_and_cancel_are_scoped_to_the_program(wizard_page):
    program = CountryProgramFactory()
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    page = _form(wizard_page(program))
    assert [s["name"] for s in page.select("#data-checkers select")] == ["individual_checker"]
    data = _data(page)
    invalid = _form(wizard_page(program, {**data, "action": "next", "individual_checker": "bad"}))
    assert invalid.select_one("#data-checkers[open] .errorlist")
    assert invalid.text.count("Please correct the errors below.") == 1
    assert wizard_page(program, {**data, "action": "next", "individual_checker": standard.pk}).status_code == 302
    other = CountryProgramFactory()
    other_data = _data(_form(wizard_page(other)))
    reopened = _form(wizard_page(program))
    assert reopened.select_one("#data-checkers[open]")
    edited = _data(reopened)
    assert edited["individual_checker"] == str(standard.pk)
    cancel = wizard_page(program, {"action": "cancel", "version": edited["version"]})
    assert cancel.url == reverse("workspace:workspaces_countryprogram_change", args=[program.pk])
    assert _data(_form(wizard_page(program)))["individual_checker"] == str(program.individual_checker_id)
    assert _data(_form(wizard_page(other)))["version"] == other_data["version"]


def test_removed_checker_option_does_not_block_retry(wizard_page):
    program = CountryProgramFactory()
    default = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    data = _data(_form(wizard_page(program))) | {"individual_checker": default.pk, "action": "next"}
    default.delete()
    page = _form(wizard_page(program, data))
    assert "The selected DataChecker is no longer available." in page.select_one('[role="alert"] .errorlist').text
    assert not page.select_one("#data-checkers")
    assert wizard_page(program, _data(page) | {"action": "next"}).url == "/?step=household"


@pytest.mark.parametrize("keep_household", [False, True])
def test_confirm_both_checker_changes_across_submissions(wizard_page, session, keep_household):
    program = CountryProgramFactory(household_checker=DataCheckerFactory(fields=[("code", forms.CharField)]))
    household = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    individual = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    document = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    data = _data(_form(wizard_page(program)))
    key = f"programme_setup:{program.pk}"
    edits = {"fields": {"code": {"label": "Local code"}}, "set_defaults": {"code": "ABC"}}
    session[key]["copies"] = {"household:1": "reviewed"}
    session[key]["beneficiaries"] = {
        "household": edits,
        "individual": {
            "new_fields": {"city": {"label": "City", "required": False, "definition_id": definition.pk}},
            "added_fieldsets": [{"fieldset_id": document.pk, "prefix": "id_"}],
        },
    }
    data.update(action="next", household_checker=household.pk, individual_checker=individual.pk)
    prompted = _form(wizard_page(program, data))
    school, student = prompted.select("#data-checkers[open] .wizard-warning")
    assert "Fields" in school.text
    assert "Defaults" in school.text
    assert "Mapping Importers" in school.text
    assert "Mapping Importers" not in student.text
    assert "New fields" in student.text
    assert "Documents and Accounts" in student.text
    assert "Defaults" not in student.text
    assert "Please correct the errors below." not in prompted.text
    assert not prompted.select(".errorlist, [name^=confirm_][checked]")
    data["confirm_household_checker"] = prompted.select_one('[name="confirm_household_checker"]')["value"]
    partial = _form(wizard_page(program, data))
    assert partial.select_one('[name="confirm_household_checker"][checked]')
    assert session[key]["beneficiaries"]["household"] == edits
    assert session[key]["copies"] == {"household:1": "reviewed"}
    data = _data(partial)
    if keep_household:
        data["household_checker"] = program.household_checker_id
    data["confirm_individual_checker"] = partial.select_one('[name="confirm_individual_checker"]')["value"]
    assert wizard_page(program, {**data, "action": "next"}).url == "/?step=household"
    assert session[key].get("copies", {}) == ({"household:1": "reviewed"} if keep_household else {})
    assert session[key]["beneficiaries"] == {
        "household": edits if keep_household else {"checker_id": household.pk},
        "individual": {"checker_id": individual.pk},
    }


@pytest.mark.parametrize("other_defaults", [{}, {"legacy": "value"}])
def test_switch_requires_new_confirmation_when_a_default_becomes_incompatible(wizard_page, session, other_defaults):
    fields = [("code", forms.CharField)]
    program = CountryProgramFactory(
        individual_checker=DataCheckerFactory(fields=[*fields, ("legacy", forms.CharField)])
    )
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=fields)
    data = _data(_form(wizard_page(program))) | {"action": "review", "individual_checker": standard.pk}
    key = f"programme_setup:{program.pk}"
    edits = {"fields": {"code": {"label": "Local code"}}, "set_defaults": {"code": "007", **other_defaults}}
    session[key]["beneficiaries"]["individual"] = edits
    prompt = _form(wizard_page(program, data))
    assert prompt.select_one(".wizard-warning strong").text == ("Fields · Defaults" if other_defaults else "Fields")
    data["confirm_individual_checker"] = prompt.select_one('[name="confirm_individual_checker"]')["value"]

    standard.fieldsets.get().fields.update(definition=FieldDefinitionFactory(field_type=forms.IntegerField))
    updated = _form(wizard_page(program, data))
    assert "Defaults" in updated.select_one(".wizard-warning strong").text
    checkbox = updated.select_one('[name="confirm_individual_checker"]')
    assert not checkbox.has_attr("checked")
    assert session[key]["beneficiaries"]["individual"] == edits
    data["confirm_individual_checker"] = checkbox["value"]
    assert wizard_page(program, data).url == "/?step=review"
    assert session[key]["beneficiaries"]["individual"] == {"checker_id": standard.pk}


@pytest.mark.parametrize("external", [None, "columns", "defaults", "target_type"])
def test_switch_keeps_columns_and_defaults_without_confirmation(wizard_page, session, external):
    fields = [("email", forms.CharField), ("age", forms.IntegerField)]
    program = CountryProgramFactory(
        household_checker=DataCheckerFactory(fields=fields),
        system_fields={"default_fields": {"household": {"email": "old"}}},
    )
    standard = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME, fields=fields)
    page = _form(wizard_page(program, step="household"))
    data = _data(page) | {"scope": "household", "columns": ["name"], "action": "clear_default:email"}
    assert wizard_page(program, data, "household").status_code == 302
    url = "/?step=household&default=age"
    editor = _form(wizard_page(program, url=url))
    data = _data(editor) | {"scope": "household", "action": "back", "default-age": "0"}
    assert wizard_page(program, data, url=url).url == "/"
    settings = _data(_form(wizard_page(program)))
    if external == "columns":
        program.household_columns = "id\nname"
    elif external == "defaults":
        program.system_fields["default_fields"]["household"]["email"] = "external"
    response = wizard_page(program, settings | {"household_checker": standard.pk, "action": "review"})
    assert response.url == "/?step=review"
    if external == "target_type":
        standard.fieldsets.get().fields.filter(name="age").update(
            definition=FieldDefinitionFactory(field_type=forms.CharField)
        )
    if external:
        with pytest.raises(ValidationError, match="Configuration changed"):
            prepare_review(program, session[f"programme_setup:{program.pk}"])
        _cancel_conflict(wizard_page, session, program, "household")
        return
    change = prepare_review(program, session[f"programme_setup:{program.pk}"]).beneficiaries["household"]
    assert change.checker == standard
    assert change.columns == ["name"]
    assert change.clear_defaults == {"email"}
    assert change.set_defaults == {"age": 0}


def test_switch_only_discards_incompatible_defaults(wizard_page, session):
    current = DataCheckerFactory(fields=[("code", forms.CharField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("code", forms.IntegerField)])
    accounts = FieldsetFactory(name=constants.ACCOUNT_FIELDSET_NAME, group="accounts")
    FlexFieldFactory(fieldset=accounts, name="data", definition__field_type=forms.JSONField)
    for checker in (current, standard):
        DataCheckerFieldsetFactory(checker=checker, fieldset=accounts, prefix="bank_")
    DataCheckerFieldsetFactory(checker=current, fieldset=accounts, prefix="card_")
    program = CountryProgramFactory(individual_checker=current)
    settings = _data(_form(wizard_page(program)))
    key = f"programme_setup:{program.pk}"
    values = {"code": "007", "bank_data": [False, 0, "0", {}], "card_data": False}
    session[key]["beneficiaries"]["individual"] = {"set_defaults": values}
    data = settings | {"action": "review", "individual_checker": standard.pk}
    prompt = _form(wizard_page(program, data | {"confirm_individual_checker": current.pk}))
    assert prompt.select_one(".wizard-warning strong").text == "Defaults"
    assert session[key]["beneficiaries"]["individual"]["set_defaults"] == values
    data["confirm_individual_checker"] = prompt.select_one('[name="confirm_individual_checker"]')["value"]
    assert wizard_page(program, data).url == "/?step=review"
    change = prepare_review(program, session[key]).beneficiaries["individual"]
    assert change.set_defaults == {"bank_data": values["bank_data"]}


def test_missing_checker_and_expired_session(wizard_page):
    program = CountryProgramFactory(individual_checker=None, beneficiary_group__member_label="Student")
    page = _form(wizard_page(program))
    assert "No available DataChecker for Student." in page.text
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
    assert form.select_one("button[type=submit]").has_attr("disabled")
    assert not form.select_one('[name="columns"][value="household"]')
    data = {
        "version": session[key]["version"],
        "scope": "household",
        "action": "next",
        "flex_fields__address_label": "Residence",
        "columns": ["flex_fields__address"],
        "new_alien_field": " code \n\n code\n  other ",
    }
    assert wizard_page(program, data, "household").url == "/?step=individual"
    individual = _form(wizard_page(program, step="individual"))
    assert individual.select_one("#columns-title").text.strip() == "Columns"
    assert [box["value"] for box in individual.select('[role="group"] [name=columns]')] == [
        "name",
        "id",
        "household",
        "flex_fields__email",
    ]
    assert individual.select_one("#show-all-columns:not([name]):not([checked])")
    assert individual.select_one('[name="columns"][value="household"]')
    assert not individual.select_one('[value="next"]')
    assert not individual.select_one("#alien-fields textarea, [name=alien_fields]")
    data = {
        "version": session[key]["version"],
        "scope": "individual",
        "action": "back",
        "columns": ["id", "household"],
        "flex_fields__email_label": "email",
        "new_alien_field": "different",
    }
    assert wizard_page(program, data, "individual").url == "/?step=household"
    reopened = _form(wizard_page(program, step="household"))
    assert reopened.select_one('[name="flex_fields__address_label"]')["value"] == "Residence"
    assert _data(reopened)["alien_fields"] == ["code", "other"]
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


def test_columns_noop_preserves_order_and_legacy_keys(wizard_page, session):
    program = CountryProgramFactory(
        household_checker=DataCheckerFactory(fields=[("admin2", forms.CharField), ("address", forms.CharField)]),
        household_columns="legacy\nflex_fields__admin2\nname",
        hh_alien_columns_to_ignore="audit\ndeviceid",
    )
    page = _form(wizard_page(program, step="household"))
    assert [box["value"] for box in page.select("[name=columns]")] == [
        "name",
        "id",
        "flex_fields__address",
        "flex_fields__admin2",
    ]
    assert not page.select_one("#alien-fields[open]")
    data = _data(page) | {"scope": "household", "action": "review"}
    assert data["alien_fields"] == ["audit", "deviceid"]
    assert data["columns"] == ["name", "flex_fields__admin2"]
    assert wizard_page(program, data, "household").status_code == 302
    draft = session[f"programme_setup:{program.pk}"]
    assert not draft["beneficiaries"]
    assert not prepare_review(program, draft).kinds


def test_failed_step_and_stale_configuration_leave_draft_unchanged(wizard_page, session):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = CountryProgramFactory(individual_checker=checker, beneficiary_group__member_label="Student")
    key = f"programme_setup:{program.pk}"
    wizard_page(program, step="individual")
    draft = session[key]
    data = {
        "scope": "individual",
        "version": draft["version"],
        "action": "review",
        "flex_fields__email_label": "Contact",
        "new_alien_field": "other",
    }
    form = _form(wizard_page(program, data, "individual"))
    assert "Select at least one column" in form.text
    assert form.select_one("#show-all-columns[checked]")
    assert "Please correct the errors below." not in form.text
    assert form.select_one('[name="flex_fields__email_label"]')["value"] == "Contact"
    assert form.select_one("#alien-fields[open] [name=new_alien_field]")["value"] == "other"
    assert wizard_page(program, data, "household").status_code == 400
    assert not draft["beneficiaries"]
    checker.fieldsets.get().fields.update(attrs={"required": True})
    data["columns"] = ["name"]
    conflict = _form(wizard_page(program, data, "individual"))
    assert "Configuration changed on step Student." in conflict.text
    assert session[key]["version"] == data["version"]
    assert not session[key]["beneficiaries"]


def _cancel_conflict(wizard_page, session, program, step):
    conflict = _form(wizard_page(program, step=step))
    assert [button["value"] for button in conflict.select('button[name="action"]')] == ["cancel"]
    assert "All unsaved changes will be discarded." in conflict.text
    cancel = wizard_page(program, _data(conflict) | {"action": "cancel"}, step)
    assert cancel.url == reverse("workspace:workspaces_countryprogram_change", args=[program.pk])
    assert f"programme_setup:{program.pk}" not in session


@pytest.mark.parametrize("value", ["", "local"])
def test_checker_switch_keeps_alien_fields_conflict_until_cancel(wizard_page, session, value):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="original", beneficiary_group__group_label="School")
    standard = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    key = f"programme_setup:{program.pk}"
    wizard_page(program, step="household")
    data = {"version": session[key]["version"], "scope": "household", "action": "back", "columns": ["name", "id"]}
    wizard_page(program, {**data, "new_alien_field": value}, "household")
    settings = _data(_form(wizard_page(program)))
    program.hh_alien_columns_to_ignore = "external"
    wizard_page(program, {**settings, "household_checker": standard.pk, "action": "review"})

    with pytest.raises(ValidationError, match="School"):
        prepare_review(program, session[key])
    _cancel_conflict(wizard_page, session, program, "household")
    assert _data(_form(wizard_page(program, step="household")))["alien_fields"] == ["external"]
    assert not session[key]["beneficiaries"]


def test_previously_open_household_returns_to_settings_after_type_change(wizard_page, session):
    program = CountryProgramFactory()
    wizard_page(program, step="household")
    draft = session[f"programme_setup:{program.pk}"]
    program.is_social_worker_program = True
    data = {"version": draft["version"], "action": "next", "scope": "household"}
    assert wizard_page(program, data, "household").url == "/"
    assert "Configuration changed on step settings." in _form(wizard_page(program)).text
    assert session[f"programme_setup:{program.pk}"] == draft


def test_add_alien_field_keeps_edits_and_allows_reselecting_saved_names(wizard_page, session):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="audit\nend")
    key = f"programme_setup:{program.pk}"
    page = _form(wizard_page(program, step="household"))
    assert page.select_one("#alien-fields button[value=add_alien_field]")
    data = _data(page) | {"scope": "household", "action": "add_alien_field", "columns": ["id"], "alien_fields": ["end"]}
    invalid = _form(wizard_page(program, data, "household"))
    assert invalid.select_one("#alien-fields[open] .errorlist")
    assert _data(invalid)["alien_fields"] == ["end"]
    assert not session[key]["beneficiaries"]
    url = wizard_page(program, data | {"new_alien_field": " trace_id, code, trace_id, end "}, "household").url
    assert url == "/?step=household&group=alien-fields#alien-fields"
    page = _form(wizard_page(program, url=url))
    assert "Alien Fields to Ignore (3)" in page.select_one("#alien-fields[open] summary").text
    assert page.select_one("[name=alien_fields][value=audit]:not([checked])")
    assert _data(page)["alien_fields"] == ["end", "trace_id", "code"]
    assert _data(page)["columns"] == ["id"]
    program.refresh_from_db()
    assert program.hh_alien_columns_to_ignore == "audit\nend"
    data.update(version=session[key]["version"], action="review", new_alien_field="audit")
    assert wizard_page(program, data, "household").url == "/?step=review"
    assert "alien_fields" not in session[key]["beneficiaries"]["household"]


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
    warning = page.select_one("#alien-fields[open] .wizard-warning")
    assert warning.text.strip() == "email is a required DataChecker field. It has a default value."
    assert not page.select_one("#alien-fields details")
    assert "Constance" not in page.text
    data = {
        "scope": "individual",
        "version": session[key]["version"],
        "action": "review",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "alien_fields": [],
    }
    invalid = {**data, "flex_fields__email_label": "", "alien_fields": ignored.splitlines()}
    del invalid["flex_fields__email_required"]
    assert (
        "email is a DataChecker field. It has a default value."
        in _form(wizard_page(program, invalid, "individual")).text
    )
    assert wizard_page(program, data, "individual").url == "/?step=review"
    assert session[key]["beneficiaries"] == {"individual": {"alien_fields": []}}
    review = _form(wizard_page(program, step="review"))
    removed = "email, code" if "\n" in ignored else '"email, code"'
    assert list(review.select_one("#review-individual tbody tr").stripped_strings) == [
        "Alien Fields to Ignore",
        f"Removed · {removed}",
    ]
    assert "imports will still ignore" not in review.text
    reopened = _form(wizard_page(program, step="individual"))
    assert not reopened.select_one("#alien-fields[open]")
    assert "email is a required DataChecker field." not in reopened.text
    data.update(version=session[key]["version"], alien_fields=ignored.splitlines())
    assert wizard_page(program, data, "individual").url == "/?step=review"
    assert not session[key]["beneficiaries"]


def test_alien_warnings_use_the_same_lines_as_the_draft(wizard_page, session, rf):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": True})
    program = CountryProgramFactory(household_checker=checker, beneficiary_group__group_label="School")
    wizard_page(program, step="household")
    key = f"programme_setup:{program.pk}"
    data = {
        "version": session[key]["version"],
        "scope": "household",
        "action": "next",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "new_alien_field": "email\u2028code\u2029email",
    }
    request = rf.post("/?step=household", data)
    request.session = session
    request._messages = FallbackStorage(request)
    assert wizard_step(request, {"original": program}).url == "/?step=individual"
    assert session[key]["beneficiaries"]["household"] == {"alien_fields": ["email", "code"]}
    assert list(map(str, request._messages)) == ["School · email is a required DataChecker field."]


@pytest.mark.parametrize(("social", "title"), [(False, "Individual"), (True, "People")])
def test_required_change_warns_once_without_editing_alien_fields(wizard_page, session, rf, social, title):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": False})
    program = CountryProgramFactory(
        is_social_worker_program=social,
        individual_checker=checker,
        ind_alien_columns_to_ignore="email",
        beneficiary_group__member_label="",
    )
    wizard_page(program, step="individual")
    data = {
        "scope": "individual",
        "action": "review",
        "columns": ["name", "id"],
        "flex_fields__email_label": "email",
        "flex_fields__email_required": "on",
        "alien_fields": ["email"],
    }
    for expected in ([f"{title} · email is a required DataChecker field."], []):
        data["version"] = session[f"programme_setup:{program.pk}"]["version"]
        request = rf.post("/?step=individual", data)
        request.session = session
        request._messages = FallbackStorage(request)
        assert wizard_step(request, {"original": program}).url == "/?step=review"
        assert list(map(str, request._messages)) == expected


def test_inline_defaults_keep_table_edits_and_apply_one_typed_value_at_a_time(wizard_page, session):
    checker = DataCheckerFactory(
        fields=[("active", forms.BooleanField), ("count", forms.IntegerField), ("date", forms.DateField)]
    )
    program = CountryProgramFactory(individual_checker=checker)
    page = _form(wizard_page(program, step="individual"))
    key = f"programme_setup:{program.pk}"
    labels = {f"flex_fields__{name}_label": name.title() for name in ("active", "count", "date")}
    data = labels | {"scope": "individual", "columns": ["id"]}
    assert not page.select_one("#defaults, [name=default_name]")
    for name, value in (("active", "False"), ("count", "0"), ("date", "2026-12-01")):
        action = page.select_one(f'#field-{name} [value="edit_default:{name}"]')
        assert "Set" in action.text
        url = wizard_page(program, _data(page) | data | {"action": action["value"]}, "individual").url
        assert url == f"/?step=individual&default={name}#default-{name}"
        step = session[key]["beneficiaries"]["individual"]
        assert step["fields"]["count"]["label"] == "Count"
        assert name not in step.get("set_defaults", {})
        editor = _form(wizard_page(program, url=url))
        assert not editor.select_one("#defaults [name=action]")
        assert editor.select_one(f"#fields[open] #default-{name} [name=default-{name}]")
        assert len(editor.select("[name^=default-]")) == 1
        values = _data(editor) | data | {"action": "apply_defaults", f"default-{name}": value}
        page = _form(wizard_page(program, url=wizard_page(program, values, url=url).url))
        assert page.select_one(f'#fields[open] #field-{name} [value="clear_default:{name}"]')
    assert [" ".join(item.stripped_strings) for item in page.select("#defaults dd")] == ["· No", "· 0", "· 2026-12-01"]
    assert page.select_one("#help-default-summary[popover]")
    assert [button["value"] for button in page.select("#defaults button[name=action]")] == [
        "edit_default:active",
        "edit_default:count",
        "edit_default:date",
    ]
    saved = session[key]["beneficiaries"]["individual"]["set_defaults"]
    assert saved["active"] is False
    assert saved["count"] == 0
    assert type(saved["count"]) is int
    assert saved["date"] == "2026-12-01"
    program.refresh_from_db()
    assert not program.system_fields.get("default_fields")


def test_default_actions_only_accept_available_fields(wizard_page, session):
    checker = DataCheckerFactory(
        fields=[("items", forms.IntegerField), ("uid", IdentityField), ("city", forms.CharField)]
    )
    program = CountryProgramFactory(
        individual_checker=checker, system_fields={"default_fields": {"individual": {"items": 0, "uid": "legacy"}}}
    )
    page = _form(wizard_page(program, step="individual"))
    assert page.select_one('#defaults button[value="edit_default:items"][aria-label]')
    assert "legacy" in page.select_one("#defaults").text
    assert page.select_one('#field-uid [value="clear_default:uid"]')
    assert not page.select_one('[value="edit_default:uid"]')
    data = _data(page) | {
        "scope": "individual",
        "columns": ["id"],
        "flex_fields__items_label": "Items",
        "flex_fields__uid_label": "ID",
    }
    for action in ("edit_default:uid", "edit_default:missing", "clear_default:missing", "clear_default:city"):
        invalid = wizard_page(program, data | {"action": action}, "individual")
        assert "Cannot edit the default" in _form(invalid).select_one(".errorlist").text
        assert not session[f"programme_setup:{program.pk}"]["beneficiaries"]
    assert "Cannot edit the default" in _form(wizard_page(program, url="/?step=individual&default=uid")).text


@pytest.mark.parametrize("action", ["back", "next", "review", "cancel_defaults"])
def test_open_defaults_follow_navigation_or_local_cancel(wizard_page, session, action):
    program = CountryProgramFactory(
        household_checker=DataCheckerFactory(fields=[("age", forms.IntegerField)]),
        system_fields={"default_fields": {"household": {"age": 12}}},
    )
    url = "/?step=household&default=age"
    page = _form(wizard_page(program, url=url))
    assert page.select_one('[value="cancel_defaults"]').text.strip() == "Cancel edit"
    assert page.select_one('[value="cancel"]').text.strip() == "Cancel"
    data = _data(page) | {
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
        assert invalid.text.count("Please correct the errors below.") == 1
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
    url = "/?step=individual&default=data"
    page = _form(wizard_page(program, url=url))
    data = {
        "action": "review",
        "scope": "individual",
        "version": _data(page)["version"],
        "columns": ["id"],
        "flex_fields__active_label": "active",
        "flex_fields__data_label": "data",
    }
    for value in ("", "null", "NaN", "{"):
        errors = _form(wizard_page(program, data | {"default-data": value}, url=url))
        assert errors.select_one("#fields[open] #field-data .errorlist")
    assert wizard_page(program, data | {"action": "clear_default:data"}, "individual").status_code == 302
    url = "/?step=individual&default=active"
    page = _form(wizard_page(program, url=url))
    assert page.select_one("[name=default-active] option[selected]")["value"] == "False"
    data["version"] = _data(page)["version"]
    assert wizard_page(program, data | {"default-active": ""}, url=url).url == "/?step=review"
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
    data["action"] = "clear_default:codes"
    assert wizard_page(program, data, "individual").status_code == 302
    assert session[f"programme_setup:{program.pk}"]["beneficiaries"]["individual"]["clear_defaults"] == ["codes"]


def test_fields_show_only_main_rows_and_open_on_error(wizard_page):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    type_name = checker.fieldsets.get().fields.get().definition.name
    member = DataCheckerFieldsetFactory(checker=checker, fieldset__name=constants.DOCUMENT_FIELDSET_NAME, prefix="id_")
    FlexFieldFactory(fieldset=member.fieldset, name="number", definition__field_type=forms.CharField)
    program = CountryProgramFactory(individual_checker=checker)
    page = _form(wizard_page(program, step="individual"))
    fields = page.select_one("#fields")
    assert not fields.has_attr("open")
    assert fields.summary.text.strip() == "Fields (1)"
    for target in ("help-columns", "help-default-fields", "help-default-documents1"):
        assert page.select_one(f'button[type=button][popovertarget="{target}"]')
        (help_text,) = page.select(f"#{target}[popover]")
        assert help_text.get_text(strip=True)
    assert fields.select_one("details#add-field:not([open])")
    assert [th.find(string=True, recursive=False).strip() for th in fields.select("thead th")] == [
        "Field Name",
        "Type",
        "Label",
        "Required",
        "Default",
    ]
    assert [item["name"] for item in fields.select("#add-field [name]")] == [
        "add-name",
        "add-definition",
        "add-label",
        "add-required",
        "action",
    ]
    assert not fields.select_one("[name=columns], [name$=_show]")
    row = fields.select_one("#field-email")
    assert row.td.text.strip() == type_name
    assert row.select_one("td:nth-of-type(2) [name=flex_fields__email_label]")
    data = _data(page) | {"scope": "individual", "columns": ["id"], "action": "review", "flex_fields__email_label": ""}
    invalid = _form(wizard_page(program, data, "individual"))
    assert invalid.select_one("#fields[open] #field-email .errorlist")
    assert invalid.text.count("Please correct the errors below.") == 1


def test_add_field_excludes_specialised_definitions(wizard_page, session):
    program = CountryProgramFactory()
    allowed = FieldDefinitionFactory(field_type=IdentityField)
    excluded = [
        FieldDefinitionFactory(field_type=AccountAttachmentsField),
        FieldDefinitionFactory(field_type=BeneficiaryReferenceModelChoiceField),
    ]
    page = _form(wizard_page(program, step="individual"))
    select = page.select_one('select.django-select2[name=add-definition][data-width="style"]')
    assert select.select_one(f'option[value="{allowed.pk}"]').text == allowed.name
    data = _data(page) | {"action": "add_field", "scope": "individual", "add-name": "custom", "add-label": "Custom"}
    for definition in excluded:
        assert not select.select_one(f'option[value="{definition.pk}"]')
        invalid = _form(wizard_page(program, data | {"add-definition": definition.pk}, "individual"))
        assert invalid.select_one("#add-field[open] .errorlist")
        assert not session[f"programme_setup:{program.pk}"]["beneficiaries"]


def test_add_field_keeps_table_edits_and_ignores_posted_target(wizard_page, session):
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("email", forms.CharField)])
    member = checker.members.get()
    program = CountryProgramFactory(individual_checker=checker)
    definition = FieldDefinitionFactory(field_type=forms.IntegerField)
    page = _form(wizard_page(program, step="individual"))
    assert not page.select_one("[name=add-member_id]")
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
    url = wizard_page(program, data, "individual").url
    assert url.endswith("#fields")
    page = _form(wizard_page(program, url=url))
    assert page.select_one("#fields[open] summary").text.strip() == "Fields (2)"
    assert page.select_one("#fields #add-field:not([open])")
    assert page.select_one('#fields a[href="#field-local_age"]').text == "local_age"
    assert page.select_one('#field-local_age [value="remove_field:local_age"]')
    assert page.select_one("[name=flex_fields__local_age_required][checked]")
    assert page.select_one("[name=columns][value=flex_fields__local_age]:not([checked])")
    assert page.select_one('#field-local_age [value="edit_default:local_age"]')
    assert page.select_one("#field-local_age td").text.strip() == definition.name
    draft = session[f"programme_setup:{program.pk}"]
    step = draft["beneficiaries"]["individual"]
    assert step["fields"]["email"]["label"] == "Contact"
    assert "member_id" not in step["new_fields"]["local_age"]
    assert f"individual:definition:{definition.pk}" in draft["checksums"]
    change = prepare_review(program, draft).beneficiaries["individual"]
    copied, custom = change.fieldsets
    assert change.action == copied.action == "copy"
    assert custom.action == "create"
    assert custom.new_fields[0].name == "local_age"
    assert member.fieldset.fields.count() == 1


def test_add_field_rejects_invalid_structure_without_changing_draft(wizard_page, session):
    checker = DataCheckerFactory(fields=[("uid", IdentityField)])
    program = CountryProgramFactory(household_checker=checker)
    definition = FieldDefinitionFactory(field_type=IdentityField)
    page = _form(wizard_page(program, step="household"))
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
    for override in ({}, {"add-name": "UID"}, {"add-definition": -1}, {"add-label": ""}):
        errors = _form(wizard_page(program, data | override, "household"))
        assert errors.select_one("#fields[open] #add-field[open] .errorlist")
        assert errors.text.count("Please correct the errors below.") == 1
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


def test_deleted_definition_requires_cancel(added_age, wizard_page, session):
    program, definition, _ = added_age
    definition.delete()
    _cancel_conflict(wizard_page, session, program, "individual")


def test_remove_skips_alien_warning_only_after_success(added_age, wizard_page, session, rf):
    program, _, data = added_age
    data.update(
        version=session[f"programme_setup:{program.pk}"]["version"],
        action="remove_field:age",
        new_alien_field="age",
        flex_fields__age_label="Age",
    )
    invalid = _form(wizard_page(program, data | {"columns": []}, "individual"))
    assert "age is a DataChecker field." in invalid.text
    request = rf.post("/?step=individual", data)
    request.session = session
    request._messages = FallbackStorage(request)
    url = wizard_step(request, {"original": program}).url
    assert _form(wizard_page(program, url=url)).select_one("#fields[open] #add-field")
    assert not list(request._messages)


def test_remove_last_new_field_discards_only_its_settings(added_age, wizard_page, session):
    program, definition, data = added_age
    key = f"programme_setup:{program.pk}"
    draft = session[key]
    data.update(version=draft["version"], flex_fields__age_label="Age", columns=["name", "id", "flex_fields__age"])
    assert _form(wizard_page(program, data, "individual")).select_one("#fields[open] #add-field .errorlist")
    data.update(action="apply_defaults")
    data["default-age"] = "0"
    url = "/?step=individual&default=age"
    assert not _form(wizard_page(program, url=url)).select_one('[value="remove_field:age"]')
    assert wizard_page(program, data, url=url).status_code == 302
    page = _form(wizard_page(program, step="individual"))
    data.update(version=_data(page)["version"], action=page.select_one('[value="remove_field:age"]')["value"])
    failed = _form(wizard_page(program, data | {"columns": ["flex_fields__age"]}, "individual"))
    assert "Select at least one column" in failed.text
    assert failed.select_one("#show-all-columns[checked]")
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
    assert [item["value"] for item in section.select("datalist option")] == list(types)
    assert fieldset.validation not in section.text
    assert "Show validation rules" not in section.text
    example = "national_id" if group == "documents" else "bank"
    assert section.select_one(f'[name="{group}-field_prefix"][required][placeholder="e.g. {example}"]')
    assert ("Document type" if group == "documents" else "Account type") in section.text
    assert "not grouped" not in section.text
    assert page.select_one("button[type=submit]").has_attr("disabled")
    data = _data(page) | {"scope": "individual", "columns": ["name", "id"], "action": f"{group}:add"}
    for code in ("", "_", "%s_passport", "%S_passport", "bad_%s_%s", "x" * 30):
        invalid = _form(wizard_page(program, data | {f"{group}-field_prefix": code}, "individual"))
        assert invalid.select_one(f"#{group}[open] .errorlist")
        assert invalid.text.count("Please correct the errors below.") == 1
        assert not session[key]["beneficiaries"]

    for code, prefix in (
        (types[0], f"{types[0]}_"),
        (f"{types[0]}_", f"{types[0]}_"),
        ("local_ID", "local_id_"),
        ("x" * 29, "x" * 29 + "_"),
    ):
        data.update(version=session[key]["version"])
        assert wizard_page(program, data | {f"{group}-field_prefix": code}, "individual").status_code == 302
        page = _form(wizard_page(program, step="individual"))
        section = page.select_one(f"#{group}")
        assert session[key]["beneficiaries"]["individual"]["added_fieldsets"] == [
            {"fieldset_id": fieldset.pk, "prefix": prefix}
        ]
        assert not section.select_one(f'datalist option[value="{prefix[:-1]}"]')
        column = f"flex_fields__{prefix}number"
        assert len(page.select(f"[name=columns][value={column}]:not([checked])")) == 1
        assert not section.select_one("[name=columns]")
        assert section.select_one("details tbody th").text.strip() == f"{prefix}number"
        assert section.select_one(f'[value="edit_default:{prefix}number"]')
        assert "New" in section.text
        remove = page.select_one(f'#{group} button[value^="{group}:remove:new-"]')["value"]
        post = data | {"version": session[key]["version"], "action": remove, "columns": ["name", "id", column]}
        assert wizard_page(program, post, "individual").status_code == 302
        assert not session[key]["beneficiaries"]
        assert f"individual:fieldset:{fieldset.pk}" not in session[key]["checksums"]


@pytest.mark.parametrize(
    ("existing", "entered"),
    [("national_id", "national_id"), ("national_id", "NATIONAL_ID_"), ("National_ID", "national_id")],
)
def test_group_type_suggestions_and_legacy_prefixes(wizard_page, existing, entered):
    doc = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME, group="documents")
    FlexFieldFactory(fieldset=doc, name="number", definition__field_type=forms.CharField)
    member = DataCheckerFieldsetFactory(fieldset=doc, prefix=f"{existing}_")
    for prefix in ("", "legacy_%s_id"):
        DataCheckerFieldsetFactory(checker=member.checker, fieldset=doc, prefix=prefix)
    program = CountryProgramFactory(individual_checker=member.checker)
    page = _form(wizard_page(program, step="individual"))
    assert page.select_one("#documents #field-number")
    assert page.select_one("#documents #field-legacy_number_id")
    assert page.select_one(f"#documents #field-{existing}_number")
    assert "No prefix" in page.select_one("#documents").text
    assert not page.select_one('#documents datalist option[value="national_id"]')
    data = _data(page) | {"scope": "individual", "action": "documents:add", "documents-field_prefix": entered}
    duplicate = _form(wizard_page(program, data, "individual"))
    assert "already been added" in duplicate.select_one("#documents .errorlist").text
    removed = wizard_page(program, data | {"action": f"documents:remove:{member.pk}"}, "individual")
    page = _form(wizard_page(program, url=removed.url))
    assert page.select_one("#documents del").get_text(strip=True) == existing
    assert not page.select_one('#documents datalist option[value="national_id"]')
    retry = _form(wizard_page(program, data | _data(page), "individual"))
    assert "Undo" in retry.select_one("#documents .errorlist").text


def test_deleted_group_template_requires_cancel(wizard_page, session):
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
    _cancel_conflict(wizard_page, session, program, "individual")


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
    assert page.select_one("#fields summary").text.strip() == "Fields (0)"
    assert page.select_one("#fields #add-field summary")
    assert not page.select_one("#fields table")
    data = _data(page) | {"scope": "individual", "action": f"documents:remove:{member.pk}"}
    failed = _form(wizard_page(program, data | {"columns": ["flex_fields__id_number"]}, "individual"))
    assert failed.select_one("#show-all-columns[checked]")
    assert "Select at least one column" in failed.text
    assert not session[key]["beneficiaries"]
    assert wizard_page(program, data, "individual").status_code == 302
    page = _form(wizard_page(program, step="individual"))
    assert not page.select_one("[name=columns][value=flex_fields__id_number]")
    assert page.select_one("[name=columns][value=flex_fields__id_alt_number]")
    assert not page.select_one('#defaults, [value="edit_default:id_number"]')
    assert page.select_one('#documents [value="edit_default:id_alt_number"]')
    assert page.select_one("#documents del").get_text(strip=True) == "id"
    assert "id_number" not in page.select_one("#documents").text
    assert prepare_review(program, session[key]).beneficiaries["individual"].clear_defaults == {"id_number"}
    data = _data(page) | {"scope": "individual", "columns": ["id"]}
    duplicate = data | {"action": "documents:add", "documents-field_prefix": "id_"}
    assert "Undo" in _form(wizard_page(program, duplicate, "individual")).select_one("#documents .errorlist").text
    undo = page.select_one('#documents [value^="documents:undo:"]')["value"]
    assert wizard_page(program, data | {"action": undo}, "individual").status_code == 302
    assert not prepare_review(program, session[key]).kinds
    restored = _form(wizard_page(program, step="individual"))
    assert "123" in restored.select_one("#defaults").text
    edit = restored.select_one('#defaults button[value="edit_default:id_number"]')
    assert restored.select_one("[name=columns][value=flex_fields__id_number][checked]")
    data = _data(restored) | {"scope": "individual", "action": edit["value"]}
    editor = _form(wizard_page(program, url=wizard_page(program, data, "individual").url))
    row = editor.select_one("#documents[open] details[open] #field-id_number")
    assert row.select_one("[name=default-id_number]")["value"] == "123"
    assert not editor.select_one("#fields[open], #documents details[open] #field-id_alt_number")


def test_household_keeps_manually_attached_document_in_the_field_table(wizard_page):
    member = DataCheckerFieldsetFactory(fieldset__name=constants.DOCUMENT_FIELDSET_NAME, prefix="id_")
    FlexFieldFactory(fieldset=member.fieldset, name="number", definition__field_type=forms.CharField)
    program = CountryProgramFactory(household_checker=member.checker, household_columns="id\nflex_fields__id_number")
    page = _form(wizard_page(program, step="household"))
    assert page.select_one("#fields table #field-id_number")
    assert page.select_one("[name=columns][value=flex_fields__id_number][checked]")
    assert not page.select_one(
        "#documents, [name=flex_fields__id_number_required], [name=flex_fields__id_number_label]"
    )


@pytest.mark.parametrize(
    ("group", "template"),
    [("documents", constants.DOCUMENT_FIELDSET_NAME), ("accounts", constants.ACCOUNT_FIELDSET_NAME)],
)
def test_undo_restores_the_latest_column_selection(wizard_page, session, group, template):
    member = DataCheckerFieldsetFactory(fieldset__name=template, fieldset__group=group, prefix="local_")
    for name in ("number", "country"):
        FlexFieldFactory(fieldset=member.fieldset, name=name, definition__field_type=forms.CharField)
    program = CountryProgramFactory(
        individual_checker=member.checker, individual_columns="id\nflex_fields__local_number"
    )
    page = _form(wizard_page(program, step="individual"))
    data = _data(page) | {
        "scope": "individual",
        "action": f"{group}:remove:{member.pk}",
        "columns": ["id", "flex_fields__local_country"],
    }
    page = _form(wizard_page(program, url=wizard_page(program, data, "individual").url))
    assert _data(page)["columns"] == ["id"]
    undo = _data(page) | {"scope": "individual", "action": f"{group}:undo:{member.pk}", "columns": []}
    forged = _form(wizard_page(program, undo | {"columns": ["flex_fields__local_number"]}, "individual"))
    assert forged.select_one("#show-all-columns[checked]")
    assert wizard_page(program, undo, "individual").status_code == 302
    restored = _form(wizard_page(program, step="individual"))
    assert _data(restored)["columns"] == ["flex_fields__local_country"]
    draft = session[f"programme_setup:{program.pk}"]
    assert prepare_review(program, draft).beneficiaries["individual"].columns == ["flex_fields__local_country"]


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
