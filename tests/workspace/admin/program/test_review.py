import json

import pytest
from constance.test import override_config
from django import forms
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from django_celery_results.models import TaskResult
from hope_flex_fields.fields import FlexImageField, IdentityField
from hope_flex_fields.models import DataChecker
from strategy_field.utils import fqn
from testutils.factories import (
    AreaFactory,
    AsyncJobFactory,
    CountryProgramFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
    HouseholdFactory,
    IndividualFactory,
    MappingImporterFactory,
    RdpFactory,
    SuperUserFactory,
)
from testutils.perms import user_grant_permissions
from testutils.utils import select_office

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.account_attachments import AccountAttachmentsField
from country_workspace.contrib.hope.beneficiary_reference import BeneficiaryReferenceModelChoiceField
from country_workspace.contrib.hope.geo import Admin1Choice, CountryChoice
from country_workspace.models import Individual, MappingImporter, Rdp, UserRole
from country_workspace.utils.flex_fields import CustomMultipleChoiceField
from country_workspace.workspaces.admin.cleaners.validate import validate_queryset

pytestmark = pytest.mark.django_db


@pytest.fixture
def app(django_app_factory, settings):
    settings.CSRF_COOKIE_SECURE = False
    app = django_app_factory(csrf_checks=True)
    app.set_user(SuperUserFactory())
    return app


def _page(app, program, step=""):
    url = reverse("workspace:workspaces_countryprogram_setup_wizard", args=[program.pk])
    return app.get(f"{url}?step={step}").forms["programme-setup"]


def _next(form, action):
    return form.submit("action", value=action).follow().forms["programme-setup"]


def _rows(review, scope="individual"):
    return [tuple(row.stripped_strings) for row in review.response.html.select(f"#review-{scope} tbody tr")]


def _checker(review):
    title = review.response.html.select_one("#review-individual > p.type-value")
    label = " ".join(title.find_all(string=True, recursive=False))
    return f"{' '.join(label.split())} {title.strong.text}"


@pytest.mark.parametrize("social", [False, True])
def test_review_skips_field_steps_and_only_saves_once(app, social):
    program = CountryProgramFactory(is_social_worker_program=social, individual_checker=None, beneficiary_group=None)
    checker = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME if social else constants.INDIVIDUAL_CHECKER_NAME)
    mapping = MappingImporterFactory(office=program.country_office, data_checker=checker)
    label = "People" if social else "Individual"
    expected = f"{program.unicef_id} {label}"
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        old = _next(settings, "review")
        review = _page(app, program, "review")
        assert old["review_id"].value != review["review_id"].value
        assert ("Alien Validation Enabled", "Yes → No") in _rows(review, "settings")
        assert _checker(review) == f"New DataChecker · {expected}"
        assert f"Based on {checker.name}" in review.text
        assert mapping.name in review.text
        assert not review["copy"].checked
        steps = ["settings", "individual"] if social else ["settings", "household", "individual"]
        edit_buttons = '#programme-setup section button[name="action"]'
        assert [button["value"] for button in review.response.html.select(edit_buttons)] == steps
        assert review.response.html.select_one("#review-individual h2").text.strip() == label
        old.submit("action", value="cancel")
        old.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker is None
        assert program.alien_validation_enabled
        assert review.submit("action", value="save").location.endswith(program.get_change_url())
        program.refresh_from_db()
        assert program.individual_checker.name == expected
        assert not program.individual_checker.mapping_importers.exists()
        assert not program.alien_validation_enabled
        page = _next(_page(app, program), "review")
        assert page.text.count("No changes") == 1
        assert "No changes to save" in page.text
        assert [button["value"] for button in page.response.html.select(edit_buttons)] == steps
        assert not page.response.html.select_one('#programme-setup :is(table, [value="save"])')
        assert page.response.html.select_one('#programme-setup [value="cancel"]').text.strip() == "Back to Programme"


@pytest.mark.parametrize("when", ["review", "save"])
def test_configuration_conflict_only_allows_cancelling_the_draft(app, when):
    program = CountryProgramFactory(beneficiary_group__group_label="School")
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        fields = _next(settings, "next")
        fields["columns"] = ["id"]
        review = _next(fields, "review")
        program.household_columns = "name"
        program.save(update_fields=["household_columns"])

        if when == "save":
            conflict = review.submit("action", value="save").forms["programme-setup"]
        else:
            conflict = _page(app, program, "review")
        assert "Configuration changed on step School." in conflict.text
        assert "All unsaved changes will be discarded." in conflict.text
        buttons = conflict.response.html.select('#programme-setup button[name="action"]')
        assert [button["value"] for button in buttons] == ["cancel"]
        assert conflict.submit("action", value="cancel").location.endswith(program.get_change_url())
        program.refresh_from_db()
        assert program.alien_validation_enabled
        assert program.household_columns == "name"
        assert "No changes to save" in _next(_page(app, program), "review").text


def test_beneficiary_labels_do_not_replace_column_or_step_keys(app):
    program = CountryProgramFactory(
        beneficiary_group__group_label="School",
        beneficiary_group__member_label="Student",
        individual_columns="id",
    )
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        assert "School" in fields.response.html.select_one('#programme-setup [role="group"]').text
        fields["columns"] = ["id", "household"]
        review = _next(fields, "review")
        assert _rows(review) == [("Columns", "Added · School")]
        for step, label in (("settings", "Programme Settings"), ("household", "School"), ("individual", "Student")):
            section = review.response.html.select_one(f"#review-{step}")
            assert section.h2.text.strip() == label
            assert section.select_one(f'button[value="{step}"]')["aria-label"] == f"Edit {label}"
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_columns_for(Individual) == ["id", "household"]


def test_review_only_lists_added_and_removed_columns(app, mocker):
    checker = DataCheckerFactory(fields=[("email", forms.CharField), ("name", forms.CharField)])
    program = CountryProgramFactory(individual_checker=checker, individual_columns="name\nid\nflex_fields__email")
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields["columns"] = ["id", "flex_fields__email", "flex_fields__name"]
        access = mocker.patch("country_workspace.workspaces.admin.program.wizard.mappings.can_access_mappings")
        review = _next(fields, "review")
        access.assert_not_called()
        assert _rows(review) == [("Columns", "Added · name", "Removed · Name")]
        assert not review.response.html.select("#review-individual > p.type-value")
        for step in ("settings", "household"):
            section = review.response.html.select_one(f"#review-{step}")
            assert "No changes" in section.text
            assert not section.table
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker == checker
        assert program.get_columns_for(Individual) == ["id", "flex_fields__email", "flex_fields__name"]


@pytest.fixture
def source():
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("age", forms.IntegerField)])
    program = CountryProgramFactory(individual_checker=checker)
    mapping = MappingImporterFactory(office=program.country_office, data_checker=checker, rules="years=age")
    return program, mapping


def _copy_review(app, program):
    fields = _page(app, program, "individual")
    fields["flex_fields__age_label"] = "Local age"
    return _next(fields, "review")


def test_review_unchanged_copy_preserves_validation_with_an_unfinished_rdp(app, source):
    program, mapping = source
    checked = HouseholdFactory(batch__program=program, last_checked=timezone.now(), individuals=[])
    RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
    with select_office(app, program.country_office, program):
        review = _next(_page(app, program), "review")
        assert _checker(review) == f"New DataChecker · {program.unicef_id} Individual"
        assert not _warnings(review)
        assert not review["copy"].checked
        review["copy"] = True
        review.submit("action", value="save")
        program.refresh_from_db()
        checked.refresh_from_db()
        assert checked.last_checked is not None
        assert program.individual_checker != mapping.data_checker
        assert program.individual_checker.mapping_importers.get().rules == mapping.rules


def test_review_explains_missing_programme_code_when_copying(app, source):
    program, _ = source
    program.code = None
    program.save(update_fields=["code"])
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        message = _blocker(review).text.lower()
        assert "programme code" in message
        assert "office slug" in message
        assert not review.response.html.select_one('#programme-setup [value="save"]')


def test_review_help_is_scoped_to_each_beneficiary(app):
    program = CountryProgramFactory(
        household_checker__name=constants.HOUSEHOLD_CHECKER_NAME,
        individual_checker__name=constants.INDIVIDUAL_CHECKER_NAME,
    )
    for checker in (program.household_checker, program.individual_checker):
        MappingImporterFactory(office=program.country_office, data_checker=checker)
    with select_office(app, program.country_office, program):
        review = _next(_page(app, program), "review")
        targets = set()
        for scope in ("household", "individual"):
            section = review.response.html.select_one(f"#review-{scope}")
            buttons = section.select('button[type="button"][popovertarget]')
            assert len(buttons) == 2
            for button in buttons:
                target = button["popovertarget"]
                assert target not in targets
                targets.add(target)
                assert section.find(id=target, popover=True).get_text(strip=True)


def test_review_shows_generated_name_and_only_copies_selected_mapping(app, source):
    program, mapping = source
    MappingImporterFactory(office=program.country_office, data_checker=program.individual_checker, name="Z")
    foreign = MappingImporterFactory(data_checker=program.individual_checker, name="Foreign")
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        assert foreign.name not in review.text
        expected = f"{program.unicef_id} Individual"
        assert _checker(review) == f"New DataChecker · {expected}"
        assert f"Based on {mapping.data_checker.name}" in review.text
        assert "Currently using" not in review.text
        assert review.response.html.select_one("#review-individual details:not([open]) pre")
        summary = review.response.html.select_one("#review-individual details summary")
        assert summary.strong.text == mapping.name
        assert mapping.data_checker.name not in summary.text
        assert "Fieldset details" not in review.text
        assert not review.response.html.select('#programme-setup [name^="name-"]')
        review.get("copy", index=0).checked = True
        review = _next(_next(review, "individual"), "review")
        assert review.response.html.select_one('#review-individual [name="copy"][checked]')
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker.name == expected
        copy = program.individual_checker.mapping_importers.get()
        assert (copy.name, copy.rules, copy.description) == (f"{mapping.name} (2)", mapping.rules, mapping.description)
        assert copy.office == program.country_office
        assert copy.created_by_id
        assert mapping.data_checker.mapping_importers.filter(pk=mapping.pk).exists()


def test_review_shows_source_when_copying_a_different_checker(app):
    current = DataCheckerFactory(fields=[("age", forms.IntegerField), ("legacy", forms.CharField)])
    standard = DataCheckerFactory(
        name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("age", forms.IntegerField), ("email", forms.CharField)]
    )
    program = CountryProgramFactory(individual_checker=current)
    mapping = MappingImporterFactory(
        office=program.country_office, data_checker=current, rules="src=legacy\n src = age\nold=legacy"
    )
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        fields = _next(_next(settings, "next"), "next")
        fields["flex_fields__age_label"] = "Local age"
        review = _next(fields, "review")
        expected = f"{program.unicef_id} Individual"
        assert _checker(review) == f"New DataChecker · {expected}"
        assert f"Currently using {current.name}" in review.text
        assert f"Based on {standard.name}" in review.text
        assert "old=legacy" in _warnings(review)
        assert "src=legacy" not in _warnings(review)
        review["copy"] = True
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker.name == expected
        assert "email" in program.individual_checker.get_form_class().base_fields
        assert program.individual_checker.mapping_importers.get().rules == mapping.rules


def test_switch_does_not_list_label_and_required_restored_to_current_values(app):
    current = DataCheckerFactory(fields=[("code", forms.CharField)])
    current.fieldsets.get().fields.update(attrs={"label": "Local", "required": True})
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("code", forms.CharField)])
    standard.fieldsets.get().fields.update(attrs={"label": "Standard", "required": False})
    program = CountryProgramFactory(individual_checker=current)
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        fields = _next(_next(settings, "next"), "next")
        fields["flex_fields__code_label"] = "Local"
        fields["flex_fields__code_required"] = True
        review = _next(fields, "review")
        assert "New DataChecker" in _checker(review)
        assert not _rows(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker.fieldsets.get().fields.get().attrs == {"label": "Local", "required": True}


def test_switch_to_configured_default_lists_only_removed_fields_and_affected_settings(app):
    current = DataCheckerFactory(fields=[("code", forms.CharField)])
    default = DataCheckerFactory(name="Regional template", fields=[("new_name", forms.CharField)])
    program = CountryProgramFactory(
        individual_checker=current,
        individual_columns="id\nflex_fields__code",
        system_fields={"default_fields": {"individual": {"code": "GH"}}},
    )
    with (
        override_config(DEFAULT_INDIVIDUAL_DATACHECKER_PK=default.pk),
        select_office(app, program.country_office, program),
    ):
        settings = _page(app, program)
        settings["individual_checker"] = str(default.pk)
        review = _next(settings, "review")
        assert _checker(review) == f"New DataChecker · {program.unicef_id} Individual"
        assert f"Based on {default.name}" in review.text
        assert "No changes" not in review.response.html.select_one("#review-settings").text
        assert "new_name" not in review.text
        assert "Mapping Importers" not in review.text
        assert _rows(review) == [("Columns", "Removed · code"), ("code", "Default · GH → Cleared")]
        assert not _warnings(review)
        assert review.response.html.select_one("#review-individual details:not([open]) li").text.strip() == "code"


def test_changed_mapping_rolls_back_configuration(app, source):
    program, mapping = source
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        review["copy"] = True
        MappingImporter.objects.filter(pk=mapping.pk).update(rules="new=age")
        retry = review.submit("action", value="save").forms["programme-setup"]
        assert "Review the configuration again" in retry.text
        assert "new=age" in retry.text
        assert not retry["copy"].checked
        program.refresh_from_db()
        assert program.individual_checker == mapping.data_checker
        assert not DataChecker.objects.filter(name=f"{program.unicef_id} Individual").exists()


@pytest.mark.parametrize("view", [True, False])
def test_mapping_rights_are_independent_of_programme_changes(app, user, source, view):
    program, mapping = source
    permissions = ["workspaces.change_countryprogram"]
    if view:
        permissions.append("country_workspace.view_mappingimporter")
    app.set_user(user)
    with (
        user_grant_permissions(user, permissions, program),
        select_office(app, program.country_office, program),
    ):
        review = _copy_review(app, program)
        assert (mapping.name in review.text) is view
        assert (mapping.rules in review.text) is view
        assert "Select the mappings to copy" not in review.text
        assert "copy" not in review.fields
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker != mapping.data_checker
        assert not program.individual_checker.mapping_importers.exists()


def test_switch_to_default_offers_both_mapping_sources_and_warns_about_lost_targets(app, source):
    _, mapping = source
    current = DataCheckerFactory(fields=[("legacy", forms.CharField)])
    program = CountryProgramFactory(country_office=mapping.office, individual_checker=current)
    local = MappingImporterFactory(office=mapping.office, data_checker=current, rules="external=legacy")
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(mapping.data_checker_id)
        review = _next(settings, "review")
        assert f"Based on {mapping.data_checker.name}" in review.text
        assert f"Currently using {current.name}" in review.text
        summaries = {s.text: s.parent.text for s in review.response.html.select("#review-individual summary strong")}
        assert mapping.data_checker.name in summaries[mapping.name]
        assert current.name in summaries[local.name]
        assert "Select the mappings to copy" in review.text
        assert len(review.fields["copy"]) == 2
        assert not any(box.checked for box in review.fields["copy"])
        assert "external=legacy" in review.response.html.select_one("#review-individual p.wizard-warning code").text
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker.fieldsets.get() == mapping.data_checker.fieldsets.get()
        assert not program.individual_checker.mapping_importers.exists()


def test_switch_warns_when_an_image_becomes_text_without_removing_the_column(app):
    current = DataCheckerFactory(fields=[("photo", FlexImageField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("photo", forms.CharField)])
    program = CountryProgramFactory(individual_checker=current, individual_columns="flex_fields__photo")
    IndividualFactory(household=None, batch__program=program, blob_hashes={"photo": "existing"})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert "HOPE Storage" in _warnings(review)
        assert "Removed fields" not in review.text
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker != standard
        assert program.individual_checker.fieldsets.get() == standard.fieldsets.get()
        assert program.get_columns_for(Individual) == ["flex_fields__photo"]


def test_review_warns_when_removing_a_document_from_an_existing_checker(app):
    member = DataCheckerFieldsetFactory(fieldset__name=constants.DOCUMENT_FIELDSET_NAME, prefix="id_")
    FlexFieldFactory(fieldset=member.fieldset, name="image", definition__field_type=FlexImageField)
    program = CountryProgramFactory(individual_checker=member.checker, individual_columns="id\nflex_fields__id_image")
    IndividualFactory(household=None, batch__program=program, last_checked=timezone.now())
    MappingImporterFactory(office=program.country_office, data_checker=member.checker, rules="photo=id_image")
    with select_office(app, program.country_office, program):
        fields = _next(_page(app, program, "individual"), f"documents:remove:{member.pk}")
        review = _next(fields, "review")
        assert _checker(review) == f"Updated DataChecker · {member.checker.name}"
        assert not review.response.html.select_one("#review-individual > p.type-value button")
        assert _rows(review) == [("Columns", "Removed · id_image"), ("Documents", "Removed · id")]
        assert review.response.html.select_one("#review-individual details li").text.strip() == "id_image"
        assert "HOPE Storage" in _warnings(review)
        assert "Columns removed with their fields" not in _warnings(review)
        assert "photo=id_image" in review.response.html.select_one("#review-individual p.wizard-warning code").text
        assert "copy" not in review.fields


def test_review_warns_only_about_rules_mapping_to_removed_account_fields(app):
    member = DataCheckerFieldsetFactory(fieldset__name=constants.ACCOUNT_FIELDSET_NAME, prefix="mobile_")
    for name in ("number", "financial_institution", "data", "attachments"):
        FlexFieldFactory(fieldset=member.fieldset, name=name, definition__field_type=forms.CharField)
    program = CountryProgramFactory(individual_checker=member.checker)
    affected = [
        "contact=mobile_number",
        "phone=account__mobile__number",
        "provider=account__mobile__financial_institution",
        "branch=account__mobile__branch",
        "photo=account__mobile__attachment_1",
    ]
    rules = [
        "bad=account__unknown__number",
        "other=account__bank__number",
        "fee=account__mobile__fee",
        "account__mobile__fee=other_field",
        *affected,
    ]
    MappingImporterFactory(office=program.country_office, data_checker=member.checker, rules="\n".join(rules))

    with select_office(app, program.country_office, program):
        fields = _next(_page(app, program, "individual"), f"accounts:remove:{member.pk}")
        review = _next(fields, "review")
        (warning,) = review.response.html.select("#review-individual p.wizard-warning:has(code)")
        assert "Update the rules in Mappings" in warning.text
        assert [rule.text for rule in warning.select("code")] == affected


def test_review_groups_added_accounts_and_new_fields(app):
    program = CountryProgramFactory()
    accounts = FieldsetFactory(name=constants.ACCOUNT_FIELDSET_NAME, group="accounts")
    FlexFieldFactory(fieldset=accounts, name="number", definition__field_type=forms.CharField)
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields["accounts-field_prefix"] = "local"
        fields = _next(fields, "accounts:add")
        fields["add-name"] = "Local ID"
        fields["add-definition"] = str(definition.pk)
        fields["add-label"] = "Local code"
        fields = _next(fields, "add_field")
        editor = _next(fields, "edit_default:local_id")
        editor["default-local_id"] = "unknown"
        review = _next(editor, "review")
        assert len(review.response.html.select("#review-individual table")) == 1
        assert _rows(review) == [
            ("Accounts", "Added · local"),
            ("local_id", f"New field · {definition.name} · Optional", "Label · Local code", "Default · unknown"),
        ]


def test_review_warns_only_for_new_fields_with_empty_choices_and_allows_save(app) -> None:
    program = CountryProgramFactory(individual_checker=DataCheckerFactory(fields=[("existing", forms.ChoiceField)]))
    definitions = {
        "activities": FieldDefinitionFactory(field_type=forms.MultipleChoiceField),
        "country": FieldDefinitionFactory(field_type=CountryChoice),
        "currency": FieldDefinitionFactory(field_type=forms.ChoiceField, attrs={"choices": [["EUR", "Euro"]]}),
        "school_type": FieldDefinitionFactory(field_type=forms.ChoiceField),
    }
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        for name, definition in definitions.items():
            fields["add-name"] = fields["add-label"] = name
            fields["add-definition"] = str(definition.pk)
            fields["add-required"] = name == "school_type"
            fields = _next(fields, "add_field")

        review = _next(fields, "review")
        warnings = review.response.html.select("#review-individual .wizard-warning")
        assert len(warnings) == 1
        assert "No choices are configured for activities, school_type." in warnings[0].text
        assert review.submit("action", value="save").location.endswith(program.get_change_url())


def test_expired_change_role_cannot_save_with_active_view_role(app, user):
    program = CountryProgramFactory()
    app.set_user(user)
    with (
        user_grant_permissions(user, "workspaces.change_countryprogram", program) as editor,
        user_grant_permissions(user, "workspaces.view_countryprogram", program),
        select_office(app, program.country_office, program),
    ):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        review = _next(settings, "review")
        UserRole.objects.filter(group=editor.group).update(expires=timezone.localdate())
        review.submit("action", value="save", status=403)
        program.refresh_from_db()
        assert program.alien_validation_enabled


def test_add_first_alien_field_while_editing_a_default(app) -> None:
    checker = DataCheckerFactory(fields=[("age", forms.IntegerField)])
    program = CountryProgramFactory(individual_checker=checker, ind_alien_columns_to_ignore=None)
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:age")
        editor["new_alien_field"] = "trace_id"
        editor["default-age"] = "invalid"
        invalid = editor.submit("action", value="add_alien_field").forms["programme-setup"]
        assert "Enter a whole number" in invalid.text
        assert invalid["new_alien_field"].value == "trace_id"

        invalid["default-age"] = "15"
        fields = _next(invalid, "add_alien_field")
        assert fields["alien_fields"].checked
        assert "Alien Fields to Ignore (1)" in fields.text
        _next(fields, "review").submit("action", value="save")

    program.refresh_from_db()
    assert program.ind_alien_columns_to_ignore == "trace_id"
    assert program.get_default_fields_for(Individual) == {"age": 15}


def test_review_shows_only_changes_to_ignored_alien_fields(app):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="audit\nend\ndeviceid")
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "household")
        fields["new_alien_field"] = "trace_id"
        review = _next(fields, "review")
        assert _rows(review, "household") == [("Alien Fields to Ignore", "Added · trace_id")]

        fields = _next(review, "household")
        fields.get("alien_fields", index=1).checked = False
        fields.get("alien_fields", index=2).checked = False
        review = _next(fields, "review")
        assert _rows(review, "household") == [("Alien Fields to Ignore", "Added · trace_id", "Removed · end, deviceid")]
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore == "audit\ntrace_id"


def test_job_queued_after_review_blocks_clearing_all_alien_fields(app):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="audit")
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "household")
        fields.get("alien_fields", index=0).checked = False
        review = _next(fields, "review")
        AsyncJobFactory(program=program, curr_async_result_id="queued")
        blocked = review.submit("action", value="save").forms["programme-setup"]
        assert "conflicting background job" in _blocker(blocked).text
        assert _rows(blocked, "household") == [("Alien Fields to Ignore", "Removed · audit")]
        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore == "audit"


def test_validation_job_blocks_save_but_keeps_alien_field_review(app):
    program = CountryProgramFactory(hh_alien_columns_to_ignore="audit\ndeviceid")
    HouseholdFactory(batch__program=program, last_checked=timezone.now())
    RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
    job = AsyncJobFactory(program=program, action=fqn(validate_queryset), curr_async_result_id="validating")
    result = TaskResult.objects.create(task_id=job.curr_async_result_id, status="STARTED")
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "household")
        fields.get("alien_fields", index=1).checked = False
        blocked = _next(fields, "review")
        assert _rows(blocked, "household") == [("Alien Fields to Ignore", "Removed · deviceid")]
        assert "conflicting background job" in _blocker(blocked).text
        assert _blocker(blocked).a["href"] == reverse("workspace:workspaces_countryasyncjob_change", args=[job.pk])
        assert "Existing validation results" not in blocked.text
        assert _blocker(blocked).button.text.strip() == "Check again"
        assert not blocked.response.html.select_one('#programme-setup [value="save"]')

        result.status = "SUCCESS"
        result.save()
        app.post(
            blocked.response.request.path_qs,
            {
                "csrfmiddlewaretoken": blocked["csrfmiddlewaretoken"].value,
                "review_id": blocked["review_id"].value,
                "action": "save",
            },
            status=400,
        )
        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore == "audit\ndeviceid"
        review = _next(blocked, "review")
        assert "Check again" not in review.text
        assert _rows(review, "household") == _rows(blocked, "household")
        assert "conflicting background job" not in review.text
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.hh_alien_columns_to_ignore == "audit"


@pytest.mark.parametrize("access", ["view", "change", None])
def test_blocking_job_link_respects_permissions(app, user, access):
    program = CountryProgramFactory()
    job = AsyncJobFactory(program=program, action=fqn(validate_queryset), curr_async_result_id="queued")
    permissions = ["workspaces.change_countryprogram"]
    if access:
        permissions.append(f"workspaces.{access}_countryasyncjob")
    app.set_user(user)
    with user_grant_permissions(user, permissions, program), select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        review = _next(settings, "review")
        assert _rows(review, "settings") == [("Alien Validation Enabled", "Yes → No")]
        assert "conflicting background job" in _blocker(review).text
        url = reverse("workspace:workspaces_countryasyncjob_change", args=[job.pk])
        assert (url in review.text) is bool(access)
        if access:
            job_page = app.get(url)
            assert bool(job_page.html.select_one('input[name="description"]')) is (access == "change")


@pytest.mark.parametrize("expired", [True, False])
def test_blocking_job_link_requires_an_active_role_for_this_programme(app, user, expired):
    program = CountryProgramFactory()
    other = CountryProgramFactory(country_office=program.country_office)
    job = AsyncJobFactory(program=program, action=fqn(validate_queryset), curr_async_result_id="queued")
    app.set_user(user)
    with (
        user_grant_permissions(user, "workspaces.change_countryprogram", program),
        user_grant_permissions(user, "workspaces.view_countryasyncjob", program if expired else other) as viewer,
        select_office(app, program.country_office, program),
    ):
        if expired:
            UserRole.objects.filter(group=viewer.group).update(expires=timezone.localdate())
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        review = _next(settings, "review")
        assert "conflicting background job" in _blocker(review).text
        assert reverse("workspace:workspaces_countryasyncjob_change", args=[job.pk]) not in review.text


def test_new_rdp_blocks_save_and_keeps_edits(app, source):
    program, mapping = source
    HouseholdFactory(batch__program=program, last_checked=timezone.now())
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        assert "all checked active records" in review.text
        RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
        blocked = review.submit("action", value="save").forms["programme-setup"]
        assert _rows(blocked) == _rows(review)
        assert blocked.text.count("unfinished RDP") == 1
        assert "unfinished RDP" in _blocker(blocked).text
        assert not blocked.response.html.select_one('#programme-setup [value="save"]')
        assert blocked.response.html.select_one('#programme-setup [value="cancel"]')
        assert not blocked.response.html.select_one('#programme-setup [value="restart"]')
        blocked["copy"] = True
        blocked = _next(blocked, "review")
        assert blocked["copy"].checked
        assert "unfinished RDP" in _blocker(blocked).text
        fields = _next(blocked, "individual")
        assert fields["flex_fields__age_label"].value == "Local age"
        assert _next(fields, "review")["copy"].checked
        program.refresh_from_db()
        assert program.individual_checker == mapping.data_checker


def _blocker(review):
    return review.response.html.select_one("#programme-setup .errors[role=alert]")


def _warnings(review):
    return " ".join(p.text for p in review.response.html.select("#programme-setup .wizard-warning"))


def _program_with_defaults(checker, defaults):
    return CountryProgramFactory(individual_checker=checker, system_fields={"default_fields": {"individual": defaults}})


@pytest.mark.parametrize(
    ("control", "value", "row"),
    [
        ("columns", ["id"], ("Columns", "Removed · Name")),
        ("flex_fields__country_label", "Country of residence", ("country", "Label · country → Country of residence")),
    ],
)
def test_changing_columns_or_label_leaves_an_outdated_choice_default_alone(app, control, value, row):
    checker = DataCheckerFactory(fields=[("country", forms.ChoiceField)])
    checker.fieldsets.get().fields.update(attrs={"choices": [["PE", "Peru"]]})
    program = _program_with_defaults(checker, {"country": "CL"})
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields[control] = value
        review = _next(fields, "review")
        assert _rows(review) == [row]
        assert not _warnings(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        if control == "columns":
            assert program.get_columns_for(Individual) == value
        else:
            assert program.individual_checker.fieldsets.get().fields.get().attrs["label"] == value
        assert program.get_default_fields_for(Individual) == {"country": "CL"}


@pytest.mark.parametrize(
    ("code", "display"), [("HOST", "HOST (Host family)"), ("disabled", "disabled"), ("0", "0 (No)")]
)
def test_review_groups_field_edits_and_displays_choice_labels_once(app, code, display):
    checker = DataCheckerFactory(fields=[("items", forms.ChoiceField)])
    checker.fieldsets.get().fields.update(
        attrs={
            "required": False,
            "label": "Old",
            "choices": [["A", "First"], ["HOST", "Host family"], ["disabled", "disabled"], [0, "No"]],
        }
    )
    program = _program_with_defaults(checker, {"items": "A"})
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields["flex_fields__items_label"] = "New"
        fields["flex_fields__items_required"] = True
        editor = _next(fields, "edit_default:items")
        editor["default-items"] = code
        review = _next(editor, "review")
        assert _rows(review) == [("items", "Label · Old → New", "Required · No → Yes", f"Default · A → {display}")]


@pytest.mark.parametrize(("value", "valid"), [("A,B", True), ("A,X", False)])
def test_switch_validates_string_default_for_multiple_choice(app, value, valid):
    current = DataCheckerFactory(fields=[("partners", forms.CharField)])
    standard = DataCheckerFactory(
        name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("partners", CustomMultipleChoiceField)]
    )
    standard.fieldsets.get().fields.update(attrs={"choices": [["A", "First"], ["B", "Second"]]})
    program = _program_with_defaults(current, {"partners": value})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert not _warnings(review)
        assert bool(review.response.html.select_one('#programme-setup [value="save"]')) is valid
        if not valid:
            assert "partners" in _blocker(review).text


@pytest.mark.parametrize(("codes", "display"), [(["A", "B"], "A, B"), (["A, B"], '["A, B"]')])
def test_multiple_choice_default_display_and_save(app, codes, display):
    checker = DataCheckerFactory(fields=[("partners", forms.MultipleChoiceField)])
    checker.fieldsets.get().fields.update(attrs={"choices": [[key, key] for key in ("A", "B", "A, B")]})
    program = _program_with_defaults(checker, {"partners": ["B"]})
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:partners")
        editor["default-partners"] = codes
        fields = _next(editor, "apply_defaults")
        assert fields.response.html.select_one("#defaults dd").get_text(" ", strip=True) == f"· {display}"
        assert fields.response.html.select_one("#default-partners button").text.strip().endswith(display)
        review = _next(fields, "review")
        assert _rows(review) == [("partners", f"Default · B → {display}")]
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"partners": codes}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (["A"], '["A", {}, []]', '["A"] → ["A", {}, []]'),
        ({"x": True}, '{"city": "Chañaral"}', '{"x": true} → {"city": "Chañaral"}'),
        ("0", "0", '"0" → 0'),
        (0, "1.5", "0 → 1.5"),
        ("Yes", "true", '"Yes" → true'),
        (True, "false", "true → false"),
    ],
)
def test_review_formats_json_like_the_fields_summary(app, old, new, expected):
    checker = DataCheckerFactory(fields=[("data", forms.JSONField)])
    program = _program_with_defaults(checker, {"data": old})
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:data")
        editor["default-data"] = new
        fields = _next(editor, "apply_defaults")
        assert new in fields.response.html.select_one("#defaults").text
        review = _next(fields, "review")
        assert _rows(review) == [("data", f"Default · {expected}")]
        assert review.submit("action", value="save").status_code == 302
        program.refresh_from_db()
        record = program.apply_default_fields(Individual, {})
        assert json.dumps(record["data"], ensure_ascii=False) == new
        assert not checker.validate([record])
        assert checker.form.cleaned_data == record


@pytest.mark.parametrize("value", ['"Chile"', '"0"', '"false"', '""', "{}", "[]"])
def test_invalid_json_default_blocks_save_but_keeps_review(app, value):
    member = DataCheckerFieldsetFactory(fieldset__name=constants.ACCOUNT_FIELDSET_NAME, prefix="bank_")
    FlexFieldFactory(fieldset=member.fieldset, name="data", definition__field_type=forms.JSONField)
    program = _program_with_defaults(member.checker, {"bank_data": 0})
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:bank_data")
        editor["default-bank_data"] = value
        review = _next(editor, "review")
        assert _rows(review) == [("bank_data", f"Default · 0 → {value}")]
        assert "non-empty JSON object or array" in _blocker(review).text
        assert not review.response.html.select_one('#programme-setup [value="save"]')


def test_review_keeps_json_string_quotes_when_clearing_or_removing_an_account(app):
    member = DataCheckerFieldsetFactory(fieldset__name=constants.ACCOUNT_FIELDSET_NAME, prefix="bank_")
    FlexFieldFactory(fieldset=member.fieldset, name="data", definition__field_type=forms.JSONField)
    program = _program_with_defaults(member.checker, {"bank_data": "0"})
    with select_office(app, program.country_office, program):
        fields = _next(_page(app, program, "individual"), "clear_default:bank_data")
        review = _next(fields, "review")
        assert _rows(review) == [("bank_data", 'Default · "0" → Cleared')]
        fields = _next(_next(review, "individual"), f"accounts:remove:{member.pk}")
        assert _rows(_next(fields, "review")) == [
            ("Accounts", "Removed · bank"),
            ("bank_data", 'Default · "0" → Cleared'),
        ]


@pytest.mark.parametrize(
    ("field_type", "old", "new", "expected"),
    [
        (forms.JSONField, "0", "0", '"0" → 0'),
        (forms.IntegerField, "0", "0", '"0" → 0'),
        (forms.BooleanField, "No", "False", '"No" → false'),
    ],
)
def test_review_distinguishes_default_types_when_switching_checker(app, field_type, old, new, expected):
    current = DataCheckerFactory(fields=[("code", forms.CharField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("code", field_type)])
    program = _program_with_defaults(current, {"code": old})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        fields = _next(_next(settings, "next"), "next")
        editor = _next(fields, "edit_default:code")
        editor["default-code"] = new
        assert _rows(_next(editor, "review")) == [("code", f"Default · {expected}")]


@pytest.mark.parametrize(("defaults", "expected"), [({}, "Chile"), ({"code": 0}, '0 → "Chile"')])
def test_review_uses_previous_json_type_only_for_existing_defaults(app, defaults, expected):
    current = DataCheckerFactory(fields=[("code", forms.JSONField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("code", forms.CharField)])
    program = _program_with_defaults(current, defaults)
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        fields = _next(_next(settings, "next"), "next")
        fields["flex_fields__code_label"] = "Country"
        editor = _next(fields, "edit_default:code")
        editor["default-code"] = "Chile"
        assert _rows(_next(editor, "review")) == [("code", "Label · code → Country", f"Default · {expected}")]


def test_defaults_are_edited_individually_and_saved_together(app):
    checker = DataCheckerFactory(fields=[("active", forms.BooleanField), ("age", forms.IntegerField)])
    program = _program_with_defaults(checker, {"active": False})
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        editor = _next(fields, "edit_default:age")
        assert "default-active" not in editor.fields
        editor["default-age"] = "0"
        fields = _next(editor, "apply_defaults")
        editor = _next(fields, "edit_default:active")
        assert editor["default-active"].value == "False"
        fields = _next(editor, "cancel_defaults")
        fields = _next(fields, "clear_default:active")
        review = _next(fields, "review")
        assert _rows(review) == [("active", "Default · No → Cleared"), ("age", "Default · 0")]
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"active": False}
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"age": 0}


@pytest.mark.parametrize(
    ("field_type", "value", "expected"),
    [
        (forms.FloatField, "1.5", 1.5),
        (forms.DecimalField, "1.20", "1.20"),
        (forms.DateTimeField, "2026-12-23T01:02:03Z", "2026-12-23T01:02:03Z"),
        (forms.TimeField, "01:02:03", "01:02:03"),
        (forms.DurationField, "1 02:03:04", "P1DT02H03M04S"),
    ],
)
def test_typed_default_round_trip(app, field_type, value, expected):
    checker = DataCheckerFactory(fields=[("sample", field_type)])
    program = CountryProgramFactory(individual_checker=checker)
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:sample")
        editor["default-sample"] = value
        _next(editor, "review").submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"sample": expected}
        assert program.individual_checker == checker
        editor = _next(_page(app, program, "individual"), "edit_default:sample")
        assert "No changes to save" in _next(editor, "review").text


@pytest.mark.parametrize(
    ("field_type", "value", "before"),
    [
        (IdentityField, "legacy", "legacy"),
        (FlexImageField, "", '""'),
        (BeneficiaryReferenceModelChoiceField, None, "null"),
        (AccountAttachmentsField, [], "[]"),
    ],
)
def test_unsupported_default_can_only_be_cleared(app, field_type, value, before):
    checker = DataCheckerFactory(fields=[("legacy", field_type)])
    program = _program_with_defaults(checker, {"legacy": value})
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        assert not fields.response.html.select_one('[value="edit_default:legacy"]')
        fields = _next(fields, "clear_default:legacy")
        assert not fields.response.html.select_one('#defaults, [value="clear_default:legacy"]')
        review = _next(fields, "review")
        assert _rows(review) == [("legacy", f"Default · {before} → Cleared")]
        assert not _warnings(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {}


@pytest.mark.parametrize(
    ("group", "template"),
    [("documents", constants.DOCUMENT_FIELDSET_NAME), ("accounts", constants.ACCOUNT_FIELDSET_NAME)],
)
def test_group_columns_survive_default_editing(app, group, template):
    first = DataCheckerFieldsetFactory(fieldset__name=template, fieldset__group=group, prefix="id_")
    FlexFieldFactory(fieldset=first.fieldset, name="number", definition__field_type=forms.CharField)
    DataCheckerFieldsetFactory(checker=first.checker, fieldset=first.fieldset, prefix="id_%s_alt")
    program = CountryProgramFactory(individual_checker=first.checker, individual_columns="id\nflex_fields__id_number")
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        assert {
            section.code.text: section.select_one("tbody th").text.strip()
            for section in fields.response.html.select(f"#{group} details:has(table)")
        } == {"id": "id_number", "id_%s_alt": "id_number_alt"}
        columns = ["id", "flex_fields__id_number", "flex_fields__id_number_alt"]
        fields["columns"] = columns
        editor = _next(fields, "edit_default:id_number")
        assert editor.response.html.select_one("#default-id_number .helptext")
        assert editor.response.html.select_one(
            f"#{group}[open] details[open] #field-id_number [name=default-id_number]"
        )
        assert not editor.response.html.select(f'#{group} button[value^="{group}:"]')
        assert [box.value for box in editor.fields["columns"] if box.checked] == columns
        editor["default-id_number"] = "123"
        fields = _next(editor, "apply_defaults")
        assert fields.response.html.select_one('#defaults [value="edit_default:id_number"]')
        assert not fields.response.html.select_one("#default-id_number .helptext")
        editor = _next(fields, "edit_default:id_number")
        editor["default-id_number"] = "456"
        fields = _next(editor, "cancel_defaults")
        review = _next(fields, "review")
        assert not _warnings(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_columns_for(Individual) == columns
        assert program.get_default_fields_for(Individual) == {"id_number": "123"}


def test_switch_clears_only_defaults_that_became_unsupported(app):
    current = DataCheckerFactory(fields=[("photo", forms.CharField), ("reference", IdentityField)])
    standard = DataCheckerFactory(
        name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("photo", FlexImageField), ("reference", IdentityField)]
    )
    program = _program_with_defaults(current, {"photo": "missing.jpg", "reference": "legacy"})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert "photo" in _warnings(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"reference": "legacy"}


def test_incompatible_defaults_can_be_cleared_or_replaced_after_switch(app):
    current = DataCheckerFactory(fields=[("country", forms.MultipleChoiceField), ("birth_date", forms.IntegerField)])
    standard = DataCheckerFactory(
        name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("country", CountryChoice), ("birth_date", forms.DateField)]
    )
    defaults = {"country": ["CL"], "birth_date": 20000101}
    program = _program_with_defaults(current, defaults)
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        errors = review.response.html.select("#review-individual .errornote strong")
        assert {name.text for name in errors} == defaults.keys()
        assert f"Based on {standard.name}" in review.text
        assert not review.response.html.select_one('#programme-setup [value="save"]')
        fields = _next(review, "individual")
        fields = _next(fields, "clear_default:country")
        editor = _next(fields, "edit_default:birth_date")
        editor["default-birth_date"] = "2000-01-01"
        review = _next(editor, "review")
        assert ("country", "Default · CL → Cleared") in _rows(review)
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"birth_date": "2000-01-01"}


@pytest.mark.parametrize(("old", "replacement"), [("0", False), ("NO", True), (0, None)])
def test_switch_requires_explicit_boolean_default(app, old, replacement):
    previous_type = forms.CharField if isinstance(old, str) else forms.IntegerField
    current = DataCheckerFactory(fields=[("pregnant", previous_type), ("active", forms.BooleanField)])
    standard = DataCheckerFactory(
        name=constants.INDIVIDUAL_CHECKER_NAME,
        fields=[("pregnant", forms.BooleanField), ("active", forms.BooleanField)],
    )
    standard.fieldsets.get().fields.update(attrs={"required": False})
    program = _program_with_defaults(current, {"pregnant": old, "active": False})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert "Default for pregnant · Choose Yes or No, or clear this default." in _blocker(review).text
        assert not review.response.html.select_one('#programme-setup [value="save"]')
        fields = _next(review, "individual")
        if replacement is None:
            fields = _next(fields, "clear_default:pregnant")
        else:
            fields = _next(fields, "edit_default:pregnant")
            fields["default-pregnant"] = str(replacement)
        assert _next(fields, "review").submit("action", value="save").status_code == 302
        program.refresh_from_db()
        assert program.individual_checker != standard
        assert program.individual_checker.fieldsets.get() == standard.fieldsets.get()
        defaults = program.get_default_fields_for(Individual)
        assert defaults["active"] is False
        if replacement is None:
            assert "pregnant" not in defaults
        else:
            assert defaults["pregnant"] is replacement


def test_invalid_field_configuration_blocks_save_until_default_is_cleared(app):
    checker = DataCheckerFactory(fields=[("code", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"min_length": "invalid", "required": True})
    program = _program_with_defaults(checker, {"code": "X"})
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields["flex_fields__code_label"] = "New code"
        fields["flex_fields__code_required"] = False
        error = _next(fields, "edit_default:code")
        assert "Cannot load the field code." in error.text
        fields = error.response.click("Back to fields").forms["programme-setup"]
        assert fields["flex_fields__code_label"].value == "New code"
        assert fields.response.html.select_one('#fields[open] [value="clear_default:code"]')
        review = _next(fields, "review")
        assert "Cannot load the field code." in _blocker(review).text
        assert _rows(review)[0][0] == "code"
        assert not review.response.html.select_one('#programme-setup [value="save"]')
        fields = _next(_next(review, "individual"), "clear_default:code")
        assert _next(fields, "review").response.html.select_one('#programme-setup [value="save"]')


def test_review_keeps_pending_default_when_new_checker_cannot_load_choices(app):
    current = DataCheckerFactory(fields=[("items", forms.ChoiceField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("items", forms.ChoiceField)])
    current.fieldsets.get().fields.update(attrs={"choices": [["A", "First"]]})
    standard.fieldsets.get().fields.update(attrs={"choices": [["A", "First"]], "min_length": 1})
    program = CountryProgramFactory(individual_checker=current)
    with select_office(app, program.country_office, program):
        editor = _next(_page(app, program, "individual"), "edit_default:items")
        editor["default-items"] = "A"
        settings = _next(_next(editor, "review"), "settings")
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert "Cannot load the field items." in _blocker(review).text
        assert _rows(review) == [("items", "Default · A")]
        assert not review.response.html.select_one('#programme-setup [value="save"]')


def test_area_default_is_rechecked_after_review(app):
    area = AreaFactory(area_type__area_level=1)
    program = CountryProgramFactory(
        individual_checker=DataCheckerFactory(fields=[("admin1", Admin1Choice)]),
        country_office__countries=[area.area_type.country],
    )
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        editor = _next(fields, "edit_default:admin1")
        editor["default-admin1"].force_value("unknown")
        invalid = editor.submit("action", value="apply_defaults", status=200)
        assert invalid.html.select_one("#fields[open] #field-admin1 .errorlist")
        editor["default-admin1"] = area.p_code
        review = _next(editor, "review")
        area.delete()
        # Simulate clearing the office's area choices in Cache Manager.
        cache.delete(Admin1Choice.cache_key_fmt.format(office_id=program.country_office_id, level=Admin1Choice.level))
        blocked = review.submit("action", value="save", status=200)
        assert "admin1" in blocked.html.select_one("#review-individual .errornote").text
        assert area.p_code in blocked.html.select_one("#review-individual table").text
        assert not blocked.html.select_one('#programme-setup [value="save"]')
        program.refresh_from_db()
        assert not program.get_default_fields_for(Individual)


def test_making_boolean_optional_allows_no_as_default(app):
    checker = DataCheckerFactory(fields=[("enrolled", forms.BooleanField)])
    checker.fieldsets.get().fields.update(attrs={"required": True})
    program = CountryProgramFactory(individual_checker=checker)
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        fields["flex_fields__enrolled_required"] = False
        editor = _next(fields, "edit_default:enrolled")
        editor["default-enrolled"] = "False"
        review = _next(editor, "review")
        assert _rows(review) == [("enrolled", "Required · Yes → No", "Default · No")]
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual)["enrolled"] is False


@pytest.mark.parametrize("existing", [{}, {"enrolled": False}])
def test_required_default_errors_block_save_until_corrected(app, existing):
    checker = DataCheckerFactory(
        fields=[("enrolled", forms.BooleanField), ("info", forms.JSONField), ("age", forms.IntegerField)]
    )
    checker.fieldsets.get().fields.update(attrs={"required": False})
    defaults = {"info": {}, "age": 0, **existing}
    program = _program_with_defaults(checker, defaults)
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "individual")
        for name in ("enrolled", "info", "age"):
            fields[f"flex_fields__{name}_required"] = True
        if not existing:
            fields = _next(fields, "edit_default:enrolled")
            fields["default-enrolled"] = "False"
        review = _next(fields, "review")
        errors = review.response.html.select("#review-individual .errornote")
        assert [p.strong.text for p in errors] == ["enrolled", "info"]
        assert 'only accepts "Yes"' in errors[0].text
        assert "non-empty JSON object or array" in errors[1].text
        assert not _warnings(review)
        assert not review.response.html.select_one('#programme-setup [value="save"], [value="review"]')
        assert {row[0] for row in _rows(review)} == {"enrolled", "info", "age"}
        fields = _next(_next(review, "individual"), "clear_default:info")
        editor = _next(fields, "edit_default:enrolled")
        editor["default-enrolled"] = "True"
        review = _next(editor, "review")
        assert not _blocker(review)
        assert review.submit("action", value="save").location.endswith(program.get_change_url())
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"age": 0, "enrolled": True}


def test_save_cannot_clear_an_unreviewed_default(app):
    current = DataCheckerFactory(fields=[("photo", FlexImageField)])
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("photo", FlexImageField)])
    program = _program_with_defaults(current, {"photo": "legacy"})
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(standard.pk)
        review = _next(settings, "review")
        assert "photo" not in _warnings(review)
        current.fieldsets.get().fields.update(definition=FieldDefinitionFactory(field_type=forms.CharField))
        blocked = review.submit("action", value="save", status=200)
        assert "Review the configuration again" in blocked.text
        program.refresh_from_db()
        assert program.get_default_fields_for(Individual) == {"photo": "legacy"}


def test_default_errors_keep_both_steps_and_mapping_selection_on_review(app, source):
    program, _ = source
    program.household_checker = DataCheckerFactory(fields=[("age", forms.IntegerField)])
    program.system_fields = {"default_fields": {"household": {"age": "unknown"}, "individual": {"age": "unknown"}}}
    program.save(update_fields=["household_checker", "system_fields"])
    with select_office(app, program.country_office, program):
        fields = _page(app, program, "household")
        fields["flex_fields__age_required"] = True
        fields = _next(fields, "next")
        fields["flex_fields__age_required"] = True
        review = _next(fields, "review")
        for scope in ("household", "individual"):
            assert "age" in review.response.html.select_one(f"#review-{scope} .errornote").text
            assert _rows(review, scope)[0][0] == "age"
        assert not review.response.html.select_one('#programme-setup [value="save"]')
        app.post(review.response.request.path_qs, [*review.submit_fields(), ("action", "save")], status=400)

        review["copy"] = True
        fields = _next(_next(review, "individual"), "clear_default:age")
        review = _next(fields, "review")
        assert review["copy"].checked
        assert review.response.html.select_one("#review-household .errornote")
        assert not review.response.html.select_one("#review-individual .errornote")
