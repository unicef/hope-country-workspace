import pytest
from django import forms
from django.core.exceptions import ValidationError
from hope_flex_fields.fields import IdentityField
from hope_flex_fields.models import DataCheckerFieldset, FieldDefinition, Fieldset, FlexField

from country_workspace.workspaces.admin.program.wizard.validation import field_names, validate_structure


def _field(name, field_type=forms.CharField):
    return FlexField(name=name, definition=FieldDefinition(field_type=field_type))


def test_repeated_fieldset_and_reserved_names() -> None:
    document = Fieldset(group="documents")
    country = _field("country")
    national_id = (DataCheckerFieldset(fieldset=document, prefix="national_id_"), [country])
    passport = (DataCheckerFieldset(fieldset=document, prefix="national_%s_passport"), [country])

    assert field_names(*passport) == {"country": "national_country_passport"}
    assert validate_structure([national_id, passport], set()) == {
        "national_id_country": country,
        "national_country_passport": country,
    }
    with pytest.raises(ValidationError, match="national_id_country"):
        validate_structure([national_id], {"national_id_country"})


def test_duplicate_full_names_and_multiple_identities() -> None:
    member = DataCheckerFieldset(fieldset=Fieldset(), prefix="id_")
    root = DataCheckerFieldset(fieldset=Fieldset())
    with pytest.raises(ValidationError, match="Field names are not unique"):
        validate_structure([(member, [_field("number")]), (root, [_field("id_number")])], set())
    with pytest.raises(ValidationError, match="Only one IdentityField"):
        validate_structure([(member, [_field("number", IdentityField)]), (root, [_field("id", IdentityField)])], set())


@pytest.mark.parametrize("prefix", ["id_%s_%s", "x" * 31])
def test_invalid_prefix(prefix) -> None:
    with pytest.raises(ValidationError, match="prefix"):
        field_names(DataCheckerFieldset(prefix=prefix), [_field("country")])


def test_duplicate_slug_in_unsaved_fields() -> None:
    with pytest.raises(ValidationError, match="slugs"):
        validate_structure([(DataCheckerFieldset(fieldset=Fieldset()), [_field("Code"), _field("code")])], set())


def test_group_conflict_depends_on_effective_group_not_order() -> None:
    document = DataCheckerFieldset(fieldset=Fieldset(group="documents"), prefix="id_")
    members = [(document, [_field("number")]), (DataCheckerFieldset(fieldset=Fieldset()), [_field("documents")])]
    for order in (members, members[::-1]):
        with pytest.raises(ValidationError, match="documents"):
            validate_structure(order, set())
    document.group = ""
    validate_structure(members, set())
