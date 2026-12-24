from collections.abc import Callable
from typing import Any, Final, Mapping, Literal

from constance import config as constance_config
from constance.utils import get_values_for_keys
from django.db.models import Model, Q
from hope_flex_fields.models import DataChecker

from country_workspace.admin.sync import Stats
from country_workspace.contrib.hope.constants import CHECKER_DEFAULTS
from country_workspace.contrib.hope.sync.base import (
    HopeSyncError,
    SyncConfig,
    SkipRecordError,
    ParamDateName,
    sync_entity,
    build_endpoint,
)
from country_workspace.models import Batch, BeneficiaryGroup, Country, Office, Program, Rdi, Rdp

MODELS: Final[tuple[type[Model], ...]] = (Office, Program, BeneficiaryGroup)
"""List of models to synchronize."""

OFFICE_FIELDS = "name", "slug", "code", "long_name", "active"
BENEFICIARY_GROUP_FIELDS = (
    "name",
    "group_label",
    "group_label_plural",
    "member_label",
    "member_label_plural",
)

HOPE_ID = "hope_id"
BUSINESS_AREAS = "business-areas"
BENEFICIARY_GROUPS = "beneficiary-groups"
PROGRAMS = "programs"


def get_default_checkers(*, validate_for: tuple[str, ...] = ()) -> Mapping[str, DataChecker | None]:
    """Only a zero setting selects the built-in checker by name."""
    pks = get_values_for_keys([key for key, _ in CHECKER_DEFAULTS.values()])
    names = [name for key, name in CHECKER_DEFAULTS.values() if not pks[key]]
    checkers = DataChecker.objects.filter(Q(pk__in=pks.values()) | Q(name__in=names))
    by_pk = {checker.pk: checker for checker in checkers}
    by_name = {checker.name: checker for checker in checkers}
    result = {}
    for scope, (key, name) in CHECKER_DEFAULTS.items():
        pk = pks[key]
        checker = by_pk.get(pk) if pk else by_name.get(name)
        if pk and checker is None and scope in validate_for:
            raise HopeSyncError(f"DataChecker #{pk} configured in {key} does not exist.")
        result[scope] = checker
    return result


def get_field_extractor(fields: tuple[str, ...]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def field_extractor(record: dict[str, Any]) -> dict[str, Any]:
        return {field: record.get(field) for field in fields}

    return field_extractor


def should_process_office(record: dict[str, Any]) -> bool:
    return bool(record.get("active"))


def make_office_countries_m2m_hook() -> Callable[[Office, dict[str, Any]], None]:
    by_iso2 = {iso2.upper(): pk for iso2, pk in Country.objects.values_list("iso_code2", "pk")}

    def m2m_hook(office: Office, record: dict[str, Any]) -> None:
        if "countries" not in record:
            return

        if not (raw := record.get("countries") or []):
            office.countries.clear()
            return

        pks = {by_iso2.get((item.get("iso_code2") or "").upper()) for item in raw if isinstance(item, dict)}
        office.countries.set(pk for pk in pks if pk)

    return m2m_hook


def sync_offices(delta_sync: bool = False) -> Stats:
    return sync_entity(
        SyncConfig[Office](
            model=Office,
            reference_id=HOPE_ID,
            endpoint=build_endpoint(BUSINESS_AREAS, Office, ParamDateName.UPDATED, delta_sync),
            prepare_defaults=get_field_extractor(OFFICE_FIELDS),
            should_process=should_process_office,
            m2m_hook=make_office_countries_m2m_hook(),
            delta_sync=delta_sync,
        )
    )


def sync_beneficiary_groups(delta_sync: bool = False) -> Stats:
    return sync_entity(
        SyncConfig[BeneficiaryGroup](
            model=BeneficiaryGroup,
            reference_id=HOPE_ID,
            endpoint=build_endpoint(BENEFICIARY_GROUPS, BeneficiaryGroup, ParamDateName.UPDATED, delta_sync),
            prepare_defaults=get_field_extractor(BENEFICIARY_GROUP_FIELDS),
            delta_sync=delta_sync,
        )
    )


def get_should_process_program(programs_limit_to_office: Office | None) -> Callable[[dict[str, Any]], bool]:
    def should_process_program(record: dict[str, Any]) -> bool:
        return record.get("status") in [Program.ACTIVE, Program.DRAFT] and (
            not programs_limit_to_office or record["business_area_code"] == programs_limit_to_office.code
        )

    return should_process_program


def prepare_program_defaults(record: dict[str, Any]) -> dict[str, Any] | None:
    try:
        office = Office.objects.get(code=record["business_area_code"])
    except Office.DoesNotExist as e:
        raise SkipRecordError("Office not found") from e

    try:
        bg = BeneficiaryGroup.objects.get(hope_id=record["beneficiary_group"])
    except BeneficiaryGroup.DoesNotExist as e:
        raise SkipRecordError("Beneficiary group not found") from e

    is_social_worker_program = record.get("is_social_worker_program")
    if not isinstance(is_social_worker_program, bool):
        raise HopeSyncError("Missing or invalid is_social_worker_program value")

    program = (
        Program.objects.select_for_update()
        .filter(hope_id=record["id"])
        .exclude(is_social_worker_program=is_social_worker_program)
        .first()
    )
    if program is not None and (
        program.cleanup_in_progress
        or Batch.objects.filter(program=program).exists()
        or Rdp.objects.filter(program=program).exists()
        or Rdi.objects.filter(program=program).exists()
        or program.jobs.exclude(action="country_workspace.tasks.clean_program_data").exists()
    ):
        raise HopeSyncError(
            f"Program type mismatch: CW is_social_worker_program={program.is_social_worker_program}, "
            f"HOPE is_social_worker_program={is_social_worker_program}. "
            "Program has existing data, non-cleanup jobs or cleanup in progress."
        )

    defaults: dict[str, Any] = {
        "beneficiary_group": bg,
        "biometric_deduplication_enabled": record["biometric_deduplication_enabled"],
        "code": record["code"],
        "country_office": office,
        "is_social_worker_program": is_social_worker_program,
        "name": record["name"],
        "start_date": record["start_date"],
        "status": record["status"],
        "sector": record["sector"],
    }
    if program is not None:
        defaults.update(household_checker=None, individual_checker=None)

    return defaults


def get_default_ignored_fields(entity_type: Literal["ind", "hh"]) -> str | None:
    """Collect ignored fields from all sources for given entity type (hh or ind).

    Args:
        entity_type: Either "hh" for household or "ind" for individual.

    Returns:
        Newline-separated string of field names, or None if no fields configured.

    """
    settings = [
        f"KOBO_{entity_type.upper()}_FIELDS_TO_IGNORE",
        f"AURORA_{entity_type.upper()}_FIELDS_TO_IGNORE",
        f"XLS_{entity_type.upper()}_FIELDS_TO_IGNORE",
    ]

    fields: set[str] = set()
    for setting in settings:
        value = getattr(constance_config, setting, "")
        if value:
            fields.update(f.strip() for f in value.split(",") if f.strip())

    return "\n".join(sorted(fields)) if fields else None


def post_process_program(program: Program, created: bool) -> None:
    if not created:
        return

    default_checkers = get_default_checkers(
        validate_for=("ppl",) if program.is_social_worker_program else ("hh", "ind")
    )
    update_fields: list[str] = []

    program.household_checker = None if program.is_social_worker_program else default_checkers.get("hh")
    program.individual_checker = (
        default_checkers.get("ppl") if program.is_social_worker_program else default_checkers.get("ind")
    )
    if program.household_checker or program.individual_checker:
        update_fields.extend(["household_checker", "individual_checker"])

    hh_ignored = get_default_ignored_fields("hh")
    if hh_ignored:
        program.hh_alien_columns_to_ignore = hh_ignored
        update_fields.append("hh_alien_columns_to_ignore")

    ind_ignored = get_default_ignored_fields("ind")
    if ind_ignored:
        program.ind_alien_columns_to_ignore = ind_ignored
        update_fields.append("ind_alien_columns_to_ignore")

    if update_fields:
        program.save(update_fields=update_fields)


def sync_programs(delta_sync: bool = False, programs_limit_to_office: Office | None = None) -> Stats:
    return sync_entity(
        SyncConfig[Program](
            model=Program,
            reference_id=HOPE_ID,
            endpoint=build_endpoint(PROGRAMS, Program, ParamDateName.UPDATED, delta_sync),
            prepare_defaults=prepare_program_defaults,
            should_process=get_should_process_program(programs_limit_to_office),
            post_process=post_process_program,
            delta_sync=delta_sync,
        )
    )
