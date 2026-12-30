"""Run the HOPE syncs in dependency order; shared by the `sync` command and the periodic task."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from hope_sync import Registry, Stats

from country_workspace.contrib.hope.client import HopeClient
from country_workspace.contrib.hope.sync.context_geo import AREA_TYPES, AREAS, COUNTRIES, SOURCE
from country_workspace.contrib.hope.sync.context_programs import (
    BENEFICIARY_GROUPS_MAPPING,
    OFFICES_MAPPING,
    PROGRAMS_MAPPING,
)
from country_workspace.utils.sync_engine import make_engine

logger = logging.getLogger(__name__)

HOPE_REGISTRY: Final = Registry(
    (COUNTRIES, OFFICES_MAPPING, BENEFICIARY_GROUPS_MAPPING, PROGRAMS_MAPPING, AREA_TYPES, AREAS)
)

PROGRAM_SYNCS: Final = (OFFICES_MAPPING.name, BENEFICIARY_GROUPS_MAPPING.name, PROGRAMS_MAPPING.name)
GEO_SYNCS: Final = (COUNTRIES.name, AREA_TYPES.name, AREAS.name)


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Outcome of one mapping: `stats` if it was synced, `error` if it failed, `blocked_by` if it was not run."""

    stats: Stats | None = None
    error: Exception | None = None
    blocked_by: tuple[str, ...] = ()


def run_hope_sync(names: Iterable[str] | None = None, *, delta_sync: bool = False) -> dict[str, SyncResult]:
    """Sync the named mappings (default: all) and everything they depend on, each once, dependencies first.

    A failure does not stop unrelated mappings and is returned, not raised. Mappings that depend on a failed one
    are not run: programs of an office that is not in HCW are left out without an error, so syncing programs after
    a failed office sync would move their checkpoint past records that were never saved.
    """
    engine = make_engine(HopeClient(), SOURCE)
    results: dict[str, SyncResult] = {}
    for mapping in HOPE_REGISTRY.ordered(names, with_dependencies=True):
        if blocked_by := tuple(name for name in mapping.depends_on if results[name].stats is None):
            logger.warning("HOPE %s not synced, because of: %s", mapping.name, ", ".join(blocked_by))
            results[mapping.name] = SyncResult(blocked_by=blocked_by)
            continue
        try:
            results[mapping.name] = SyncResult(stats=engine.run(mapping, delta=delta_sync))
        except Exception as e:
            logger.exception("HOPE %s sync failed", mapping.name)
            results[mapping.name] = SyncResult(error=e)
    return results
