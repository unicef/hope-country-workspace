from collections.abc import Mapping
from typing import Any

import pytest
from constance.test import override_config
from hope_flex_fields.models import DataChecker
from pytest_mock import MockType, MockerFixture
from strategy_field.utils import fqn
from country_workspace.contrib.hope.client import HopeClient
from country_workspace.contrib.hope.constants import (
    HOUSEHOLD_CHECKER_NAME,
    INDIVIDUAL_CHECKER_NAME,
    PEOPLE_CHECKER_NAME,
)
from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.contrib.hope.sync.base import ParamDateName, SkipRecordError, SyncConfig
from country_workspace.contrib.hope.sync.context_programs import make_office_countries_m2m_hook
from country_workspace.contrib.hope.sync.context_programs import (
    BENEFICIARY_GROUPS,
    BUSINESS_AREAS,
    HOPE_ID,
    OFFICE_FIELDS,
    PROGRAMS,
    get_default_checkers,
    get_default_ignored_fields,
    get_field_extractor,
    get_should_process_program,
    post_process_program,
    prepare_program_defaults,
    should_process_office,
    sync_beneficiary_groups,
    sync_offices,
    sync_programs,
)
from country_workspace.models import AsyncJob, BeneficiaryGroup, Office, Program, Rdi, Rdp
from country_workspace.tasks import clean_program_data
from testutils.factories import (
    AsyncJobFactory,
    BatchFactory,
    DataCheckerFactory,
    HouseholdFactory,
    IndividualFactory,
    ProgramFactory,
    RdpFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def sync_entity_mock(mocker: MockerFixture) -> MockType:
    return mocker.patch("country_workspace.contrib.hope.sync.context_programs.sync_entity")


@pytest.fixture
def build_endpoint_mock(mocker: MockerFixture) -> MockType:
    return mocker.patch("country_workspace.contrib.hope.sync.context_programs.build_endpoint")


@pytest.fixture
def get_field_extractor_mock(mocker: MockerFixture) -> MockType:
    return mocker.patch("country_workspace.contrib.hope.sync.context_programs.get_field_extractor")


def test_get_default_checkers() -> None:
    household = DataCheckerFactory(name=HOUSEHOLD_CHECKER_NAME)
    individual = DataCheckerFactory(name=INDIVIDUAL_CHECKER_NAME)
    people = DataCheckerFactory(name=PEOPLE_CHECKER_NAME)
    custom = DataCheckerFactory()

    assert get_default_checkers() == {"hh": household, "ind": individual, "ppl": people}
    with override_config(DEFAULT_INDIVIDUAL_DATACHECKER_PK=custom.pk):
        assert get_default_checkers() == {"hh": household, "ind": custom, "ppl": people}
        custom.delete()
        assert get_default_checkers()["ind"] is None


@pytest.mark.parametrize(
    ("setting", "social"),
    [
        ("DEFAULT_HOUSEHOLD_DATACHECKER_PK", False),
        ("DEFAULT_INDIVIDUAL_DATACHECKER_PK", False),
        ("DEFAULT_PEOPLE_DATACHECKER_PK", True),
    ],
)
def test_missing_default_only_blocks_new_programs_that_need_it(setting: str, social: bool) -> None:
    checker = DataCheckerFactory()
    program = ProgramFactory(is_social_worker_program=social)
    with override_config(**{setting: checker.pk}):
        checker.delete()
        post_process_program(program, created=False)
        post_process_program(ProgramFactory(is_social_worker_program=not social), created=True)
        with pytest.raises(HopeSyncError):
            post_process_program(program, created=True)


def test_get_field_extractor() -> None:
    record = {
        (field0 := "field0"): "value0",
        (field1 := "field1"): "value1",
        "extra_field": "extra_value",
    }
    fields = field0, field1

    extractor = get_field_extractor(fields)
    assert extractor(record) == {field: record[field] for field in fields}


@pytest.mark.parametrize(
    ("active", "expected"),
    [
        (True, True),
        (False, False),
        (None, False),
    ],
)
def test_should_process_office(active: bool | None, expected: bool) -> None:
    assert should_process_office({"active": active}) == expected


def test_sync_offices(
    mocker: MockerFixture,
    sync_entity_mock: MockType,
    build_endpoint_mock: MockType,
    get_field_extractor_mock: MockType,
    delta_sync: bool,
) -> None:
    should_process_office_mock = mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.should_process_office"
    )
    make_m2m_hook_mock = mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.make_office_countries_m2m_hook"
    )

    sync_offices(delta_sync)
    make_m2m_hook_mock.assert_called_once_with()
    sync_entity_mock.assert_called_once_with(
        SyncConfig(
            model=Office,
            reference_id=HOPE_ID,
            endpoint=build_endpoint_mock.return_value,
            prepare_defaults=get_field_extractor_mock.return_value,
            should_process=should_process_office_mock,
            m2m_hook=make_m2m_hook_mock.return_value,
            delta_sync=delta_sync,
        )
    )
    build_endpoint_mock.assert_called_once_with(BUSINESS_AREAS, Office, ParamDateName.UPDATED, delta_sync)
    get_field_extractor_mock.assert_called_once_with(OFFICE_FIELDS)


def test_sync_beneficiary_groups(
    sync_entity_mock: MockType,
    build_endpoint_mock: MockType,
    get_field_extractor_mock: MockType,
    delta_sync: bool,
) -> None:
    sync_beneficiary_groups(delta_sync)
    sync_entity_mock.assert_called_once_with(
        SyncConfig(
            model=BeneficiaryGroup,
            reference_id=HOPE_ID,
            endpoint=build_endpoint_mock.return_value,
            prepare_defaults=get_field_extractor_mock.return_value,
            delta_sync=delta_sync,
        )
    )
    build_endpoint_mock.assert_called_once_with(
        BENEFICIARY_GROUPS,
        BeneficiaryGroup,
        ParamDateName.UPDATED,
        delta_sync,
    )
    get_field_extractor_mock.assert_called_once_with(
        ("name", "group_label", "group_label_plural", "member_label", "member_label_plural")
    )


@pytest.mark.parametrize("status", [Program.ACTIVE, Program.DRAFT, Program.FINISHED])
@pytest.mark.parametrize("business_area_code", ["matching", "some_business_area_code"])
@pytest.mark.parametrize("office_code", ["matching", "some_code", None])
def test_get_should_process_program(
    mocker: MockerFixture,
    status: str,
    business_area_code: str,
    office_code: str | None,
) -> None:
    record = {"status": status, "business_area_code": business_area_code}
    office = None if office_code is None else mocker.Mock(code=office_code)
    program_is_not_finished = status in (Program.ACTIVE, Program.DRAFT)
    office_matches = office is None or office.code == business_area_code

    predicate = get_should_process_program(office)
    assert predicate(record) == (program_is_not_finished and office_matches)


def test_prepare_program_defaults_office_not_found(mocker: MockerFixture) -> None:
    mocker.patch.object(Office.objects, "get", side_effect=Office.DoesNotExist)
    with pytest.raises(SkipRecordError):
        prepare_program_defaults({"business_area_code": "code"})


def test_prepare_program_defaults_beneficiary_group_not_found(mocker: MockerFixture) -> None:
    mocker.patch.object(Office.objects, "get")
    mocker.patch.object(BeneficiaryGroup.objects, "get", side_effect=BeneficiaryGroup.DoesNotExist)

    with pytest.raises(SkipRecordError):
        prepare_program_defaults({"business_area_code": "code", "beneficiary_group": "group"})


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"payee_type": {"name": "Household"}},
        {"is_social_worker_program": None},
        {"is_social_worker_program": "false"},
        {"is_social_worker_program": 0},
    ],
)
def test_prepare_program_defaults_invalid_flag(mocker: MockerFixture, record: dict[str, Any]) -> None:
    mocker.patch.object(Office.objects, "get")
    mocker.patch.object(BeneficiaryGroup.objects, "get")
    with pytest.raises(HopeSyncError, match="Missing or invalid is_social_worker_program value"):
        prepare_program_defaults({"business_area_code": "code", "beneficiary_group": "group", **record})


@pytest.mark.parametrize("is_social_worker_program", [True, False])
def test_prepare_program_defaults_all_found(mocker: MockerFixture, is_social_worker_program: bool) -> None:
    get_office_mock = mocker.patch.object(Office.objects, "get")
    get_group_mock = mocker.patch.object(BeneficiaryGroup.objects, "get")
    record = {
        "beneficiary_group": (bg := "bg"),
        "biometric_deduplication_enabled": (dedup_enabled := True),
        "business_area_code": (area_code := "area_code"),
        "id": "new-program",
        "is_social_worker_program": is_social_worker_program,
        "code": (code := "code"),
        "name": (name := "name"),
        "sector": (sector := "sector"),
        "start_date": (start_date := "2024-05-01"),
        "status": (status := "status"),
    }
    assert prepare_program_defaults(record) == {
        "biometric_deduplication_enabled": dedup_enabled,
        "beneficiary_group": get_group_mock.return_value,
        "code": code,
        "country_office": get_office_mock.return_value,
        "is_social_worker_program": is_social_worker_program,
        "name": name,
        "start_date": start_date,
        "status": status,
        "sector": sector,
    }
    get_office_mock.assert_called_once_with(code=area_code)
    get_group_mock.assert_called_once_with(hope_id=bg)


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
    if created:
        assert program.household_checker == household_checker
        assert program.individual_checker == individual_checker
    if should_save:
        program.save.assert_called_once_with(update_fields=["household_checker", "individual_checker"])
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


@pytest.mark.parametrize("office_code", [None, "office-code"])
def test_sync_programs(
    mocker: MockerFixture,
    sync_entity_mock: MockType,
    build_endpoint_mock: MockType,
    delta_sync: bool,
    office_code: str | None,
) -> None:
    office = None if office_code is None else mocker.Mock(code=office_code)
    prepare_program_defaults_mock = mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.prepare_program_defaults"
    )
    get_should_process_program_mock = mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.get_should_process_program"
    )
    post_process_program_mock = mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.post_process_program"
    )
    sync_programs(delta_sync, office)
    sync_entity_mock.assert_called_once_with(
        SyncConfig(
            model=Program,
            reference_id=HOPE_ID,
            endpoint=build_endpoint_mock.return_value,
            prepare_defaults=prepare_program_defaults_mock,
            should_process=get_should_process_program_mock.return_value,
            post_process=post_process_program_mock,
            delta_sync=delta_sync,
        )
    )
    build_endpoint_mock.assert_called_once_with(PROGRAMS, Program, ParamDateName.UPDATED, delta_sync)
    get_should_process_program_mock.assert_called_once_with(office)


@pytest.mark.parametrize("is_social_worker_program", [True, False])
@pytest.mark.parametrize("has_cleanup_job", [False, True])
def test_sync_programs_changes_empty_program_type(
    mocker: MockerFixture, hope_client: HopeClient, is_social_worker_program: bool, has_cleanup_job: bool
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
    record = {
        "id": program.hope_id,
        "beneficiary_group": program.beneficiary_group.hope_id,
        "biometric_deduplication_enabled": program.biometric_deduplication_enabled,
        "business_area_code": program.country_office.code,
        "code": program.code,
        "is_social_worker_program": not is_social_worker_program,
        "name": f"{program.name} updated",
        "start_date": "2024-05-01",
        "status": Program.ACTIVE,
        "sector": Program.HEALTH,
    }
    hope_client.get.return_value = iter([record])
    mocker.patch("country_workspace.contrib.hope.sync.base.HopeClient", return_value=hope_client)
    assert sync_programs() == {"add": 0, "upd": 1, "errors": []}

    program.refresh_from_db()
    assert program.is_social_worker_program is (not is_social_worker_program)
    assert program.individual_checker_id is None
    assert program.name == record["name"]
    assert program.household_checker_id is None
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
    mocker: MockerFixture, hope_client: HopeClient, is_social_worker_program: bool, blocker: str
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
    record = {
        "id": program.hope_id,
        "beneficiary_group": program.beneficiary_group.hope_id,
        "biometric_deduplication_enabled": program.biometric_deduplication_enabled,
        "business_area_code": program.country_office.code,
        "code": program.code,
        "is_social_worker_program": not is_social_worker_program,
        "name": f"{original_name} updated",
        "start_date": "2024-05-01",
        "status": Program.ACTIVE,
        "sector": Program.HEALTH,
    }
    hope_client.get.return_value = iter(
        [
            record,
            {**record, "id": other.hope_id, "code": other.code, "name": updated_name},
            {**record, "id": "new-program", "code": "new", "name": "New program"},
        ]
    )
    mocker.patch("country_workspace.contrib.hope.sync.base.HopeClient", return_value=hope_client)
    with pytest.raises(HopeSyncError, match=f"Failed to sync DB record '{program.hope_id}': Program type mismatch"):
        sync_programs()
    program.refresh_from_db()
    other.refresh_from_db()
    assert (program.name, program.is_social_worker_program) == (original_name, is_social_worker_program)
    assert (program.household_checker_id, program.individual_checker_id) == original_checker_ids
    assert (other.household_checker_id, other.individual_checker_id) == other_checker_ids
    assert other.name == updated_name
    assert Program.objects.get(hope_id="new-program").is_social_worker_program is (not is_social_worker_program)


@pytest.mark.parametrize(
    ("record", "expect_clear", "expect_pks"),
    [
        ({}, False, None),
        ({"countries": []}, True, None),
        ({"countries": [{"iso_code2": "aa"}, {"iso_code2": "BB"}, {"iso_code2": "cc"}]}, False, {11, 22}),
    ],
    ids=["missing_key", "empty_list_clears", "sets_by_iso_code2"],
)
def test_make_office_countries_m2m_hook(
    mocker: MockerFixture,
    record: dict[str, Any],
    expect_clear: bool,
    expect_pks: set[int] | None,
) -> None:
    iso2_to_pk = {"AA": 11, "BB": 22}
    mocker.patch(
        "country_workspace.contrib.hope.sync.context_programs.Country.objects.values_list",
        return_value=list(iso2_to_pk.items()),
    )
    hook = make_office_countries_m2m_hook()

    office = mocker.Mock()
    office.countries = mocker.Mock()

    hook(office, record)

    if expect_clear:
        office.countries.clear.assert_called_once_with()
        office.countries.set.assert_not_called()
        return

    office.countries.clear.assert_not_called()
    if expect_pks is None:
        office.countries.set.assert_not_called()
        return

    office.countries.set.assert_called_once()
    iterable = office.countries.set.call_args.args[0]
    assert set(iterable) == expect_pks
