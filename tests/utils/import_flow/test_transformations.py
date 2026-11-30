import pytest
from django import forms
from django.utils import timezone
from hope_flex_fields.fields import IdentityField
from pytest_mock import MockerFixture

from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.contrib.hope.phone_numbers import PhoneNumberField
from country_workspace.models.household import RELATIONSHIP_NON_BENEFICIARY
from country_workspace.utils.import_flow import transformations
from country_workspace.utils.import_flow.batch_postprocessing import run_batch_postprocessing
from country_workspace.utils.import_flow.collector_identity import compute_collector_hash
from country_workspace.utils.import_flow.transformations import (
    _apply_transformer,
    _get_transformer,
    apply_batch_transformers,
)


MOD = "country_workspace.utils.import_flow.transformations"
pytestmark = pytest.mark.django_db


def test_get_transformer_returns_none_without_id(mocker: MockerFixture) -> None:
    batch = mocker.MagicMock()

    assert _get_transformer(batch, None) is None

    batch.country_office.transformers.filter.assert_not_called()


def test_get_transformer_uses_country_office_transformers(mocker: MockerFixture) -> None:
    batch = mocker.MagicMock()
    transformer = mocker.MagicMock()
    batch.country_office.transformers.filter.return_value.first.return_value = transformer

    assert _get_transformer(batch, 10) is transformer

    batch.country_office.transformers.filter.assert_called_once_with(pk=10)


@pytest.mark.parametrize("normalize_types", [False, True])
def test_apply_transformer_returns_zero_without_transformer(mocker: MockerFixture, normalize_types: bool) -> None:
    qs = mocker.MagicMock()
    get_field_types = mocker.patch(f"{MOD}.get_normalizable_field_types")

    assert _apply_transformer(qs, None, normalize_types=normalize_types) == 0

    qs.only.assert_not_called()
    get_field_types.assert_not_called()


def test_apply_transformer_updates_changed_records_only(mocker: MockerFixture) -> None:
    unchanged = mocker.MagicMock()
    unchanged.flex_fields = {"name": "John"}

    changed = mocker.MagicMock()
    changed.flex_fields = {"name": "Jane"}

    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter([unchanged, changed])

    transformer = mocker.MagicMock()
    transformer.apply.side_effect = [
        {"name": "John"},
        {"name": "Jane", "role": "PRIMARY"},
    ]

    assert _apply_transformer(qs, transformer) == 1

    qs.only.assert_called_once_with("pk", "flex_fields")
    assert transformer.apply.call_args_list == [
        mocker.call({"name": "John"}),
        mocker.call({"name": "Jane"}),
    ]

    unchanged.save.assert_not_called()

    assert changed.flex_fields == {"name": "Jane", "role": "PRIMARY"}
    assert changed.last_checked is None
    assert changed.errors == {}
    changed.save.assert_called_once_with(update_fields=("flex_fields", "last_checked", "errors"))


def test_apply_transformer_handles_empty_flex_fields(mocker: MockerFixture) -> None:
    record = mocker.MagicMock()
    record.flex_fields = None

    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter([record])

    transformer = mocker.MagicMock()
    transformer.apply.return_value = {"defaulted": True}

    assert _apply_transformer(qs, transformer) == 1

    transformer.apply.assert_called_once_with({})
    assert record.flex_fields == {"defaulted": True}
    record.save.assert_called_once_with(update_fields=("flex_fields", "last_checked", "errors"))


def test_apply_batch_transformers_applies_households_and_individuals_for_master_detail(
    mocker: MockerFixture, import_flow_batch
) -> None:
    batch = import_flow_batch
    households = batch.household_set.filter.return_value
    individuals = batch.individual_set.filter.return_value

    household_transformer = mocker.MagicMock()
    individual_transformer = mocker.MagicMock()
    get_transformer = mocker.patch(
        f"{MOD}._get_transformer",
        side_effect=[household_transformer, individual_transformer],
    )
    apply_transformer = mocker.patch(f"{MOD}._apply_transformer", side_effect=[2, 3])

    result = apply_batch_transformers(
        batch,
        household_transformer_id=10,
        individual_transformer_id=20,
    )

    assert result == {
        "transformed_households": 2,
        "transformed_individuals": 3,
    }
    batch.household_set.filter.assert_called_once_with(removed=False)
    batch.individual_set.filter.assert_called_once_with(removed=False)
    assert get_transformer.call_args_list == [
        mocker.call(batch, 10),
        mocker.call(batch, 20),
    ]
    assert apply_transformer.call_args_list == [
        mocker.call(households, household_transformer, normalize_types=False),
        mocker.call(individuals, individual_transformer, normalize_types=False),
    ]


def test_apply_transformer_blocks_external_collector_structural_fields(mocker: MockerFixture) -> None:
    from testutils.factories import IndividualFactory

    collector = IndividualFactory(
        household=None,
        flex_fields={
            "relationship": RELATIONSHIP_NON_BENEFICIARY,
            "role": "PRIMARY",
            "given_name": "Ada",
        },
    )
    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter([collector])
    transformer = mocker.MagicMock()
    transformer.apply.return_value = {
        "relationship": "HEAD",
        "role": "ALTERNATE",
        "given_name": "Ada",
        "phone_no": "1",
    }

    assert _apply_transformer(qs, transformer) == 1

    collector.refresh_from_db()
    assert collector.flex_fields == {
        "relationship": RELATIONSHIP_NON_BENEFICIARY,
        "role": "PRIMARY",
        "given_name": "Ada",
        "phone_no": "1",
    }


def test_apply_transformer_blocks_member_to_external_collector(mocker: MockerFixture) -> None:
    from testutils.factories import IndividualFactory

    member = IndividualFactory(flex_fields={"relationship": "HEAD", "role": "PRIMARY", "given_name": "Bob"})
    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter([member])
    transformer = mocker.MagicMock()
    transformer.apply.return_value = {
        "relationship": RELATIONSHIP_NON_BENEFICIARY,
        "role": "PRIMARY",
        "given_name": "Bob",
    }

    assert _apply_transformer(qs, transformer) == 0

    member.refresh_from_db()
    assert member.flex_fields == {"relationship": "HEAD", "role": "PRIMARY", "given_name": "Bob"}


@pytest.mark.parametrize("normalize_types", [False, True])
def test_apply_batch_transformers_skips_households_for_people_only(
    mocker: MockerFixture, import_flow_batch, normalize_types: bool
) -> None:
    batch = import_flow_batch
    batch.program.is_master_detail = False

    individuals = batch.individual_set.filter.return_value
    individual_transformer = mocker.MagicMock()

    get_transformer = mocker.patch(f"{MOD}._get_transformer", return_value=individual_transformer)
    apply_transformer = mocker.patch(f"{MOD}._apply_transformer", return_value=4)

    result = apply_batch_transformers(
        batch,
        household_transformer_id=10,
        individual_transformer_id=20,
        normalize_types=normalize_types,
    )

    assert result == {
        "transformed_households": 0,
        "transformed_individuals": 4,
    }
    batch.household_set.filter.assert_called_once_with(removed=False)
    batch.individual_set.filter.assert_called_once_with(removed=False)
    get_transformer.assert_called_once_with(batch, 20)
    apply_transformer.assert_called_once_with(individuals, individual_transformer, normalize_types=normalize_types)


@pytest.mark.parametrize("normalize_types", [False, True])
def test_batch_transformer_normalization_preserves_references(mocker: MockerFixture, normalize_types: bool) -> None:
    from testutils.factories import (
        BatchFactory,
        DataCheckerFactory,
        HouseholdFactory,
        IndividualFactory,
        ProgramFactory,
        TransformerFactory,
    )
    from testutils.factories.program import BeneficiaryGroupFactory

    refs = HOUSEHOLD_ROLE_REF_FIELDS
    program = ProgramFactory(
        beneficiary_group=BeneficiaryGroupFactory(master_detail=True),
        household_checker=DataCheckerFactory(
            fields=[(name, forms.CharField) for name in ("address", "household_id", *refs)]
        ),
        individual_checker=DataCheckerFactory(
            fields=[
                ("phone_no", PhoneNumberField),
                ("individual_id", forms.CharField),
                ("collector_id", forms.CharField),
                ("uid", IdentityField),
                ("role", forms.CharField),
                ("relationship", forms.CharField),
            ]
        ),
        system_fields={},
    )
    batch = BatchFactory(program=program, country_office=program.country_office)
    collector_fields = {
        "individual_id": "COLLECTOR-99",
        "relationship": RELATIONSHIP_NON_BENEFICIARY,
        "role": "PRIMARY",
    }
    identity_hash = compute_collector_hash({**collector_fields, "phone_no": "123"})
    collector = IndividualFactory(
        batch=batch, household=None, flex_fields={**collector_fields, "phone_no": "123"}, identity_hash=identity_hash
    )
    household_fields = {"household_id": 7, refs.primary_collector: collector.pk, "address": "old"}
    household = HouseholdFactory(batch=batch, individuals=[], flex_fields=household_fields, raw_data=household_fields)
    member_fields = {"individual_id": "MEMBER-42", "uid": 7, "collector_id": collector.pk, "relationship": "HEAD"}
    member = IndividualFactory(
        batch=batch, household=household, flex_fields=member_fields, raw_data=member_fields, errors={"old": "error"}
    )
    household_transformer = TransformerFactory(
        office=batch.country_office,
        value_transformations="function transform(record) { record.address = 123; return record; }",
    )
    individual_transformer = TransformerFactory(
        office=batch.country_office,
        value_transformations=(
            'function transform(record) { record.phone_no = 456; record.relationship = "HEAD"; '
            'record.role = "ALTERNATE"; return record; }'
        ),
    )
    get_field_types = mocker.spy(transformations, "get_normalizable_field_types")
    kwargs = {
        "household_transformer_id": household_transformer.pk,
        "individual_transformer_id": individual_transformer.pk,
    }
    if normalize_types:
        result = run_batch_postprocessing(batch, **kwargs)
    else:
        result = apply_batch_transformers(batch, **kwargs)

    household.refresh_from_db()
    member.refresh_from_db()
    collector.refresh_from_db()
    assert result["transformed_households"] == 1
    assert result["transformed_individuals"] == 2
    assert household.flex_fields == {**household_fields, "address": "123" if normalize_types else 123}
    assert member.flex_fields == {**member_fields, "phone_no": "456" if normalize_types else 456, "role": "ALTERNATE"}
    assert collector.flex_fields == {**collector_fields, "phone_no": "456" if normalize_types else 456}
    assert household.raw_data == household_fields
    assert member.raw_data == member_fields
    assert collector.identity_hash == identity_hash
    assert member.last_checked is None
    assert member.errors == {}
    if normalize_types:
        assert get_field_types.call_args_list == [
            mocker.call(program.household_checker),
            mocker.call(program.individual_checker),
        ]
    else:
        get_field_types.assert_not_called()


@pytest.mark.parametrize(
    ("script", "phone_no", "lookups"),
    [
        ("return record;", 42, 0),
        ('throw new Error("failure");', 42, 0),
        ("record.phone_no = 42; return record;", "42", 1),
        ('record.relationship = "NON_BENEFICIARY"; return record;', 42, 0),
    ],
    ids=["unchanged", "error", "normalizes_to_current", "blocked_structural_change"],
)
def test_apply_transformer_skips_unchanged_final_data(
    mocker: MockerFixture, script: str, phone_no: int | str, lookups: int
) -> None:
    from testutils.factories import (
        BatchFactory,
        DataCheckerFactory,
        IndividualFactory,
        ProgramFactory,
        TransformerFactory,
    )

    program = ProgramFactory(individual_checker=DataCheckerFactory(fields=[("phone_no", PhoneNumberField)]))
    batch = BatchFactory(program=program, country_office=program.country_office)
    current = {"phone_no": phone_no, "relationship": "HEAD"}
    individual = IndividualFactory(
        batch=batch, household=None, flex_fields=current, last_checked=timezone.now(), errors={"old": "error"}
    )
    last_checked = individual.last_checked
    transformer = TransformerFactory(
        office=batch.country_office, value_transformations=f"function transform(record) {{ {script} }}"
    )
    get_field_types = mocker.spy(transformations, "get_normalizable_field_types")

    assert _apply_transformer(batch.individual_set.all(), transformer, normalize_types=True) == 0

    individual.refresh_from_db()
    assert individual.flex_fields == current
    assert individual.last_checked == last_checked
    assert individual.errors == {"old": "error"}
    assert get_field_types.call_count == lookups


def test_apply_transformer_caches_missing_checker(mocker: MockerFixture) -> None:
    records = [mocker.MagicMock(flex_fields={}, checker=None) for _ in range(2)]
    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter(records)
    transformer = mocker.MagicMock()
    transformer.apply.side_effect = [{"phone_no": 42}, {"phone_no": 43}]
    get_field_types = mocker.spy(transformations, "get_normalizable_field_types")

    assert _apply_transformer(qs, transformer, normalize_types=True) == 2

    assert [record.flex_fields for record in records] == [{"phone_no": 42}, {"phone_no": 43}]
    get_field_types.assert_called_once_with(None)


def test_apply_transformer_does_not_normalize_non_dict_result(mocker: MockerFixture) -> None:
    record = mocker.MagicMock(flex_fields={"phone_no": 42})
    qs = mocker.MagicMock()
    qs.only.return_value.iterator.return_value = iter([record])
    transformer = mocker.MagicMock()
    transformer.apply.return_value = [42]
    get_field_types = mocker.patch(f"{MOD}.get_normalizable_field_types")

    assert _apply_transformer(qs, transformer, normalize_types=True) == 1

    assert record.flex_fields == [42]
    get_field_types.assert_not_called()
