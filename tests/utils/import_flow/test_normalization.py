import pytest
from django import forms
from hope_flex_fields.fields import IdentityField
from hope_flex_fields.models import DataChecker
from testutils.factories import DataCheckerFactory, DataCheckerFieldsetFactory, FieldsetFactory, FlexFieldFactory

from country_workspace.contrib.hope.collision import get_identity_field, get_identity_field_name
from country_workspace.contrib.hope.phone_numbers import PhoneNumberField
from country_workspace.utils.flex_fields import normalize_field_types
from country_workspace.utils.import_flow.normalization import get_normalizable_field_types


pytestmark = pytest.mark.django_db


PROTECTED_VALUES = {
    "household_id": 42.0,
    "individual_id": 42.0,
    "index_id": 42.0,
    "collector_id": 42,
    "relationship": 42,
    "role": 42,
    "head_of_household_id": 42,
    "primary_collector_id": 42,
    "alternate_collector_id": 42,
    "head_of_household": 42,
    "primary_collector": 42,
    "alternate_collector": 42,
}


@pytest.fixture
def checker() -> DataChecker:
    return DataCheckerFactory(
        fields=[
            *((name, forms.CharField) for name in PROTECTED_VALUES),
            ("uid", IdentityField),
            ("phone_no", PhoneNumberField),
            ("document_id", forms.CharField),
        ],
    )


def test_get_normalizable_field_types(checker: DataChecker) -> None:
    assert get_normalizable_field_types(checker) == {
        "phone_no": PhoneNumberField,
        "document_id": forms.CharField,
    }


def test_get_normalizable_field_types_without_checker() -> None:
    assert get_normalizable_field_types(None) == {}


def test_normalization_preserves_protected_values(checker: DataChecker) -> None:
    data = {
        **PROTECTED_VALUES,
        "uid": 0,
        "phone_no": 9328772,
        "document_id": 123,
    }

    assert normalize_field_types(data, get_normalizable_field_types(checker)) == {
        **PROTECTED_VALUES,
        "uid": 0,
        "phone_no": "9328772",
        "document_id": "123",
    }


@pytest.mark.parametrize(
    ("prefix", "identity_name"),
    [("legacy_", "legacy_uid"), ("%s_legacy", "uid_legacy")],
)
def test_normalization_preserves_bare_and_prefixed_identity_names(prefix: str, identity_name: str) -> None:
    checker = DataCheckerFactory(fields=[("uid", forms.CharField), ("phone_no", PhoneNumberField)])
    fieldset = FieldsetFactory()
    FlexFieldFactory(fieldset=fieldset, name="uid", definition__field_type=IdentityField)
    DataCheckerFieldsetFactory(checker=checker, fieldset=fieldset, prefix=prefix)

    assert get_identity_field_name(checker) == "uid"
    assert get_identity_field(checker)[0] == identity_name
    field_types = get_normalizable_field_types(checker)
    assert field_types == {"phone_no": PhoneNumberField}
    assert normalize_field_types({"uid": 42, identity_name: 43, "phone_no": 123}, field_types) == {
        "uid": 42,
        identity_name: 43,
        "phone_no": "123",
    }
