import logging
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import Any, Final, NamedTuple

from django.db import transaction
from django.db.models import Count, F, Q, QuerySet, Value
from django.db.models.expressions import CombinedExpression
from django.db.models.fields.json import JSONField, KeyTextTransform, KeyTransform
from strategy_field.utils import fqn

from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.contrib.hope.collision import invalidate_identity_checks
from country_workspace.contrib.ona.import_processing import (
    build_household_processor as build_ona_household_processor,
    build_individual_processor as build_ona_individual_processor,
)
from country_workspace.contrib.aurora.import_processing import (
    build_household_processor as build_aurora_household_processor,
    build_individual_processor as build_aurora_individual_processor,
)
from country_workspace.contrib.kobo.sync import (
    build_household_processor as build_kobo_household_processor,
    build_individual_processor as build_kobo_individual_processor,
)
from country_workspace.datasources.rdi.processors import import_from_rdi, normalize_row_structure
from country_workspace.models import AsyncJob, Batch, Household, Individual, MappingImporter, Program
from country_workspace.models.household import RELATIONSHIP_NON_BENEFICIARY
from country_workspace.utils.fields import to_reference_key
from country_workspace.utils.import_flow import run_batch_postprocessing, build_import_processor
from country_workspace.utils.import_flow.collector_identity import compute_collector_hash
from country_workspace.utils.import_flow.structural_fields import enforce_locked_fields
from country_workspace.utils.import_flow.transformations import (
    apply_batch_transformers as apply_transformers_to_batch,
)
from country_workspace.workspaces.admin.cleaners.validate import create_validation_jobs


logger = logging.getLogger(__name__)

PRESERVED_FLEX_FIELDS: Final[dict[str, dict[type[Household | Individual], tuple[str, ...]]]] = {
    Batch.BatchSource.KOBO: {
        Household: (
            "household_id",
            HOUSEHOLD_ROLE_REF_FIELDS.primary_collector,
            HOUSEHOLD_ROLE_REF_FIELDS.alternate_collector,
        ),
    },
    Batch.BatchSource.ONA: {
        Household: (
            "household_id",
            HOUSEHOLD_ROLE_REF_FIELDS.primary_collector,
            HOUSEHOLD_ROLE_REF_FIELDS.alternate_collector,
        ),
    },
}


class ResolvedReprocessConfig(NamedTuple):
    household_transformer_id: int | None
    individual_transformer_id: int | None
    household_mapping_id: int | None
    individual_mapping_id: int | None
    household_mapping: MappingImporter | None
    individual_mapping: MappingImporter | None


def _preserve_flex_fields(
    records: QuerySet[Household | Individual],
    batch: Batch,
    model: type[Household | Individual],
) -> tuple[QuerySet[Household | Individual], dict[str, str] | None]:
    if not (fields := PRESERVED_FLEX_FIELDS.get(batch.source, {}).get(model, ())):
        return records, None
    preserved = {field: f"_preserved_flex_field_{i}" for i, field in enumerate(fields)}
    return records.annotate(
        **{attr: KeyTransform(field, "flex_fields") for field, attr in preserved.items()}
    ), preserved


def _get_batch_from_job(job: AsyncJob) -> tuple[int, Batch]:
    batch_id = job.config.get("batch_id")
    if not batch_id:
        raise ValueError("batch_id is required in job config")

    batch = Batch.objects.select_related("program", "country_office").filter(pk=batch_id).first()
    if not batch:
        logger.error("Batch %s not found", batch_id)
        raise Batch.DoesNotExist(f"Batch {batch_id} not found")
    return batch_id, batch


def _role_reference_pk(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _drop_invalid_role_refs(batch: Batch) -> None:
    """Drop role references that do not point at a member or an external collector.

    Reprocessing rebuilds household fields from raw data, so a mapped form answer such as
    ``alternate_collector="0"`` comes back as ``alternate_collector_id``. A reference that
    already points at a household member or a program-wide external collector is kept.
    """
    member_pks: dict[int, set[int]] = defaultdict(set)
    for household_id, pk in batch.individual_set.filter(removed=False, household_id__isnull=False).values_list(
        "household_id", "pk"
    ):
        member_pks[household_id].add(pk)
    external_pks = set(
        Individual.objects.filter(
            removed=False,
            household__isnull=True,
            batch__program_id=batch.program_id,
        ).values_list("pk", flat=True)
    )

    for household in batch.household_set.filter(removed=False).only("pk", "flex_fields").iterator():
        flex_fields = dict(household.flex_fields or {})
        valid_pks = member_pks.get(household.pk, set()) | external_pks
        removed_any = False
        for field_name in HOUSEHOLD_ROLE_REF_FIELDS:
            if field_name not in flex_fields:
                continue
            if _role_reference_pk(flex_fields[field_name]) not in valid_pks:
                flex_fields.pop(field_name)
                removed_any = True
        if removed_any:
            household.flex_fields = flex_fields
            household.save(update_fields=["flex_fields"])


def _sync_household_refs(batch: Batch) -> None:
    match batch.source:
        case Batch.BatchSource.KOBO:
            _sync_kobo_household_refs(batch)
        case Batch.BatchSource.ONA:
            _drop_invalid_role_refs(batch)
            _sync_kobo_household_refs(batch)
        case Batch.BatchSource.RDI:
            _sync_rdi_household_refs(batch)


def _apply_import_processor(
    record: Household | Individual,
    processor: Callable[[Any], dict[str, Any]],
    preserved: dict[str, str] | None = None,
) -> bool:
    if not record.raw_data:
        logger.warning("Record %s has no raw data, skipping import processor", record)
        return False

    flex_fields = processor(record.raw_data)
    if isinstance(record, Individual):
        # Mapping must not rewrite structural fields of external collectors
        # (frozen, shared program-wide) nor turn a member into a collector.
        flex_fields = enforce_locked_fields(record, record.flex_fields or {}, flex_fields)
    if preserved:
        flex_fields |= {
            field: value for field, attr in preserved.items() if (value := getattr(record, attr, None)) is not None
        }
    record.flex_fields = flex_fields
    record.last_checked = None
    record.errors = {}
    update_fields = ["flex_fields", "last_checked", "errors"]
    if isinstance(record, Individual) and flex_fields.get("relationship") == RELATIONSHIP_NON_BENEFICIARY:
        # Keep the dedup key in sync with the rebuilt identity fields.
        record.identity_hash = compute_collector_hash(flex_fields)
        update_fields.append("identity_hash")
    record.save(update_fields=update_fields)
    return True


def _clean_prefix(value: object) -> str | None:
    if isinstance(value, str) and (prefix := value.strip()):
        return prefix
    return None


def _people_prefix_from_import_job(batch: Batch) -> str | None:
    """Prefix passed with the original RDI import and kept on that job's config."""
    job = batch.jobs.filter(action=fqn(import_from_rdi)).order_by("pk").only("config").first()
    if job is None or not isinstance(job.config, dict):
        return None
    return _clean_prefix(job.config.get("people_prefix"))


def _people_prefix_for_job(job: AsyncJob, batch: Batch) -> str | None:
    """Prefix for this reprocess run: the value passed on the job, or the original import."""
    if isinstance(job.config, dict) and (prefix := _clean_prefix(job.config.get("people_prefix"))):
        return prefix
    return _people_prefix_from_import_job(batch)


def _strip_people_prefix(prefix: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def strip_prefix(data: dict[str, Any]) -> dict[str, Any]:
        cleaned, _name_column = normalize_row_structure(data, prefix)
        return dict(cleaned)

    return strip_prefix


def _build_processor(
    *,
    batch: Batch,
    program: Program,
    model: type[Household] | type[Individual],
    mapping_id: int | None,
    people_prefix: str | None = None,
) -> Callable[[Any], dict[str, Any]]:
    if batch.source == Batch.BatchSource.KOBO:
        builder = build_kobo_household_processor if model is Household else build_kobo_individual_processor
        return builder(program, mapping_id)

    if batch.source == Batch.BatchSource.AURORA:
        builder = build_aurora_household_processor if model is Household else build_aurora_individual_processor
        return builder(program, mapping_id)

    prefix = _clean_prefix(people_prefix)
    if model is Individual and prefix and batch.source == Batch.BatchSource.RDI and program.is_social_worker_program:
        return build_import_processor(
            program=program,
            model=model,
            mapping_id=mapping_id,
            source=batch.source,
            pre_processors=[_strip_people_prefix(prefix)],
        )

    if batch.source == Batch.BatchSource.ONA:
        builder = build_ona_household_processor if model is Household else build_ona_individual_processor
        return builder(program, mapping_id)

    return build_import_processor(
        program=program,
        model=model,
        mapping_id=mapping_id,
        source=batch.source,
    )


def _process_records(
    records: QuerySet[Household | Individual],
    processor: Callable[[Any], dict[str, Any]],
    preserved: dict[str, str] | None = None,
) -> int:
    return sum(int(_apply_import_processor(record, processor, preserved)) for record in records.iterator())


def _sync_rdi_household_refs(batch: Batch) -> None:
    individuals = (
        batch.individual_set.filter(removed=False)
        .annotate(_individual_id=KeyTextTransform("individual_id", "flex_fields"))
        .values_list("pk", "_individual_id")
    )
    pk_mapping = {ref: pk for pk, individual_id in individuals.iterator() if (ref := to_reference_key(individual_id))}

    fields = HOUSEHOLD_ROLE_REF_FIELDS
    households = (
        batch.household_set.filter(removed=False)
        .annotate(
            _hoh_ref=KeyTextTransform(fields.head_of_household, "flex_fields"),
            _primary_ref=KeyTextTransform(fields.primary_collector, "flex_fields"),
            _alternate_ref=KeyTextTransform(fields.alternate_collector, "flex_fields"),
        )
        .values_list("pk", "_hoh_ref", "_primary_ref", "_alternate_ref")
    )

    for pk, hoh_ref, primary_ref, alternate_ref in households.iterator():
        patch = {
            fields.head_of_household: pk_mapping.get(to_reference_key(hoh_ref)),
            fields.primary_collector: pk_mapping.get(to_reference_key(primary_ref)),
        }
        if alternate_ref := to_reference_key(alternate_ref):
            patch[fields.alternate_collector] = pk_mapping.get(alternate_ref)
        Household.objects.filter(pk=pk).update(
            flex_fields=CombinedExpression(
                F("flex_fields"),
                "||",
                Value(patch, output_field=JSONField()),
            )
        )


def _sync_kobo_household_refs(batch: Batch) -> None:
    members = (
        batch.individual_set.filter(
            removed=False,
            household__removed=False,
            household_id__isnull=False,
        )
        .annotate(
            _role=KeyTextTransform("role", "flex_fields"),
            _relationship=KeyTextTransform("relationship", "flex_fields"),
        )
        .values_list("household_id", "pk", "_role", "_relationship")
        .order_by("household_id", "pk")
    )

    fields = HOUSEHOLD_ROLE_REF_FIELDS
    patches: dict[int, dict[str, int]] = {}

    for household_id, pk, role, relationship in members.iterator():
        patch = patches.setdefault(household_id, {})

        if role == "PRIMARY" and fields.primary_collector not in patch:
            patch[fields.primary_collector] = pk
        if role == "ALTERNATE" and fields.alternate_collector not in patch:
            patch[fields.alternate_collector] = pk
        if relationship == "HEAD" and fields.head_of_household not in patch:
            patch[fields.head_of_household] = pk

    for household_id, patch in patches.items():
        Household.objects.filter(pk=household_id).update(
            flex_fields=CombinedExpression(
                F("flex_fields"),
                "||",
                Value(patch, output_field=JSONField()),
            )
        )


def _resolve_config_object[T](
    queryset: QuerySet[T],
    object_id: int | None,
    label: str,
) -> tuple[int | None, T | None]:
    if object_id is None:
        return None, None
    if obj := queryset.filter(pk=object_id).first():
        logger.info("Using %s: %s", label.lower(), obj)
        return object_id, obj
    raise ValueError(f"{label} {object_id} is not available for this batch")


def _resolve_reprocess_config(batch: Batch, config: dict[str, Any]) -> ResolvedReprocessConfig:
    program = batch.program

    household_transformer_id, _ = _resolve_config_object(
        batch.country_office.transformers.all(),
        config.get("household_transformer_id"),
        "Household transformer",
    )
    individual_transformer_id, _ = _resolve_config_object(
        batch.country_office.transformers.all(),
        config.get("individual_transformer_id"),
        "Individual transformer",
    )

    household_mapping_id, household_mapping = (
        _resolve_config_object(
            MappingImporter.objects.filter(
                office=batch.country_office,
                data_checker=program.household_checker,
            ),
            config.get("household_mapping_id"),
            "Household mapping",
        )
        if not program.is_social_worker_program and program.household_checker
        else (None, None)
    )

    individual_mapping_id, individual_mapping = (
        _resolve_config_object(
            MappingImporter.objects.filter(
                office=batch.country_office,
                data_checker=program.individual_checker,
            ),
            config.get("individual_mapping_id"),
            "Individual mapping",
        )
        if program.individual_checker
        else (None, None)
    )

    return ResolvedReprocessConfig(
        household_transformer_id=household_transformer_id,
        individual_transformer_id=individual_transformer_id,
        household_mapping_id=household_mapping_id,
        individual_mapping_id=individual_mapping_id,
        household_mapping=household_mapping,
        individual_mapping=individual_mapping,
    )


def _run_import_processors(  # noqa: PLR0913
    label: str,
    records: QuerySet[Household | Individual],
    count: int,
    mapping: MappingImporter | None,
    processor: Callable[[Any], dict[str, Any]],
    preserved: dict[str, str] | None = None,
) -> int:
    if count == 0:
        return 0
    logger.info(
        "Applying %s import processors to %d records (mapping: %s)",
        label,
        count,
        mapping.name if mapping else None,
    )
    processed = _process_records(records, processor, preserved)
    logger.info("Applied %s import processors to %d records", label, processed)
    return processed


def _active_records(
    records: QuerySet[Household | Individual],
) -> tuple[QuerySet[Household | Individual], int, int]:
    stats = records.aggregate(
        total=Count("pk"),
        active=Count("pk", filter=Q(removed=False)),
    )
    active = stats["active"] or 0
    total = stats["total"] or 0
    return records.filter(removed=False), active, total - active


def reprocess_batch(job: AsyncJob) -> dict[str, Any]:
    batch_id, batch = _get_batch_from_job(job)

    config = _resolve_reprocess_config(batch, job.config)
    is_master_detail = not batch.program.is_social_worker_program

    households, household_count, skipped_households = (
        _active_records(batch.household_set.all()) if is_master_detail else (batch.household_set.none(), 0, 0)
    )
    individuals, individual_count, skipped_individuals = _active_records(batch.individual_set.all())
    if skipped_households or skipped_individuals:
        logger.info(
            "Skipping %d household(s) and %d individual(s) already pushed to HOPE (removed=True) in batch %s",
            skipped_households,
            skipped_individuals,
            batch.name,
        )

    if is_master_detail and household_count:
        invalidate_identity_checks(Household, [batch_id])
    if individual_count:
        invalidate_identity_checks(Individual, [batch_id])

    build_processor = partial(
        _build_processor,
        batch=batch,
        program=batch.program,
        people_prefix=_people_prefix_for_job(job, batch),
    )

    household_records, household_preserved = _preserve_flex_fields(
        households.only("pk", "name", "raw_data"),
        batch,
        Household,
    )
    processed_households = (
        _run_import_processors(
            label="household",
            records=household_records,
            count=household_count,
            mapping=config.household_mapping,
            processor=build_processor(model=Household, mapping_id=config.household_mapping_id),
            preserved=household_preserved,
        )
        if is_master_detail and household_count
        else 0
    )
    processed_individuals = (
        _run_import_processors(
            label="individual",
            records=individuals.only("pk", "name", "raw_data", "flex_fields"),
            count=individual_count,
            mapping=config.individual_mapping,
            processor=build_processor(model=Individual, mapping_id=config.individual_mapping_id),
        )
        if individual_count
        else 0
    )

    run_batch_postprocessing(
        batch,
        household_transformer_id=config.household_transformer_id,
        individual_transformer_id=config.individual_transformer_id,
        sync_household_refs=_sync_household_refs,
    )

    if household_count > 0 and is_master_detail:
        create_validation_jobs(
            description=f"Validate records for batch {batch.pk}",
            owner=job.owner,
            program=batch.program,
            queryset=households.prefetch_related("members"),
            validation_scope="batch",
        )
    elif individual_count > 0:
        create_validation_jobs(
            description=f"Validate records for batch {batch.pk}",
            owner=job.owner,
            program=batch.program,
            queryset=individuals,
            validation_scope="batch",
        )

    response = {
        "batch_id": batch_id,
        "batch_name": batch.name,
        "individuals": individual_count,
        "skipped_individuals": skipped_individuals,
        "mapped_individuals": processed_individuals,
    }

    if is_master_detail:
        response.update(
            {
                "households": household_count,
                "skipped_households": skipped_households,
                "mapped_households": processed_households,
            }
        )

    logger.info("Batch reprocessing initiated: %s", response)
    return response


@transaction.atomic
def apply_batch_transformers(job: AsyncJob) -> dict[str, Any]:
    batch_id, batch = _get_batch_from_job(job)

    household_transformer_id, _ = _resolve_config_object(
        batch.country_office.transformers.all(),
        job.config.get("household_transformer_id"),
        "Household transformer",
    )
    individual_transformer_id, _ = _resolve_config_object(
        batch.country_office.transformers.all(),
        job.config.get("individual_transformer_id"),
        "Individual transformer",
    )
    if not household_transformer_id and not individual_transformer_id:
        raise ValueError("At least one transformer id is required in job config")

    if household_transformer_id and not batch.program.is_social_worker_program:
        invalidate_identity_checks(Household, [batch_id])
    if individual_transformer_id:
        invalidate_identity_checks(Individual, [batch_id])

    transformer_result = apply_transformers_to_batch(
        batch,
        household_transformer_id=household_transformer_id,
        individual_transformer_id=individual_transformer_id,
    )

    response = {
        "batch_id": batch_id,
        "batch_name": batch.name,
        "transformed_individuals": transformer_result.get("transformed_individuals", 0),
    }
    if not batch.program.is_social_worker_program:
        response["transformed_households"] = transformer_result.get("transformed_households", 0)

    logger.info("Batch transformer apply finished: %s", response)
    return response
