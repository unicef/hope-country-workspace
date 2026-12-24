from collections.abc import Generator
from typing import Any
import pytest
from django.core.exceptions import ValidationError

from country_workspace.state import state
from country_workspace.context import area_choices_ctx, get_area_choices_store
from country_workspace.contrib.hope.geo import Admin1Choice, Admin2Choice
from country_workspace.models import Area, AreaType, Country, Office

from tests.extras.testutils.factories import (
    AreaFactory,
    AreaTypeFactory,
    CountryBatchFactory,
    CountryFactory,
    CountryHouseholdFactory,
    CountryProgramFactory,
    DataCheckerFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
    OfficeFactory,
)


@pytest.fixture
def country1() -> Country:
    return CountryFactory.create()


@pytest.fixture
def country2() -> Country:
    return CountryFactory.create()


@pytest.fixture
def office(country1: Country, country2: Country) -> Generator[Office, None, None]:
    co = OfficeFactory(countries=[country1, country2])
    state.tenant = co
    yield co
    state.tenant = None


@pytest.fixture
def areas(office: Office) -> None:
    c_list = list(office.countries.all())
    assert len(c_list) >= 2
    c1, c2 = c_list[0], c_list[1]

    at1c1 = AreaTypeFactory.create(country=c1, area_level=1, name="Region")
    at2c1 = AreaTypeFactory.create(country=c1, area_level=2, name="Subregion")
    at1c2 = AreaTypeFactory.create(country=c2, area_level=1, name="Region")

    AreaFactory.create(area_type=at1c1, p_code="AAA11", name="ValidRegion1")
    AreaFactory.create(area_type=at1c1, p_code="", name="EmptyCode")
    AreaFactory.create(area_type=at1c1, p_code=None, name="NullCode")
    AreaFactory.create(area_type=at2c1, p_code="AAA21", name="ValidSubregion1")
    AreaFactory.create(area_type=at1c2, p_code="BBB12", name="ValidRegion2")


def test_admin_level_choice_validate_with_parent_ok_and_bad(office: Office, areas: list[Area]) -> None:
    f1 = Admin1Choice(required=False)
    f2 = Admin2Choice(required=False)

    # valid
    f1.validate_with_parent(office.pk, "AAA11")
    f1.validate_with_parent(office.pk, "BBB12")
    f1.validate_with_parent(office.pk, "")
    f2.validate_with_parent(None, "AAA11")
    f2.validate_with_parent(office.pk, "AAA21")
    f2.validate("")

    # invalid / cross-level
    with pytest.raises(ValidationError):
        f1.validate_with_parent(office.pk, "AAA21")  # code of level-2 should not pass for level-1
    with pytest.raises(ValidationError):
        f2.validate_with_parent(office.pk, "AAA11")  # code of level-1 should not pass for level-2
    with pytest.raises(ValidationError):
        f1.validate_with_parent(office.pk, "BAD")


def test_admin_level_choice_choices_level1(office: Office, areas: list[Area]) -> None:
    f1 = Admin1Choice()

    all_choices = f1.get_choices_for_parent_value(office.pk, only_codes=False)
    assert all_choices[0] == ("", "None")
    assert ("AAA11", "AAA11 - ValidRegion1") in all_choices
    assert ("BBB12", "BBB12 - ValidRegion2") in all_choices
    assert ("AAA21", "AAA21 - ValidSubregion1") not in all_choices  # code of level-2 should not pass for level-1

    # full codes
    assert f1.get_choices_for_parent_value(office.pk, only_codes=True) == ["AAA11", "BBB12"]


def test_admin_level_choice_choices_level2(office: Office, areas: list[Area]) -> None:
    f2 = Admin2Choice()

    all_choices = f2.get_choices_for_parent_value(office.pk, only_codes=False)
    assert all_choices[0] == ("", "None")
    assert ("AAA21", "AAA21 - ValidSubregion1") in all_choices
    assert ("AAA11", "AAA11 - ValidRegion1") not in all_choices
    assert ("BBB12", "BBB12 - ValidRegion2") not in all_choices

    assert f2.get_choices_for_parent_value(office.pk, only_codes=True) == ["AAA21"]


def test_admin_level_choice_no_parent_returns_empty():
    f = Admin1Choice()
    assert f.get_choices_for_parent_value(None, only_codes=False) == [("", "None")]
    assert f.get_choices_for_parent_value(None, only_codes=True) == []


def test_admin_level_choice_shares_areas_within_validation_run(
    office: Office, areas: list[Area], django_assert_num_queries: Any
) -> None:
    at2 = AreaType.objects.get(country__in=office.countries.all(), area_level=2)

    with area_choices_ctx():
        assert ("AAA21", "AAA21 - ValidSubregion1") in Admin2Choice().choices
        AreaFactory.create(area_type=at2, p_code="AAA22", name="ValidSubregion2")
        with django_assert_num_queries(0):
            codes = Admin2Choice().get_choices_for_parent_value(office.pk, only_codes=True)
        assert codes == ["AAA21"]

    # Outside a run (and in the next one) areas are read fresh: the new area is visible.
    assert Admin2Choice().get_choices_for_parent_value(office.pk, only_codes=True) == ["AAA21", "AAA22"]
    with area_choices_ctx():
        assert Admin2Choice().get_choices_for_parent_value(office.pk, only_codes=True) == ["AAA21", "AAA22"]


def test_admin_level_choice_reuse_keeps_active_run(office: Office, areas: list[Area]) -> None:
    with area_choices_ctx():
        Admin2Choice()
        store = get_area_choices_store()
        with area_choices_ctx(reuse=True):
            assert get_area_choices_store() is store
        with area_choices_ctx():
            assert get_area_choices_store() is not store
        assert get_area_choices_store() is store
    assert get_area_choices_store() is None


@pytest.mark.parametrize(
    ("field_class", "valid_code", "invalid_codes"),
    [
        (Admin1Choice, "AAA11", ["BAD", "AAA21"]),
        (Admin2Choice, "AAA21", ["BAD", "AAA11", "BBB12"]),
    ],
)
def test_admin_level_choice_validate_rejects_codes_not_in_choices(
    office: Office, areas: list[Area], field_class: type[Admin1Choice], valid_code: str, invalid_codes: list[str]
) -> None:
    field = field_class(required=False)

    field.validate(valid_code)
    field.validate("")
    for code in invalid_codes:
        with pytest.raises(ValidationError, match="Select a valid choice"):
            field.validate(code)


def test_admin_level_choice_validate_required(office: Office, areas: list[Area]) -> None:
    field = Admin2Choice(required=True)

    with pytest.raises(ValidationError, match="required"):
        field.validate("")


def test_admin_level_choice_datachecker_reports_invalid_code(office: Office, areas: list[Area]) -> None:
    fs = FieldsetFactory()
    for name, field_type in (("admin1", Admin1Choice), ("admin2", Admin2Choice)):
        FlexFieldFactory(
            fieldset=fs,
            name=name,
            definition=FieldDefinitionFactory(name=f"issue566-{name}", field_type=field_type),
        )
    dc = DataCheckerFactory()
    dc.fieldsets.add(fs)

    assert dc.validate([{"admin1": "AAA11", "admin2": "AAA21"}]) == {}
    errors = dc.validate([{"admin1": "AAA11", "admin2": "HT0110"}])
    assert list(errors[1]) == ["admin2"]


def test_validate_with_checker_uses_record_office(office: Office, areas: list[Area]) -> None:
    fs = FieldsetFactory()
    FlexFieldFactory(
        fieldset=fs, name="admin2", definition=FieldDefinitionFactory(name="issue566-admin2", field_type=Admin2Choice)
    )
    dc = DataCheckerFactory()
    dc.fieldsets.add(fs)
    program = CountryProgramFactory(country_office=office, household_checker=dc)
    household = CountryHouseholdFactory(batch=CountryBatchFactory(program=program), flex_fields={"admin2": "AAA21"})

    other_country = CountryFactory.create()
    other_office = OfficeFactory(countries=[other_country])
    at2 = AreaTypeFactory.create(country=other_country, area_level=2, name="OtherSubregion")
    AreaFactory.create(area_type=at2, p_code="ZZZ21", name="OtherSubregion1")

    # Another Office selected (e.g. in Workspace) must not change which areas are valid.
    state.tenant = other_office
    household.validate_with_checker()
    assert "admin2" not in household.errors
    assert state.tenant == other_office

    household.flex_fields = {"admin2": "ZZZ21"}
    household.validate_with_checker()
    assert "admin2" in household.errors

    # No Office selected at all (e.g. Staff Administration).
    state.tenant = None
    household.flex_fields = {"admin2": "AAA21"}
    household.validate_with_checker()
    assert "admin2" not in household.errors
