from collections.abc import Iterator, Mapping
from datetime import date
from typing import Any
from unittest.mock import Mock

import pytest
from constance.test import override_config
from pytest_mock import MockerFixture
from testutils.factories import CountryFactory, OfficeFactory, ProgramFactory
from testutils.factories.program import BeneficiaryGroupFactory

from country_workspace.contrib.hope.constants import (
    HOUSEHOLD_CHECKER_NAME,
    INDIVIDUAL_CHECKER_NAME,
    PEOPLE_CHECKER_NAME,
)
from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.contrib.hope.sync.context_programs import (
    LIMIT_TO_OFFICE,
    get_default_checkers,
    get_default_ignored_fields,
    post_process_program,
    should_process_office,
    should_process_program,
    sync_beneficiary_groups,
    sync_offices,
    sync_programs,
)
from country_workspace.models import BeneficiaryGroup, Office, Program


@pytest.fixture
def hope(mocker: MockerFixture) -> Mock:
    """Fake `HopeClient`: set `.records[path]`; requests are kept in `.calls`."""
    client = mocker.patch("country_workspace.contrib.hope.sync.context_programs.HopeClient").return_value
    client.records = {}
    client.calls = []

    def get(path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        client.calls.append((path, params))
        yield from client.records.get(path, [])

    client.get.side_effect = get
    return client


def _office(hope_id: str, code: str, **extra: Any) -> dict[str, Any]:
    return {"id": hope_id, "name": code, "slug": code, "code": code, "long_name": code, "active": True, **extra}


def _program(hope_id: str, office: str = "AFG", group: str = "bg1", **extra: Any) -> dict[str, Any]:
    return {
        "id": hope_id,
        "business_area_code": office,
        "beneficiary_group": group,
        "biometric_deduplication_enabled": False,
        "code": hope_id.upper(),
        "name": hope_id,
        "start_date": "2025-01-01",
        "status": Program.ACTIVE,
        "sector": "EDUCATION",
        **extra,
    }


def test_get_default_checkers(mocker: MockerFixture) -> None:
    dc = mocker.patch("country_workspace.contrib.hope.sync.context_programs.DataChecker")

    assert get_default_checkers().keys() == {"hh", "ind", "ppl"}

    assert set(dc.objects.filter.call_args.kwargs["name__in"]) == {
        HOUSEHOLD_CHECKER_NAME,
        INDIVIDUAL_CHECKER_NAME,
        PEOPLE_CHECKER_NAME,
    }


@pytest.mark.parametrize(
    ("active", "expected"),
    [
        (True, True),
        (False, False),
        (None, False),
    ],
)
def test_should_process_office(active: bool | None, expected: bool) -> None:
    assert should_process_office({"active": active}, {}) == expected


@pytest.mark.parametrize("status", [Program.ACTIVE, Program.DRAFT, Program.FINISHED])
@pytest.mark.parametrize("business_area_code", ["matching", "some_business_area_code"])
@pytest.mark.parametrize("office_code", ["matching", "some_code", None])
def test_should_process_program(
    mocker: MockerFixture,
    status: str,
    business_area_code: str,
    office_code: str | None,
) -> None:
    record = {"status": status, "business_area_code": business_area_code}
    office = None if office_code is None else mocker.Mock(code=office_code)

    program_is_not_finished = status in (Program.ACTIVE, Program.DRAFT)
    office_matches = office is None or office.code == business_area_code

    assert should_process_program(record, {LIMIT_TO_OFFICE: office}) == (program_is_not_finished and office_matches)


def test_get_default_ignored_fields_collects_from_all_sources() -> None:
    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="field1, field2",
        AURORA_HH_FIELDS_TO_IGNORE="field3",
        XLS_HH_FIELDS_TO_IGNORE="field4, field5",
    ):
        result = get_default_ignored_fields("hh")
        assert result is not None
        fields = set(result.split("\n"))
        assert fields == {"field1", "field2", "field3", "field4", "field5"}


def test_get_default_ignored_fields_removes_duplicates() -> None:
    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="field1, field2",
        AURORA_HH_FIELDS_TO_IGNORE="field1, field3",
        XLS_HH_FIELDS_TO_IGNORE="field2",
    ):
        result = get_default_ignored_fields("hh")
        assert result is not None
        fields = result.split("\n")
        assert len(fields) == 3
        assert set(fields) == {"field1", "field2", "field3"}


def test_get_default_ignored_fields_returns_none_when_empty() -> None:
    with override_config(
        KOBO_IND_FIELDS_TO_IGNORE="",
        AURORA_IND_FIELDS_TO_IGNORE="",
        XLS_IND_FIELDS_TO_IGNORE="",
    ):
        result = get_default_ignored_fields("ind")
        assert result is None


def test_get_default_ignored_fields_handles_whitespace() -> None:
    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="  field1  ,  field2  ",
        AURORA_HH_FIELDS_TO_IGNORE="",
        XLS_HH_FIELDS_TO_IGNORE="  , field3,  ",
    ):
        result = get_default_ignored_fields("hh")
        assert result is not None
        fields = set(result.split("\n"))
        assert fields == {"field1", "field2", "field3"}


def test_get_default_ignored_fields_sorts_results() -> None:
    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="zebra, apple",
        AURORA_HH_FIELDS_TO_IGNORE="mango",
        XLS_HH_FIELDS_TO_IGNORE="",
    ):
        result = get_default_ignored_fields("hh")
        assert result is not None
        fields = result.split("\n")
        assert fields == ["apple", "mango", "zebra"]


@pytest.mark.parametrize("created", [True, False])
@pytest.mark.parametrize("master_detail", [True, False])
@pytest.mark.parametrize(
    "checkers",
    [
        {},
        {"hh": "hh"},
        {"ind": "ind"},
        {"ppl": "ppl"},
        {"hh": "hh", "ind": "ind"},
        {"hh": "hh", "ppl": "ppl"},
        {"ind": "ind", "ppl": "ppl"},
        {"hh": "hh", "ind": "ind", "ppl": "ppl"},
    ],
)
def test_post_process_program_checkers(
    mocker: MockerFixture,
    created: bool,
    master_detail: bool,
    checkers: Mapping[str, str],
) -> None:
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_checkers", return_value=checkers)
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_ignored_fields", return_value=None)

    program = mocker.Mock()
    program.beneficiary_group.master_detail = master_detail

    household_checker = checkers.get("hh")
    individual_checker = checkers.get("ind") if master_detail else checkers.get("ppl")
    checkers_set = household_checker or individual_checker
    should_save = created and checkers_set

    post_process_program(program, created)

    if should_save:
        assert program.household_checker == household_checker
        assert program.individual_checker == individual_checker
        program.save.assert_called_once()
    else:
        program.save.assert_not_called()


def test_post_process_program_sets_ignored_fields_on_creation(mocker: MockerFixture) -> None:
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_checkers", return_value={})

    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="hh_field1, hh_field2",
        AURORA_HH_FIELDS_TO_IGNORE="",
        XLS_HH_FIELDS_TO_IGNORE="",
        KOBO_IND_FIELDS_TO_IGNORE="ind_field1",
        AURORA_IND_FIELDS_TO_IGNORE="",
        XLS_IND_FIELDS_TO_IGNORE="",
    ):
        program = mocker.Mock()
        program.beneficiary_group.master_detail = True

        post_process_program(program, created=True)

        assert program.hh_alien_columns_to_ignore == "hh_field1\nhh_field2"
        assert program.ind_alien_columns_to_ignore == "ind_field1"
        program.save.assert_called_once()
        call_args = program.save.call_args
        update_fields = call_args.kwargs.get("update_fields", [])
        assert "hh_alien_columns_to_ignore" in update_fields
        assert "ind_alien_columns_to_ignore" in update_fields


def test_post_process_program_does_not_set_ignored_fields_when_not_created(mocker: MockerFixture) -> None:
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_checkers", return_value={})

    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="hh_field1",
        AURORA_HH_FIELDS_TO_IGNORE="",
        XLS_HH_FIELDS_TO_IGNORE="",
        KOBO_IND_FIELDS_TO_IGNORE="ind_field1",
        AURORA_IND_FIELDS_TO_IGNORE="",
        XLS_IND_FIELDS_TO_IGNORE="",
    ):
        program = mocker.Mock()

        post_process_program(program, created=False)

        program.save.assert_not_called()


def test_sync_offices(db: Any, hope: Mock) -> None:
    aa, bb = CountryFactory(iso_code2="AA"), CountryFactory(iso_code2="BB")
    hope.records["business-areas"] = [
        _office("o1", "AFG", countries=[{"iso_code2": "aa"}, {"iso_code2": "BB"}, {"iso_code2": "zz"}, "junk"]),
        _office("o2", "INA", active=False),
    ]

    assert sync_offices() == {"errors": [], "add": 1, "upd": 0, "skip": 0}
    office = Office.objects.get(hope_id="o1")
    assert (office.name, office.slug, office.code, office.long_name, office.active) == (
        "AFG",
        "AFG",
        "AFG",
        "AFG",
        True,
    )
    assert set(office.countries.all()) == {aa, bb}
    assert not Office.objects.filter(hope_id="o2").exists()


@pytest.mark.parametrize(
    ("countries", "expected"),
    [(None, "kept"), ([], "cleared")],
    ids=["key-absent-keeps", "empty-list-clears"],
)
def test_sync_offices_countries_absent_or_empty(db: Any, hope: Mock, countries: list | None, expected: str) -> None:
    country = CountryFactory(iso_code2="AA")
    office = OfficeFactory(hope_id="o1", code="AFG")
    office.countries.add(country)
    record = _office("o1", "AFG") if countries is None else _office("o1", "AFG", countries=countries)
    hope.records["business-areas"] = [record]

    assert sync_offices() == {"errors": [], "add": 0, "upd": 1, "skip": 0}
    assert list(office.countries.all()) == ([country] if expected == "kept" else [])


def test_sync_beneficiary_groups(db: Any, hope: Mock) -> None:
    record = {
        "id": "bg1",
        "name": "Household",
        "group_label": "Household",
        "group_label_plural": "Households",
        "member_label": "Individual",
        "member_label_plural": "Individuals",
        "master_detail": True,
    }
    hope.records["beneficiary-groups"] = [record]

    assert sync_beneficiary_groups() == {"errors": [], "add": 1, "upd": 0, "skip": 0}
    group = BeneficiaryGroup.objects.get(hope_id="bg1")
    assert {k: getattr(group, k) for k in record if k != "id"} == {k: v for k, v in record.items() if k != "id"}


def test_sync_programs(db: Any, hope: Mock) -> None:
    office = OfficeFactory(code="AFG")
    group = BeneficiaryGroupFactory(hope_id="bg1")
    hope.records["programs"] = [
        _program("p1"),
        _program("p2", status=Program.DRAFT),
        _program("p3", status="FINISHED"),
        _program("p4", office="UNKNOWN"),  # office not synced (e.g. inactive): skipped on purpose
    ]

    assert sync_programs() == {"errors": [], "add": 2, "upd": 0, "skip": 1}
    program = Program.objects.get(hope_id="p1")
    assert (program.country_office, program.beneficiary_group) == (office, group)
    assert (program.code, program.name, program.start_date, program.sector) == (
        "P1",
        "p1",
        date(2025, 1, 1),
        "EDUCATION",
    )
    assert set(Program.objects.values_list("hope_id", flat=True)) == {"p1", "p2"}


@override_config(
    KOBO_HH_FIELDS_TO_IGNORE="hh1",
    AURORA_HH_FIELDS_TO_IGNORE="",
    XLS_HH_FIELDS_TO_IGNORE="",
    KOBO_IND_FIELDS_TO_IGNORE="",
    AURORA_IND_FIELDS_TO_IGNORE="",
    XLS_IND_FIELDS_TO_IGNORE="",
)
def test_sync_programs_post_process_on_create_only(db: Any, hope: Mock) -> None:
    OfficeFactory(code="AFG")
    BeneficiaryGroupFactory(hope_id="bg1")
    hope.records["programs"] = [_program("p1")]

    sync_programs()
    assert Program.objects.get(hope_id="p1").hh_alien_columns_to_ignore == "hh1"

    Program.objects.update(hh_alien_columns_to_ignore="custom")
    sync_programs()
    assert Program.objects.get(hope_id="p1").hh_alien_columns_to_ignore == "custom"


def test_sync_programs_unknown_beneficiary_group_fails(db: Any, hope: Mock) -> None:
    """A group not synced yet fails the sync, so the next delta sync fetches the program again."""
    OfficeFactory(code="AFG")
    BeneficiaryGroupFactory(hope_id="bg1")
    hope.records["programs"] = [_program("p1"), _program("p2", group="unknown")]

    with pytest.raises(HopeSyncError, match="'p2': beneficiary_group: BeneficiaryGroup not found"):
        sync_programs()
    assert list(Program.objects.values_list("hope_id", flat=True)) == ["p1"]


def test_sync_programs_limit_to_office(db: Any, hope: Mock) -> None:
    office = OfficeFactory(code="AFG")
    OfficeFactory(code="SYR")
    BeneficiaryGroupFactory(hope_id="bg1")
    hope.records["programs"] = [_program("p1"), _program("p2", office="SYR")]

    assert sync_programs(programs_limit_to_office=office) == {"errors": [], "add": 1, "upd": 0, "skip": 0}
    assert list(Program.objects.values_list("hope_id", flat=True)) == ["p1"]


@pytest.mark.parametrize("missing", ["name", "start_date", "sector", "business_area_code", "beneficiary_group"])
def test_sync_programs_missing_key_fails(db: Any, hope: Mock, missing: str) -> None:
    OfficeFactory(code="AFG")
    BeneficiaryGroupFactory(hope_id="bg1")
    record = _program("p1")
    del record[missing]
    hope.records["programs"] = [record, _program("p2")]

    with pytest.raises(HopeSyncError, match="Failed to sync DB record 'p1'"):
        sync_programs()

    assert Program.objects.filter(hope_id="p2").exists()


def test_sync_programs_updates_existing(db: Any, hope: Mock) -> None:
    office = OfficeFactory(code="AFG")
    group = BeneficiaryGroupFactory(hope_id="bg1")
    program = ProgramFactory(hope_id="p1", country_office=office, beneficiary_group=group, name="Old")
    hope.records["programs"] = [_program("p1", name="New")]

    assert sync_programs() == {"errors": [], "add": 0, "upd": 1, "skip": 0}
    program.refresh_from_db()
    assert program.name == "New"


def test_params(db: Any, hope: Mock, delta_sync: bool) -> None:
    sync_offices(delta_sync)
    sync_beneficiary_groups(delta_sync)
    sync_programs(delta_sync)

    assert [path for path, _ in hope.calls] == ["business-areas", "beneficiary-groups", "programs"]
    assert all(params == {"format": "json"} for _, params in hope.calls)  # never synced: full fetch
