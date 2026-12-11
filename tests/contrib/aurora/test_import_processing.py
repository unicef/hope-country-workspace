from typing import Any

import pytest
from django import forms
from pytest_mock import MockerFixture
from testutils.factories import BatchFactory, DataCheckerFactory, MappingImporterFactory, UserFactory

from country_workspace.contrib.aurora import import_processing
from country_workspace.contrib.aurora.import_processing import (
    Config,
    ImportResult,
    build_individual_processor,
    create_individual,
    flatten_top2_prefixed,
    import_data,
    import_result,
    prepare_record,
    _validation_queryset,
)
from country_workspace.exceptions import RemoteError
from country_workspace.models import AsyncJob, FlexFieldFile
from country_workspace.utils.flex_files import FlexFileContent
from country_workspace.models.jobs import GracefulJobCancellationError
from country_workspace.utils.import_flow import records
from tests.contrib.aurora.test_attachments import PDF, PNG, _b64
from tests.contrib.aurora.test_crypto import PRIVATE, _encrypt_fields
from tests.extras.testutils.factories.aurora import RegistrationFactory
from tests.extras.testutils.factories.program import ProgramFactory


@pytest.fixture
def config() -> Config:
    return {
        "batch_name": "Aurora batch",
        "validate_after_import": False,
        "registration_reference_pk": "27",
        "master_detail": False,
    }


@pytest.fixture(autouse=True)
def _mock_bitcaster_dispatch(mocker: MockerFixture):
    return mocker.patch("country_workspace.notifications.handlers.send_bitcaster_event_task.delay")


@pytest.fixture
def job(mocker: MockerFixture, config: Config):
    job = mocker.MagicMock()
    job.config = config
    job.program.country_office = mocker.MagicMock()
    job.owner = mocker.MagicMock()
    return job


def _mock_sync_log(
    mocker: MockerFixture,
    *,
    last_id: str | None = None,
):
    mocker.patch("country_workspace.contrib.aurora.import_processing.get_aurora_sync_log_name", return_value="sync")
    mocker.patch(
        "country_workspace.contrib.aurora.import_processing.ContentType.objects.get_for_model",
        return_value=mocker.MagicMock(),
    )
    sync_log = None
    if last_id is not None:
        sync_log = mocker.MagicMock(last_id=last_id)

    filtered = mocker.patch("country_workspace.contrib.aurora.import_processing.SyncLog.objects.filter")
    filtered.return_value.first.return_value = sync_log
    return mocker.patch("country_workspace.contrib.aurora.import_processing.SyncLog.objects.update_or_create")


def _mock_atomic(mocker: MockerFixture) -> None:
    atomic = mocker.patch("country_workspace.contrib.aurora.import_processing.transaction.atomic")
    atomic.return_value.__enter__.return_value = None
    atomic.return_value.__exit__.return_value = None


# --- import_data -----------------------------------------------------------------


def test_import_data_requires_registration_reference_pk(job) -> None:
    job.config = {**job.config, "registration_reference_pk": None}

    with pytest.raises(ImportError, match="registration_reference_pk is required"):
        import_data(job)


@pytest.mark.parametrize(
    ("master_detail", "imported_results", "expected"),
    [
        pytest.param(
            False,
            [ImportResult(people=1), ImportResult(people=2)],
            ImportResult(people=3),
            id="people_only",
        ),
        pytest.param(
            True,
            [ImportResult(people=1, households=1), ImportResult(people=2, households=3)],
            ImportResult(people=3, households=4),
            id="master_detail",
        ),
    ],
)
@pytest.mark.django_db
def test_import_data_calls_client_and_aggregates(
    mocker: MockerFixture,
    job,
    config: Config,
    master_detail: bool,
    imported_results: list[ImportResult],
    expected: ImportResult,
) -> None:
    job.config = {**config, "master_detail": master_detail}
    registration = RegistrationFactory(
        reference_pk=int(config["registration_reference_pk"]), rsa_private_key=PRIVATE.decode()
    )
    job.program = registration.project.program

    batch_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.Batch")
    batch = batch_cls.objects.create.return_value

    client_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.AuroraClient")
    client_cls.return_value.get.return_value = [{"pk": "5"}, {"pk": "6"}]

    postprocessing = mocker.patch("country_workspace.contrib.aurora.import_processing.run_batch_postprocessing")
    import_result_mock = mocker.patch("country_workspace.contrib.aurora.import_processing.import_result")
    import_result_mock.side_effect = imported_results

    result = import_data(job)

    assert result == expected
    client_cls.return_value.get.assert_called_once_with(
        f"registration/{config['registration_reference_pk']}/records/", params={"ser": "encrypted"}
    )
    import_result_mock.assert_any_call(batch, {"pk": "5"}, job.config, private_key=PRIVATE.decode(), files=None)
    import_result_mock.assert_any_call(batch, {"pk": "6"}, job.config, private_key=PRIVATE.decode(), files=None)
    postprocessing.assert_called_once_with(
        batch,
        household_transformer_id=None,
        individual_transformer_id=None,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("master_detail", "members_per_submission", "submission_count"),
    [(False, 1, 2), (True, 2, 2), (True, 0, 2), (True, 0, 0)],
    ids=["people_only", "master_detail", "households_only", "empty_stream"],
)
def test_import_data_reuses_field_metadata(
    mocker: MockerFixture,
    job: AsyncJob,
    config: Config,
    master_detail: bool,
    members_per_submission: int,
    submission_count: int,
) -> None:
    household_checker = DataCheckerFactory(fields=[("address", forms.CharField)])
    individual_checker = DataCheckerFactory(fields=[("phone_no", forms.CharField)])
    program = ProgramFactory(
        is_social_worker_program=not master_detail,
        household_checker=household_checker,
        individual_checker=individual_checker,
    )
    job.program = program
    job.owner = UserFactory()
    config = {
        **config,
        "master_detail": master_detail,
        "household_mapping_id": MappingImporterFactory(
            office=program.country_office, data_checker=household_checker, rules="legacy_address=address"
        ).pk,
        "individual_mapping_id": MappingImporterFactory(
            office=program.country_office, data_checker=individual_checker, rules="legacy_phone=phone_no"
        ).pk,
    }
    job.config = config
    mocker.patch.object(import_processing, "_load_rsa_private_key", return_value="")
    mocker.patch.object(import_processing, "run_batch_postprocessing")
    get_field_types = mocker.spy(records, "get_normalizable_field_types")

    households = [{"legacy_address": pk} for pk in range(1, submission_count + 1)] if master_detail else []
    members = [
        [{"legacy_phone": pk * 10 + idx} for idx in range(members_per_submission)]
        for pk in range(1, submission_count + 1)
    ]
    submissions = [
        {"pk": str(pk), "fields": {"household": households[pk - 1], "individuals": rows} if master_detail else rows[0]}
        for pk, rows in enumerate(members, start=1)
    ]
    mocker.patch.object(import_processing, "AuroraClient").return_value.get.return_value = submissions
    people = [row for rows in members for row in rows]

    assert import_data(job) == ImportResult(people=len(people), households=len(households))
    expected_checkers = ([household_checker] if households else []) + ([individual_checker] if people else [])
    assert get_field_types.call_args_list == [mocker.call(checker) for checker in expected_checkers]
    assert job.batch is not None
    imported_households = list(job.batch.household_set.order_by("pk"))
    imported_people = list(job.batch.individual_set.order_by("pk"))
    assert [record.flex_fields["address"] for record in imported_households] == [
        str(row["legacy_address"]) for row in households
    ]
    assert [record.flex_fields["phone_no"] for record in imported_people] == [
        str(row["legacy_phone"]) for row in people
    ]
    assert [record.raw_data for record in imported_households] == households
    assert [record.raw_data for record in imported_people] == (people if master_detail else submissions)


@pytest.mark.django_db
def test_import_data_requests_full_serializer_without_private_key(
    mocker: MockerFixture,
    job,
    config: Config,
) -> None:
    registration = RegistrationFactory(reference_pk=int(config["registration_reference_pk"]), rsa_private_key="")
    job.program = registration.project.program

    mocker.patch("country_workspace.contrib.aurora.import_processing.Batch")
    client_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.AuroraClient")
    client_cls.return_value.get.return_value = []
    client_cls.return_value.retrieve.return_value = {"encrypt_data": False}
    mocker.patch("country_workspace.contrib.aurora.import_processing.run_batch_postprocessing")

    import_data(job)

    path = f"registration/{config['registration_reference_pk']}/records/"
    assert client_cls.return_value.get.call_args_list == [
        mocker.call(path, params={"ser": "files"}),
        mocker.call(path, params={"ser": "full"}),
    ]


@pytest.mark.django_db
def test_import_data_ignores_private_key_from_other_program(
    mocker: MockerFixture,
    job,
    config: Config,
) -> None:
    registration = RegistrationFactory(
        reference_pk=int(config["registration_reference_pk"]), rsa_private_key=PRIVATE.decode()
    )
    job.program = ProgramFactory()
    assert job.program != registration.project.program

    mocker.patch("country_workspace.contrib.aurora.import_processing.Batch")
    client_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.AuroraClient")
    client_cls.return_value.get.return_value = []
    client_cls.return_value.retrieve.return_value = {"encrypt_data": False}
    mocker.patch("country_workspace.contrib.aurora.import_processing.run_batch_postprocessing")

    import_data(job)

    path = f"registration/{config['registration_reference_pk']}/records/"
    assert client_cls.return_value.get.call_args_list == [
        mocker.call(path, params={"ser": "files"}),
        mocker.call(path, params={"ser": "full"}),
    ]


@pytest.mark.django_db
def test_import_data_passes_transformers_to_postprocessing(mocker: MockerFixture, job, config: Config) -> None:
    job.config = {
        **config,
        "household_transformer_id": 10,
        "individual_transformer_id": 20,
    }
    job.program = ProgramFactory()

    batch_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.Batch")
    batch = batch_cls.objects.create.return_value

    client_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.AuroraClient")
    client_cls.return_value.get.return_value = []

    postprocessing = mocker.patch("country_workspace.contrib.aurora.import_processing.run_batch_postprocessing")

    assert import_data(job) == ImportResult(people=0, households=0)
    postprocessing.assert_called_once_with(
        batch,
        household_transformer_id=10,
        individual_transformer_id=20,
    )


@pytest.mark.django_db
def test_import_data_creates_validation_jobs_when_enabled(mocker: MockerFixture, job, config: Config) -> None:
    job.config = {**config, "validate_after_import": True}
    job.program = ProgramFactory()

    batch_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.Batch")
    batch = batch_cls.objects.create.return_value

    client_cls = mocker.patch("country_workspace.contrib.aurora.import_processing.AuroraClient")
    client_cls.return_value.get.return_value = []

    mocker.patch("country_workspace.contrib.aurora.import_processing.run_batch_postprocessing")
    validation_queryset = mocker.MagicMock()
    mocker.patch(
        "country_workspace.contrib.aurora.import_processing._validation_queryset", return_value=validation_queryset
    )
    create_validation_jobs = mocker.patch("country_workspace.contrib.aurora.import_processing.create_validation_jobs")

    import_data(job)

    create_validation_jobs.assert_called_once_with(
        description=f"Validate records for batch {batch.pk}",
        owner=job.owner,
        program=job.program,
        queryset=validation_queryset,
        validation_scope="batch",
    )


@pytest.mark.parametrize(
    "master_detail",
    [
        pytest.param(True, id="master_detail"),
        pytest.param(False, id="people_only"),
    ],
)
def test_validation_queryset_uses_import_mode(mocker: MockerFixture, config: Config, master_detail: bool) -> None:
    batch = mocker.MagicMock()
    config = {**config, "master_detail": master_detail}

    result = _validation_queryset(batch, config)

    if master_detail:
        household_qs = batch.household_set.filter.return_value

        assert result is household_qs.prefetch_related.return_value
        batch.household_set.filter.assert_called_once_with(removed=False)
        household_qs.prefetch_related.assert_called_once_with("members")
        batch.individual_set.filter.assert_not_called()
        return

    assert result is batch.individual_set.filter.return_value
    batch.individual_set.filter.assert_called_once_with(household__isnull=True, removed=False)
    batch.household_set.filter.assert_not_called()


def test_import_data_honors_cancellation_before_start(mocker: MockerFixture, config: Config) -> None:
    job = mocker.MagicMock()
    job.config = config
    job.ensure_not_cancelled.side_effect = GracefulJobCancellationError("cancel requested")

    with pytest.raises(GracefulJobCancellationError):
        import_data(job)


# --- prepare_record --------------------------------------------------------------


def _encrypt_payload(fields: dict, files: dict | None = None) -> dict:
    return {
        "encryption": "rsa",
        "fields": _encrypt_fields(fields),
        "files": _encrypt_fields(files) if files is not None else "",
    }


def test_prepare_record_passthrough_plaintext_dict() -> None:
    record = {"pk": 1, "fields": {"first_name": "Alice"}}
    assert prepare_record(record, "") == (record, {})


def test_prepare_record_raises_when_encrypted_without_key() -> None:
    payload = _encrypt_payload({"first_name": "Alice"})
    record = {"pk": 1, "payload": payload}

    with pytest.raises(ImportError, match="requires an RSA private key"):
        prepare_record(record, "")


def test_prepare_record_decrypts_payload_and_sets_files_aside() -> None:
    fields = {"given_name_i_c": "Alice", "individuals": [{"name": "Bob"}, {"name": "Eve"}]}
    files = {"attachment_i_c": _b64(PNG), "individuals": [{}, {"photo": _b64(PNG)}]}
    record = {"pk": 1, "payload": _encrypt_payload(fields, files)}

    prepared, contents = prepare_record(record, PRIVATE.decode())

    assert prepared["fields"] == {
        "attachment_i_c": "flexfile-pending:attachment_i_c",
        "given_name_i_c": "Alice",
        "individuals": [{"name": "Bob"}, {"name": "Eve", "photo": "flexfile-pending:individuals.1.photo"}],
    }
    assert "payload" not in prepared
    assert set(contents) == {"attachment_i_c", "individuals.1.photo"}
    assert contents["individuals.1.photo"] == FlexFileContent(content=PNG, mimetype="image/png", filename="photo.png")


def test_prepare_record_decrypts_payload_without_files() -> None:
    fields = {"given_name_i_c": "Alice"}
    record = {"pk": 1, "payload": _encrypt_payload(fields)}

    prepared, contents = prepare_record(record, PRIVATE.decode())

    assert prepared["fields"] == fields
    assert contents == {}


def test_prepare_record_raises_when_aurora_forbids_encrypted_payload() -> None:
    record = {"pk": 1, "payload": {"Forbidden": "Cannot access encrypted data without public key registered"}}

    with pytest.raises(ImportError, match="Aurora refused to return the encrypted payload"):
        prepare_record(record, PRIVATE.decode())


def test_prepare_record_raises_when_decryption_fails(mocker: MockerFixture) -> None:
    mocker.patch(
        "country_workspace.contrib.aurora.import_processing.decrypt_payload",
        side_effect=ValueError("bad data"),
    )
    record = {"pk": 1, "payload": _encrypt_payload({"first_name": "Alice"})}

    with pytest.raises(ImportError, match="failed to decrypt payload") as exc_info:
        prepare_record(record, PRIVATE.decode())

    assert isinstance(exc_info.value.__cause__, ValueError)


def test_prepare_record_sets_files_of_merged_data_aside() -> None:
    data = {
        "given_name_i_c": "Alice",
        "photo_i_c": _b64(PNG),
        "individuals": [{"name": "Bob"}, {"name": "Eve", "id_card": _b64(PDF)}],
    }
    files = {"photo_i_c": _b64(PNG), "individuals": [{}, {"id_card": _b64(PDF)}]}
    record = {"pk": 1, "data": data}

    prepared, contents = prepare_record(record, "", files)

    assert prepared["fields"] == {
        "given_name_i_c": "Alice",
        "photo_i_c": "flexfile-pending:photo_i_c",
        "individuals": [{"name": "Bob"}, {"name": "Eve", "id_card": "flexfile-pending:individuals.1.id_card"}],
    }
    assert set(contents) == {"photo_i_c", "individuals.1.id_card"}
    assert contents["photo_i_c"].mimetype == "image/png"


@pytest.mark.parametrize("files", [None, {}], ids=["unavailable", "no_files"])
def test_prepare_record_keeps_merged_data_without_files(files: dict | None) -> None:
    record = {"pk": 1, "data": {"photo_i_c": _b64(PNG)}}

    prepared, contents = prepare_record(record, "", files)

    assert prepared["fields"] == {"photo_i_c": _b64(PNG)}
    assert contents == {}


def test_prepare_record_uses_pre_merged_data_when_present() -> None:
    record = {"pk": 1, "data": {"given_name_i_c": "Alice"}}

    prepared, contents = prepare_record(record, "")

    assert prepared["fields"] == {"given_name_i_c": "Alice"}
    assert contents == {}
    assert "data" not in prepared


def test_prepare_record_raises_when_aurora_forbids_merged_data() -> None:
    record = {"pk": 1, "data": {"Forbidden": "Cannot access encrypted data"}}

    with pytest.raises(ImportError, match="Aurora refused to return merged data"):
        prepare_record(record, "")


# --- import_result ----------------------------------------------------------------


def test_import_result_skips_when_id_not_greater_than_last(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 1

    update_or_create = _mock_sync_log(mocker, last_id="10")
    create_individual_mock = mocker.patch("country_workspace.contrib.aurora.import_processing.create_individual")

    result = import_result(batch, {"pk": "5"}, config)

    assert result == ImportResult(people=0)
    create_individual_mock.assert_not_called()
    update_or_create.assert_not_called()


def test_import_result_success_updates_synclog(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 42
    batch.import_date.timestamp.return_value = 1_234_567_890.123

    _mock_atomic(mocker)
    update_or_create = _mock_sync_log(mocker)
    get_originating_id = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.get_aurora_originating_id", return_value="AUR#7"
    )
    create_individual_mock = mocker.patch("country_workspace.contrib.aurora.import_processing.create_individual")

    result = import_result(batch, {"pk": "7"}, config)

    assert result == ImportResult(people=1)
    get_originating_id.assert_called_once_with("7", epoch=1_234_567_890_123)
    create_individual_mock.assert_called_once_with(batch, {"pk": "7"}, config, "AUR#7", files={})
    update_or_create.assert_called_once()


def test_import_result_decrypts_encrypted_fields_before_create(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 42

    fields = {"given_name_i_c": "Alice", "family_name_i_c": "Green"}
    encrypted_record = {"pk": "8", "payload": _encrypt_payload(fields)}

    _mock_atomic(mocker)
    _mock_sync_log(mocker)
    mocker.patch("country_workspace.contrib.aurora.import_processing.get_aurora_originating_id", return_value="AUR#8")
    create_individual_mock = mocker.patch("country_workspace.contrib.aurora.import_processing.create_individual")

    import_result(batch, encrypted_record, config, private_key=PRIVATE.decode())

    create_individual_mock.assert_called_once()
    passed_record = create_individual_mock.call_args.args[1]
    assert passed_record["fields"] == fields


def test_import_result_master_detail_creates_households_and_people(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 42
    batch.pk = 1

    config = {**config, "master_detail": True}
    result_payload = {
        "pk": "9",
        "fields": {
            "enumerator": "abc",
            "household": [{"hh_field": "hhv"}],
            "individuals": [{"ind_field": "indv"}],
        },
    }

    _mock_atomic(mocker)
    update_or_create = _mock_sync_log(mocker)
    create_household_and_individuals = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.create_household_and_individuals",
        return_value=(1, 1),
    )

    result = import_result(batch, result_payload, config)

    assert result == ImportResult(people=1, households=1)
    create_household_and_individuals.assert_called_once_with(batch, result_payload, config, files={})
    update_or_create.assert_called_once()


def test_import_result_wraps_exception(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 42

    _mock_atomic(mocker)
    update_or_create = _mock_sync_log(mocker)
    mocker.patch("country_workspace.contrib.aurora.import_processing.create_individual", side_effect=ValueError("boom"))

    with pytest.raises(ImportError) as exc_info:
        import_result(batch, {"pk": "9"}, config)

    message = str(exc_info.value)
    assert "record 9" in message
    assert "Error: boom" in message
    update_or_create.assert_not_called()


def test_import_result_rejects_missing_pk(mocker: MockerFixture, config: Config) -> None:
    batch = mocker.MagicMock()
    batch.program.id = 42

    update_or_create = _mock_sync_log(mocker)

    with pytest.raises(ImportError, match="Missing record pk"):
        import_result(batch, {}, config)

    update_or_create.assert_not_called()


# --- create_household_and_individuals --------------------------------------------


@pytest.mark.parametrize(
    ("fields", "expected_household_fields", "expected_individual_fields"),
    [
        pytest.param(
            {"household": {"hh_field": "hhv"}},
            {"hh_field": "hhv"},
            [],
            id="household_mapping_no_individuals",
        ),
        pytest.param(
            {"household": {"hh_field": "hhv"}, "individuals": {"ind_field": "x"}},
            {"hh_field": "hhv"},
            [{"ind_field": "x"}],
            id="mapping_normalized_to_list",
        ),
        pytest.param(
            {
                "shared": "value",
                "household-info": {"hh_field": "hhv"},
                "individual-details": {"ind_field": "x"},
            },
            {"shared": "value", "hh_field": "hhv"},
            [{"shared": "value", "ind_field": "x"}],
            id="hyphenated_group_keys",
        ),
        pytest.param(
            {"shared_field": "shared_value"},
            {"shared_field": "shared_value"},
            [],
            id="no_groups",
        ),
        pytest.param(
            {"household": None, "individuals": [], "shared_field": "x"},
            {"shared_field": "x"},
            [],
            id="falsy_groups",
        ),
    ],
)
def test_create_household_and_individuals_success_cases(
    mocker: MockerFixture,
    config: Config,
    fields: dict[str, Any],
    expected_household_fields: dict[str, Any],
    expected_individual_fields: list[dict[str, Any]],
) -> None:
    batch = mocker.MagicMock()
    batch.pk = 1
    batch.import_date.timestamp.return_value = 1_234_567_890.123

    config = {**config, "master_detail": True}
    record = {"pk": "1", "fields": fields}
    household = mocker.MagicMock()

    create_household = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.create_household",
        return_value=household,
    )
    create_individual_mock = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.create_individual",
        return_value=mocker.MagicMock(),
    )

    assert import_processing.create_household_and_individuals(batch, record, config) == (
        1,
        len(expected_individual_fields),
    )
    create_household.assert_called_once_with(
        batch, expected_household_fields, config, "AUR#1#HH0#1234567890123", files=None
    )

    if not expected_individual_fields:
        create_individual_mock.assert_not_called()
        return

    assert create_individual_mock.call_args_list == [
        mocker.call(
            batch,
            individual_fields,
            config,
            f"AUR#1#IND{idx}#1234567890123",
            household=household,
            files=None,
        )
        for idx, individual_fields in enumerate(expected_individual_fields)
    ]


def test_create_household_and_individuals_raises_on_individual_error(
    mocker: MockerFixture,
    config: Config,
) -> None:
    batch = mocker.MagicMock()
    batch.pk = 1
    batch.import_date.timestamp.return_value = 1_234_567_890.123

    config = {**config, "master_detail": True}
    record = {
        "pk": "2",
        "fields": {
            "household": [{"hh_field": "hhv"}],
            "individuals": [{"ind_field": "x"}],
        },
    }

    mocker.patch(
        "country_workspace.contrib.aurora.import_processing.create_household",
        return_value=mocker.MagicMock(),
    )
    mocker.patch(
        "country_workspace.contrib.aurora.import_processing.create_individual",
        side_effect=ValueError("boom"),
    )

    with pytest.raises(ImportError, match="Failed to create Aurora individual #0 for record 2") as exc_info:
        import_processing.create_household_and_individuals(batch, record, config)

    assert isinstance(exc_info.value.__cause__, ValueError)


# --- create_individual / processors ----------------------------------------------


@pytest.mark.parametrize(
    ("record", "has_household", "expected_row", "originating_id"),
    [
        pytest.param({"fields": {"foo": "bar"}}, False, {"foo": "bar"}, "AUR#1", id="fields_envelope"),
        pytest.param({"foo": "bar"}, True, {"foo": "bar"}, "AUR#2", id="extra_household"),
    ],
)
def test_create_individual_creates_record(
    mocker: MockerFixture,
    config: Config,
    record: dict[str, Any],
    has_household: bool,
    expected_row: dict[str, Any],
    originating_id: str,
) -> None:
    batch = mocker.MagicMock()
    batch.pk = 5
    household = mocker.MagicMock() if has_household else None

    processor = mocker.MagicMock(return_value={"x": "y"})
    build_processor = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.build_individual_processor",
        return_value=processor,
    )
    create_individual_mock = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.Individual.objects.create"
    )

    kwargs = {"household": household} if has_household else {}
    result = create_individual(batch, record, config, originating_id, **kwargs)

    build_processor.assert_called_once_with(batch.program, mapping_id=None)
    processor.assert_called_once_with(expected_row)
    create_individual_mock.assert_called_once_with(
        batch_id=5,
        name="",
        household=household,
        originating_id=originating_id,
        flex_fields={"x": "y"},
        raw_data=record,
    )
    assert result is create_individual_mock.return_value


def test_build_individual_processor_builds_aurora_import_processor(mocker: MockerFixture) -> None:
    program = mocker.MagicMock()
    processor = mocker.MagicMock()
    build_import_processor = mocker.patch(
        "country_workspace.contrib.aurora.import_processing.build_import_processor",
        return_value=processor,
    )

    result = build_individual_processor(program, mapping_id=11)

    assert result is processor
    build_import_processor.assert_called_once_with(
        program=program,
        model=import_processing.Individual,
        mapping_id=11,
        pre_processors=(import_processing.flatten_top2_prefixed,),
        post_processors=(import_processing.make_full_name,),
        source=import_processing.Batch.BatchSource.AURORA,
    )


# --- flatten_top2_prefixed / make_full_name --------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(
            {
                "household-info": [{"admin1_h_c": "FO001"}],
                "intro-and-consent": [{"consent_h_c": True, "enumerator_code": "TestEnum001"}],
                "individual-details": [
                    {
                        "email_i_c": "tester@example.org",
                        "given_name_i_c": "Zara",
                        "family_name_i_c": "Kowalski",
                        "account_details": {"name": "Test Bank", "number": "000123456"},
                    }
                ],
            },
            {
                "admin1_h_c": "FO001",
                "consent_h_c": True,
                "enumerator_code": "TestEnum001",
                "email_i_c": "tester@example.org",
                "given_name_i_c": "Zara",
                "family_name_i_c": "Kowalski",
                "account_details_name": "Test Bank",
                "account_details_number": "000123456",
            },
            id="aurora_like_payload",
        ),
        pytest.param(
            {"a": 1, "b": "x", "c": [1, 2]},
            {"a": 1, "b": "x", "c": [1, 2]},
            id="non_mapping_values",
        ),
    ],
)
def test_flatten_top2_prefixed(data: dict[str, Any], expected: dict[str, Any]) -> None:
    assert flatten_top2_prefixed(data) == expected


@pytest.mark.parametrize(
    ("row", "expected", "same_object"),
    [
        pytest.param(
            {"given_name": "Ada", "middle_name": "", "family_name": "Lovelace"},
            {"given_name": "Ada", "middle_name": "", "family_name": "Lovelace", "full_name": "Ada Lovelace"},
            False,
            id="builds_from_parts",
        ),
        pytest.param(
            {"full_name": "Existing Name", "given_name": "Ada", "family_name": "Lovelace"},
            {"full_name": "Existing Name", "given_name": "Ada", "family_name": "Lovelace"},
            True,
            id="keeps_existing",
        ),
        pytest.param(
            {"given_name": "Ada", "family_name": "Lovelace", "full_name_latin": "Ada Lovelace"},
            {
                "given_name": "Ada",
                "family_name": "Lovelace",
                "full_name_latin": "Ada Lovelace",
                "full_name": "Ada Lovelace",
            },
            False,
            id="full_name_latin_is_untouched_and_not_used_as_source",
        ),
        pytest.param(
            # No transliteration/derivation: `*_latin` fields must never be used to build
            # `full_name`, and `full_name_latin` must never be invented.
            {"given_name_latin": "Ada", "family_name_latin": "Lovelace"},
            {"given_name_latin": "Ada", "family_name_latin": "Lovelace"},
            True,
            id="latin_only_fields_are_not_used_for_full_name",
        ),
    ],
)
def test_make_full_name(row: dict[str, Any], expected: dict[str, Any], same_object: bool) -> None:
    result = import_processing.make_full_name(row)

    assert result == expected
    if same_object:
        assert result is row


# --- files -----------------------------------------------------------------------


@pytest.mark.parametrize("master_detail", [False, True], ids=["people_only", "master_detail"])
@pytest.mark.django_db
def test_import_result_stores_encrypted_files_as_flex_files(master_detail: bool) -> None:
    household_checker = DataCheckerFactory(fields=[("hh_photo", forms.CharField)])
    individual_checker = DataCheckerFactory(fields=[("given_name", forms.CharField), ("photo", forms.CharField)])
    program = ProgramFactory(household_checker=household_checker, individual_checker=individual_checker)
    batch = BatchFactory(program=program)
    config: Config = {
        "batch_name": "Aurora batch",
        "validate_after_import": False,
        "registration_reference_pk": "27",
        "master_detail": master_detail,
    }
    if master_detail:
        fields = {"household": [{"name": "H"}], "individuals": [{"given_name": "Bob"}]}
        files = {"household": [{"hh_photo": _b64(PNG)}], "individuals": [{"photo": _b64(PNG)}]}
    else:
        fields = {"given_name": "Bob"}
        files = {"photo": _b64(PNG)}
    record = {"pk": "3", "payload": _encrypt_payload(fields, files)}

    result = import_result(batch, record, config, private_key=PRIVATE.decode())

    assert result == ImportResult(people=1, households=int(master_detail))
    individual = batch.individual_set.get()
    flex_file = FlexFieldFile.objects.with_content().get(object_id=individual.pk, field_name="photo")
    assert individual.flex_fields["photo"] == flex_file.reference
    assert flex_file.content_bytes == PNG
    assert flex_file.mimetype == "image/png"
    assert "flexfile-pending:" not in str(individual.raw_data)
    assert _b64(PNG) not in str(individual.raw_data)
    if master_detail:
        household = batch.household_set.get()
        assert FlexFieldFile.parse_reference(household.flex_fields["hh_photo"]) is not None


@pytest.mark.django_db
def test_import_data_pairs_files_with_records_by_pk(mocker: MockerFixture, job, config: Config) -> None:
    registration = RegistrationFactory(reference_pk=int(config["registration_reference_pk"]), rsa_private_key="")
    job.program = registration.project.program
    mocker.patch.object(import_processing, "Batch")
    mocker.patch.object(import_processing, "run_batch_postprocessing")
    import_result_mock = mocker.patch.object(import_processing, "import_result", return_value=ImportResult(people=1))
    streams = {
        "full": [{"pk": 1, "data": {}}, {"pk": 2, "data": {}}, {"pk": 4, "data": {}}],
        # record 3 was deleted and record 2 has no files
        "files": [{"pk": 1, "files": {"photo": "a"}}, {"pk": 3, "files": {"photo": "c"}}, {"pk": 4, "files": {}}],
    }
    client = mocker.patch.object(import_processing, "AuroraClient").return_value
    client.retrieve.return_value = {"id": 29, "encrypt_data": False}
    client.get.side_effect = lambda path, params: iter(streams[params["ser"]])

    import_data(job)

    client.retrieve.assert_called_once_with(f"registration/{config['registration_reference_pk']}/")

    assert [(c.args[1]["pk"], c.kwargs["files"]) for c in import_result_mock.call_args_list] == [
        (1, {"photo": "a"}),
        (2, {}),
        (4, {}),
    ]


@pytest.mark.django_db
def test_import_data_keeps_files_inline_for_registration_encrypted_by_aurora(
    mocker: MockerFixture, job, config: Config
) -> None:
    registration = RegistrationFactory(reference_pk=int(config["registration_reference_pk"]), rsa_private_key="")
    job.program = registration.project.program
    mocker.patch.object(import_processing, "Batch")
    mocker.patch.object(import_processing, "run_batch_postprocessing")
    import_result_mock = mocker.patch.object(import_processing, "import_result", return_value=ImportResult(people=1))
    client = mocker.patch.object(import_processing, "AuroraClient").return_value
    client.retrieve.return_value = {"id": 29, "encrypt_data": True}
    client.get.return_value = iter([{"pk": 1, "data": {}}, {"pk": 2, "data": {}}])

    assert import_data(job) == ImportResult(people=2)
    client.get.assert_called_once_with(
        f"registration/{config['registration_reference_pk']}/records/", params={"ser": "full"}
    )
    assert [c.kwargs["files"] for c in import_result_mock.call_args_list] == [None, None]


@pytest.mark.django_db
def test_import_data_fails_when_files_cannot_be_fetched(mocker: MockerFixture, job, config: Config) -> None:
    registration = RegistrationFactory(reference_pk=int(config["registration_reference_pk"]), rsa_private_key="")
    job.program = registration.project.program
    mocker.patch.object(import_processing, "Batch")
    mocker.patch.object(import_processing, "run_batch_postprocessing")
    import_result_mock = mocker.patch.object(import_processing, "import_result", return_value=ImportResult(people=1))

    def files_stream():
        yield {"pk": 1, "files": {"photo": "a"}}
        raise RemoteError("500 fetching ser=files")

    client = mocker.patch.object(import_processing, "AuroraClient").return_value
    client.retrieve.return_value = {"id": 29, "encrypt_data": False}
    client.get.side_effect = lambda path, params: (
        files_stream() if params["ser"] == "files" else iter([{"pk": 1, "data": {}}, {"pk": 2, "data": {}}])
    )

    with pytest.raises(RemoteError):
        import_data(job)
    # record 2 is not imported, so the next import retries it with its files
    assert [(c.args[1]["pk"], c.kwargs["files"]) for c in import_result_mock.call_args_list] == [(1, {"photo": "a"})]


@pytest.mark.parametrize("master_detail", [False, True], ids=["people_only", "master_detail"])
@pytest.mark.django_db
def test_import_result_stores_files_of_merged_data_as_flex_files(master_detail: bool) -> None:
    household_checker = DataCheckerFactory(fields=[("hh_photo", forms.CharField)])
    individual_checker = DataCheckerFactory(fields=[("given_name", forms.CharField), ("photo", forms.CharField)])
    program = ProgramFactory(household_checker=household_checker, individual_checker=individual_checker)
    batch = BatchFactory(program=program)
    config: Config = {
        "batch_name": "Aurora batch",
        "validate_after_import": False,
        "registration_reference_pk": "29",
        "master_detail": master_detail,
    }
    if master_detail:
        files = {"household": [{"hh_photo": _b64(PNG)}], "individuals": [{"photo": _b64(PNG)}]}
        data = {
            "household": [{"name": "H", "hh_photo": _b64(PNG)}],
            "individuals": [{"given_name": "Bob", "photo": _b64(PNG)}],
        }
    else:
        files = {"photo": _b64(PNG)}
        data = {"given_name": "Bob", "photo": _b64(PNG)}

    result = import_result(batch, {"pk": "3", "data": data}, config, files=files)

    assert result == ImportResult(people=1, households=int(master_detail))
    individual = batch.individual_set.get()
    flex_file = FlexFieldFile.objects.with_content().get(object_id=individual.pk, field_name="photo")
    assert individual.flex_fields["photo"] == flex_file.reference
    assert individual.flex_fields["given_name"] == "Bob"
    assert flex_file.content_bytes == PNG
    assert _b64(PNG) not in str(individual.raw_data)
    assert "flexfile-pending:" not in str(individual.raw_data)
    if master_detail:
        household = batch.household_set.get()
        assert FlexFieldFile.parse_reference(household.flex_fields["hh_photo"]) is not None
