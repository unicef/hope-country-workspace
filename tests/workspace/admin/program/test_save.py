import json

import pytest
from django import forms
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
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
    ProgramFactory,
    RdpFactory,
)

from country_workspace import signals
from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.models import Program, Rdp
from country_workspace.models.program import BeneficiaryScope
from country_workspace.workspaces.admin.program.draft import edit_draft, new_draft
from country_workspace.workspaces.admin.program.save import prepare_review, save_configuration, suggested_names

pytestmark = pytest.mark.django_db
HH = BeneficiaryScope.HOUSEHOLD
IND = BeneficiaryScope.INDIVIDUAL


def _review(program, **step):
    draft = new_draft()
    if step:
        draft["beneficiaries"][IND] = step
    names = suggested_names(program, prepare_review(program, draft))
    return draft, names


def _save(program, draft, names):
    return save_configuration(
        program,
        json.loads(json.dumps(draft)),
        draft["review"]["id"],
        names,
        can_change=lambda locked: locked.pk == program.pk,
    )


@pytest.fixture
def standard():
    return DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("email", forms.CharField)])


def test_noop_and_settings_do_not_write_checker_or_invalidate(standard) -> None:
    program = ProgramFactory(individual_checker=standard, code=None)
    checked = IndividualFactory(household=None, batch__program=program, last_checked=timezone.now())
    draft, names = _review(program)
    with CaptureQueriesContext(connection) as sql:
        _save(program, draft, names)
    assert not any(q["sql"].startswith(("INSERT", "UPDATE", "DELETE")) for q in sql)

    draft = new_draft()
    draft["settings"] = {"alien_validation_enabled": False}
    draft["beneficiaries"] = {
        IND: {"set_defaults": {"email": "hello"}, "alien_fields": ["office", "source"]},
        HH: {"columns": {"id": False}},
    }
    assert not suggested_names(program, prepare_review(program, draft))
    assert draft["review"]["locks"] == {}
    Program.objects.filter(pk=program.pk).update(system_fields={"other": 1}, name="Updated elsewhere")
    _save(program, draft, {})
    program.refresh_from_db()
    checked.refresh_from_db()
    assert program.name == "Updated elsewhere"
    assert program.individual_checker == standard
    assert program.household_columns == "name"
    assert program.system_fields == {"other": 1, "default_fields": {"individual": {"email": "hello"}}}
    assert program.ind_alien_columns_to_ignore == "office\nsource"
    assert not program.alien_validation_enabled
    assert checked.last_checked is not None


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
    draft, names = _review(
        program,
        fields={"email": {"label": "Local", "required": False}},
        removed_fieldsets=[second.pk],
        added_fieldsets=[{"fieldset_id": document.pk, "prefix": "local_"}],
    )
    assert set(names.values()) == {f"{program.unicef_id} Individual", f"{program.unicef_id} Individual core base"}
    _save(program, draft, names)
    program.refresh_from_db()
    checker = program.individual_checker
    assert checker != standard
    copied, retained, added = checker.members.order_by("order", "pk")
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

    draft, names = _review(program, fields={"email": {"label": "Final"}})
    assert not names
    _save(program, draft, names)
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
    draft, names = _review(program, fields={"home_city": {"label": "Town"}})
    _save(program, draft, names)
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
    draft, names = _review(program, fields={"email": {"label": "Contact"}})
    with pytest.raises(ValidationError, match="external master"):
        _save(program, draft, names)
    assert not DataChecker.objects.filter(name__in=names.values()).exists()
    assert not Fieldset.objects.filter(name__in=names.values()).exists()
    program.refresh_from_db()
    assert program.individual_checker_id == standard.pk


def test_custom_fieldset_is_created_once_and_can_be_selected_again() -> None:
    standard = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME)
    program = ProgramFactory(is_social_worker_program=True, individual_checker=None)
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    spec = {"definition_id": definition.pk, "member_id": None, "label": "Field", "required": False}
    draft, names = _review(program, new_fields={"code": spec, "info": spec})
    assert names["individual_checker"] == f"{program.unicef_id} People"
    saved = _save(program, draft, names)
    member = saved.individual_checker.members.get()
    assert member.fieldset.name == f"{program.unicef_id} People Custom"
    assert not standard.members.exists()
    draft, names = _review(saved, new_fields={"more": {**spec, "member_id": member.pk}})
    assert not names
    _save(saved, draft, names)
    assert set(member.fieldset.get_fieldnames()) == {"code", "info", "more"}


def test_only_deleted_member_invalidates_active_records_and_removes_settings() -> None:
    document = FieldsetFactory(name=constants.DOCUMENT_FIELDSET_NAME)
    FlexFieldFactory(fieldset=document, name="country", definition__field_type=forms.CharField)
    member = DataCheckerFieldsetFactory(fieldset=document, prefix="id_")
    program = ProgramFactory(
        individual_checker=member.checker,
        individual_columns="id\nflex_fields__id_country",
        system_fields={"default_fields": {"individual": {"id_country": "CL"}}},
    )
    draft, names = _review(program, removed_fieldsets=[member.pk])
    active = IndividualFactory(
        household=None, batch__program=program, last_checked=timezone.now(), flex_fields={"id_country": "CL"}
    )
    with pytest.raises(ValidationError) as conflict:
        _save(program, draft, names)
    assert conflict.value.code == "review_changed"
    prepare_review(program, draft)
    historic = IndividualFactory(household=None, batch=active.batch, removed=True, last_checked=timezone.now())
    IndividualFactory(household=None, batch=active.batch, last_checked=timezone.now())
    saved = _save(program, draft, names)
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
        _save(program, draft, {})
    mocker.stop(failing)
    program.refresh_from_db()
    assert not isinstance(program.beneficiary_validator, FullHouseholdValidator)
    assert not checker.fieldsets.get().fields.get(name="email").attrs
    reset = mocker.spy(signals, "_process_program")
    saved = _save(program, draft, {})
    reset.assert_called_once()
    assert isinstance(saved.beneficiary_validator, FullHouseholdValidator)
    checked.refresh_from_db()
    assert checked.last_checked is None


def test_names_are_reserved_and_rechecked_after_review(standard) -> None:
    program = ProgramFactory(individual_checker=standard)
    collision = DataCheckerFactory(name=f"{program.unicef_id} Individual")
    draft, names = _review(program, fields={"email": {"label": "Local"}})
    assert names["individual_checker"] == f"{collision.name} (2)"
    DataCheckerFactory(name=names["individual_checker"])
    with pytest.raises(ValidationError, match="taken"):
        _save(program, draft, names)
    names["individual_checker"] = constants.PEOPLE_CHECKER_NAME
    with pytest.raises(ValidationError, match="reserved"):
        _save(program, draft, names)
    names["individual_checker"] = "Reviewed copy"
    assert _save(program, draft, names).individual_checker.name == "Reviewed copy"
    assert not collision.members.exists()


def test_missing_code_only_matters_for_generated_names(standard) -> None:
    program = ProgramFactory(code=None, individual_checker=standard)
    with pytest.raises(ImproperlyConfigured, match=r"Program\.code"):
        _review(program, fields={"email": {"label": "Local"}})


def test_stale_review_access_and_policy_are_rechecked_before_any_write(standard) -> None:
    program = ProgramFactory(individual_checker=standard)
    draft, names = _review(program, fields={"email": {"label": "Updated"}}, columns={"id": False})
    previous = draft["review"]["id"]
    prepare_review(program, draft)
    with pytest.raises(ValidationError, match="latest review"):
        save_configuration(program, draft, previous, names, can_change=lambda p: True)
    assert "review" not in edit_draft(draft, draft["version"])
    with pytest.raises(PermissionDenied):
        save_configuration(program, draft, draft["review"]["id"], names, can_change=lambda p: False)
    RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
    with pytest.raises(ValidationError, match="unfinished RDP"):
        _save(program, draft, names)
    program.refresh_from_db()
    assert program.individual_checker == standard
    assert program.individual_columns == "name\nid"
    assert not DataChecker.objects.filter(name__in=names.values()).exists()


def test_new_fieldset_user_requires_review_before_copying_latest_choices() -> None:
    field = FlexFieldFactory(name="level", definition__field_type=forms.ChoiceField, attrs={"choices": [["a", "Old"]]})
    member = DataCheckerFieldsetFactory(fieldset=field.fieldset, prefix="")
    program = ProgramFactory(individual_checker=member.checker)
    draft, names = _review(program, fields={"level": {"label": "Grade"}})
    assert not names
    other = DataCheckerFieldsetFactory(fieldset=field.fieldset, prefix="other_")
    with pytest.raises(ValidationError) as conflict:
        _save(program, draft, names)
    assert conflict.value.code == "review_changed"

    names = suggested_names(program, prepare_review(program, draft))
    FlexField.objects.filter(pk=field.pk).update(attrs={"choices": [["a", "New"]]})
    _save(program, draft, names)
    member.refresh_from_db()
    other.refresh_from_db()
    assert member.fieldset.fields.get().attrs == {"label": "Grade", "choices": [["a", "New"]]}
    assert other.fieldset == field.fieldset
    assert other.fieldset.fields.get().attrs == {"choices": [["a", "New"]]}


def test_switch_to_existing_standard_keeps_compatible_defaults(standard) -> None:
    current = DataCheckerFactory(fields=[("email", forms.CharField), ("old", forms.CharField)])
    program = ProgramFactory(
        individual_checker=current, system_fields={"default_fields": {"individual": {"email": "keep", "old": "drop"}}}
    )
    draft, names = _review(program, checker_id=standard.pk)
    assert not names
    saved = _save(program, draft, names)
    assert saved.individual_checker == standard
    assert saved.system_fields["default_fields"]["individual"] == {"email": "keep"}
    assert current.members.exists()
