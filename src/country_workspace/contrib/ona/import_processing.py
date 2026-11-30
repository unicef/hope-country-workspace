from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, NamedTuple, NotRequired

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from constance import config as constance_config
from country_workspace.contrib.ona.attachments import download_attachments
from country_workspace.contrib.ona.client import OnaClient
from country_workspace.contrib.ona.transformers import (
    DEFAULT_INDIVIDUALS_KEY,
    filter_ona_sys_fields,
    flatten_ona_data,
    normalize_ona_field_names,
    transform_submission_to_records,
)
from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.models import AsyncJob, Batch, Household, Individual, Program, SyncLog
from country_workspace.notifications.signals import data_imported_signal
from country_workspace.models.jobs import GracefulJobCancellationError
from country_workspace.models.household import (
    RELATIONSHIP_HEAD,
    RELATIONSHIP_NON_BENEFICIARY,
    ROLE_ALTERNATE,
    ROLE_PRIMARY,
)
from country_workspace.utils.config import BatchNameConfig, ValidateModeConfig
from country_workspace.utils.fields import (
    HOUSEHOLD_FIELDS_TO_UPPERCASE,
    INDIVIDUAL_FIELDS_TO_UPPERCASE,
    TO_UPPERCASE_FIELDS,
)
from country_workspace.utils.flex_files import materialize_pending_files
from country_workspace.utils.import_flow import (
    build_import_processor,
    get_or_create_collector,
    run_batch_postprocessing,
)
from country_workspace.utils.import_flow.records import lazy_processor
from country_workspace.workspaces.admin.cleaners.validate import create_validation_jobs

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from django.db.models import QuerySet

    from country_workspace.utils.flex_files import FlexFileContent


def get_ona_sync_log_name(form_id: str | int) -> str:
    return f"ona_{form_id}"


class Config(BatchNameConfig, ValidateModeConfig):
    form_id: str
    master_detail: bool
    household_mapping_id: NotRequired[int | None]
    individual_mapping_id: NotRequired[int | None]
    household_transformer_id: NotRequired[int | None]
    individual_transformer_id: NotRequired[int | None]
    individuals_key: NotRequired[str]


class ImportResult(NamedTuple):
    people: int
    households: int = 0
    completed: bool = True


class ImportedIndividual(NamedTuple):
    individual: Individual
    fields: dict[str, Any]
    created: bool = True


def import_data(job: AsyncJob) -> ImportResult:
    """
    INFORM/ONA RDI import entry point.

    Pulls submissions from ONA/INFORM, transforms them into Country Workspace
    household/individual records, then reuses the existing import processors,
    post-processing, and optional validation.

    Each submission commits independently. On timebox exhaustion, persist
    the cursor before queuing a continuation for the same batch. Only the
    final run performs post-processing, validation, and completion.

    This does not push anything to HOPE.
    """
    config: Config = job.config

    job.ensure_not_cancelled(refresh=True)

    if not config.get("form_id"):
        raise ImportError("form_id is required for ONA import")

    with transaction.atomic():
        batch_id = getattr(job, "batch_id", None)
        if batch_id:
            batch = (
                Batch.objects.select_for_update().select_related("program", "program__country_office").get(pk=batch_id)
            )
        else:
            batch = Batch.objects.create(
                name=config["batch_name"],
                program=job.program,
                country_office=job.program.country_office,
                imported_by=job.owner,
                source=Batch.BatchSource.ONA,
                status=Batch.BatchStatus.LOADING,
            )
            job.batch = batch
            job.save(update_fields=["batch"])

        if batch_id and batch.status != Batch.BatchStatus.LOADING:
            batch.status = Batch.BatchStatus.LOADING
            batch.save(update_fields=["status"])

    attachment_max_mb = constance_config.ONA_ATTACHMENT_MAX_MB
    client = OnaClient(
        base_url=constance_config.ONA_API_URL,
        token=constance_config.ONA_API_TOKEN,
        max_download_bytes=attachment_max_mb * 1024 * 1024 if attachment_max_mb > 0 else None,
    )

    timebox_minutes = getattr(constance_config, "ONA_IMPORT_TIMEBOX_MINUTES", 0) or 0
    timebox_seconds = int(timebox_minutes * 60) if timebox_minutes > 0 else None

    lock_key = f"lock:ona-import:{job.program.id}:{config['form_id']}"
    with cache.lock(lock_key, 60, auto_renewal=True):
        result = import_submissions(batch, client, config, job=job, timebox_seconds=timebox_seconds)

    job.ensure_not_cancelled(refresh=True)
    if result.completed:
        run_batch_postprocessing(
            batch,
            household_transformer_id=config.get("household_transformer_id"),
            individual_transformer_id=config.get("individual_transformer_id"),
        )

        job.ensure_not_cancelled(refresh=True)
        if config.get("validate_after_import"):
            create_validation_jobs(
                description=f"Validate records for batch {batch.pk}",
                owner=job.owner,
                program=job.program,
                queryset=_validation_queryset(batch, config),
                validation_scope="batch",
            )

        job.ensure_not_cancelled(refresh=True)
        with transaction.atomic():
            batch.status = Batch.BatchStatus.COMPLETE
            batch.save(update_fields=["status"])

        data_imported_signal.send(
            sender=Batch,
            program_id=batch.program_id,
            batch_id=batch.id,
            record_count=batch.household_set.count() + batch.individual_set.count(),
            source=Batch.BatchSource.ONA,
        )
    else:
        AsyncJob.objects.create(
            description=f"ONA / INFORM import: {job.program.name}",
            type=job.type,
            action=job.action,
            file=getattr(job, "file", None),
            program=job.program,
            owner=job.owner,
            config=config,
            batch=batch,
        ).queue()

    return result


def import_submissions(
    batch: Batch,
    client: OnaClient,
    config: Config,
    *,
    job: AsyncJob,
    timebox_seconds: int | None = None,
) -> ImportResult:
    """Import committed submissions and persist their cursor before returning."""
    total_people = 0
    total_households = 0
    sync_log_name = get_ona_sync_log_name(config["form_id"])
    program_ct = ContentType.objects.get_for_model(Program)
    sync_log = SyncLog.objects.filter(name=sync_log_name, content_type=program_ct, object_id=job.program.id).first()
    last_id = int(sync_log.last_id) if sync_log and sync_log.last_id else None
    last_successful_id = last_id
    current_submission_id: int | None = None
    start_time = timezone.now()
    time_exhausted = False
    household_processor = lazy_processor(
        lambda: build_household_processor(batch.program, mapping_id=config.get("household_mapping_id"))
    )
    individual_processor = lazy_processor(
        lambda: build_individual_processor(batch.program, mapping_id=config.get("individual_mapping_id"))
    )

    try:
        for raw_submission in client.iter_submissions(config["form_id"], last_id=last_id):
            job.ensure_not_cancelled(refresh=True)
            current_submission_id = get_ona_submission_cursor_id(raw_submission)
            if last_id is not None and current_submission_id <= last_id:
                continue

            submission, files = download_attachments(client.download, raw_submission)
            # import_submission commits the whole submission before returning.
            imported = import_submission(
                batch=batch,
                submission=submission,
                config=config,
                files=files,
                household_processor=household_processor,
                individual_processor=individual_processor,
            )
            total_people += imported.people
            total_households += imported.households
            last_successful_id = current_submission_id

            if timebox_seconds is not None:
                elapsed_seconds = (timezone.now() - start_time).total_seconds()
                if elapsed_seconds >= timebox_seconds:
                    time_exhausted = True
                    break
    except GracefulJobCancellationError:
        raise
    except Exception:
        logger.exception(
            "INFORM/ONA import failed",
            extra={
                "batch_id": batch.pk,
                "form_id": config.get("form_id"),
                "submission_id": current_submission_id,
                "last_successful_submission_id": last_successful_id,
            },
        )
        raise
    finally:
        if last_successful_id is not None and last_successful_id != last_id:
            SyncLog.objects.update_or_create(
                name=sync_log_name,
                content_type=program_ct,
                object_id=job.program.id,
                defaults={"last_id": str(last_successful_id), "last_update_date": timezone.now()},
            )

    return ImportResult(people=total_people, households=total_households, completed=not time_exhausted)


def import_submission(  # noqa: PLR0913
    *,
    batch: Batch,
    submission: Mapping[str, Any],
    config: Config,
    files: Mapping[str, FlexFileContent] | None = None,
    household_processor: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    individual_processor: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> ImportResult:
    originating_id = get_ona_originating_id(submission)

    transformed = transform_submission_to_records(
        submission,
        master_detail=config.get("master_detail", False),
        individuals_key=config.get("individuals_key", DEFAULT_INDIVIDUALS_KEY),
    )

    with transaction.atomic():
        if individual_processor is None:
            individual_processor = lazy_processor(
                lambda: build_individual_processor(batch.program, mapping_id=config.get("individual_mapping_id"))
            )
        if config.get("master_detail"):
            household_record = transformed["household"] or {"fields": {}, "raw_data": {}}
            individual_records = transformed["individuals"]

            household = create_household(
                batch=batch,
                row=household_record["fields"],
                raw_data=household_record["raw_data"],
                config=config,
                originating_id=f"{originating_id}#HH0",
                files=files,
                processor=household_processor,
            )

            people_counter = 0
            imported_individuals: list[ImportedIndividual] = []
            for index, individual_record in enumerate(individual_records):
                imported_individual = create_individual(
                    batch=batch,
                    row=individual_record["fields"],
                    raw_data=individual_record["raw_data"],
                    config=config,
                    originating_id=f"{originating_id}#IND{index}",
                    household=household,
                    files=files,
                    processor=individual_processor,
                )
                imported_individuals.append(imported_individual)
                people_counter += 1
            set_roles_and_relationships(household, imported_individuals)

            return ImportResult(
                people=people_counter,
                households=1,
            )

        people_counter = 0
        for index, individual_record in enumerate(transformed["individuals"]):
            create_individual(
                batch=batch,
                row=individual_record["fields"],
                raw_data=individual_record["raw_data"],
                config=config,
                originating_id=f"{originating_id}#IND{index}",
                files=files,
                processor=individual_processor,
            )
            people_counter += 1

        return ImportResult(
            people=people_counter,
            households=0,
        )


def create_individual(  # noqa: PLR0913
    *,
    batch: Batch,
    row: Mapping[str, Any],
    raw_data: Mapping[str, Any],
    config: Config,
    originating_id: str,
    household: Household | None = None,
    files: Mapping[str, FlexFileContent] | None = None,
    processor: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> ImportedIndividual:
    if processor is None:
        processor = build_individual_processor(batch.program, mapping_id=config.get("individual_mapping_id"))
    individual_fields = processor(row)

    if individual_fields.get("relationship") == RELATIONSHIP_NON_BENEFICIARY:
        individual, created = get_or_create_collector(
            program=batch.program,
            batch=batch,
            individual_fields=individual_fields,
            raw_data=dict(raw_data),
            originating_id=originating_id,
        )
    else:
        individual = Individual.objects.create(
            batch_id=batch.pk,
            name="",
            originating_id=originating_id,
            household=household,
            flex_fields=individual_fields,
            raw_data=dict(raw_data),
        )
        created = True

    # a reused collector keeps the files of the import that created it
    if created and files:
        materialize_pending_files(individual, files)

    return ImportedIndividual(
        individual=individual,
        fields=individual_fields,
        created=created,
    )


def set_roles_and_relationships(
    household: Household,
    individuals: list[ImportedIndividual],
) -> None:
    fields = HOUSEHOLD_ROLE_REF_FIELDS
    # Submission answers can share these names (e.g. the yes/no `alternate_collector`), so refs are
    # derived from member roles only.
    for ref_field in fields:
        household.flex_fields.pop(ref_field, None)

    primary_collector = next(
        (item.individual for item in individuals if item.fields.get("role") == ROLE_PRIMARY),
        None,
    )
    if primary_collector is not None:
        household.flex_fields[fields.primary_collector] = primary_collector.id

    alternate_collector = next(
        (item.individual for item in individuals if item.fields.get("role") == ROLE_ALTERNATE),
        None,
    )
    if alternate_collector is not None:
        household.flex_fields[fields.alternate_collector] = alternate_collector.id

    head_of_household = next(
        (item.individual for item in individuals if item.fields.get("relationship") == RELATIONSHIP_HEAD),
        None,
    )
    if head_of_household is not None:
        household.flex_fields[fields.head_of_household] = head_of_household.id

    household.save(update_fields=["flex_fields"])


def create_household(  # noqa: PLR0913
    *,
    batch: Batch,
    row: Mapping[str, Any],
    raw_data: Mapping[str, Any],
    config: Config,
    originating_id: str,
    files: Mapping[str, FlexFileContent] | None = None,
    processor: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> Household:
    if processor is None:
        processor = build_household_processor(batch.program, mapping_id=config.get("household_mapping_id"))
    flex_fields = processor(row)
    flex_fields["household_id"] = batch.household_set.count() + 1

    household = Household.objects.create(
        batch_id=batch.pk,
        name="",
        originating_id=originating_id,
        flex_fields=flex_fields,
        raw_data=dict(raw_data),
    )
    if files:
        materialize_pending_files(household, files)
    return household


def get_ona_submission_id(submission: Mapping[str, Any]) -> str:
    value = submission.get("_uuid") or submission.get("_id") or submission.get("id") or submission.get("uuid")

    if value is None:
        raise ImportError("ONA submission is missing _uuid/_id/id/uuid")

    return str(value)


def get_ona_submission_cursor_id(submission: Mapping[str, Any]) -> int:
    value = submission.get("_id") or submission.get("id")

    if value is None:
        raise ImportError("ONA submission is missing numeric _id/id required for resumable import cursor")

    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ImportError("ONA submission _id/id must be numeric for resumable import cursor") from exc


def get_ona_originating_id(submission: Mapping[str, Any]) -> str:
    return f"ONA#{get_ona_submission_id(submission)}"


def build_individual_processor(
    program: Program,
    mapping_id: int | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    return build_import_processor(
        program=program,
        model=Individual,
        mapping_id=mapping_id,
        fields_to_uppercase=INDIVIDUAL_FIELDS_TO_UPPERCASE + TO_UPPERCASE_FIELDS,
        pre_processors=(flatten_ona_data, filter_ona_sys_fields, normalize_ona_field_names),
        post_processors=(),
        source=Batch.BatchSource.ONA,
    )


def build_household_processor(
    program: Program,
    mapping_id: int | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    return build_import_processor(
        program=program,
        model=Household,
        mapping_id=mapping_id,
        fields_to_uppercase=HOUSEHOLD_FIELDS_TO_UPPERCASE,
        pre_processors=(flatten_ona_data, filter_ona_sys_fields, normalize_ona_field_names),
        post_processors=(),
        source=Batch.BatchSource.ONA,
    )


def _validation_queryset(batch: Batch, config: Config) -> QuerySet[Household | Individual]:
    if config.get("master_detail"):
        return batch.household_set.filter(removed=False).prefetch_related("members")

    return batch.individual_set.filter(household__isnull=True, removed=False)
