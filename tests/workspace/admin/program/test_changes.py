import json
from datetime import date

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from hope_flex_fields.models import FieldDefinition, Fieldset, FlexField
from testutils.factories import (
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
    ProgramFactory,
)

from country_workspace.contrib.hope import constants
from country_workspace.models import Individual
from country_workspace.models.program import BeneficiaryScope
from country_workspace.workspaces.admin.program.policy import ChangeKind
from country_workspace.workspaces.admin.program.wizard.changes import build_configuration_changes
from country_workspace.workspaces.admin.program.wizard.draft import (
    edit_draft,
    new_draft,
    remove_fieldset,
    select_checker,
    set_default,
)

pytestmark = pytest.mark.django_db
IND = BeneficiaryScope.INDIVIDUAL
HH = BeneficiaryScope.HOUSEHOLD


@pytest.fixture
def program_with_field():
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    return ProgramFactory(individual_checker=checker)


def test_no_op_is_json_serializable_and_read_only(program_with_field) -> None:
    program = program_with_field
    program.individual_columns = "__str__\nid"
    program.system_fields = {"default_fields": {IND: {"legacy": "keep"}}}
    draft = new_draft()
    draft["settings"] = {"alien_validation_enabled": True}
    draft["beneficiaries"][IND] = {"columns": {"id": True}, "fields": {"email": {"label": "email"}}}
    with CaptureQueriesContext(connection) as queries:
        changes = build_configuration_changes(program, draft)
    assert not changes.beneficiaries
    assert not changes.kinds
    assert all(q["sql"].startswith("SELECT") for q in queries)
    restored = json.loads(json.dumps(draft))
    assert not build_configuration_changes(program, restored).kinds


def test_legacy_column_is_preserved_but_not_sufficient(program_with_field) -> None:
    program_with_field.individual_columns = "flex_fields__old"
    draft = new_draft()
    with pytest.raises(ValidationError, match="at least one column"):
        build_configuration_changes(program_with_field, draft)

    draft["beneficiaries"][IND] = {"columns": {"id": True}}
    changes = build_configuration_changes(program_with_field, draft)
    assert changes.beneficiaries[IND].columns == ["flex_fields__old", "id"]


def test_settings_only_and_reverting_defaults(program_with_field) -> None:
    program = program_with_field
    program.individual_columns = "id\nname"
    program.system_fields = {"default_fields": {IND: {"email": "a"}}}
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"columns": {"flex_fields__email": True}}
    set_default(step, {"email": "a"}, "email", None)
    changes = build_configuration_changes(program, draft)
    assert changes.kinds == {ChangeKind.COLUMNS, ChangeKind.FIELD_SETTINGS}
    assert changes.beneficiaries[IND].columns == ["id", "name", "flex_fields__email"]
    assert changes.beneficiaries[IND].clear_defaults == {"email"}
    assert changes.beneficiaries[IND].action == "keep"
    set_default(step, {"email": "a"}, "email", "a")
    assert "clear_defaults" not in step
    assert build_configuration_changes(program, draft).kinds == {ChangeKind.COLUMNS}
    step["columns"] = {"id": False, "name": False}
    with pytest.raises(ValidationError, match="at least one column"):
        build_configuration_changes(program, draft)


@pytest.mark.parametrize(
    ("field_type", "old", "replacement"), [(forms.IntegerField, "unknown", 0), (forms.BooleanField, "0", False)]
)
def test_new_field_revalidates_existing_default(program_with_field, field_type, old, replacement) -> None:
    program_with_field.system_fields = {"default_fields": {IND: {"local": old}}}
    definition = FieldDefinitionFactory(field_type=field_type)
    draft = new_draft()
    spec = {"definition_id": definition.pk, "label": "Local", "required": False}
    step = draft["beneficiaries"][IND] = {"new_fields": {"local": spec}}
    assert build_configuration_changes(program_with_field, draft).beneficiaries[IND].default_errors["local"]

    step["set_defaults"] = {"local": replacement}
    change = build_configuration_changes(program_with_field, draft).beneficiaries[IND]
    assert not change.default_errors
    assert change.set_defaults == {"local": replacement}
    assert type(change.set_defaults["local"]) is type(replacement)


@pytest.mark.parametrize("field_type", [forms.IntegerField, forms.BooleanField])
def test_new_group_revalidates_existing_default(program_with_field, field_type) -> None:
    program_with_field.system_fields = {"default_fields": {IND: {"bank_number": "unknown"}}}
    group = FieldsetFactory(name=constants.ACCOUNT_FIELDSET_NAME)
    FlexFieldFactory(fieldset=group, name="number", definition__field_type=field_type)
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"added_fieldsets": [{"fieldset_id": group.pk, "prefix": "bank_"}]}
    assert build_configuration_changes(program_with_field, draft).beneficiaries[IND].default_errors["bank_number"]

    step["clear_defaults"] = ["bank_number"]
    change = build_configuration_changes(program_with_field, draft).beneficiaries[IND]
    assert not change.default_errors
    assert change.clear_defaults == {"bank_number"}


def test_default_values_keep_their_json_types() -> None:
    step = {}
    for name, value in {"active": False, "count": 0, "day": date(2026, 12, 21)}.items():
        set_default(step, {"active": 0, "count": False}, name, value)
    saved = json.loads(json.dumps(step))["set_defaults"]
    assert saved["active"] is False
    assert type(saved["count"]) is int
    assert saved["day"] == "2026-12-21"
    set_default(step, {}, "active", None)
    assert "active" not in step["set_defaults"]


def test_alien_fields_are_independent_of_enabled_flag(program_with_field) -> None:
    draft = new_draft()
    draft["settings"] = {"alien_validation_enabled": False}
    draft["beneficiaries"][IND] = {"alien_fields": ["  email", "", "email", " other "]}
    changes = build_configuration_changes(program_with_field, draft)
    assert changes.kinds == {ChangeKind.FIELD_SETTINGS}
    assert changes.settings == {"alien_validation_enabled": False}
    assert changes.beneficiaries[IND].alien_fields == ["email", "other"]
    assert changes.beneficiaries[IND].action == "keep"


def test_recalculate_sharing_even_when_the_configuration_is_unchanged(program_with_field) -> None:
    program = program_with_field
    draft = new_draft()
    draft["beneficiaries"][IND] = {"fields": {"email": {"label": "Contact"}}}
    changes = build_configuration_changes(program, draft)
    assert changes.kinds == {ChangeKind.VALIDATION}
    assert changes.beneficiaries[IND].action == "update"
    assert changes.beneficiaries[IND].fieldsets[0].action == "update"
    ProgramFactory(household_checker=program.individual_checker)
    shared = build_configuration_changes(program, draft).beneficiaries[IND]
    assert shared.action == "copy"
    assert shared.fieldsets[0].action == "copy"


def test_distinct_memberships_of_same_fieldset_and_inherited_fields() -> None:
    base = FieldsetFactory()
    FlexFieldFactory(fieldset=base, name="code", definition__field_type=forms.CharField)
    child = FieldsetFactory(extends=base)
    FlexFieldFactory(fieldset=child, name="info", definition__field_type=forms.CharField)
    first = DataCheckerFieldsetFactory(fieldset=child, prefix="a_")
    program = ProgramFactory(individual_checker=first.checker)
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"fields": {"a_code": {"label": "Special"}}}
    assert build_configuration_changes(program, draft).beneficiaries[IND].fieldsets[0].action == "copy"
    step["fields"] = {"a_info": {"label": "Local"}}
    assert build_configuration_changes(program, draft).beneficiaries[IND].fieldsets[0].action == "update"
    DataCheckerFieldsetFactory(checker=first.checker, fieldset=child, prefix="a_info_")
    another = new_draft()
    another["beneficiaries"][IND] = step
    (change,) = build_configuration_changes(program, another).beneficiaries[IND].fieldsets
    assert change.member == first
    assert change.action == "copy"


def test_remove_undo_restores_defaults_and_columns_by_member() -> None:
    document = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME, group="documents")
    FlexFieldFactory(fieldset=document, name="country", definition__field_type=forms.CharField)
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    first = DataCheckerFieldsetFactory(checker=checker, fieldset=document, prefix="id_")
    DataCheckerFieldsetFactory(checker=checker, fieldset=document, prefix="passport_")
    program = ProgramFactory(
        individual_checker=checker,
        individual_columns="flex_fields__id_country\nid\nflex_fields__passport_country",
        system_fields={"default_fields": {IND: {"id_country": "CL", "passport_country": "AR"}}},
    )
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"removed_fieldsets": [first.pk], "set_defaults": {"id_country": "PE"}}
    changes = build_configuration_changes(program, draft)
    assert changes.kinds == {ChangeKind.COLUMNS, ChangeKind.FIELD_SETTINGS, ChangeKind.VALIDATION}
    change = changes.beneficiaries[IND]
    assert change.action == "copy"
    assert change.removed_fields == {"id_country"}
    assert change.clear_defaults == {"id_country"}
    assert not change.set_defaults
    assert change.columns == ["id", "flex_fields__passport_country"]
    assert [(item.member, item.action) for item in change.fieldsets] == [(first, "remove")]
    remove_fieldset(step, first, undo=True)
    restored = build_configuration_changes(program, draft)
    assert restored.kinds == {ChangeKind.FIELD_SETTINGS}
    assert restored.beneficiaries[IND].set_defaults == {"id_country": "PE"}
    step["set_defaults"].clear()
    copy = build_configuration_changes(program, draft).beneficiaries[IND]
    assert copy.is_unchanged_copy
    assert {member.prefix for member in copy.reused_members} == {"id_", "passport_"}
    assert not copy.clear_defaults


@pytest.mark.parametrize("template", [constants.DOCUMENT_FIELDSET_NAME, constants.ACCOUNT_FIELDSET_NAME])
def test_group_templates_are_read_only_and_accept_custom_prefixes(program_with_field, template) -> None:
    group = FieldsetFactory(name=template)
    FlexFieldFactory(fieldset=group, name="number", definition__field_type=forms.CharField)
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"added_fieldsets": [{"fieldset_id": group.pk, "prefix": "custom"}]}
    (item,) = build_configuration_changes(program_with_field, draft).beneficiaries[IND].fieldsets
    assert item.action == "reuse"
    assert item.member.prefix == "custom"
    assert item.member.fieldset == group
    step["fields"] = {"customnumber": {"label": "Changed"}}
    with pytest.raises(ValidationError, match="cannot be modified"):
        build_configuration_changes(program_with_field, draft)
    step.pop("fields")
    step["set_defaults"] = {"customnumber": "123", "email": "keep"}
    step["columns"] = {"flex_fields__customnumber": True}
    remove_fieldset(step, item.member)
    assert step["set_defaults"] == {"email": "keep"}
    assert not step.get("columns")
    assert build_configuration_changes(program_with_field, draft).kinds == {ChangeKind.FIELD_SETTINGS}


def test_new_fields_share_custom_and_protect_detached_template(program_with_field) -> None:
    program = program_with_field
    member = program.individual_checker.members.get()
    Fieldset.objects.filter(pk=member.fieldset_id).update(name=constants.INDIVIDUAL_BASE_FIELDSET_NAME)
    program.system_fields = {"custom_fieldsets": {IND: member.fieldset_id}}
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    spec = {"definition_id": definition.pk, "label": "New", "required": False}
    draft = new_draft()
    draft["beneficiaries"][IND] = {
        "fields": {"email": {"label": "Contact"}},
        "new_fields": {"Local Name": spec, "age": spec},
    }
    change = build_configuration_changes(program, draft).beneficiaries[IND]
    assert change.action == "update"
    copy, custom = change.fieldsets
    assert copy.action == "copy"
    assert not copy.new_fields
    assert custom.action == "create"
    assert [f.name for f in custom.new_fields] == ["local_name", "age"]
    assert not FlexField.objects.filter(definition=definition).exists()
    FieldDefinition.objects.filter(pk=definition.pk).update(validation="new rule")
    with pytest.raises(ValidationError) as error:
        build_configuration_changes(program, draft)
    assert error.value.code == "stale"


@pytest.mark.parametrize("prefix", [None, "old_"])
def test_unavailable_custom_is_replaced_only_when_adding_fields(program_with_field, prefix) -> None:
    program = program_with_field
    custom = FieldsetFactory()
    if prefix:
        DataCheckerFieldsetFactory(checker=program.individual_checker, fieldset=custom, prefix=prefix)
    program.system_fields = {"custom_fieldsets": {IND: custom.pk}}
    draft = new_draft()
    assert not build_configuration_changes(program, draft).kinds
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    draft["beneficiaries"][IND] = {
        "new_fields": {"city": {"definition_id": definition.pk, "label": "City", "required": False}}
    }
    (item,) = build_configuration_changes(program, draft).beneficiaries[IND].fieldsets
    assert item.action == "create"
    assert item.member.fieldset.pk is None


def test_social_program_uses_people_and_no_household() -> None:
    standard = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME)
    program = ProgramFactory(individual_checker=None, is_social_worker_program=True)
    draft = new_draft()
    changes = build_configuration_changes(program, draft)
    assert list(changes.beneficiaries) == [IND]
    assert changes.beneficiaries[IND].action == "copy"
    assert changes.kinds == {ChangeKind.VALIDATION}
    assert changes.beneficiaries[IND].checker == standard
    draft["beneficiaries"][IND] = {"columns": {"id": False}}
    select_checker(draft, IND, standard.pk, standard.pk)
    assert build_configuration_changes(program, draft).beneficiaries[IND].columns == ["name"]
    draft["beneficiaries"][HH] = {"columns": {"id": False}}
    with pytest.raises(ValidationError, match="beneficiary type"):
        build_configuration_changes(program, draft)


def test_switching_base_reports_lost_edits_and_is_local(program_with_field) -> None:
    program = program_with_field
    current = program.individual_checker
    program.individual_columns = "id\nflex_fields__email"
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    draft = new_draft()
    draft["beneficiaries"] = {
        HH: {"columns": {"id": False}},
        IND: {"fields": {"email": {"label": "My address"}}, "alien_fields": ["other"]},
    }
    build_configuration_changes(program, draft)
    assert not select_checker(draft, IND, current.pk, current.pk)
    assert draft["beneficiaries"][IND]["fields"]
    assert select_checker(draft, IND, current.pk, standard.pk) == ["Fields"]
    assert draft["beneficiaries"] == {
        HH: {"columns": {"id": False}},
        IND: {"checker_id": standard.pk, "alien_fields": ["other"]},
    }
    changes = build_configuration_changes(program, draft)
    assert changes.beneficiaries[IND].action == "copy"
    assert ChangeKind.VALIDATION in changes.kinds
    assert changes.beneficiaries[IND].removed_fields == {"email"}
    assert changes.beneficiaries[IND].columns == ["id"]
    assert changes.beneficiaries[HH].columns == ["name"]
    draft["beneficiaries"][IND]["checker_id"] = DataCheckerFactory().pk
    with pytest.raises(ValidationError, match="No available DataChecker"):
        build_configuration_changes(program, draft)


def test_switch_back_restores_hidden_columns_and_explicit_clear(program_with_field) -> None:
    program = program_with_field
    current = program.individual_checker
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    program.system_fields = {"default_fields": {IND: {"email": "old"}}}
    draft = new_draft()
    draft["beneficiaries"][IND] = {"columns": {"flex_fields__email": True}, "clear_defaults": ["email"]}
    build_configuration_changes(program, draft)
    assert not select_checker(draft, IND, current.pk, standard.pk)
    switched = build_configuration_changes(program, draft).beneficiaries[IND]
    assert switched.columns is None
    assert switched.clear_defaults == {"email"}
    assert not select_checker(draft, IND, current.pk, current.pk)
    restored = build_configuration_changes(program, draft).beneficiaries[IND]
    assert restored.columns == [*program.get_columns_for(Individual), "flex_fields__email"]
    assert restored.clear_defaults == {"email"}


def test_configuration_changes_except_choices_make_only_their_step_stale(program_with_field) -> None:
    program = program_with_field
    flex = program.individual_checker.fieldsets.get().fields.get()
    draft = new_draft()
    draft["beneficiaries"][HH] = {"columns": {"id": False}}
    build_configuration_changes(program, draft)
    FlexField.objects.filter(pk=flex.pk).update(attrs={"choices": []})
    FieldDefinition.objects.filter(pk=flex.definition_id).update(attrs=flex.definition.attrs | {"choices": []})
    assert build_configuration_changes(program, draft).beneficiaries[HH].columns == ["name"]
    FlexField.objects.filter(pk=flex.pk).update(attrs={"required": True})
    with pytest.raises(ValidationError) as error:
        build_configuration_changes(program, draft)
    assert error.value.code == "stale"
    assert error.value.messages == [f"Configuration changed on step {program.beneficiary_group.member_label}."]
    assert draft["beneficiaries"][HH]["columns"] == {"id": False}
    program.alien_validation_enabled = False
    with pytest.raises(ValidationError, match="settings"):
        build_configuration_changes(program, draft)


def test_stale_tab_cannot_replace_a_newer_draft() -> None:
    initial = new_draft()
    active = edit_draft(initial, initial["version"])
    active["settings"]["alien_validation_enabled"] = False
    assert not initial["settings"]
    with pytest.raises(ValidationError, match="out of date"):
        edit_draft(active, initial["version"])


def test_standard_checker_is_a_template_even_when_unshared() -> None:
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("code", forms.CharField)])
    field = standard.fieldsets.get().fields.get()
    FlexField.objects.filter(pk=field.pk).update(attrs={"required": True})
    program = ProgramFactory(individual_checker=standard)
    draft = new_draft()
    draft["beneficiaries"][IND] = {"fields": {"code": {"required": False}}}
    change = build_configuration_changes(program, draft).beneficiaries[IND]
    assert change.action == "copy"
    assert change.fieldsets[0].action == "copy"
    assert change.fieldsets[0].fields == {"code": {"required": False}}


def test_choice_refresh_revalidates_changed_defaults_without_resetting_edits() -> None:
    definition = FieldDefinitionFactory(field_type=forms.ChoiceField, attrs={"choices": [["CL", "Chile"]]})
    flex = FlexFieldFactory(name="country", definition=definition)
    member = DataCheckerFieldsetFactory(fieldset=flex.fieldset, prefix="")
    program = ProgramFactory(individual_checker=member.checker)
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {"set_defaults": {"country": "CL"}, "columns": {"id": False}}
    assert build_configuration_changes(program, draft).kinds == {ChangeKind.FIELD_SETTINGS, ChangeKind.COLUMNS}
    FieldDefinition.objects.filter(pk=definition.pk).update(attrs=definition.attrs | {"choices": [["PE", "Peru"]]})
    change = build_configuration_changes(program, draft).beneficiaries[IND]
    assert change.default_errors["country"]
    assert change.set_defaults == {"country": "CL"}
    step.pop("set_defaults")
    assert build_configuration_changes(program, draft).kinds == {ChangeKind.COLUMNS}


def test_reserved_document_name_after_normalization() -> None:
    group = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    field = FlexFieldFactory(fieldset=group, name="country", definition__field_type=forms.CharField)
    member = DataCheckerFieldsetFactory(fieldset=group, prefix="id_")
    program = ProgramFactory(individual_checker=member.checker)
    draft = new_draft()
    step = draft["beneficiaries"][IND] = {
        "new_fields": {
            "Id Country": {
                "definition_id": field.definition_id,
                "label": "Country",
                "required": False,
            }
        }
    }
    remove_fieldset(step, member)
    with pytest.raises(ValidationError, match=r"Undo.*id_country"):
        build_configuration_changes(program, draft)
    remove_fieldset(step, member, undo=True)
    with pytest.raises(ValidationError, match="Field names are not unique"):
        build_configuration_changes(program, draft)


def test_defaults_use_the_actual_field_type_and_reject_identity_edits() -> None:
    from hope_flex_fields.fields import IdentityField

    checker = DataCheckerFactory(
        fields=[
            ("active", forms.BooleanField),
            ("count", forms.IntegerField),
            ("data", forms.JSONField),
            ("reference", IdentityField),
        ]
    )
    program = ProgramFactory(individual_checker=checker)
    draft = new_draft()
    defaults = {"active": False, "count": 0, "data": {"a": [False, 0]}}
    draft["beneficiaries"][IND] = {"set_defaults": defaults}
    changes = build_configuration_changes(program, draft)
    assert changes.beneficiaries[IND].set_defaults == defaults
    defaults["reference"] = "123"
    assert build_configuration_changes(program, draft).beneficiaries[IND].default_errors["reference"]
