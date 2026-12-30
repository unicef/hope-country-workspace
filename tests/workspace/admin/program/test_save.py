import json

import pytest
from constance.test import override_config
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, Fieldset, FlexField
from strategy_field.utils import fqn
from testutils.factories import (
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
    HouseholdFactory,
    IndividualFactory,
    MappingImporterFactory,
    ProgramFactory,
    RdpFactory,
)

from country_workspace import signals
from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.models import Program, Rdp
from country_workspace.models.program import BeneficiaryScope
from country_workspace.workspaces.admin.program.policy import ChangeKind
from country_workspace.workspaces.admin.program.wizard.draft import edit_draft, new_draft
from country_workspace.workspaces.admin.program.wizard.mappings import copy_mappings
from country_workspace.workspaces.admin.program.wizard.save import prepare_review, save_configuration

pytestmark = pytest.mark.django_db
HH = BeneficiaryScope.HOUSEHOLD
IND = BeneficiaryScope.INDIVIDUAL


def _review(program, **step):
    draft = new_draft()
    if step:
        draft["beneficiaries"][IND] = step
    prepare_review(program, draft)
    return draft


def _save(program, draft):
    return save_configuration(
        program,
        json.loads(json.dumps(draft)),
        draft["review"]["id"],
        can_change=lambda locked: locked.pk == program.pk,
    )


@pytest.fixture
def standard():
    return DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("email", forms.CharField)])


def test_noop_and_settings_do_not_write_personal_checker_or_invalidate() -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = ProgramFactory(individual_checker=checker, code=None)
    checked = IndividualFactory(household=None, batch__program=program, last_checked=timezone.now())
    draft = _review(program)
    with CaptureQueriesContext(connection) as sql:
        _save(program, draft)
    assert not any(q["sql"].startswith(("INSERT", "UPDATE", "DELETE")) for q in sql)

    draft = new_draft()
    draft["settings"] = {"alien_validation_enabled": False}
    draft["beneficiaries"] = {
        IND: {"set_defaults": {"email": "hello"}, "alien_fields": ["office", "source"]},
        HH: {"columns": {"id": False}},
    }
    prepare_review(program, draft)
    assert draft["review"]["locks"] == {}
    Program.objects.filter(pk=program.pk).update(system_fields={"other": 1}, name="Updated elsewhere")
    _save(program, draft)
    program.refresh_from_db()
    checked.refresh_from_db()
    assert program.name == "Updated elsewhere"
    assert program.individual_checker == checker
    assert program.household_columns == "name"
    assert program.system_fields == {"other": 1, "default_fields": {"individual": {"email": "hello"}}}
    assert program.ind_alien_columns_to_ignore == "office\nsource"
    assert not program.alien_validation_enabled
    assert checked.last_checked is not None


def test_unchanged_copies_reuse_fieldsets_and_preserve_checked_records(standard) -> None:
    household = DataCheckerFactory(fields=[("town", forms.CharField)])
    program = ProgramFactory(household_checker=household, individual_checker=standard)
    checked = timezone.now()
    hh = HouseholdFactory(batch__program=program, last_checked=checked, individuals=[], errors={})
    ind = IndividualFactory(household=hh, last_checked=checked, errors={"identity": "duplicate"})
    draft = new_draft()
    draft["beneficiaries"][IND] = {"set_defaults": {"email": "hello"}, "alien_fields": ["source"]}
    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=household.pk):
        changes = prepare_review(program, draft)
        assert changes.kinds == {ChangeKind.FIELD_SETTINGS}
        assert not changes.risks
        saved = _save(program, draft)
        assert not prepare_review(saved, new_draft()).kinds

    assert saved.household_checker != household
    assert saved.individual_checker != standard
    assert saved.household_checker.fieldsets.get() == household.fieldsets.get()
    assert saved.individual_checker.fieldsets.get() == standard.fieldsets.get()
    assert saved.ind_alien_columns_to_ignore == "source"
    assert saved.system_fields["default_fields"][IND] == {"email": "hello"}
    hh.refresh_from_db()
    ind.refresh_from_db()
    assert hh.last_checked == ind.last_checked == checked
    assert hh.errors == {}
    assert ind.errors == {"identity": "duplicate"}


@pytest.mark.parametrize("validator", [False, True])
def test_unchanged_copy_does_not_mask_other_validation_changes(standard, validator) -> None:
    household = DataCheckerFactory(fields=[("town", forms.CharField)])
    household.fieldsets.get().fields.update(attrs={"required": False})
    program = ProgramFactory(household_checker=household, individual_checker=standard)
    checked = IndividualFactory(batch__program=program, household=None, last_checked=timezone.now())
    draft = new_draft()
    if validator:
        draft["settings"] = {"beneficiary_validator": fqn(FullHouseholdValidator)}
    else:
        draft["beneficiaries"][HH] = {"fields": {"town": {"required": True}}}
    changes = prepare_review(program, draft)
    assert changes.beneficiaries[IND].is_unchanged_copy
    assert changes.risks["individual_reset"]
    _save(program, draft)
    checked.refresh_from_db()
    assert checked.last_checked is None


def test_new_record_does_not_require_another_review_for_alien_fields() -> None:
    program = ProgramFactory()
    draft = _review(program, alien_fields=["trace_id"])
    checked = IndividualFactory(household=None, batch__program=program, last_checked=timezone.now())

    assert _save(program, draft).ind_alien_columns_to_ignore == "trace_id"
    checked.refresh_from_db()
    assert checked.last_checked is not None


def test_default_is_protected_even_when_used_in_another_role() -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    original = checker.fieldsets.get()
    program = ProgramFactory(individual_checker=checker)
    with override_config(DEFAULT_PEOPLE_DATACHECKER_PK=checker.pk):
        saved = _save(program, _review(program, fields={"email": {"label": "Local"}}))

    assert saved.individual_checker != checker
    copied = saved.individual_checker.fieldsets.get()
    assert copied != original
    assert copied.fields.get().attrs["label"] == "Local"
    assert checker.fieldsets.get() == original
    assert not original.fields.get().attrs


@pytest.mark.parametrize("becomes_default", [True, False])
def test_changed_default_requires_new_review(becomes_default: bool) -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = ProgramFactory(individual_checker=checker)
    with override_config(DEFAULT_INDIVIDUAL_DATACHECKER_PK=0 if becomes_default else checker.pk):
        draft = _review(program, fields={"email": {"label": "Local"}})

    with override_config(DEFAULT_INDIVIDUAL_DATACHECKER_PK=checker.pk if becomes_default else 0):
        with pytest.raises(ValidationError) as conflict:
            _save(program, draft)
        assert conflict.value.code == "review_changed"
        assert not checker.fieldsets.get().fields.get().attrs

        prepare_review(program, draft)
        saved = _save(program, draft).individual_checker
        assert (saved != checker) is becomes_default
        assert saved.fieldsets.get().fields.get().attrs["label"] == "Local"


def test_copy_one_connection_preserves_order_rules_and_templates(standard) -> None:
    core = standard.fieldsets.get()
    core.name = constants.INDIVIDUAL_BASE_FIELDSET_NAME
    core.validation = "return {};"
    core.save()
    document = FieldsetFactory(
        name=constants.DOCUMENT_FIELDSET_NAME,
        group="documents",
        validation=(
            "if (data.number && !data.country) return {country: 'Required'};"
            "if (data.country && !data.number) return {number: 'Required'};"
            "return true;"
        ),
    )
    for name in ("country", "number"):
        FlexFieldFactory(
            fieldset=document, name=name, definition__field_type=forms.CharField, attrs={"required": False}
        )
    first = DataCheckerFieldsetFactory(
        checker=standard, fieldset=document, prefix="id_", group="ids", override_group_default_value=True
    )
    second = DataCheckerFieldsetFactory(checker=standard, fieldset=document, prefix="passport_", order=4)
    program = ProgramFactory(individual_checker=standard)
    original = core.fields.get()
    original.attrs = {"required": True}
    original.save(update_fields=["attrs"])
    draft = _review(
        program,
        fields={"email": {"label": "Local", "required": False}},
        removed_fieldsets=[second.pk],
        added_fieldsets=[{"fieldset_id": document.pk, "prefix": "local_"}],
    )
    _save(program, draft)
    program.refresh_from_db()
    checker = program.individual_checker
    assert checker != standard
    copied, retained, added = checker.members.order_by("order", "pk")
    assert checker.name == f"{program.unicef_id} Individual"
    assert copied.fieldset.name == f"{program.unicef_id} Individual core base"
    assert copied.fieldset != core
    assert copied.fieldset.validation == core.validation
    assert copied.fieldset.fields.get().attrs == {"label": "Local", "required": False}
    assert FlexField.objects.get(pk=original.pk).attrs == {"required": True}
    assert retained.fieldset == added.fieldset == document
    assert (retained.prefix, retained.group, retained.override_group_default_value) == (first.prefix, "ids", True)
    assert added.prefix == "local_"
    assert standard.members.filter(pk=second.pk).exists()
    form = checker.get_form_class()(data={"id_number": "123", "local_country": "CL"})
    assert set(form.errors) == {"id_country", "local_number"}

    draft = _review(program, fields={"email": {"label": "Final"}})
    _save(program, draft)
    assert copied.fieldset.fields.get().attrs == {"label": "Final", "required": False}
    assert program.individual_checker_id == checker.pk


def test_inherited_master_is_rebound_to_the_effective_field() -> None:
    base = FieldsetFactory(validation="parent")
    old = FlexFieldFactory(name="country", fieldset=base, definition__field_type=forms.CharField)
    city = FlexFieldFactory(
        name="city",
        fieldset=base,
        master=old,
        definition=old.definition,
        regex="^[A-Z]+$",
        validation="return true;",
        attrs={"help_text": "Your city"},
    )
    child = FieldsetFactory(extends=base, validation="child")
    local = FlexFieldFactory(name="country", fieldset=child, definition=old.definition, attrs={"label": "Override"})
    member = DataCheckerFieldsetFactory(fieldset=child, prefix="home_%s")
    program = ProgramFactory(individual_checker=member.checker)
    draft = _review(program, fields={"home_city": {"label": "Town"}})
    _save(program, draft)
    member.refresh_from_db()
    target = member.fieldset
    assert target.extends_id is None
    assert target.validation == "child"
    copied = target.fields.get(name="city")
    assert copied.master == target.fields.get(name="country")
    assert copied.master.attrs == local.attrs
    assert copied.attrs == {"label": "Town", "help_text": "Your city"}
    city.refresh_from_db()
    assert (copied.definition_id, copied.regex, copied.validation) == (city.definition_id, city.regex, city.validation)
    old.delete()
    assert target.fields.count() == 2


def test_external_master_rolls_back_even_when_local_name_matches(standard) -> None:
    core = standard.fieldsets.get()
    external = FlexFieldFactory(name="email", definition__field_type=forms.CharField)
    FlexFieldFactory(fieldset=core, name="other", master=external, definition=external.definition)
    program = ProgramFactory(individual_checker=standard)
    draft = _review(program, fields={"email": {"label": "Contact"}})
    before = Fieldset.objects.count()
    with pytest.raises(ValidationError, match="external master"):
        _save(program, draft)
    assert not DataChecker.objects.filter(name=f"{program.unicef_id} Individual").exists()
    assert Fieldset.objects.count() == before
    program.refresh_from_db()
    assert program.individual_checker_id == standard.pk


def test_custom_fieldset_is_created_once_and_reused() -> None:
    standard = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME)
    program = ProgramFactory(is_social_worker_program=True, individual_checker=None)
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    spec = {"definition_id": definition.pk, "label": "Field", "required": False}
    draft = _review(program, new_fields={"code": spec, "info": spec}, set_defaults={"code": "CL"})
    saved = _save(program, draft)
    saved.refresh_from_db()
    assert saved.individual_checker.name == f"{program.unicef_id} People"
    member = saved.individual_checker.members.get()
    assert member.fieldset.name == f"{program.unicef_id} People Custom"
    assert saved.system_fields == {
        "custom_fieldsets": {IND: member.fieldset_id},
        "default_fields": {IND: {"code": "CL"}},
    }
    assert not standard.members.exists()
    Fieldset.objects.filter(pk=member.fieldset_id).update(name="Renamed")
    draft = _review(saved, new_fields={"more": spec})
    _save(saved, draft)
    assert set(member.fieldset.get_fieldnames()) == {"code", "info", "more"}


def test_custom_fieldsets_are_independent_by_scope() -> None:
    program = ProgramFactory()
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    spec = {"definition_id": definition.pk, "label": "Code", "required": False}
    draft = new_draft()
    draft["beneficiaries"] = {scope: {"new_fields": {"code": spec}} for scope in (HH, IND)}
    prepare_review(program, draft)
    saved = _save(program, draft)
    saved.refresh_from_db()
    ids = saved.system_fields["custom_fieldsets"]
    assert ids[HH] == saved.household_checker.fieldsets.get().pk
    assert ids[IND] == saved.individual_checker.fieldsets.get().pk
    assert ids[HH] != ids[IND]


def test_shared_checker_copies_custom_only_for_the_edited_program() -> None:
    checker = DataCheckerFactory(fields=[("code", forms.CharField)])
    original = checker.fieldsets.get()
    program = ProgramFactory(individual_checker=checker, system_fields={"custom_fieldsets": {IND: original.pk}})
    other = ProgramFactory(individual_checker=checker)
    spec = {"definition_id": original.fields.get().definition_id, "label": "City", "required": False}
    saved = _save(program, _review(program, new_fields={"city": spec}))
    saved.refresh_from_db()
    other.refresh_from_db()
    custom = saved.individual_checker.fieldsets.get()
    assert saved.system_fields["custom_fieldsets"][IND] == custom.pk
    assert set(custom.get_fieldnames()) == {"code", "city"}
    assert other.individual_checker == checker
    assert checker.fieldsets.get() == original
    assert set(original.get_fieldnames()) == {"code"}


def test_custom_fieldset_changed_after_review_blocks_save() -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    program = ProgramFactory(individual_checker=checker)
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    spec = {"definition_id": definition.pk, "label": "Code", "required": False}
    draft = _review(program, new_fields={"code": spec})
    Program.objects.filter(pk=program.pk).update(system_fields={"custom_fieldsets": {IND: checker.fieldsets.get().pk}})
    with pytest.raises(ValidationError) as error:
        _save(program, draft)
    assert error.value.code == "stale"
    assert not FlexField.objects.filter(definition=definition).exists()


def test_adding_a_document_to_a_personal_checker_invalidates_checked_records() -> None:
    document = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    FlexFieldFactory(fieldset=document, name="number", definition__field_type=forms.CharField)
    program = ProgramFactory()
    checked = IndividualFactory(household=None, batch__program=program, last_checked=timezone.now())
    draft = _review(program, added_fieldsets=[{"fieldset_id": document.pk, "prefix": "id_"}])

    saved = _save(program, draft)

    assert saved.individual_checker == program.individual_checker
    assert saved.individual_checker.members.get(prefix="id_").fieldset == document
    checked.refresh_from_db()
    assert checked.last_checked is None


def test_only_deleted_member_invalidates_active_records_and_removes_settings() -> None:
    document = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    FlexFieldFactory(fieldset=document, name="country", definition__field_type=forms.CharField)
    member = DataCheckerFieldsetFactory(fieldset=document, prefix="id_")
    program = ProgramFactory(
        individual_checker=member.checker,
        individual_columns="id\nflex_fields__id_country",
        system_fields={"default_fields": {"individual": {"id_country": "CL"}}},
    )
    draft = _review(program, removed_fieldsets=[member.pk])
    active = IndividualFactory(
        household=None, batch__program=program, last_checked=timezone.now(), flex_fields={"id_country": "CL"}
    )
    with pytest.raises(ValidationError) as conflict:
        _save(program, draft)
    assert conflict.value.code == "review_changed"
    prepare_review(program, draft)
    historic = IndividualFactory(household=None, batch=active.batch, removed=True, last_checked=timezone.now())
    IndividualFactory(household=None, batch=active.batch, last_checked=timezone.now())
    saved = _save(program, draft)
    assert not DataCheckerFieldset.objects.filter(pk=member.pk).exists()
    assert Fieldset.objects.filter(pk=document.pk).exists()
    assert saved.individual_columns == "id"
    assert not saved.get_default_fields_for(type(active))
    active.refresh_from_db()
    historic.refresh_from_db()
    assert active.last_checked is None
    assert active.flex_fields == {"id_country": "CL"}
    assert historic.last_checked is not None


def test_program_and_local_edits_share_one_reset_and_rollback_on_failure(mocker) -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField), ("title", forms.CharField)])
    program = ProgramFactory(individual_checker=checker)
    checked = HouseholdFactory(batch__program=program, last_checked=timezone.now(), flex_fields={})
    draft = new_draft()
    draft["settings"] = {"beneficiary_validator": fqn(FullHouseholdValidator)}
    draft["beneficiaries"][IND] = {"fields": {"email": {"label": "E"}, "title": {"label": "T"}}}
    prepare_review(program, draft)
    failing = mocker.patch.object(signals, "_process_program", side_effect=RuntimeError("reset failed"))
    with pytest.raises(RuntimeError, match="reset failed"):
        _save(program, draft)
    mocker.stop(failing)
    program.refresh_from_db()
    assert not isinstance(program.beneficiary_validator, FullHouseholdValidator)
    assert not checker.fieldsets.get().fields.get(name="email").attrs
    reset = mocker.spy(signals, "_process_program")
    saved = _save(program, draft)
    reset.assert_called_once()
    assert isinstance(saved.beneficiary_validator, FullHouseholdValidator)
    checked.refresh_from_db()
    assert checked.last_checked is None


def test_mapping_copies_share_one_office_name_lookup(django_assert_num_queries) -> None:
    program = ProgramFactory()
    office = program.country_office
    first = MappingImporterFactory(office=office, name="XLS")
    second = MappingImporterFactory(office=office, name="XLS (2)")
    MappingImporterFactory(office=office, name="XLS (4)")
    MappingImporterFactory(name="XLS (3)")

    with django_assert_num_queries(0):
        copy_mappings(program, [], None)
    with django_assert_num_queries(3):  # One name lookup and two inserts.
        copy_mappings(program, [(HH, first), (IND, second)], None)

    assert program.household_checker.mapping_importers.get().name == "XLS (3)"
    assert program.individual_checker.mapping_importers.get().name == "XLS (5)"


def test_name_taken_after_review_requires_confirmation(standard) -> None:
    program = ProgramFactory(individual_checker=standard)
    collision = DataCheckerFactory(name=f"{program.unicef_id} Individual")
    draft = _review(program, fields={"email": {"label": "Local"}})
    DataCheckerFactory(name=f"{collision.name} (2)")
    with pytest.raises(ValidationError) as error:
        _save(program, draft)
    assert error.value.code == "review_changed"
    prepare_review(program, draft)
    assert _save(program, draft).individual_checker.name == f"{collision.name} (3)"
    assert not collision.members.exists()


def test_two_copies_of_one_fieldset_have_distinct_names(standard) -> None:
    member = standard.members.get()
    original = member.fieldset
    original.name = "Contact (2)"
    original.save()
    DataCheckerFieldsetFactory(checker=standard, fieldset=original, prefix="other_")
    program = ProgramFactory(individual_checker=standard)
    draft = _review(program, fields={"email": {"label": "Primary"}, "other_email": {"label": "Secondary"}})
    checker = _save(program, draft).individual_checker
    assert set(checker.fieldsets.values_list("name", flat=True)) == {"Contact (3)", "Contact (4)"}
    assert not original.fields.get().attrs


@pytest.mark.parametrize("missing", ["code", "slug"])
def test_missing_code_or_slug_only_matters_for_generated_names(standard, missing) -> None:
    program = ProgramFactory()
    if missing == "code":
        program.code = None
    else:
        program.country_office.slug = None
    _review(program, columns={"id": False})
    with pytest.raises(ValidationError, match="programme code and office slug"):
        _review(program, checker_id=standard.pk)


def test_stale_review_access_and_policy_are_rechecked_before_any_write(standard) -> None:
    program = ProgramFactory(individual_checker=standard)
    draft = _review(program, fields={"email": {"label": "Updated"}}, columns={"id": False})
    previous = draft["review"]["id"]
    prepare_review(program, draft)
    with pytest.raises(ValidationError, match="latest review"):
        save_configuration(program, draft, previous, can_change=lambda p: True)
    assert "review" not in edit_draft(draft, draft["version"])
    with pytest.raises(PermissionDenied):
        save_configuration(program, draft, draft["review"]["id"], can_change=lambda p: False)
    RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
    with pytest.raises(ValidationError, match="unfinished RDP"):
        _save(program, draft)
    program.refresh_from_db()
    assert program.individual_checker == standard
    assert program.individual_columns == "name\nid"
    assert not DataChecker.objects.filter(name=f"{program.unicef_id} Individual").exists()


def test_new_fieldset_user_requires_review_before_copying_latest_choices() -> None:
    field = FlexFieldFactory(name="level", definition__field_type=forms.ChoiceField, attrs={"choices": [["a", "Old"]]})
    member = DataCheckerFieldsetFactory(fieldset=field.fieldset, prefix="")
    program = ProgramFactory(
        individual_checker=member.checker, system_fields={"custom_fieldsets": {IND: field.fieldset_id}, "other": 1}
    )
    draft = _review(program, fields={"level": {"label": "Grade"}})
    other = DataCheckerFieldsetFactory(fieldset=field.fieldset, prefix="other_")
    with pytest.raises(ValidationError) as conflict:
        _save(program, draft)
    assert conflict.value.code == "review_changed"

    prepare_review(program, draft)
    FlexField.objects.filter(pk=field.pk).update(attrs={"choices": [["a", "New"]]})
    _save(program, draft)
    program.refresh_from_db()
    member.refresh_from_db()
    other.refresh_from_db()
    assert program.system_fields == {"custom_fieldsets": {IND: member.fieldset_id}, "other": 1}
    assert member.fieldset.fields.get().attrs == {"label": "Grade", "choices": [["a", "New"]]}
    assert other.fieldset == field.fieldset
    assert other.fieldset.fields.get().attrs == {"choices": [["a", "New"]]}


def test_switch_to_default_copies_checker_and_keeps_compatible_defaults(standard) -> None:
    current = DataCheckerFactory(fields=[("email", forms.CharField), ("old", forms.CharField)])
    program = ProgramFactory(
        individual_checker=current, system_fields={"default_fields": {"individual": {"email": "keep", "old": "drop"}}}
    )
    draft = _review(program, checker_id=standard.pk)
    saved = _save(program, draft)
    assert saved.individual_checker not in (standard, current)
    assert saved.individual_checker.fieldsets.get() == standard.fieldsets.get()
    assert saved.system_fields["default_fields"]["individual"] == {"email": "keep"}
    assert current.members.exists()
