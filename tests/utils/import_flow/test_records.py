from functools import partial

import pytest
from constance.test.unittest import override_config
from django import forms
from django.db import connection
from django.test.utils import CaptureQueriesContext
from hope_flex_fields.fields import IdentityField
from pytest_mock import MockerFixture
from testutils.factories import DataCheckerFactory, MappingImporterFactory, ProgramFactory

from country_workspace.contrib.hope.phone_numbers import PhoneNumberField
from country_workspace.exceptions import InvalidFlexFileValueError
from country_workspace.models import Batch, Household, Individual
from country_workspace.utils.import_flow import records
from country_workspace.utils.import_flow.records import (
    _normalize_source,
    _split_ignored_fields,
    build_import_processor,
    get_ignored_fields,
    import_processor_context,
    process_import_record,
)


MOD = "country_workspace.utils.import_flow.records"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(None, None, id="none"),
        pytest.param("", None, id="empty"),
        pytest.param(Batch.BatchSource.RDI, "XLS", id="rdi"),
        pytest.param("RDI", "XLS", id="rdi_string"),
        pytest.param(Batch.BatchSource.KOBO, "KOBO", id="kobo"),
        pytest.param("KOBO", "KOBO", id="kobo_string"),
        pytest.param(Batch.BatchSource.AURORA, "AURORA", id="aurora"),
        pytest.param("AURORA", "AURORA", id="aurora_string"),
        pytest.param("CUSTOM", "CUSTOM", id="custom"),
    ],
)
def test_normalize_source(source: Batch.BatchSource | str | None, expected: str | None) -> None:
    assert _normalize_source(source) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, set(), id="none"),
        pytest.param("", set(), id="empty"),
        pytest.param("a,b\nc", {"a", "b", "c"}, id="comma_and_newline"),
        pytest.param(" a , \n b \n\n c ", {"a", "b", "c"}, id="strips_empty_parts"),
    ],
)
def test_split_ignored_fields(value: str | None, expected: set[str]) -> None:
    assert _split_ignored_fields(value) == expected


def test_get_ignored_fields_uses_program_fields(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    program.hh_alien_columns_to_ignore = "hh_a, hh_b"
    program.ind_alien_columns_to_ignore = "ind_a\nind_b"

    assert get_ignored_fields(program, Household) == {"hh_a", "hh_b"}
    assert get_ignored_fields(program, Individual) == {"ind_a", "ind_b"}


def test_get_ignored_fields_uses_source_specific_constance_fields(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    program.hh_alien_columns_to_ignore = "local_hh"
    program.ind_alien_columns_to_ignore = "local_ind"

    with (
        override_config(XLS_HH_FIELDS_TO_IGNORE="xls_hh"),
        override_config(KOBO_IND_FIELDS_TO_IGNORE="kobo_ind"),
        override_config(KOBO_FIELDS_TO_IGNORE="kobo_common"),
    ):
        assert get_ignored_fields(program, Household, Batch.BatchSource.RDI) == {"local_hh", "xls_hh"}
        assert get_ignored_fields(program, Individual, Batch.BatchSource.KOBO) == {
            "local_ind",
            "kobo_ind",
            "kobo_common",
        }


def test_process_import_record_runs_pipeline_and_removes_ignored_fields(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    program.apply_mapping_importer.side_effect = lambda model, data, mapping_id=None: {
        **data,
        "mapped": mapping_id,
    }
    program.apply_default_fields.side_effect = lambda model, data: {
        **data,
        "defaulted": True,
    }

    pre_processor = mocker.MagicMock(side_effect=lambda data: {**data, "pre": True})
    post_processor = mocker.MagicMock(side_effect=lambda data: {**data, "post": True})

    clean_field_names = mocker.patch(
        f"{MOD}.clean_field_names",
        side_effect=lambda data, fields_to_uppercase=None: {**data, "clean": True},
    )
    expand_document_columns = mocker.patch(
        f"{MOD}.expand_document_columns",
        side_effect=lambda data: {**data, "documents": True},
    )

    result = process_import_record(
        {"raw": "value", "ignored": "drop"},
        program=program,
        model=Household,
        mapping_id=7,
        fields_to_uppercase=("role",),
        pre_processors=(pre_processor,),
        post_processors=(post_processor,),
        ignored_fields={"ignored"},
    )

    assert result == {
        "raw": "value",
        "pre": True,
        "clean": True,
        "mapped": 7,
        "documents": True,
        "post": True,
        "defaulted": True,
    }
    pre_processor.assert_called_once_with({"raw": "value", "ignored": "drop"})
    clean_field_names.assert_called_once_with(
        {"raw": "value", "ignored": "drop", "pre": True},
        fields_to_uppercase=("role",),
    )
    program.apply_mapping_importer.assert_called_once()
    expand_document_columns.assert_called_once()
    post_processor.assert_called_once()
    program.apply_default_fields.assert_called_once()


def test_process_import_record_can_skip_mapping_and_defaults(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    mocker.patch(f"{MOD}.clean_field_names", side_effect=lambda data, fields_to_uppercase=None: data)
    mocker.patch(f"{MOD}.expand_document_columns", side_effect=lambda data: data)

    result = process_import_record(
        {"field": "value"},
        program=program,
        model=Individual,
        apply_mapping=False,
        apply_defaults=False,
        ignored_fields=(),
    )

    assert result == {"field": "value"}
    program.apply_mapping_importer.assert_not_called()
    program.apply_default_fields.assert_not_called()


def test_process_import_record_expands_document_columns(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    program.apply_mapping_importer.side_effect = lambda model, data, mapping_id=None: data
    program.apply_default_fields.side_effect = lambda model, data: data

    result = process_import_record(
        {
            "document_1_type": "national_id",
            "document_1_number": "123",
            "document_1_country": "AF",
        },
        program=program,
        model=Individual,
        ignored_fields=(),
    )

    assert result == {
        "national_id_document_number": "123",
        "national_id_country": "AF",
    }


def test_build_import_processor_binds_arguments(mocker: MockerFixture) -> None:
    process_import_record_mock = mocker.patch(
        f"{MOD}.process_import_record",
        return_value={"processed": True},
    )
    program = mocker.MagicMock()
    program.get_checker_for.return_value = None

    processor = build_import_processor(
        program=program,
        model=Individual,
        mapping_id=5,
        fields_to_uppercase=("role",),
        pre_processors=(pre_processor := mocker.MagicMock(),),
        post_processors=(post_processor := mocker.MagicMock(),),
        apply_defaults=False,
        apply_mapping=False,
        source=Batch.BatchSource.KOBO,
        ignored_fields={"ignored"},
    )

    result = processor({"raw": "value"})

    assert result == {"processed": True}
    process_import_record_mock.assert_called_once_with(
        {"raw": "value"},
        program=program,
        model=Individual,
        mapping_id=5,
        fields_to_uppercase=("role",),
        pre_processors=(pre_processor,),
        post_processors=(post_processor,),
        apply_defaults=False,
        apply_mapping=False,
        source=Batch.BatchSource.KOBO,
        ignored_fields={"ignored"},
    )


@pytest.mark.django_db
@pytest.mark.parametrize("model", [Household, Individual])
def test_build_import_processor_normalizes_final_fields(
    mocker: MockerFixture, model: type[Household | Individual]
) -> None:
    checker = DataCheckerFactory(
        fields=[
            ("phone_no", PhoneNumberField),
            ("default_text", forms.CharField),
            ("post_text", forms.CharField),
            ("age", forms.IntegerField),
            ("individual_id", forms.CharField),
            ("head_of_household_id", forms.CharField),
            ("uid", IdentityField),
            ("ignored", forms.CharField),
        ],
    )
    program = ProgramFactory(
        household_checker=checker if model is Household else None,
        individual_checker=checker if model is Individual else None,
    )
    mapping = MappingImporterFactory(
        office=program.country_office,
        data_checker=checker,
        rules="legacy_phone=phone_no",
    )
    program.save_default_fields_for(model, {"default_text": 123})
    get_field_types = mocker.spy(records, "get_normalizable_field_types")
    post_processor = mocker.Mock(side_effect=lambda data: {**data, "post_text": 456})
    processor = build_import_processor(
        program=program,
        model=model,
        mapping_id=mapping.pk,
        post_processors=(post_processor,),
        ignored_fields={"ignored"},
    )
    get_field_types.assert_not_called()

    raw = {
        "legacy_phone": 9328772,
        "default_text": None,
        "age": 35,
        "individual_id": 42.0,
        "head_of_household_id": 42,
        "uid": 0,
        "unknown": 789,
        "ignored": 999,
    }
    original = dict(raw)
    expected = {
        "phone_no": "9328772",
        "default_text": "123",
        "post_text": "456",
        "age": 35,
        "individual_id": 42.0,
        "head_of_household_id": 42,
        "uid": 0,
        "unknown": 789,
    }

    result = processor(raw)
    assert expected.items() <= result.items()
    assert "ignored" not in result
    assert post_processor.call_args.args[0]["phone_no"] == 9328772
    assert raw == original

    assert processor({**raw, "legacy_phone": 123})["phone_no"] == "123"
    get_field_types.assert_called_once_with(checker)


def test_build_import_processor_caches_missing_checker(mocker: MockerFixture) -> None:
    program = mocker.Mock()
    program.get_checker_for.return_value = None
    processor = build_import_processor(
        program=program,
        model=Individual,
        apply_mapping=False,
        apply_defaults=False,
        ignored_fields=(),
    )
    program.get_checker_for.assert_not_called()

    assert processor({"phone_no": 42}) == {"phone_no": 42}
    assert processor({"phone_no": 43}) == {"phone_no": 43}
    program.get_checker_for.assert_called_once_with(Individual)


@pytest.mark.django_db
def test_import_processor_context_shares_metadata(mocker: MockerFixture) -> None:
    household_checker = DataCheckerFactory(fields=[("address", forms.CharField)])
    individual_checker = DataCheckerFactory(fields=[("phone_no", forms.CharField)])
    program = ProgramFactory(household_checker=household_checker, individual_checker=individual_checker)
    get_field_types = mocker.spy(records, "get_normalizable_field_types")
    build = partial(
        build_import_processor, program=program, apply_mapping=False, apply_defaults=False, ignored_fields=()
    )
    raw = {"address": 42, "phone_no": 123}
    household = {**raw, "address": "42"}
    individual = {**raw, "phone_no": "123"}

    with import_processor_context():
        first = build(model=Individual)
        second = build(model=Individual)
        get_field_types.assert_not_called()
        assert first(raw) == individual
        with import_processor_context(reuse=True):
            with CaptureQueriesContext(connection) as queries:
                assert second(raw) == individual
            assert len(queries) == 0
            assert build(model=Household)(raw) == household
        assert get_field_types.call_args_list == [mocker.call(individual_checker), mocker.call(household_checker)]
        with import_processor_context():
            assert build(model=Individual)(raw) == individual
        assert build(model=Individual)(raw) == individual
        assert get_field_types.call_count == 3

    with import_processor_context():
        assert build(model=Individual)(raw) == individual
    assert get_field_types.call_count == 4


@pytest.mark.django_db
def test_import_processor_context_distinguishes_checker_instances(mocker: MockerFixture) -> None:
    checker = DataCheckerFactory(fields=[("phone_no", forms.CharField)])
    reloaded_checker = type(checker).objects.get(pk=checker.pk)
    program = ProgramFactory(individual_checker=checker)
    get_field_types = mocker.spy(records, "get_normalizable_field_types")
    build = partial(
        build_import_processor,
        program=program,
        model=Individual,
        apply_mapping=False,
        apply_defaults=False,
        ignored_fields=(),
    )

    with import_processor_context():
        assert build()({"phone_no": 42}) == {"phone_no": "42"}
        program.individual_checker = reloaded_checker
        assert build()({"phone_no": 43}) == {"phone_no": "43"}
    assert get_field_types.call_count == 2
    assert get_field_types.call_args_list[0].args[0] is checker
    assert get_field_types.call_args_list[1].args[0] is reloaded_checker


@pytest.mark.parametrize("reuse", [False, True])
def test_import_processor_context_resets_after_exception(mocker: MockerFixture, reuse: bool) -> None:
    program = mocker.Mock()
    program.get_checker_for.return_value = None
    get_field_types = mocker.spy(records, "get_normalizable_field_types")
    build = partial(
        build_import_processor,
        program=program,
        model=Individual,
        apply_mapping=False,
        apply_defaults=False,
        ignored_fields=(),
    )
    raw = {"phone_no": 42}

    @import_processor_context(reuse=reuse)
    def fail() -> None:
        assert build()(raw) == raw
        assert build()(raw) == raw
        get_field_types.assert_called_once_with(None)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        fail()

    assert build()(raw) == raw
    assert build()(raw) == raw
    assert get_field_types.call_count == 3


@pytest.mark.parametrize("check_files", [True, False])
def test_build_import_processor_checks_file_fields_on_request(mocker: MockerFixture, check_files: bool) -> None:
    program = mocker.MagicMock()
    program.get_checker_for.return_value.get_file_field_names.return_value = {"photo"}
    mocker.patch(f"{MOD}.process_import_record", side_effect=lambda raw, **_: dict(raw))
    mocker.patch(f"{MOD}._get_field_types", return_value={})
    processor = build_import_processor(program=program, model=Individual, check_files=check_files)

    assert processor({"photo": ""}) == {"photo": ""}
    if check_files:
        with pytest.raises(InvalidFlexFileValueError, match="field 'photo' holds '#VALUE!'"):
            processor({"photo": "#VALUE!"})
    else:
        assert processor({"photo": "#VALUE!"}) == {"photo": "#VALUE!"}


def test_build_import_processor_reads_file_fields_once(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    get_file_field_names = program.get_checker_for.return_value.get_file_field_names
    get_file_field_names.return_value = {"photo"}
    mocker.patch(f"{MOD}.process_import_record", side_effect=lambda raw, **_: dict(raw))
    mocker.patch(f"{MOD}._get_field_types", return_value={})
    processor = build_import_processor(program=program, model=Individual, check_files=True)

    processor({"photo": ""})
    processor({"photo": None})

    get_file_field_names.assert_called_once_with()
