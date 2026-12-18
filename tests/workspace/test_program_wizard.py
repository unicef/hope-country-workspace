import pytest
from django import forms

from country_workspace.validators.registry import NoopValidator, beneficiary_validator_registry
from country_workspace.workspaces.admin.program_wizard import (
    AddFieldForm,
    ProgramWizardStep1Form,
    add_custom_field,
    apply_field_edits,
    clone_checker_for_program,
    get_default_checker,
    get_checker_field_rows,
    get_wizard_scopes,
    _unique_name,
)
from testutils.factories import (
    CountryProgramFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)


pytestmark = pytest.mark.django_db


def _non_noop_validator_key():
    for v in beneficiary_validator_registry:
        if v is not NoopValidator:
            return v.__name__
    return None


def test_get_wizard_scopes_master_detail():
    program = CountryProgramFactory()
    program.is_social_worker_program = False
    program.save(update_fields=["is_social_worker_program"])

    scopes = get_wizard_scopes(program)
    assert [s.key for s in scopes] == ["household", "individual"]
    assert scopes[0].checker_attr == "household_checker"
    assert scopes[1].checker_attr == "individual_checker"
    assert scopes[0].default_setting == "DEFAULT_HOUSEHOLD_DATACHECKER_PK"
    assert scopes[1].default_setting == "DEFAULT_INDIVIDUAL_DATACHECKER_PK"


def test_get_wizard_scopes_people_only():
    program = CountryProgramFactory()
    program.is_social_worker_program = True
    program.save(update_fields=["is_social_worker_program"])

    scopes = get_wizard_scopes(program)
    assert [s.key for s in scopes] == ["individual"]
    assert scopes[0].default_setting == "DEFAULT_PEOPLE_DATACHECKER_PK"


def test_program_wizard_step1_form_shows_only_beneficiary_validator_dropdown():
    program = CountryProgramFactory()
    program.beneficiary_validator = NoopValidator
    program.alien_validation_enabled = False
    program.save(update_fields=["beneficiary_validator", "alien_validation_enabled"])

    form = ProgramWizardStep1Form(program=program)

    assert list(form.fields.keys()) == ["beneficiary_validator"]
    assert "beneficiary_validator_enabled" not in form.fields
    assert "alien_validation_enabled" not in form.fields
    assert isinstance(form.fields["beneficiary_validator"].widget, forms.Select)

    key = _non_noop_validator_key()
    if key is None:
        pytest.skip("No non-noop validator registered")

    form = ProgramWizardStep1Form(data={"beneficiary_validator": key}, program=program)
    assert form.is_valid(), form.errors
    form.save()
    program.refresh_from_db()
    assert not isinstance(program.beneficiary_validator, NoopValidator)
    # alien flag is not part of the wizard step anymore
    assert program.alien_validation_enabled is False


def test_program_wizard_step1_form_initializes_none_validator_and_rejects_invalid():
    program = CountryProgramFactory()
    program.beneficiary_validator = None
    program.save(update_fields=["beneficiary_validator"])

    form = ProgramWizardStep1Form(program=program)
    assert form.fields["beneficiary_validator"].initial == NoopValidator.__name__

    # unregistered current validator name -> initial not forced
    class UnknownValidator(NoopValidator):
        pass

    program.beneficiary_validator = UnknownValidator
    form = ProgramWizardStep1Form(program=program)
    assert form.fields["beneficiary_validator"].initial is None

    form = ProgramWizardStep1Form(data={"beneficiary_validator": "MissingValidator"}, program=program)
    assert not form.is_valid()
    assert "beneficiary_validator" in form.errors

    # direct clean method branch
    form2 = ProgramWizardStep1Form(program=program)
    form2.cleaned_data = {"beneficiary_validator": "MissingValidator"}
    with pytest.raises(forms.ValidationError):
        form2.clean_beneficiary_validator()


def test_get_default_checker_errors(settings):
    from country_workspace.workspaces.admin.program_wizard import WizardScope

    scope = WizardScope(
        "household",
        "Household",
        "household_checker",
        "household_columns",
        "hh_alien_columns_to_ignore",
        "DEFAULT_HOUSEHOLD_DATACHECKER_PK",
    )
    from constance.test import override_config

    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=0):
        with pytest.raises(ValueError, match="not configured"):
            get_default_checker(scope)
    with override_config(DEFAULT_HOUSEHOLD_DATACHECKER_PK=999999):
        with pytest.raises(ValueError, match="was not found"):
            get_default_checker(scope)


def test_get_scope_for_program_unknown():
    from country_workspace.workspaces.admin.program_wizard import get_scope_for_program

    program = CountryProgramFactory()
    with pytest.raises(ValueError, match="Unknown scope"):
        get_scope_for_program(program, "nonexistent")


def test_add_field_form_sets_choices():
    form = AddFieldForm()
    assert form.fields["field_type"].choices


def test_unique_name_handles_empty_and_collisions():
    from hope_flex_fields.models import Fieldset

    FieldsetFactory(name="checker")
    # empty base falls back to "checker", but "checker" already exists -> suffixed
    assert _unique_name(Fieldset, "name", "").startswith("checker")
    assert _unique_name(Fieldset, "name", "checker").startswith("checker (")


def test_clone_checker_skips_empty_fieldset_and_add_custom_field_branches():
    program = CountryProgramFactory()
    scope = get_wizard_scopes(program)[0]
    source = DataCheckerFactory()
    # empty membership
    empty_fs = FieldsetFactory()
    DataCheckerFieldsetFactory(checker=source, fieldset=empty_fs, prefix="x_")
    # real field
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    FlexFieldFactory(fieldset=fs, name="name", definition=fd)
    DataCheckerFieldsetFactory(checker=source, fieldset=fs, prefix="")

    cloned = clone_checker_for_program(program=program, scope=scope, source=source)
    assert cloned.members.count() == 1

    # add_custom_field when checker has no members creates a fieldset
    checker2 = DataCheckerFactory()
    # ensure a definition exists for CharField
    FieldDefinitionFactory(field_type=forms.CharField)
    field = add_custom_field(checker=checker2, name="My Field", label="My Label", field_type="CharField", required=True)
    assert field.name == "my_field"
    assert checker2.members.count() == 1

    # collision name path
    field2 = add_custom_field(
        checker=checker2, name="My Field", label="My Label 2", field_type="CharField", required=False
    )
    assert field2.name == "my_field_1"

    # unknown type falls back to CharField (covers fallback branch)
    field3 = add_custom_field(checker=checker2, name="x", label="X", field_type="NotARealType", required=False)
    assert field3.name == "x"

    # no definition for resolved type
    from hope_flex_fields.models import FieldDefinition

    FieldDefinition.objects.all().delete()
    with pytest.raises(ValueError, match="No existing FieldDefinition found"):
        add_custom_field(checker=checker2, name="t", label="T", field_type="CharField", required=False)


def test_apply_field_edits_and_get_checker_field_rows():
    source = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    f1 = FlexFieldFactory(fieldset=fs, name="first_name", definition=fd, attrs={"label": "First", "required": False})
    f2 = FlexFieldFactory(fieldset=fs, name="last_name", definition=fd, attrs={"label": "Last", "required": False})
    f3 = FlexFieldFactory(fieldset=fs, name="age", definition=fd, attrs={"label": "Age", "required": False})
    DataCheckerFieldsetFactory(checker=source, fieldset=fs, prefix="p_")
    # duplicate name across fieldsets to cover dedupe branch
    fs2 = FieldsetFactory()
    FlexFieldFactory(fieldset=fs2, name="first_name", definition=fd, attrs={"label": "First2", "required": False})
    DataCheckerFieldsetFactory(checker=source, fieldset=fs2, prefix="p_")

    rows = get_checker_field_rows(source)
    assert [r["name"] for r in rows] == ["p_first_name", "p_last_name", "p_age"]

    from django.http import QueryDict

    post = QueryDict(mutable=True)
    post.setlist("columns", ["p_first_name"])
    post["field_name__p_first_name"] = "p_given_name"
    post["field_label__p_first_name"] = "Given name"
    post["field_required__p_first_name"] = "on"
    # empty name falls back to existing field name
    post["field_name__p_last_name"] = "   "
    post["field_label__p_last_name"] = ""
    # collision: rename age -> given_name should become given_name_1
    post["field_name__p_age"] = "p_given_name"
    post["field_label__p_age"] = "Age"
    # f3 not in selected columns so required not updated
    rename = apply_field_edits(checker=source, post_data=post)
    assert rename["p_first_name"] == "p_given_name"
    assert rename["p_last_name"] == "p_last_name"
    assert rename["p_age"] == "p_given_name_1"

    f1.refresh_from_db()
    f2.refresh_from_db()
    f3.refresh_from_db()
    assert f1.name == "given_name"
    assert f1.attrs["label"] == "Given name"
    assert f1.attrs["required"] is True
    assert f2.name == "last_name"
    assert f3.name == "given_name_1"
    assert f3.attrs["required"] is False

    # no-op post: no updates
    post2 = QueryDict(mutable=True)
    post2["field_name__p_last_name"] = "p_last_name"
    post2["field_label__p_last_name"] = "last_name"
    rename2 = apply_field_edits(checker=source, post_data=post2)
    assert rename2["p_last_name"] == "p_last_name"


def test_clone_checker_for_program_preserves_structure_and_does_not_mutate_source():
    source = DataCheckerFactory()
    # build structure: 2 fieldsets, prefixes/order/group
    fs1 = FieldsetFactory()
    fs2 = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    f1 = FlexFieldFactory(fieldset=fs1, name="first_name", definition=fd)
    f2 = FlexFieldFactory(fieldset=fs1, name="last_name", definition=fd)
    FlexFieldFactory(fieldset=fs2, name="age", definition=FieldDefinitionFactory(field_type=forms.IntegerField))
    # master link
    f2.master = f1
    f2.save(update_fields=["master"])

    m1 = DataCheckerFieldsetFactory(checker=source, fieldset=fs1, prefix="hh_", order=1)
    DataCheckerFieldsetFactory(checker=source, fieldset=fs2, prefix="", order=2)
    # set group/override if present
    if hasattr(m1, "group"):
        m1.group = "demo"
        m1.save(update_fields=["group"])
    if hasattr(m1, "override_group_default_value"):
        m1.override_group_default_value = True
        m1.save(update_fields=["override_group_default_value"])

    program = CountryProgramFactory()
    scope = get_wizard_scopes(program)[0]  # household

    before_checker_count = type(source).objects.count()
    before_fs_count = type(fs1).objects.count()
    before_field_count = type(f1).objects.count()

    cloned = clone_checker_for_program(program=program, scope=scope, source=source)

    assert cloned.pk != source.pk
    assert type(source).objects.count() == before_checker_count + 1
    assert type(fs1).objects.count() == before_fs_count + 2
    assert type(f1).objects.count() == before_field_count + 3

    # source unchanged
    source.refresh_from_db()
    assert list(source.members.order_by("order", "id").values_list("prefix", flat=True)) == ["hh_", ""]
    src_fs1 = source.members.get(pk=m1.pk).fieldset
    assert list(src_fs1.fields.order_by("id").values_list("name", flat=True)) == ["first_name", "last_name"]
    src_f2 = src_fs1.fields.get(name="last_name")
    assert src_f2.master_id == f1.pk

    # cloned structure preserved
    cloned_members = list(cloned.members.order_by("order", "id"))
    assert [m.prefix for m in cloned_members] == ["hh_", ""]
    assert [m.order for m in cloned_members] == [1, 2]
    if hasattr(cloned_members[0], "group"):
        assert cloned_members[0].group == "demo"
    if hasattr(cloned_members[0], "override_group_default_value"):
        assert cloned_members[0].override_group_default_value is True

    cloned_fs1 = cloned_members[0].fieldset
    cloned_fs2 = cloned_members[1].fieldset
    assert cloned_fs1.pk != fs1.pk
    assert cloned_fs2.pk != fs2.pk
    assert list(cloned_fs1.fields.order_by("id").values_list("name", flat=True)) == ["first_name", "last_name"]
    cloned_f1 = cloned_fs1.fields.get(name="first_name")
    cloned_f2 = cloned_fs1.fields.get(name="last_name")
    assert cloned_f2.master_id == cloned_f1.pk
    assert cloned_f2.master_id != f1.pk


def test_clone_checker_supports_legacy_override_group_default(mocker):
    """Older hope_flex_fields versions expose ``override_group_default`` instead of ``override_group_default_value``."""
    from types import SimpleNamespace

    from hope_flex_fields.models import DataCheckerFieldset

    program = CountryProgramFactory()
    scope = get_wizard_scopes(program)[0]
    source = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    FlexFieldFactory(fieldset=fs, name="legacy", definition=fd)

    # A membership from an older hope_flex_fields: no ``override_group_default_value``,
    # only the legacy ``override_group_default`` attribute.
    membership = SimpleNamespace(fieldset=fs, prefix="lg_", group="", order=1, override_group_default=True)
    queryset = mocker.MagicMock()
    queryset.order_by.return_value.all.return_value = [membership]
    mocker.patch.object(type(source.members), "select_related", return_value=queryset)
    create = mocker.patch.object(DataCheckerFieldset.objects, "create")

    clone_checker_for_program(program=program, scope=scope, source=source)

    assert create.call_args.kwargs["override_group_default"] is True
    assert "override_group_default_value" not in create.call_args.kwargs


def test_get_checker_field_rows_dedupes_names_from_different_prefixes():
    """Two memberships with different prefixes can still produce the same fully-qualified field name."""
    source = DataCheckerFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)

    fs1 = FieldsetFactory()
    FlexFieldFactory(fieldset=fs1, name="dup", definition=fd)
    DataCheckerFieldsetFactory(checker=source, fieldset=fs1, prefix="p_")

    fs2 = FieldsetFactory()
    FlexFieldFactory(fieldset=fs2, name="p_dup", definition=fd)
    DataCheckerFieldsetFactory(checker=source, fieldset=fs2, prefix="")

    assert [row["name"] for row in get_checker_field_rows(source)] == ["p_dup"]


def test_add_custom_field_adds_only_to_cloned_checker():
    source = DataCheckerFactory()
    fs = FieldsetFactory()
    DataCheckerFieldsetFactory(checker=source, fieldset=fs, prefix="hh_")
    FlexFieldFactory(fieldset=fs, name="existing", definition=FieldDefinitionFactory(field_type=forms.CharField))

    program = CountryProgramFactory()
    scope = get_wizard_scopes(program)[0]
    cloned = clone_checker_for_program(program=program, scope=scope, source=source)

    source_field_names = set(source.members.first().fieldset.fields.values_list("name", flat=True))
    cloned_field_names_before = set(cloned.members.first().fieldset.fields.values_list("name", flat=True))

    field = add_custom_field(checker=cloned, name="Address Line", label="Address", field_type="text", required=False)

    assert field.name == "address_line"
    cloned_field_names_after = set(cloned.members.first().fieldset.fields.values_list("name", flat=True))
    assert "address_line" in cloned_field_names_after
    assert cloned_field_names_after - cloned_field_names_before == {"address_line"}
    # source unchanged
    assert set(source.members.first().fieldset.fields.values_list("name", flat=True)) == source_field_names
