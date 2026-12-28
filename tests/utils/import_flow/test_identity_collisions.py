from types import ModuleType
from typing import Any

import pytest
from hope_flex_fields.fields import IdentityField
from pytest_mock import MockerFixture
from testutils.factories import AsyncJobFactory, DataCheckerFactory, ProgramFactory

from country_workspace.contrib.aurora import import_processing as aurora
from country_workspace.contrib.kobo import sync as kobo
from country_workspace.contrib.kobo.api.data.submission import Submission
from country_workspace.contrib.ona import import_processing as ona
from country_workspace.models import Batch


@pytest.mark.django_db
@pytest.mark.parametrize("source", [aurora, kobo, ona], ids=["aurora", "kobo", "ona"])
def test_import_marks_duplicates_without_validation(source: ModuleType, mocker: MockerFixture) -> None:
    program = ProgramFactory(
        is_social_worker_program=source is not kobo,
        individual_checker=DataCheckerFactory(fields=[("external_id", IdentityField)]),
    )
    config: dict[str, Any] = {"batch_name": "Duplicate identities", "validate_after_import": False}
    rows = [{"external_id": "ABC123", "full_name": name} for name in ("Alice", "Bob")]
    if source is aurora:
        config.update(registration_reference_pk="27", master_detail=False)
        client = mocker.patch.object(aurora, "AuroraClient").return_value
        client.retrieve.return_value = {"encrypt_data": True}
        client.get.return_value = [{"pk": i, "data": row} for i, row in enumerate(rows, 1)]
    elif source is kobo:
        config.update(project_id="asset", individual_records_field="members")
        asset = mocker.patch.object(kobo, "make_client").return_value.get_asset.return_value
        asset.uid = "asset"
        asset.submissions.return_value = [Submission({"_id": i, "members": [row]}) for i, row in enumerate(rows, 1)]
    else:
        config.update(form_id="9153", master_detail=False)
        mocker.patch.object(ona, "flag_enabled", return_value=True)
        mocker.patch.object(ona.cache, "lock")
        client = mocker.patch.object(ona, "OnaClient").return_value
        client.iter_submissions.return_value = [{"_id": i, **row} for i, row in enumerate(rows, 1)]

    job = AsyncJobFactory(program=program, config=config)
    mocker.patch.object(source.data_imported_signal, "send")
    validation_jobs = mocker.patch.object(source, "create_validation_jobs")
    source.import_data(job)

    validation_jobs.assert_not_called()
    job.refresh_from_db()
    assert job.batch.status == Batch.BatchStatus.COMPLETE
    flagged = job.batch.individual_set.filter(errors__has_key="identity", system_fields__identity_collision=True)
    assert flagged.count() == 2
