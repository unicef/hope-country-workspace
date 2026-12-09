"""Sync of HOPE offices, beneficiary groups and programs, described as `hope-sync` mappings."""

from collections.abc import Mapping
from typing import Final, Literal

from constance import config as constance_config
from django.db.models import Model
from hope_flex_fields.models import DataChecker
from hope_sync import Endpoint, Field, ForeignKey, ManyToMany, Options, Record, Stats, SyncMapping, copy_fields

from country_workspace.contrib.hope.client import HopeClient
from country_workspace.contrib.hope.constants import (
    HOUSEHOLD_CHECKER_NAME,
    INDIVIDUAL_CHECKER_NAME,
    PEOPLE_CHECKER_NAME,
)
from country_workspace.models import BeneficiaryGroup, Country, Office, Program
from country_workspace.utils.sync_engine import make_engine

MODELS: Final[tuple[type[Model], ...]] = (Office, Program, BeneficiaryGroup)
"""List of models to synchronize."""

SOURCE: Final = "HOPE core"
DELTA_PARAM: Final = "updated_at_after"

OFFICE_FIELDS = "name", "slug", "code", "long_name", "active"
BENEFICIARY_GROUP_FIELDS = (
    "name",
    "group_label",
    "group_label_plural",
    "member_label",
    "member_label_plural",
    "master_detail",
)
PROGRAM_REQUIRED_FIELDS = "biometric_deduplication_enabled", "code", "name", "start_date", "status", "sector"

HOPE_ID = "hope_id"
BUSINESS_AREAS = "business-areas"
BENEFICIARY_GROUPS = "beneficiary-groups"
PROGRAMS = "programs"

LIMIT_TO_OFFICE: Final = "programs_limit_to_office"
"""Option holding an `Office`: only its programs are synced."""


def get_default_checkers() -> Mapping[str, DataChecker | None]:
    target_to_checker_name = {"hh": HOUSEHOLD_CHECKER_NAME, "ind": INDIVIDUAL_CHECKER_NAME, "ppl": PEOPLE_CHECKER_NAME}
    checker_by_name = {c.name: c for c in DataChecker.objects.filter(name__in=target_to_checker_name.values())}
    return {k: checker_by_name.get(v) for k, v in target_to_checker_name.items()}


def should_process_office(record: Record, options: Options | None = None) -> bool:
    return bool(record.get("active"))


def should_process_program(record: Record, options: Options | None = None) -> bool:
    office: Office | None = (options or {}).get(LIMIT_TO_OFFICE)
    return record.get("status") in [Program.ACTIVE, Program.DRAFT] and (
        not office or record["business_area_code"] == office.code
    )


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

    default_checkers = get_default_checkers()
    update_fields: list[str] = []

    program.household_checker = default_checkers.get("hh")
    program.individual_checker = (
        default_checkers.get("ind") if program.beneficiary_group.master_detail else default_checkers.get("ppl")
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


def _endpoint(path: str) -> Endpoint:
    return Endpoint(path, params={"format": "json"}, delta_param=DELTA_PARAM)


OFFICES_MAPPING: Final = SyncMapping(
    name="offices",
    model=Office,
    endpoint=_endpoint(BUSINESS_AREAS),
    reference_id=HOPE_ID,
    depends_on=("countries",),
    fields={
        **copy_fields(*OFFICE_FIELDS),
        "countries": ManyToMany(
            Country, source="countries", item_key="iso_code2", lookup="iso_code2", case_insensitive=True
        ),
    },
    should_process=should_process_office,
)

BENEFICIARY_GROUPS_MAPPING: Final = SyncMapping(
    name="beneficiary_groups",
    model=BeneficiaryGroup,
    endpoint=_endpoint(BENEFICIARY_GROUPS),
    reference_id=HOPE_ID,
    fields=copy_fields(*BENEFICIARY_GROUP_FIELDS),
)

PROGRAMS_MAPPING: Final = SyncMapping(
    name="programs",
    model=Program,
    endpoint=_endpoint(PROGRAMS),
    reference_id=HOPE_ID,
    depends_on=("offices", "beneficiary_groups"),
    fields={
        # inactive offices are not synced on purpose (see should_process_office), so their programs are skipped
        "country_office": ForeignKey(
            Office, source="business_area_code", lookup="code", required=True, on_missing="skip"
        ),
        "beneficiary_group": ForeignKey(BeneficiaryGroup, source="beneficiary_group", lookup=HOPE_ID, required=True),
        **{name: Field(required=True) for name in PROGRAM_REQUIRED_FIELDS},
    },
    should_process=should_process_program,
    post_process=post_process_program,
)


def sync_offices(delta_sync: bool = False) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(OFFICES_MAPPING, delta=delta_sync)


def sync_beneficiary_groups(delta_sync: bool = False) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(BENEFICIARY_GROUPS_MAPPING, delta=delta_sync)


def sync_programs(delta_sync: bool = False, programs_limit_to_office: Office | None = None) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(
        PROGRAMS_MAPPING, delta=delta_sync, options={LIMIT_TO_OFFICE: programs_limit_to_office}
    )
