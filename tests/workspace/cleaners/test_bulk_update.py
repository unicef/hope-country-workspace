import io
from datetime import date, datetime
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from constance.test import override_config
from openpyxl import load_workbook
from pytest_mock import MockerFixture

from country_workspace.state import state
from country_workspace.models import AsyncJob, Country
from country_workspace.utils.flex_files import write_flex_file
from country_workspace.workspaces.admin.cleaners.bulk_update import (
    create_bulk_update_template,
    import_household_updates,
    import_individual_updates,
    validate_date_datetime_fields,
    _coerce_imported_value,
    _validate_datetime_format,
    _validate_date_format,
    _write_country_choices,
    _write_field_choices,
    _add_choices_worksheet,
    _extract_choices_from_field,
)
from country_workspace.workspaces.models import CountryIndividual

PHOTO = b"\x89PNG\r\n\x1a\nphoto"


@pytest.fixture
def office():
    from testutils.factories import OfficeFactory

    co = OfficeFactory()
    state.tenant = co
    return co


@pytest.fixture(params=[True, False], ids=["master_detail_true", "master_detail_false"])
def program(request, office, household_checker, individual_checker):
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        country_office=office,
        household_checker=household_checker,
        individual_checker=individual_checker,
        household_columns="__str__\nid\nxx",
        individual_columns="__str__\nid\nxx",
        is_social_worker_program=not request.param,
    )


@pytest.fixture
def job(program) -> AsyncJob:
    from testutils.factories import AsyncJobFactory

    job = AsyncJobFactory(program=program)
    job.file = io.BytesIO(b"dummy content")
    return job


@pytest.fixture
def households(program):
    from testutils.factories import CountryHouseholdFactory

    if not program.is_social_worker_program:
        return [CountryHouseholdFactory(batch__program=program) for _ in range(3)]
    return []


@pytest.fixture
def individuals(program):
    from testutils.factories import CountryIndividualFactory

    if program.is_social_worker_program:
        return [CountryIndividualFactory(batch__program=program, household=None) for _ in range(3)]
    return []


@pytest.fixture
def countries():
    from testutils.factories import CountryFactory

    CountryFactory.create_batch(3)
    return Country.objects.only("iso_code2", "name").order_by("name")


@pytest.fixture
def worksheet_mock():
    ws = MagicMock()
    ws.write = MagicMock()
    return ws


@pytest.fixture
def test_data(households, individuals, program) -> dict[str, Any]:
    is_master_detail = not program.is_social_worker_program
    entities = households if is_master_detail else individuals
    import_function = import_household_updates if is_master_detail else import_individual_updates

    missing_version_entity = entities[0]  # For row 4: missing version
    version_mismatch_entity = entities[1]  # For row 5: version mismatch
    valid_entity = entities[2]  # For row 6: successful update

    rows = [
        {"version": "1", "some_field": "value"},  # Row 1: missing 'id'
        {"id": "notanint", "version": "1", "some_field": "value"},  # Row 2: non-integer 'id'
        {"id": "9999", "version": "1", "some_field": "value"},  # Row 3: valid id but not found
        {"id": str(missing_version_entity.id), "some_field": "value"},  # Row 4: missing 'version' (when guard enabled)
        {
            "id": str(version_mismatch_entity.id),
            "version": str(version_mismatch_entity.version + 1),
            "some_field": "value",
        },  # Row 5: version mismatch (when guard enabled)
        {"id": str(valid_entity.id), "version": str(valid_entity.version), "some_field": "value"},  # Row 6: valid row
        {"id": "", "version": "", "some_field": ""},  # empty row
    ]

    return {
        "rows": rows,
        "import_function": import_function,
        "valid_entity": valid_entity,
        "version_mismatch_entity": version_mismatch_entity,
    }


@pytest.mark.parametrize("guard", [True, False], ids=["guard_enabled", "guard_disabled"])
def test_import_bulk_update_file(
    mocker: MockerFixture,
    job: AsyncJob,
    test_data: dict[str, Any],
    guard: bool,
) -> None:
    from country_workspace.workspaces.admin.cleaners.exceptions import BulkImportFileProcessingError

    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=test_data["rows"])

    with override_config(CONCURRENCY_GUARD=guard):
        with pytest.raises(BulkImportFileProcessingError) as exc:
            test_data["import_function"](job=job)

    msg = str(exc.value)
    assert "Invalid data on line" in msg
    assert "1" in msg
    assert "2" in msg
    if guard:
        assert "4" in msg
    else:
        assert "4" not in msg


@pytest.mark.parametrize(
    ("error_type", "expected_message"),
    [
        ("processing", "Validation failed"),
        ("file", "Cannot read file"),
    ],
    ids=["processing_error", "file_error"],
)
def test_import_bulk_update_file_errors(
    mocker: MockerFixture,
    job: AsyncJob,
    test_data: dict,
    error_type: str,
    expected_message: str,
) -> None:
    from country_workspace.workspaces.admin.cleaners.exceptions import BulkImportFileProcessingError

    if error_type == "processing":
        mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=test_data["rows"])
        mocker.patch(
            "country_workspace.workspaces.admin.cleaners.bulk_update.validate_date_datetime_fields",
            side_effect=RuntimeError("Validation failed"),
        )
    else:
        mocker.patch(
            "country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", side_effect=IOError("Cannot read file")
        )

    with override_config(CONCURRENCY_GUARD=True):
        with pytest.raises(BulkImportFileProcessingError) as exc:
            test_data["import_function"](job=job)

    assert expected_message in str(exc.value)


def test_validate_datetime_format():
    assert _validate_datetime_format("2023-12-25 14:30:00") is True
    assert _validate_datetime_format("2023-12-25 14:30") is True
    assert _validate_datetime_format("25/12/2023 14:30:00") is True
    assert _validate_datetime_format("25/12/2023 14:30") is True

    assert _validate_datetime_format("invalid") is False
    assert _validate_datetime_format("2023-13-25 14:30:00") is False
    assert _validate_datetime_format("2023-12-32 14:30:00") is False
    assert _validate_datetime_format("25:12:2023 14:30") is False
    assert _validate_datetime_format("") is False
    assert _validate_datetime_format(None) is False


def test_validate_date_format():
    assert _validate_date_format("2023-12-25") is True
    assert _validate_date_format("25/12/2023") is True
    assert _validate_date_format("12/25/2023") is True
    assert _validate_date_format("2023/12/25") is True

    assert _validate_date_format("invalid") is False
    assert _validate_date_format("2023-13-25") is False
    assert _validate_date_format("2023-12-32") is False
    assert _validate_date_format("25:12:2023") is False
    assert _validate_date_format("") is False

    with pytest.raises(TypeError):
        _validate_date_format(None)


def test_validate_date_datetime_fields():
    from django.forms.fields import DateField, DateTimeField
    from hope_flex_fields.models import FlexField, FieldDefinition
    from unittest.mock import Mock

    mock_date_field = Mock(spec=FlexField)
    mock_datetime_field = Mock(spec=FlexField)

    date_def = Mock(spec=FieldDefinition)
    date_def.field_type = DateField
    datetime_def = Mock(spec=FieldDefinition)
    datetime_def.field_type = DateTimeField

    mock_date_field.definition = date_def
    mock_datetime_field.definition = datetime_def

    field_lookup = {
        "birth_date": mock_date_field,
        "created_at": mock_datetime_field,
    }

    row = {
        "flex_fields__birth_date": "not-a-date",
        "flex_fields__created_at": "not-a-datetime",
    }
    errors = {}
    line_number = 1

    validate_date_datetime_fields(row, field_lookup, line_number, errors)

    assert "Invalid date format for field 'flex_fields__birth_date' on line" in errors
    assert "Invalid datetime format for field 'flex_fields__created_at' on line" in errors
    assert errors["Invalid date format for field 'flex_fields__birth_date' on line"] == [line_number]
    assert errors["Invalid datetime format for field 'flex_fields__created_at' on line"] == [line_number]


def test_coerce_imported_value_turns_dates_into_strings():
    from django.forms.fields import DateField

    date_field = Mock()
    date_field.definition.field_type = DateField

    assert _coerce_imported_value(datetime(2020, 1, 2, 15, 4, 5), None) == "2020-01-02 15:04:05"  # noqa: DTZ001
    assert _coerce_imported_value(datetime(2020, 1, 2, 0, 0, 0), date_field) == "2020-01-02"  # noqa: DTZ001
    assert _coerce_imported_value(date(2020, 1, 2), None) == "2020-01-02"
    assert _coerce_imported_value("already-text", None) == "already-text"


def test_import_bulk_update_file_stores_excel_datetimes_as_strings(
    mocker: MockerFixture,
    job: AsyncJob,
    test_data: dict[str, Any],
) -> None:
    entity = test_data["valid_entity"]
    rows = [
        {
            "id": str(entity.id),
            "version": str(entity.version),
            "birth_date": datetime(2020, 1, 2, 0, 0, 0),  # noqa: DTZ001
            "registered_at": datetime(2020, 1, 2, 15, 4, 5),  # noqa: DTZ001
        },
    ]
    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=rows)

    with override_config(CONCURRENCY_GUARD=True):
        result = test_data["import_function"](job=job)

    entity.refresh_from_db()
    assert result["processed"] == 1
    assert entity.flex_fields["birth_date"] == "2020-01-02 00:00:00"
    assert entity.flex_fields["registered_at"] == "2020-01-02 15:04:05"


@pytest.mark.parametrize(
    ("prefix", "column"),
    [
        ("national_passport_", "national_passport_issuance_date"),
        ("%s_passport", "issuance_date_passport"),
    ],
    ids=["plain_prefix", "template_prefix"],
)
def test_import_bulk_update_file_stores_prefixed_date_fields_as_dates(
    mocker: MockerFixture,
    job: AsyncJob,
    test_data: dict[str, Any],
    prefix: str,
    column: str,
) -> None:
    from django.forms.fields import DateField
    from testutils.factories.smart_fields import (
        DataCheckerFactory,
        DataCheckerFieldsetFactory,
        FieldsetFactory,
        FlexFieldFactory,
    )

    fieldset = FieldsetFactory()
    FlexFieldFactory(fieldset=fieldset, name="issuance_date", definition__field_type=DateField)
    checker = DataCheckerFactory()
    DataCheckerFieldsetFactory(checker=checker, fieldset=fieldset, prefix=prefix)
    mocker.patch.object(type(job.program), "get_checker_for", return_value=checker)

    entity = test_data["valid_entity"]
    rows = [
        {
            "id": str(entity.id),
            "version": str(entity.version),
            column: datetime(2020, 1, 2, 0, 0, 0),  # noqa: DTZ001
        },
    ]
    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=rows)

    with override_config(CONCURRENCY_GUARD=True):
        result = test_data["import_function"](job=job)

    entity.refresh_from_db()
    assert result["processed"] == 1
    assert entity.flex_fields[column] == "2020-01-02"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("prefix", "column"),
    [("national_passport_", "national_passport_document_number"), ("%s_passport", "document_number_passport")],
    ids=["plain_prefix", "template_prefix"],
)
def test_import_bulk_update_file_normalizes_only_imported_fields(
    mocker: MockerFixture, job: AsyncJob, program, households, individuals, prefix: str, column: str
) -> None:
    from django import forms
    from django.utils import timezone
    from hope_flex_fields.fields import IdentityField
    from openpyxl import Workbook
    from testutils.factories.smart_fields import (
        DataCheckerFactory,
        DataCheckerFieldsetFactory,
        FieldsetFactory,
        FlexFieldFactory,
    )

    from country_workspace.contrib.hope.phone_numbers import PhoneNumberField
    from country_workspace.workspaces.admin.cleaners import bulk_update

    master_detail = not program.is_social_worker_program
    entities = households if master_detail else individuals
    identifier = "household_id" if master_detail else "individual_id"
    reference = "head_of_household_id" if master_detail else "collector_id"
    checker = DataCheckerFactory(
        fields=[
            ("phone_no", PhoneNumberField),
            ("untouched", forms.CharField),
            ("age", forms.IntegerField),
            ("uid", IdentityField),
            (identifier, forms.CharField),
            (reference, forms.CharField),
        ],
    )
    fieldset = FieldsetFactory()
    FlexFieldFactory(fieldset=fieldset, name="document_number", definition__field_type=forms.CharField)
    DataCheckerFieldsetFactory(checker=checker, fieldset=fieldset, prefix=prefix)
    checker_attr = "household_checker" if master_detail else "individual_checker"
    setattr(job.program, checker_attr, checker)
    job.program.save(update_fields=[checker_attr])
    get_field_types = mocker.spy(bulk_update, "get_normalizable_field_types")

    original = {"untouched": 789, "phone_no": "old"}
    for entity in entities:
        entity.flex_fields = dict(original)
        entity.raw_data = dict(original)
        entity.errors = {"old": ["error"]}
        entity.last_checked = timezone.now()
        entity.save(update_fields=["flex_fields", "raw_data", "errors", "last_checked"])
        entity.refresh_from_db()

    first, second, stale = entities
    workbook = Workbook()
    for row in (
        ["id", "version", "phone_no", column, "age", "uid", identifier, reference, "unknown"],
        [stale.pk, str(stale.version + 1), 111, 111, 20, 11, 1, 2, 3],
        [first.pk, str(first.version), 9328772, 123, 30, 42, 7, 8, 9],
        [second.pk, str(second.version), "00123", "00042", 31, "42", 10, 11, 12],
    ):
        workbook.active.append(row)
    job.file = io.BytesIO()
    workbook.save(job.file)
    workbook.close()
    job.file.seek(0)

    import_function = import_household_updates if master_detail else import_individual_updates
    with override_config(CONCURRENCY_GUARD=True):
        result = import_function(job=job)

    assert result == {"processed": 2, "not_found": [], "errors": {}, "version_mismatch": [stale.pk]}
    get_field_types.assert_called_once_with(checker)
    for entity in entities:
        entity.refresh_from_db()
    assert first.flex_fields == {
        "untouched": 789,
        "phone_no": "9328772",
        column: "123",
        "age": 30,
        "uid": 42,
        identifier: 7,
        reference: 8,
        "unknown": 9,
    }
    assert second.flex_fields == {
        "untouched": 789,
        "phone_no": "00123",
        column: "00042",
        "age": 31,
        "uid": "42",
        identifier: 10,
        reference: 11,
        "unknown": 12,
    }
    for entity in (first, second):
        assert entity.raw_data == original
        assert entity.errors == {}
        assert entity.last_checked is None
    assert stale.flex_fields == stale.raw_data == original
    assert stale.errors == {"old": ["error"]}
    assert stale.last_checked is not None


def test_bulk_update_invalidates_only_written_batches(mocker: MockerFixture, job: AsyncJob, test_data: dict) -> None:
    first, stale = test_data["valid_entity"], test_data["version_mismatch_entity"]
    scope = "individual" if job.program.is_social_worker_program else "household"
    checked = {"identity_fields": {scope: {"name": "uid", "strip": True}}}
    for record in (first, stale):
        record.batch.system_fields = checked
        record.batch.save(update_fields=["system_fields"])
    rows = [
        {"id": first.pk, "version": first.version, "uid": "A"},
        {"id": stale.pk, "version": stale.version + 1, "uid": "B"},
    ]
    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=rows)
    with override_config(CONCURRENCY_GUARD=True):
        test_data["import_function"](job=job)
    first.batch.refresh_from_db()
    stale.batch.refresh_from_db()
    assert scope not in first.batch.system_fields["identity_fields"]
    assert stale.batch.system_fields == checked


def test_validate_date_datetime_fields_with_empty_values():
    row = {
        "birth_date": None,
        "created_at": "",
        "name": "John Doe",
    }
    errors = {}
    line_number = 1

    validate_date_datetime_fields(row, {}, line_number, errors)

    assert not errors


def test_import_bulk_update_file_ignores_export_status_columns(
    mocker: MockerFixture,
    job: AsyncJob,
    households,
    individuals,
    program,
) -> None:
    from django.utils import timezone

    is_master_detail = not program.is_social_worker_program
    entities = households if is_master_detail else individuals
    updated = entities[0]
    unchanged = entities[1]
    import_function = import_household_updates if is_master_detail else import_individual_updates

    updated.flex_fields = {"kept": "yes", "is_valid": "False", "errors": "old"}
    updated.errors = {"old": ["err"]}
    updated.last_checked = timezone.now()
    updated.save(update_fields=["flex_fields", "errors", "last_checked"])
    updated.refresh_from_db()

    unchanged.flex_fields = {"kept": "original", "is_valid": "True", "errors": "old"}
    unchanged.errors = {"old": ["err"]}
    unchanged.last_checked = timezone.now()
    unchanged.save(update_fields=["flex_fields", "errors", "last_checked"])
    unchanged.refresh_from_db()

    rows = [
        {
            "id": str(updated.id),
            "version": str(updated.version),
            "some_field": "value",
            "is_valid": "False",
            "errors": "{'field': ['bad']}",
        },
        {
            "id": str(unchanged.id),
            "version": str(unchanged.version),
            "is_valid": "True",
            "errors": "",
        },
    ]
    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=rows)

    with override_config(CONCURRENCY_GUARD=True):
        result = import_function(job=job)

    updated.refresh_from_db()
    unchanged.refresh_from_db()

    assert result["processed"] == 1
    assert updated.flex_fields == {"kept": "yes", "some_field": "value"}
    assert updated.errors == {}
    assert updated.last_checked is None
    assert unchanged.flex_fields == {"kept": "original", "is_valid": "True", "errors": "old"}
    assert unchanged.errors == {"old": ["err"]}
    assert unchanged.last_checked is not None


def test_import_bulk_update_file_with_individual_reference_validation_errors(
    mocker: MockerFixture,
    job: AsyncJob,
    test_data: dict,
) -> None:
    from country_workspace.workspaces.admin.cleaners.exceptions import BulkImportFileProcessingError

    invalid_rows = [
        {
            "id": str(test_data["valid_entity"].id),
            "version": str(test_data["valid_entity"].version),
            "head_of_household_id": "not_a_number",
        },
    ]

    mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update.open_xls", return_value=invalid_rows)

    with override_config(CONCURRENCY_GUARD=True):
        with pytest.raises(BulkImportFileProcessingError) as exc:
            test_data["import_function"](job=job)

    assert "Invalid data for head_of_household_id field. Must be of integer type" in str(exc.value)


def test_validate_individual_reference_ids():
    from country_workspace.workspaces.admin.cleaners.bulk_update import validate_individual_reference_ids

    errors = {}
    line_number = 1

    valid_row = {
        "head_of_household_id": "123",
        "primary_collector_id": "456",
        "alternate_collector_id": "789",
    }
    validate_individual_reference_ids(valid_row, line_number, errors)
    assert not errors

    empty_alternate = {**valid_row, "alternate_collector_id": None}
    validate_individual_reference_ids(empty_alternate, line_number, errors)
    assert not errors

    invalid_row = {
        "head_of_household_id": "not_a_number",
        "primary_collector_id": "",
        "alternate_collector_id": "456.78",
    }
    validate_individual_reference_ids(invalid_row, line_number, errors)

    assert "Invalid data for head_of_household_id field. Must be of integer type" in errors
    assert "Invalid data. primary_collector_id field is required" in errors
    assert "Invalid data for alternate_collector_id field. Must be of integer type" in errors


def test_write_country_choices_with_correct_data(worksheet_mock: MagicMock, countries):
    start_row = 10
    result_row = _write_country_choices(worksheet_mock, start_row=start_row)

    worksheet_mock.write.assert_any_call(start_row, 0, "country")
    assert result_row == start_row + len(countries)

    for index, country in enumerate(countries):
        worksheet_mock.write.assert_any_call(start_row + index, 1, country.iso_code2)
        worksheet_mock.write.assert_any_call(start_row + index, 2, country.name)


def test_write_field_choices(worksheet_mock, countries):
    start_row = 5
    field_to_choices = {"field": [("test1", "Test 1"), ("test2", "Test 2")]}
    result_row = _write_field_choices(worksheet_mock, field_to_choices, start_row=start_row)
    worksheet_mock.write.assert_any_call(start_row, 0, "field")

    for i, d in enumerate(field_to_choices.get("field")):
        worksheet_mock.write.assert_any_call(start_row + i, 1, d[0])
        worksheet_mock.write.assert_any_call(start_row + i, 2, d[1])

    assert result_row == start_row + 2 + 1


@pytest.mark.parametrize(
    ("has_field_choices", "has_country_col"),
    [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ],
    ids=["no_choices_no_country", "choices_no_country", "no_choices_country", "choices_and_country"],
)
def test_add_choices_worksheet_calls(mocker, has_field_choices, has_country_col):
    workbook = MagicMock()
    worksheet = MagicMock()
    workbook.add_worksheet.return_value = worksheet
    workbook.add_format.return_value = "header_fmt"

    write_headers = mocker.patch("country_workspace.workspaces.admin.cleaners.bulk_update._write_headers")
    write_field_choices = mocker.patch(
        "country_workspace.workspaces.admin.cleaners.bulk_update._write_field_choices", return_value=1
    )
    write_country_choices = mocker.patch(
        "country_workspace.workspaces.admin.cleaners.bulk_update._write_country_choices", return_value=1
    )

    field_to_choices = {"field": [("k", "v")]} if has_field_choices else {}
    columns = ["some_col", "Country"] if has_country_col else ["some_col"]

    _add_choices_worksheet(workbook, field_to_choices, columns)

    workbook.add_worksheet.assert_called_once_with("Choices")
    write_headers.assert_called_once_with(worksheet, "header_fmt")

    if has_field_choices:
        write_field_choices.assert_called_once_with(worksheet, field_to_choices, start_row=1)
    else:
        write_field_choices.assert_not_called()

    if has_country_col:
        write_country_choices.assert_called_once()
        args, kwargs = write_country_choices.call_args
        assert args[0] is worksheet
        assert "start_row" in kwargs
        assert isinstance(kwargs["start_row"], int)
    else:
        write_country_choices.assert_not_called()

    worksheet.set_column.assert_any_call(0, 0, 20)
    worksheet.set_column.assert_any_call(1, 1, 25)
    worksheet.set_column.assert_any_call(2, 2, 20)


def test_extract_choices_for_admin_fields():
    class DummyFieldType:
        def __init__(self):
            self.choices = [("a", "A"), ("b", "B")]

    fake_field = MagicMock()
    fake_field.name = "admin1"
    fake_field.attrs = {}
    fake_field.definition = MagicMock()
    fake_field.definition.attrs = {}
    fake_field.definition.field_type = DummyFieldType

    result = _extract_choices_from_field(fake_field)
    assert result == DummyFieldType().choices


@pytest.fixture
def photo_program(office, photo_checker):
    """A program whose individual checker has an image field next to a text field."""
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        country_office=office,
        individual_checker=photo_checker,
        individual_columns="id\nfamily_name\nphoto",
        is_social_worker_program=True,
    )


@pytest.fixture
def individual_with_photo(photo_program):
    from testutils.factories import CountryIndividualFactory

    individual = CountryIndividualFactory(
        batch__program=photo_program, household=None, flex_fields={"family_name": "Smith"}
    )
    individual.flex_fields["photo"] = write_flex_file(individual, "photo", PHOTO, "image/png")
    individual.save(update_fields=["flex_fields"])
    return individual


@pytest.fixture
def photo_job(photo_program) -> AsyncJob:
    from testutils.factories import AsyncJobFactory

    job = AsyncJobFactory(program=photo_program)
    job.file = io.BytesIO(b"dummy content")
    return job


def test_create_bulk_update_template_leaves_file_columns_out(
    individual_with_photo: CountryIndividual, photo_program
) -> None:
    out = create_bulk_update_template(
        CountryIndividual.objects.filter(pk=individual_with_photo.pk),
        photo_program,
        ["id", "family_name", "photo"],
    )

    header = [cell.value for cell in next(load_workbook(out).worksheets[0].iter_rows())]
    assert "family_name" in header
    assert "photo" not in header


def test_import_bulk_update_file_ignores_file_columns(
    mocker: MockerFixture, photo_job: AsyncJob, individual_with_photo: CountryIndividual
) -> None:
    reference = individual_with_photo.flex_fields["photo"]
    mocker.patch(
        "country_workspace.workspaces.admin.cleaners.bulk_update.open_xls",
        return_value=[
            {
                "id": str(individual_with_photo.pk),
                "version": str(individual_with_photo.version),
                "family_name": "Jones",
                "photo": "pasted by hand",
            }
        ],
    )

    with override_config(CONCURRENCY_GUARD=True):
        total = import_individual_updates(job=photo_job)

    assert total["processed"] == 1
    individual_with_photo.refresh_from_db()
    assert individual_with_photo.flex_fields["family_name"] == "Jones"
    assert individual_with_photo.flex_fields["photo"] == reference
