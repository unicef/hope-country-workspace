"""Relink local records to HOPE records whose ids changed, matching them by a natural key.

Use it when ids changed in HOPE (e.g. after HOPE data was reloaded on a dev environment) and the sync fails with
duplicate key errors or would create duplicates. Afterwards, run `./manage.py sync` as usual.
"""

from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from django.core.management import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Model

from country_workspace.contrib.hope.client import HopeClient
from country_workspace.contrib.hope.sync.context_programs import (
    BENEFICIARY_GROUPS,
    BUSINESS_AREAS,
    PROGRAMS,
    program_type_change_blocked,
)
from country_workspace.models import Area, AreaType, BeneficiaryGroup, Country, Office, Program

type Lookup = Callable[[dict[str, Any]], dict[str, Any] | None]
type Check = Callable[[Any, dict[str, Any], "RelinkContext"], str | None]

PARAMS: dict[str, Any] = {"format": "json", "ordering": "id"}
"""Stable ordering: default orderings (e.g. by name) are not unique and can skip records across pages."""


class RelinkContext:
    """HOPE data shared between targets, fetched on first use."""

    def __init__(self, client: HopeClient) -> None:
        self.client = client

    @cached_property
    def business_area_ids(self) -> dict[str, str]:
        """HOPE business area id by code."""
        return {r["code"]: r["id"] for r in self.client.get(BUSINESS_AREAS, params=PARAMS) if r.get("code")}


@dataclass(frozen=True)
class Target:
    model: type[Model]
    path: str
    lookup: Lookup
    """Maps a HOPE record to filter kwargs that find the local record, or None when it cannot be matched."""
    unique_key: bool = True
    """False if the lookup key is not unique locally, so duplicates are looked for even for already linked records."""
    check: Check | None = None
    """Returns a conflict reason if the matched local record must not take the HOPE record's id."""


class RelinkConflictError(Exception):
    pass


def check_program_office(program: Program, record: dict[str, Any], context: RelinkContext) -> str | None:
    """Conflict unless the programme's office is linked to the HOPE business area that now has this code.

    Otherwise the code belongs to another business area in HOPE (e.g. an office conflict), or offices were not
    relinked yet, and the programme could be linked to a programme of another office.
    """
    code = record.get("business_area_code")
    business_area_id = context.business_area_ids.get(code or "")
    if program.country_office.hope_id != business_area_id:
        return (
            f"office '{code}' (hope_id '{program.country_office.hope_id}') is not linked to the HOPE business area "
            f"with this code ('{business_area_id}'); relink offices first or resolve the office conflict"
        )
    return None


def check_program(program: Program, record: dict[str, Any], context: RelinkContext) -> str | None:
    return check_program_office(program, record, context) or check_program_type(program, record)


def check_program_type(program: Program, record: dict[str, Any]) -> str | None:
    is_social_worker_program = record.get("is_social_worker_program")
    if not isinstance(is_social_worker_program, bool):
        return "missing or invalid is_social_worker_program in HOPE"
    if program.is_social_worker_program != is_social_worker_program and program_type_change_blocked(program):
        return (
            f"programme type differs (CW is_social_worker_program={program.is_social_worker_program}, "
            f"HOPE {is_social_worker_program}) and the programme has data, jobs or cleanup in progress"
        )
    return None


def _if_all(**lookup: Any) -> dict[str, Any] | None:
    return lookup if all(v not in (None, "") for v in lookup.values()) else None


# Order matters: area types are matched through their country's (already relinked) hope_id.
TARGETS: dict[str, Target] = {
    "offices": Target(Office, BUSINESS_AREAS, lambda r: _if_all(code=r.get("code"))),
    "beneficiary_groups": Target(BeneficiaryGroup, BENEFICIARY_GROUPS, lambda r: _if_all(name=r.get("name"))),
    "programs": Target(
        Program,
        PROGRAMS,
        lambda r: _if_all(country_office__code=r.get("business_area_code"), code=r.get("code")),
        unique_key=False,
        check=check_program,
    ),
    "countries": Target(Country, "lookups/country", lambda r: _if_all(iso_code2=r.get("iso_code2"))),
    "area_types": Target(
        AreaType,
        "areatypes",
        lambda r: _if_all(country__hope_id=r.get("country"), area_level=r.get("area_level", 1), name=r.get("name")),
    ),
    "areas": Target(Area, "areas", lambda r: _if_all(p_code=r.get("p_code"))),
}


class Command(BaseCommand):
    help = "Update hope_id of local records from HOPE, matching records by a natural key (code, name, ...)."
    requires_migrations_checks = False
    requires_system_checks = []

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "models",
            nargs="*",
            help=f"Models to relink, in this order: {', '.join(TARGETS)}. Default: all.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            dest="dry_run",
            default=False,
            help="Report what would change, then roll everything back",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if unknown := set(options["models"]) - set(TARGETS):
            raise CommandError(f"Unknown model(s): {', '.join(sorted(unknown))}. Choose from: {', '.join(TARGETS)}")
        selected = options["models"] or list(TARGETS)
        dry_run: bool = options["dry_run"]
        context = RelinkContext(HopeClient())
        # Dry run still writes, so later models are matched against relinked ones, then rolls everything back.
        with transaction.atomic():
            for name, target in TARGETS.items():
                if name in selected:
                    self.relink(context, name, target, dry_run=dry_run)
            transaction.set_rollback(dry_run)
        if dry_run:
            self.stdout.write("Dry run: nothing was saved.")

    def relink(self, context: RelinkContext, name: str, target: Target, dry_run: bool) -> None:
        manager = target.model._default_manager
        records = list(context.client.get(target.path, params=PARAMS))
        hope_ids = {hope_id for record in records if (hope_id := record.get("id"))}
        known_ids = set(manager.values_list("hope_id", flat=True))
        relinked = conflicts = 0
        for record in records:
            hope_id = record.get("id")
            if not hope_id or not (lookup := target.lookup(record)):
                continue
            if hope_id in known_ids and target.unique_key:
                continue
            try:
                instance = self.find_instance(manager, lookup, hope_id, hope_ids, known_ids, target, record, context)
            except RelinkConflictError as e:
                conflicts += 1
                self.stderr.write(f"{name}: skipped {lookup} -> '{hope_id}': {e}")
                continue
            if instance is None:
                continue
            self.stdout.write(f"{name}: {lookup} hope_id '{instance.hope_id}' -> '{hope_id}'")
            instance.hope_id = hope_id
            instance.save(update_fields=["hope_id"])
            known_ids.add(hope_id)
            relinked += 1
        action = "would relink" if dry_run else "relinked"
        self.stdout.write(f"{name}: {action} {relinked}, {conflicts} conflict(s)")

    @staticmethod
    def find_instance(  # noqa: PLR0913
        manager: Any,
        lookup: dict[str, Any],
        hope_id: str,
        hope_ids: set[str],
        known_ids: set[str],
        target: Target,
        record: dict[str, Any],
        context: RelinkContext,
    ) -> Any:
        """Return the local record to relink, None if there is nothing to do, or raise RelinkConflictError."""
        matches = list(manager.filter(**lookup))
        if len(matches) > 1:
            ids = ", ".join(sorted(str(m.hope_id) for m in matches))
            raise RelinkConflictError(f"more than one local record matches (hope_ids: {ids})")
        if not matches:
            return None
        instance = matches[0]
        if instance.hope_id == hope_id:
            return None
        if hope_id in known_ids:
            raise RelinkConflictError(f"hope_id '{hope_id}' already belongs to another local record")
        if instance.hope_id in hope_ids:
            raise RelinkConflictError(f"current hope_id '{instance.hope_id}' still exists in HOPE")
        if target.check and (reason := target.check(instance, record, context)):
            raise RelinkConflictError(reason)
        return instance
