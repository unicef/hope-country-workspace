from collections.abc import Iterator, Mapping
from datetime import date
from typing import Any
from unittest.mock import Mock

import pytest
from constance.test import override_config
from hope_flex_fields.models import DataChecker
from pytest_mock import MockerFixture
from strategy_field.utils import fqn
from testutils.factories import (
    AsyncJobFactory,
    BatchFactory,
    CountryFactory,
    DataCheckerFactory,
    HouseholdFactory,
    IndividualFactory,
    OfficeFactory,
    ProgramFactory,
    RdpFactory,
)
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
from country_workspace.models import AsyncJob, BeneficiaryGroup, Office, Program, Rdi, Rdp
from country_workspace.tasks import clean_program_data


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
        "is_social_worker_program": False,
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
    db: Any,
    mocker: MockerFixture,
    status: str,
    business_area_code: str,
    office_code: str | None,
) -> None:
    OfficeFactory(code="matching")
    record = {"status": status, "business_area_code": business_area_code}
    office = None if office_code is None else mocker.Mock(code=office_code)

    program_is_not_finished = status in (Program.ACTIVE, Program.DRAFT)
    # without a limit, only programs of offices synced to HCW
    office_matches = (office.code if office else "matching") == business_area_code

    assert should_process_program(record, {LIMIT_TO_OFFICE: office}) == (program_is_not_finished and office_matches)


def test_get_default_ignored_fields_collects_from_all_sources() -> None:
    with override_config(
        KOBO_HH_FIELDS_TO_IGNORE="field1, field2",
        AURORA_HH_FIELDS_TO_IGNORE="field3",
        ONA_HH_FIELDS_TO_IGNORE="field6",
        XLS_HH_FIELDS_TO_IGNORE="field4, field5",
    ):
        result = get_default_ignored_fields("hh")
        assert result is not None
        fields = set(result.split("\n"))
        assert fields == {"field1", "field2", "field3", "field4", "field5", "field6"}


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
@pytest.mark.parametrize("is_social_worker_program", [True, False])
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
    is_social_worker_program: bool,
    checkers: Mapping[str, str],
) -> None:
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_checkers", return_value=checkers)
    mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_default_ignored_fields", return_value=None)

    program = mocker.Mock()
    program.is_social_worker_program = is_social_worker_program

    household_checker = None if is_social_worker_program else checkers.get("hh")
    individual_checker = checkers.get("ppl") if is_social_worker_program else checkers.get("ind")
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
        program.is_social_worker_program = False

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
        _office("o1", "AFG", countries=[{"iso_code2": "aa"}, {"iso_code2": "BB"}, {"iso_code2": None}]),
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
    ("unknown", "error"),
    [({"iso_code2": "zz"}, "Country not found"), ("junk", "expected an object with 'iso_code2'")],
)
def test_sync_offices_unknown_country_fails(db: Any, hope: Mock, unknown: dict | str, error: str) -> None:
    country = CountryFactory(iso_code2="AA")
    office = OfficeFactory(hope_id="o1", code="AFG")
    office.countries.add(country)
    hope.records["business-areas"] = [_office("o1", "AFG", name="renamed", countries=[{"iso_code2": "aa"}, unknown])]

    with pytest.raises(HopeSyncError, match=f"'o1': countries: {error}"):
        sync_offices()

    # the record was rolled back
    assert (Office.objects.get(pk=office.pk).name, list(office.countries.all())) == (office.name, [country])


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
        _program("p4", office="UNKNOWN"),  # office not synced (e.g. inactive): left out on purpose
    ]

    assert sync_programs() == {"errors": [], "add": 2, "upd": 0, "skip": 0}
    assert not Program.objects.filter(hope_id="p4").exists()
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


@pytest.mark.parametrize("flag", [None, "false", 0], ids=["null", "string", "int"])
def test_sync_programs_invalid_program_type_fails(db: Any, hope: Mock, flag: Any) -> None:
    OfficeFactory(code="AFG")
    BeneficiaryGroupFactory(hope_id="bg1")
    absent = _program("p1")
    del absent["is_social_worker_program"]
    hope.records["programs"] = [_program("p0", is_social_worker_program=flag), absent, _program("p2")]

    with pytest.raises(HopeSyncError) as e:
        sync_programs()

    assert str(e.value).count("Missing or invalid is_social_worker_program value") == 2
    assert list(Program.objects.values_list("hope_id", flat=True)) == ["p2"]


@pytest.mark.parametrize("is_social_worker_program", [True, False])
@pytest.mark.parametrize("has_cleanup_job", [False, True])
def test_sync_programs_changes_empty_program_type(
    db: Any, hope: Mock, is_social_worker_program: bool, has_cleanup_job: bool
) -> None:
    program = ProgramFactory(
        is_social_worker_program=is_social_worker_program,
        household_checker=None if is_social_worker_program else DataCheckerFactory(),
        individual_checker=DataCheckerFactory(),
        ind_alien_columns_to_ignore="custom_field",
    )
    if has_cleanup_job:
        AsyncJobFactory(program=program, type=AsyncJob.JobType.TASK, action=fqn(clean_program_data))
    DataCheckerFactory(name=HOUSEHOLD_CHECKER_NAME)
    DataCheckerFactory(name=INDIVIDUAL_CHECKER_NAME if is_social_worker_program else PEOPLE_CHECKER_NAME)
    checker_ids = {program.household_checker_id, program.individual_checker_id} - {None}
    record = _program(
        program.hope_id,
        office=program.country_office.code,
        group=program.beneficiary_group.hope_id,
        code=program.code,
        name=f"{program.name} updated",
        is_social_worker_program=not is_social_worker_program,
    )
    hope.records["programs"] = [record]

    assert sync_programs() == {"errors": [], "add": 0, "upd": 1, "skip": 0}

    program.refresh_from_db()
    assert program.is_social_worker_program is (not is_social_worker_program)
    assert program.name == record["name"]
    assert (program.household_checker_id, program.individual_checker_id) == (None, None)
    assert DataChecker.objects.filter(pk__in=checker_ids).count() == len(checker_ids)
    assert program.ind_alien_columns_to_ignore == "custom_field"


@pytest.mark.parametrize(
    ("is_social_worker_program", "blocker"),
    [
        (True, "beneficiaries"),
        (False, "beneficiaries"),
        (False, "batch"),
        (False, "rdp"),
        (False, "rdi"),
        (False, "job"),
        (False, "cleanup"),
    ],
)
def test_sync_programs_rejects_type_change_and_continues(
    db: Any, hope: Mock, is_social_worker_program: bool, blocker: str
) -> None:
    program = ProgramFactory(
        is_social_worker_program=is_social_worker_program,
        cleanup_in_progress=blocker == "cleanup",
    )
    match blocker:
        case "beneficiaries":
            batch = BatchFactory(program=program)
            if is_social_worker_program:
                IndividualFactory(batch=batch, household=None)
            else:
                HouseholdFactory(batch=batch, individuals=[])
        case "batch":
            BatchFactory(program=program)
        case "rdp":
            RdpFactory(program=program, status=Rdp.PushStatus.SUCCESS)
        case "rdi":
            Rdi.objects.create(program=program, hhs=[], inds=[])
        case "job":
            AsyncJobFactory(program=program)
        case "cleanup":
            AsyncJobFactory(program=program, type=AsyncJob.JobType.TASK, action=fqn(clean_program_data))
    other = ProgramFactory(
        country_office=program.country_office,
        beneficiary_group=program.beneficiary_group,
        is_social_worker_program=not is_social_worker_program,
    )
    BatchFactory(program=other)
    original_checker_ids = program.household_checker_id, program.individual_checker_id
    other_checker_ids = other.household_checker_id, other.individual_checker_id
    original_name = program.name
    updated_name = f"{other.name} updated"
    record = _program(
        program.hope_id,
        office=program.country_office.code,
        group=program.beneficiary_group.hope_id,
        code=program.code,
        name=f"{original_name} updated",
        is_social_worker_program=not is_social_worker_program,
    )
    hope.records["programs"] = [
        record,
        {**record, "id": other.hope_id, "code": other.code, "name": updated_name},
        {**record, "id": "new-program", "code": "new", "name": "New program"},
    ]

    with pytest.raises(HopeSyncError, match=f"Failed to sync DB record '{program.hope_id}': Program type mismatch"):
        sync_programs()

    program.refresh_from_db()
    other.refresh_from_db()
    assert (program.name, program.is_social_worker_program) == (original_name, is_social_worker_program)
    assert (program.household_checker_id, program.individual_checker_id) == original_checker_ids
    assert (other.household_checker_id, other.individual_checker_id) == other_checker_ids
    assert other.name == updated_name
    assert Program.objects.get(hope_id="new-program").is_social_worker_program is (not is_social_worker_program)
