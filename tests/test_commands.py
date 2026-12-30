import os
import random
import re
from base64 import b64encode
from io import StringIO
from pathlib import Path
from typing import Any, TYPE_CHECKING
from uuid import uuid4

import pytest
from azure.core.exceptions import AzureError, ResourceExistsError
from constance.test import override_config
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command, CommandError
from pytest_mock import MockerFixture
from responses import RequestsMock

from country_workspace.management.commands.sync import (
    Command as SyncCommand,
    run_flex_fields_sync,
)
from country_workspace.contrib.hope.sync.runner import GEO_SYNCS, PROGRAM_SYNCS
import country_workspace.management.commands.gen_rdi as gen_rdi_cmd
from country_workspace.models import Program
from country_workspace.models.flex_file import FlexFieldFile
from country_workspace.utils.gen_rdi import GenerationMode, GeneratorConfig
from testutils.factories import (
    AreaFactory,
    AreaTypeFactory,
    BatchFactory,
    CountryFactory,
    OfficeFactory,
    ProgramFactory,
)
from testutils.factories.program import BeneficiaryGroupFactory


if TYPE_CHECKING:
    from django.conf import LazySettings

    from country_workspace.models import User

pytestmark = pytest.mark.django_db

PHOTO = b"\x89PNG\r\n\x1a\nphoto"


@pytest.fixture
def environment() -> dict[str, str]:
    return {
        "ADMIN_EMAIL": "test@example.com",
        "ADMIN_PASSWORD": "test",
        "ALLOWED_HOSTS": "test",
        "AURORA_API_TOKEN": "test",
        "CSRF_COOKIE_SECURE": "test",
        "CSRF_TRUSTED_ORIGINS": "http://testserver/,",
        "HOPE_API_TOKEN": "test",
        "CELERY_BROKER_URL": "",
        "CACHE_URL": "",
        "DATABASE_URL": "",
        "SECRET_KEY": "",
        "MEDIA_ROOT": "/tmp/media",
        "STATIC_ROOT": "/tmp/static",
        "DJANGO_SETTINGS_MODULE": "country_workspace.config.settings",
        "SECURE_SSL_REDIRECT": "1",
        "SESSION_COOKIE_SECURE": "1",
    }


@pytest.mark.parametrize("static_root", ["static", ""], ids=["static_missing", "static_existing"])
@pytest.mark.parametrize("static", [True, False], ids=["static", "no-static"])
@pytest.mark.parametrize("verbosity", [1, 0], ids=["verbose", ""])
@pytest.mark.parametrize("migrate", [True, False], ids=["migrate", ""])
@override_config(HOPE_API_URL="https://dev-hope.unitst.org/api/rest/")
def test_upgrade_init(
    mocker: MockerFixture,
    verbosity: int,
    migrate: bool,
    environment: dict[str, str],
    static: bool,
    static_root: str,
    tmp_path: Path,
    settings: "LazySettings",
) -> None:
    if static_root:
        static_root_path = tmp_path / static_root
        static_root_path.mkdir()
    else:
        static_root_path = tmp_path / str(random.randint(1, 10000))
        assert not Path(static_root_path).exists()
    out = StringIO()
    settings.STATIC_ROOT = str(static_root_path.absolute())
    mocker.patch.dict(os.environ, environment, clear=True)
    call_command(
        "upgrade",
        static=static,
        admin_email="user@test.com",
        admin_password="123",
        migrate=migrate,
        stdout=out,
        checks=False,
        verbosity=verbosity,
    )
    assert "error" not in str(out.getvalue())


@pytest.mark.parametrize("verbosity", [1, 0], ids=["verbose", ""])
@pytest.mark.parametrize("migrate", [1, 0], ids=["migrate", ""])
@override_config(HOPE_API_URL="https://dev-hope.unitst.org/api/rest/")
def test_upgrade(verbosity: int, migrate: int, mocker: MockerFixture, environment: dict[str, str]) -> None:
    from testutils.factories import SuperUserFactory

    out = StringIO()
    SuperUserFactory()
    mocker.patch.dict(os.environ, environment, clear=True)
    call_command("upgrade", stdout=out, checks=False, verbosity=verbosity, sync_with_hope=False)
    assert "error" not in str(out.getvalue())


@override_config(HOPE_API_URL="https://dev-hope.unitst.org/api/rest/")
def test_upgrade_next(mocked_responses: RequestsMock) -> None:
    from testutils.factories import SuperUserFactory

    SuperUserFactory()
    out = StringIO()
    call_command("upgrade", stdout=out, checks=False, sync_with_hope=False)
    assert "error" not in str(out.getvalue())


@override_config(HOPE_API_URL="https://dev-hope.unitst.org/api/rest/")
def test_upgrade_check(
    mocker: MockerFixture, mocked_responses: RequestsMock, admin_user: "User", environment: dict[str, str]
) -> None:
    out = StringIO()
    mocker.patch.dict(os.environ, environment, clear=True)
    call_command("upgrade", stdout=out, checks=True, sync_with_hope=False)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("admin", [True, False], ids=["existing_admin", "new_admin"])
def test_upgrade_admin(
    mocker: MockerFixture, mocked_responses: RequestsMock, environment: dict[str, str], admin: str
) -> None:
    from testutils.factories import SuperUserFactory

    if admin:
        email = SuperUserFactory().email
    else:
        email = "new-@example.com"

    out = StringIO()
    mocker.patch.dict(os.environ, environment, clear=True)
    call_command("upgrade", stdout=out, checks=True, admin_email=email, sync_with_hope=False)


@pytest.mark.django_db(transaction=True)
@pytest.mark.xdist_group("remote")
def test_upgrade_sync(mocker: MockerFixture, environment: dict[str, str]) -> None:
    out = StringIO()
    mocker.patch.dict(os.environ, environment, clear=True)
    handle_mock = mocker.patch.object(SyncCommand, "handle")
    handle_mock.return_value = None
    call_command("upgrade", stdout=out, sync_with_hope=True, migrate=False, static=False, prompt=False, checks=False)
    handle_mock.assert_called_once()


def test_run_flex_fields_sync(mocker: MockerFixture) -> None:
    refresh = mocker.patch("country_workspace.management.commands.sync.SyncLog.objects.refresh", return_value=7)

    result = run_flex_fields_sync()

    refresh.assert_called_once_with()
    assert result == {"refreshed": 7}


@pytest.mark.parametrize(
    ("cli_args", "names", "flex_fields", "delta_sync"),
    [
        ([], [*PROGRAM_SYNCS, *GEO_SYNCS], True, False),
        (["--only-context-programs"], [*PROGRAM_SYNCS], False, False),
        (["--only-context-geo"], [*GEO_SYNCS], False, False),
        (["--only-flex-fields"], None, True, False),
        (["--delta"], [*PROGRAM_SYNCS, *GEO_SYNCS], True, True),
    ],
)
def test_sync(
    mocker: MockerFixture, cli_args: list[str], names: list[str] | None, flex_fields: bool, delta_sync: bool
) -> None:
    run_hope_sync = mocker.patch("country_workspace.management.commands.sync.run_hope_sync", return_value={})
    run_flex_fields = mocker.patch("country_workspace.management.commands.sync.run_flex_fields_sync")

    call_command("sync", *cli_args, stdout=StringIO())

    assert run_hope_sync.call_args_list == ([] if names is None else [mocker.call(names, delta_sync=delta_sync)])
    assert run_flex_fields.call_count == flex_fields


@pytest.mark.parametrize(
    ("cli_args", "expect"),
    [
        # PEOPLE mode
        (
            [
                "afghanistan",
                "-P",
                "5",
                "-L",
                "en_US",
                "-S",
                "42",
                "-o",
                "out.xlsx",
                "-X",
                "wallet_address, email",
                "-X",
                "phone_no",
            ],
            {
                "mode": GenerationMode.PEOPLE,
                "office": "afghanistan",
                "people": 5,
                "locale": "en_US",
                "seed": 42,
                "filename": "out.xlsx",
                "exclude": ("wallet_address", "email", "phone_no"),
                "with_postfix": False,
                "image_dir": None,
            },
        ),
        # HH_IND mode
        (
            ["afghanistan", "-H", "3", "--inds-min", "2", "--inds-max", "4", "-L", "en_US", "-S", "7"],
            {
                "mode": GenerationMode.HH_IND,
                "office": "afghanistan",
                "hh": 3,
                "inds": (2, 4),
                "locale": "en_US",
                "seed": 7,
                "filename": None,
                "exclude": (),
                "with_postfix": False,
                "image_dir": None,
            },
        ),
        (
            [
                "afghanistan",
                "-P",
                "2",
                "--with-postfix",
                "--image-dir",
                "/tmp/images",
            ],
            {
                "mode": GenerationMode.PEOPLE,
                "office": "afghanistan",
                "people": 2,
                "locale": "en",
                "seed": None,
                "filename": None,
                "exclude": (),
                "with_postfix": True,
                "image_dir": "/tmp/images",
            },
        ),
    ],
)
def test_gen_rdi_happy_paths(mocker: MockerFixture, cli_args: list[str], expect: dict[str, Any]) -> None:
    out = StringIO()
    gen = mocker.patch.object(gen_rdi_cmd, "generate", return_value="used.xlsx")

    call_command("gen_rdi", *cli_args, stdout=out)

    assert gen.call_count == 1
    (cfg,), _ = gen.call_args
    assert isinstance(cfg, GeneratorConfig)

    assert cfg.mode is expect["mode"]
    assert cfg.office_slug == expect["office"]
    assert cfg.locale == expect["locale"]
    assert cfg.seed == expect["seed"]
    assert cfg.filename == expect["filename"]
    assert tuple(cfg.exclude_fields) == expect["exclude"]
    assert cfg.with_postfix is expect.get("with_postfix", False)
    assert cfg.image_dir == expect.get("image_dir")

    if cfg.mode is GenerationMode.PEOPLE:
        assert cfg.people == expect["people"]
    else:
        assert cfg.hh_amount == expect["hh"]
        assert cfg.inds_per_hh == expect["inds"]

    assert "RDI file 'used.xlsx' generated successfully." in out.getvalue()


@pytest.mark.parametrize(
    ("cli_args", "err"),
    [
        (["afghanistan", "-H", "1", "-P", "2"], "Cannot mix HH parameters"),
        (["afghanistan", "-H", "0"], "--households must be > 0"),
        (["afghanistan", "--inds-min", "2"], "Pass both --inds-min and --inds-max"),
        (["afghanistan", "--inds-min", "5", "--inds-max", "3"], "--inds-min must be > 0"),
        (["afghanistan", "-P", "0"], "--people must be > 0"),
    ],
)
def test_gen_rdi_validation_errors(cli_args: list[str], err: str) -> None:
    """Validation errors should raise CommandError with a helpful message."""
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match=re.escape(err)):
        call_command("gen_rdi", *cli_args)


class _FakeAzureStorage:
    def __init__(self, client: Any) -> None:
        self.client = client


@pytest.fixture
def hope_storage(mocker: MockerFixture):
    def _patch(storage: Any) -> Any:
        mocker.patch("country_workspace.management.commands.init_hope_storage.storages", {"hope": storage})
        return storage

    return _patch


def test_init_hope_storage_skips_non_azure_backend(hope_storage, tmp_path: Path) -> None:
    hope_storage(FileSystemStorage(location=str(tmp_path)))
    out = StringIO()

    call_command("init_hope_storage", stdout=out)

    assert "not an Azure backend" in out.getvalue()


def test_init_hope_storage_creates_container(hope_storage, mocker: MockerFixture) -> None:
    client = mocker.Mock()
    hope_storage(_FakeAzureStorage(client))
    out = StringIO()

    call_command("init_hope_storage", stdout=out)

    client.create_container.assert_called_once_with()
    assert "Created HOPE blob container" in out.getvalue()


def test_init_hope_storage_handles_existing_container(hope_storage, mocker: MockerFixture) -> None:
    client = mocker.Mock()
    client.create_container.side_effect = ResourceExistsError("already there")
    hope_storage(_FakeAzureStorage(client))
    out = StringIO()

    call_command("init_hope_storage", stdout=out)

    assert "already exists" in out.getvalue()


def test_init_hope_storage_raises_command_error_on_azure_failure(hope_storage, mocker: MockerFixture) -> None:
    client = mocker.Mock()
    client.create_container.side_effect = AzureError("boom")
    hope_storage(_FakeAzureStorage(client))

    with pytest.raises(CommandError, match="Failed to create HOPE blob container"):
        call_command("init_hope_storage")


@pytest.fixture
def legacy_individual():
    """An individual whose photo is still inline, keyed differently in each payload."""
    from testutils.factories import IndividualFactory

    data_uri = "data:image/png;base64,%s" % b64encode(PHOTO).decode()
    return IndividualFactory(
        flex_fields={"individual_id": "I-1", "photo": data_uri},
        raw_data={"individual_id": "I-1", "beneficiary_photo": data_uri},
    )


def test_migrate_flex_files_converts_inline_data_uris(legacy_individual) -> None:
    out = StringIO()

    call_command("migrate_flex_files", stdout=out)

    legacy_individual.refresh_from_db()
    flex_file = legacy_individual.flex_field_files.get()
    assert legacy_individual.flex_fields["photo"] == flex_file.reference
    assert legacy_individual.raw_data["beneficiary_photo"] == flex_file.reference
    assert legacy_individual.flex_fields["individual_id"] == "I-1"
    assert FlexFieldFile.objects.with_content().get(pk=flex_file.pk).content_bytes == PHOTO
    assert "individual: converted 1 record(s)" in out.getvalue()


def test_migrate_flex_files_leaves_converted_records_alone(legacy_individual) -> None:
    call_command("migrate_flex_files", stdout=StringIO())
    out = StringIO()

    call_command("migrate_flex_files", stdout=out)

    assert legacy_individual.flex_field_files.count() == 1
    assert "individual: converted 0 record(s)" in out.getvalue()


def test_migrate_flex_files_dry_run_writes_nothing(legacy_individual) -> None:
    out = StringIO()

    call_command("migrate_flex_files", "--dry-run", stdout=out)

    legacy_individual.refresh_from_db()
    assert legacy_individual.flex_fields["photo"].startswith("data:image/png;base64,")
    assert not FlexFieldFile.objects.exists()
    assert "[dry-run] individual: converted 1 record(s)" in out.getvalue()


def test_migrate_flex_files_reverse_restores_inline_data_uris(legacy_individual) -> None:
    call_command("migrate_flex_files", stdout=StringIO())
    out = StringIO()

    call_command("migrate_flex_files", "--reverse", stdout=out)

    legacy_individual.refresh_from_db()
    data_uri = "data:image/png;base64,%s" % b64encode(PHOTO).decode()
    assert legacy_individual.flex_fields["photo"] == data_uri
    assert legacy_individual.raw_data["beneficiary_photo"] == data_uri
    assert not FlexFieldFile.objects.exists()
    assert "individual: restored 1 record(s)" in out.getvalue()


@pytest.fixture
def legacy_household():
    """A household whose signature is still inline, on a model --model individual should skip."""
    from testutils.factories import HouseholdFactory

    data_uri = "data:image/png;base64,%s" % b64encode(PHOTO).decode()
    return HouseholdFactory(flex_fields={"consent_sign": data_uri})


def test_migrate_flex_files_model_filter_only_touches_the_given_model(legacy_individual, legacy_household) -> None:
    out = StringIO()

    call_command("migrate_flex_files", "--model", "individual", stdout=out)

    legacy_individual.refresh_from_db()
    legacy_household.refresh_from_db()
    assert FlexFieldFile.is_reference(legacy_individual.flex_fields["photo"])
    assert legacy_household.flex_fields["consent_sign"].startswith("data:image/png;base64,")
    assert "household" not in out.getvalue()


def test_migrate_flex_files_start_pk_requires_an_explicit_model() -> None:
    with pytest.raises(CommandError, match="--start-pk needs an explicit --model"):
        call_command("migrate_flex_files", "--start-pk", "5")


@pytest.fixture
def other_legacy_individual(legacy_individual):
    """A second legacy individual, created after the first so it sorts after it by pk."""
    from testutils.factories import IndividualFactory

    data_uri = "data:image/png;base64,%s" % b64encode(PHOTO).decode()
    return IndividualFactory(flex_fields={"individual_id": "I-2", "photo": data_uri})


def test_migrate_flex_files_limit_stops_early_with_a_resume_hint(legacy_individual, other_legacy_individual) -> None:
    out = StringIO()

    call_command("migrate_flex_files", "--model", "individual", "--limit", "1", stdout=out)

    assert FlexFieldFile.objects.count() == 1
    assert legacy_individual.flex_field_files.exists()
    assert not other_legacy_individual.flex_field_files.exists()
    assert (
        "individual: the limit was reached, resume with --model individual --start-pk %d" % legacy_individual.pk
        in out.getvalue()
    )


def test_migrate_flex_files_continue_on_error_converts_the_rest_and_reports_the_failure(
    legacy_individual, other_legacy_individual, monkeypatch
) -> None:
    import country_workspace.management.commands.migrate_flex_files as module

    original_write = module.write_flex_file

    def flaky_write(record, field_name, content, mimetype=module.DEFAULT_MIMETYPE, filename=""):
        if record.pk == legacy_individual.pk:
            raise ValueError("boom")
        return original_write(record, field_name, content, mimetype, filename)

    monkeypatch.setattr(module, "write_flex_file", flaky_write)
    out = StringIO()

    with pytest.raises(CommandError, match=r"1 record\(s\) failed"):
        call_command("migrate_flex_files", "--model", "individual", "--continue-on-error", stdout=out)

    other_legacy_individual.refresh_from_db()
    assert other_legacy_individual.flex_field_files.exists()
    legacy_individual.refresh_from_db()
    assert legacy_individual.flex_fields["photo"].startswith("data:image/png;base64,")
    assert "failed 1" in out.getvalue()


def test_migrate_flex_files_stops_at_the_first_failure_by_default(
    legacy_individual, other_legacy_individual, monkeypatch
) -> None:
    import country_workspace.management.commands.migrate_flex_files as module

    def flaky_write(*args, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(module, "write_flex_file", flaky_write)
    out = StringIO()

    with pytest.raises(ValueError, match="boom"):
        call_command("migrate_flex_files", "--model", "individual", stdout=out)

    assert not FlexFieldFile.objects.exists()
    assert (
        "individual: #%s failed, resume with --model individual --start-pk %d"
        % (legacy_individual.pk, legacy_individual.pk - 1)
        in out.getvalue()
    )


def test_migrate_flex_files_no_lock_skips_the_concurrency_lock(legacy_individual) -> None:
    out = StringIO()

    call_command("migrate_flex_files", "--no-lock", stdout=out)

    assert "individual: converted 1 record(s)" in out.getvalue()


def test_migrate_flex_files_refuses_to_run_twice_at_once(legacy_individual) -> None:
    from django.core.cache import cache

    from country_workspace.management.commands.migrate_flex_files import LOCK_EXPIRE, LOCK_KEY

    lock = cache.lock(LOCK_KEY, LOCK_EXPIRE)
    lock.acquire(blocking=False)
    try:
        with pytest.raises(CommandError, match="another migrate_flex_files run is in progress"):
            call_command("migrate_flex_files", stdout=StringIO())
    finally:
        lock.release()


@pytest.fixture
def individual_with_garbled_data_uri():
    """A value that looks like a data-URI but does not decode as base64."""
    from testutils.factories import IndividualFactory

    return IndividualFactory(flex_fields={"individual_id": "I-3", "photo": "data:image/png;base64,not-base64!!"})


def test_migrate_flex_files_skips_an_unreadable_data_uri(individual_with_garbled_data_uri) -> None:
    out = StringIO()

    call_command("migrate_flex_files", stdout=out)

    individual_with_garbled_data_uri.refresh_from_db()
    assert individual_with_garbled_data_uri.flex_fields["photo"] == "data:image/png;base64,not-base64!!"
    assert not FlexFieldFile.objects.exists()
    assert "individual: converted 0 record(s)" in out.getvalue()
    assert "unreadable 1" in out.getvalue()


def test_migrate_flex_files_reverse_skips_a_reference_without_a_row(legacy_individual) -> None:
    call_command("migrate_flex_files", stdout=StringIO())
    legacy_individual.refresh_from_db()
    dangling = "flexfile:%s" % uuid4()
    legacy_individual.flex_fields["extra"] = dangling
    legacy_individual.save(update_fields=["flex_fields"])

    out = StringIO()
    call_command("migrate_flex_files", "--reverse", stdout=out)

    legacy_individual.refresh_from_db()
    assert legacy_individual.flex_fields["extra"] == dangling
    assert "unreadable 1" in out.getvalue()


def test_migrate_flex_files_reverse_drops_rows_of_a_deleted_owner() -> None:
    """Rows left by a record deleted outside the cascade are swept on --reverse."""
    from django.contrib.contenttypes.models import ContentType

    from country_workspace.models import Individual

    orphan = FlexFieldFile.objects.create(
        content_type=ContentType.objects.get_for_model(Individual),
        object_id=999_999,
        field_name="photo",
        content=PHOTO,
        mimetype="image/png",
        size=len(PHOTO),
        checksum="deadbeef",
    )

    dry_out = StringIO()
    call_command("migrate_flex_files", "--reverse", "--model", "individual", "--dry-run", stdout=dry_out)
    assert FlexFieldFile.objects.filter(pk=orphan.pk).exists()
    assert "orphan row(s) dropped" in dry_out.getvalue()

    out = StringIO()
    call_command("migrate_flex_files", "--reverse", "--model", "individual", stdout=out)
    assert not FlexFieldFile.objects.filter(pk=orphan.pk).exists()
    assert "orphan row(s) dropped" in out.getvalue()


@pytest.fixture
def individual_edited_during_the_run(legacy_individual, other_legacy_individual, monkeypatch):
    """The second individual, edited by someone else while the first one is being converted."""
    import country_workspace.management.commands.migrate_flex_files as module
    from country_workspace.models import Individual

    original_write = module.write_flex_file

    def write_during_edit(record, *args, **kwargs):
        if record.pk == legacy_individual.pk:
            edited = {**other_legacy_individual.flex_fields, "individual_id": "edited"}
            Individual.objects.filter(pk=other_legacy_individual.pk).update(flex_fields=edited)
        return original_write(record, *args, **kwargs)

    monkeypatch.setattr(module, "write_flex_file", write_during_edit)
    return other_legacy_individual


def test_migrate_flex_files_keeps_an_edit_made_during_the_run(individual_edited_during_the_run) -> None:
    call_command("migrate_flex_files", stdout=StringIO())

    individual_edited_during_the_run.refresh_from_db()
    assert individual_edited_during_the_run.flex_fields["individual_id"] == "edited"
    assert FlexFieldFile.is_reference(individual_edited_during_the_run.flex_fields["photo"])


def test_migrate_flex_files_does_not_retain_statements_in_debug(
    legacy_individual, other_legacy_individual, settings: "LazySettings"
) -> None:
    from django.db import connection

    settings.DEBUG = True

    call_command("migrate_flex_files", stdout=StringIO())

    inserts = [q for q in connection.queries if q["sql"].startswith('INSERT INTO "country_workspace_flexfieldfile"')]
    assert FlexFieldFile.objects.count() == 2
    assert len(inserts) <= 1


@pytest.fixture
def individual_without_files(legacy_individual):
    """Sits between the two legacy individuals, so a batch of one holds nothing to convert."""
    from testutils.factories import IndividualFactory

    return IndividualFactory(flex_fields={"individual_id": "I-0"})


def test_migrate_flex_files_goes_past_a_batch_without_files(
    legacy_individual, individual_without_files, other_legacy_individual
) -> None:
    call_command("migrate_flex_files", "--batch-size", "1", stdout=StringIO())

    assert legacy_individual.flex_field_files.count() == 1
    assert other_legacy_individual.flex_field_files.count() == 1


def test_migrate_flex_files_rejects_an_empty_batch_size() -> None:
    with pytest.raises(CommandError, match="--batch-size must be at least 1"):
        call_command("migrate_flex_files", "--batch-size", "0")


@pytest.fixture
def two_failing_individuals(legacy_individual, other_legacy_individual, monkeypatch):
    """Neither individual can be converted, and only one failure may be reported."""
    import country_workspace.management.commands.migrate_flex_files as module

    def failing_write(record, *args, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(module, "write_flex_file", failing_write)
    monkeypatch.setattr(module, "MAX_REPORTED_FAILURES", 1)
    return legacy_individual, other_legacy_individual


def test_migrate_flex_files_keeps_only_the_first_failures(two_failing_individuals, mocker: MockerFixture) -> None:
    from country_workspace.management.commands.migrate_flex_files import Command

    first, _ = two_failing_individuals
    report = mocker.spy(Command, "_report")

    with pytest.raises(CommandError, match=r"^2 record\(s\) failed: individual #%d: boom$" % first.pk):
        call_command("migrate_flex_files", "--model", "individual", "--continue-on-error", stdout=StringIO())

    stats = report.call_args.args[-1]
    assert stats.failed == 2
    assert stats.failures == ["individual #%d: boom" % first.pk]


@pytest.fixture
def individual_deleted_during_the_run(legacy_individual, other_legacy_individual, monkeypatch):
    """The second individual, deleted by someone else while the first one is being converted."""
    import country_workspace.management.commands.migrate_flex_files as module
    from country_workspace.models import Individual

    original_write = module.write_flex_file

    def write_during_delete(record, *args, **kwargs):
        Individual.objects.filter(pk=other_legacy_individual.pk).delete()
        return original_write(record, *args, **kwargs)

    monkeypatch.setattr(module, "write_flex_file", write_during_delete)
    return other_legacy_individual


def test_migrate_flex_files_skips_a_record_deleted_during_the_run(
    legacy_individual, individual_deleted_during_the_run
) -> None:
    out = StringIO()

    call_command("migrate_flex_files", "--model", "individual", stdout=out)

    assert legacy_individual.flex_field_files.count() == 1
    assert "individual: converted 1 record(s)" in out.getvalue()
    assert "(scanned 2, unreadable 0, failed 0)" in out.getvalue()


@pytest.fixture
def converted_individual(legacy_individual):
    call_command("migrate_flex_files", stdout=StringIO())
    legacy_individual.refresh_from_db()
    return legacy_individual


def test_migrate_flex_files_reverse_dry_run_writes_nothing(converted_individual) -> None:
    flex_file = converted_individual.flex_field_files.get()
    out = StringIO()

    call_command("migrate_flex_files", "--reverse", "--dry-run", stdout=out)

    converted_individual.refresh_from_db()
    assert converted_individual.flex_fields["photo"] == flex_file.reference
    assert converted_individual.flex_field_files.filter(pk=flex_file.pk).exists()
    assert "[dry-run] individual: restored 1 record(s), 1 file(s)" in out.getvalue()


@pytest.fixture
def hope_records(mocker: MockerFixture) -> dict[str, list[dict[str, Any]]]:
    records: dict[str, list[dict[str, Any]]] = {}
    client = mocker.patch("country_workspace.management.commands.relink_hope_ids.HopeClient").return_value
    client.get.side_effect = lambda path, params=None: iter(records.get(path, []))
    return records


def _program(hope_id: str, code: str, is_social_worker_program: Any = False) -> dict[str, Any]:
    return {
        "id": hope_id,
        "business_area_code": "0060",
        "code": code,
        "is_social_worker_program": is_social_worker_program,
    }


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry_run"])
def test_relink_hope_ids(hope_records: dict[str, list[dict[str, Any]]], dry_run: bool) -> None:
    office = OfficeFactory(hope_id="office-old", code="0060")
    group = BeneficiaryGroupFactory(hope_id="group-old", name="Household")
    program = ProgramFactory(hope_id="program-old", code="P1", country_office=office)
    country = CountryFactory(hope_id="country-old", iso_code2="AF")
    area_type = AreaTypeFactory(hope_id="area-type-old", country=country, area_level=1, name="Province")
    area = AreaFactory(hope_id="area-old", p_code="AF01", area_type=area_type)
    hope_records.update(
        {
            "business-areas": [{"id": "office-new", "code": "0060"}],
            "beneficiary-groups": [{"id": "group-new", "name": "Household"}],
            "programs": [_program("program-new", "P1")],
            "lookups/country": [{"id": "country-new", "iso_code2": "AF"}],
            # HOPE refers to the area type's country by its new id, so countries must be relinked first.
            "areatypes": [{"id": "area-type-new", "country": "country-new", "area_level": 1, "name": "Province"}],
            "areas": [{"id": "area-new", "p_code": "AF01"}],
        }
    )
    out = StringIO()

    call_command("relink_hope_ids", dry_run=dry_run, stdout=out, stderr=StringIO())

    for instance, name in [
        (office, "office"),
        (group, "group"),
        (program, "program"),
        (country, "country"),
        (area_type, "area-type"),
        (area, "area"),
    ]:
        instance.refresh_from_db()
        assert instance.hope_id == f"{name}-{'old' if dry_run else 'new'}"
    assert out.getvalue().count("would relink 1," if dry_run else "relinked 1,") == 6
    assert ("Dry run: nothing was saved." in out.getvalue()) is dry_run


def test_relink_hope_ids_skips(hope_records: dict[str, list[dict[str, Any]]]) -> None:
    office = OfficeFactory(hope_id="office-1", code="0060")
    ProgramFactory(hope_id="program-a", code="DUP", country_office=office)
    ProgramFactory(hope_id="program-b", code="DUP", country_office=office)
    hope_records.update(
        {
            "business-areas": [
                {"id": "office-1", "code": "0060"},  # already linked
                {"id": "office-2", "code": "9999"},  # no local office with this code
                {"id": "office-3", "code": ""},  # no natural key
                {"id": None, "code": "0060"},  # no id
            ],
            "programs": [_program("program-new", "DUP")],  # ambiguous
        }
    )
    out, err = StringIO(), StringIO()

    call_command("relink_hope_ids", stdout=out, stderr=err)

    office.refresh_from_db()
    assert office.hope_id == "office-1"
    assert set(Program.objects.values_list("hope_id", flat=True)) == {"program-a", "program-b"}
    assert "offices: relinked 0, 0 conflict(s)" in out.getvalue()
    assert "programs: relinked 0, 1 conflict(s)" in out.getvalue()
    assert "more than one local record matches" in err.getvalue()


def test_relink_hope_ids_selected_models(hope_records: dict[str, list[dict[str, Any]]]) -> None:
    out = StringIO()
    call_command("relink_hope_ids", "areas", "offices", stdout=out)
    assert out.getvalue().splitlines() == ["offices: relinked 0, 0 conflict(s)", "areas: relinked 0, 0 conflict(s)"]


def test_relink_hope_ids_unknown_model() -> None:
    with pytest.raises(CommandError, match="Unknown model"):
        call_command("relink_hope_ids", "households")


def test_relink_hope_ids_requests_stable_ordering(mocker: MockerFixture) -> None:
    client = mocker.patch("country_workspace.management.commands.relink_hope_ids.HopeClient").return_value
    client.get.return_value = iter([])
    call_command("relink_hope_ids", "areas", stdout=StringIO())
    client.get.assert_called_once_with("areas", params={"format": "json", "ordering": "id"})


def test_relink_hope_ids_current_id_still_in_hope(hope_records: dict[str, list[dict[str, Any]]]) -> None:
    # The office's code was reused in HOPE by another business area; the office's own id still exists there.
    office = OfficeFactory(hope_id="office-old", code="0060")
    hope_records["business-areas"] = [{"id": "office-new", "code": "0060"}, {"id": "office-old", "code": "0061"}]
    out, err = StringIO(), StringIO()

    call_command("relink_hope_ids", "offices", stdout=out, stderr=err)

    office.refresh_from_db()
    assert office.hope_id == "office-old"
    assert "current hope_id 'office-old' still exists in HOPE" in err.getvalue()
    assert "offices: relinked 0, 1 conflict(s)" in out.getvalue()


def test_relink_hope_ids_duplicate_already_linked(hope_records: dict[str, list[dict[str, Any]]]) -> None:
    # A previous sync already created a duplicate programme with the new HOPE id.
    office = OfficeFactory(hope_id="office-1", code="0060")
    ProgramFactory(hope_id="program-old", code="P1", country_office=office)
    ProgramFactory(hope_id="program-new", code="P1", country_office=office)
    hope_records["business-areas"] = [{"id": "office-1", "code": "0060"}]
    hope_records["programs"] = [_program("program-new", "P1")]
    out, err = StringIO(), StringIO()

    call_command("relink_hope_ids", "programs", stdout=out, stderr=err)

    assert "more than one local record matches (hope_ids: program-new, program-old)" in err.getvalue()
    assert "programs: relinked 0, 1 conflict(s)" in out.getvalue()


@pytest.mark.parametrize(
    ("hope_is_social", "has_data", "relinked"),
    [
        (False, True, True),  # same type
        (True, False, True),  # type differs, no data: the next sync can change the type
        (True, True, False),  # type differs and the programme has data
        (None, False, False),  # invalid type in HOPE
    ],
    ids=["same_type", "type_differs_no_data", "type_differs_with_data", "invalid_type"],
)
def test_relink_hope_ids_program_type(
    hope_records: dict[str, list[dict[str, Any]]],
    hope_is_social: bool | None,
    has_data: bool,
    relinked: bool,
) -> None:
    office = OfficeFactory(hope_id="office-1", code="0060")
    program = ProgramFactory(hope_id="program-old", code="P1", country_office=office, is_social_worker_program=False)
    if has_data:
        BatchFactory(program=program, country_office=office)
    hope_records["business-areas"] = [{"id": "office-1", "code": "0060"}]
    hope_records["programs"] = [_program("program-new", "P1", hope_is_social)]
    err = StringIO()

    call_command("relink_hope_ids", "programs", stdout=StringIO(), stderr=err)

    program.refresh_from_db()
    assert program.hope_id == ("program-new" if relinked else "program-old")
    assert bool(err.getvalue()) is not relinked


def test_relink_hope_ids_new_id_used_by_other_record(hope_records: dict[str, list[dict[str, Any]]]) -> None:
    office = OfficeFactory(hope_id="office-1", code="0060")
    program = ProgramFactory(hope_id="program-old", code="P1", country_office=office)
    ProgramFactory(hope_id="program-new", code="P2", country_office=office)
    hope_records["business-areas"] = [{"id": "office-1", "code": "0060"}]
    hope_records["programs"] = [_program("program-new", "P1")]
    err = StringIO()

    call_command("relink_hope_ids", "programs", stdout=StringIO(), stderr=err)

    program.refresh_from_db()
    assert program.hope_id == "program-old"
    assert "hope_id 'program-new' already belongs to another local record" in err.getvalue()


@pytest.mark.parametrize("models", [(), ("programs",)], ids=["office_conflict", "offices_not_relinked"])
def test_relink_hope_ids_program_office_not_linked(
    hope_records: dict[str, list[dict[str, Any]]], models: tuple[str, ...]
) -> None:
    office = OfficeFactory(hope_id="office-old", code="0060")
    program = ProgramFactory(hope_id="program-old", code="P1", country_office=office)
    hope_records["business-areas"] = [{"id": "office-new", "code": "0060"}]
    if not models:
        # Code 0060 now belongs to another business area in HOPE; the office's own id is still there.
        hope_records["business-areas"].append({"id": "office-old", "code": "0061"})
    hope_records["programs"] = [_program("program-new", "P1")]
    err = StringIO()

    call_command("relink_hope_ids", *models, stdout=StringIO(), stderr=err)

    program.refresh_from_db()
    office.refresh_from_db()
    assert office.hope_id == "office-old"
    assert program.hope_id == "program-old"
    assert "office '0060' (hope_id 'office-old') is not linked to the HOPE business area" in err.getvalue()
