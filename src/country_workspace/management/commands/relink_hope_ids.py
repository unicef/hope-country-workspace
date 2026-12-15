"""Relink local records to HOPE records whose ids changed, matching them by a natural key.

Use it when ids changed in HOPE (e.g. after HOPE data was reloaded on a dev environment) and the sync fails with
duplicate key errors or would create duplicates. Afterwards, run `./manage.py sync` as usual.
"""

from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.core.management import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Model

from country_workspace.contrib.hope.client import HopeClient
from country_workspace.contrib.hope.sync.context_programs import BENEFICIARY_GROUPS, BUSINESS_AREAS, PROGRAMS
from country_workspace.models import Area, AreaType, BeneficiaryGroup, Country, Office, Program

type Lookup = Callable[[dict[str, Any]], dict[str, Any] | None]


@dataclass(frozen=True)
class Target:
    model: type[Model]
    path: str
    lookup: Lookup
    """Maps a HOPE record to filter kwargs that find the local record, or None when it cannot be matched."""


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
        client = HopeClient()
        # Dry run still writes, so later models are matched against relinked ones, then rolls everything back.
        with transaction.atomic():
            for name, target in TARGETS.items():
                if name in selected:
                    self.relink(client, name, target, dry_run=dry_run)
            transaction.set_rollback(dry_run)
        if dry_run:
            self.stdout.write("Dry run: nothing was saved.")

    def relink(self, client: HopeClient, name: str, target: Target, dry_run: bool) -> None:
        manager = target.model._default_manager
        known_ids = set(manager.values_list("hope_id", flat=True))
        relinked = conflicts = 0
        for record in client.get(target.path, params={"format": "json"}):
            hope_id = record.get("id")
            if not hope_id or hope_id in known_ids or not (lookup := target.lookup(record)):
                continue
            matches = list(manager.filter(**lookup)[:2])
            if not matches:
                continue
            if len(matches) > 1:
                conflicts += 1
                self.stderr.write(f"{name}: skipped {lookup}, more than one local record matches")
                continue
            instance = matches[0]
            self.stdout.write(f"{name}: {lookup} hope_id '{instance.hope_id}' -> '{hope_id}'")
            instance.hope_id = hope_id
            instance.save(update_fields=["hope_id"])
            known_ids.add(hope_id)
            relinked += 1
        action = "would relink" if dry_run else "relinked"
        self.stdout.write(f"{name}: {action} {relinked}, {conflicts} conflict(s)")
