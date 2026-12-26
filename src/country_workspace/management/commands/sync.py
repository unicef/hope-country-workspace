import logging
from argparse import ArgumentParser
from typing import Any
from django.core.management import BaseCommand
from hope_sync import log_to

from country_workspace.contrib.hope.sync.runner import GEO_SYNCS, PROGRAM_SYNCS, run_hope_sync
from country_workspace.models import SyncLog

logger = logging.getLogger(__name__)


ONLY_CONTEXT_PROGRAMS = "only_context_programs"
ONLY_CONTEXT_GEO = "only_context_geo"
ONLY_FLEX_FIELDS = "only_flex_fields"


def run_flex_fields_sync() -> dict[str, int]:
    return {"refreshed": SyncLog.objects.refresh()}


class Command(BaseCommand):
    requires_migrations_checks = False
    requires_system_checks = []

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--no-input",
            action="store_true",
            dest="no_input",
            default=False,
            help="Do not ask confirmation",
        )
        parser.add_argument(
            "--only-context-programs",
            action="store_true",
            dest=ONLY_CONTEXT_PROGRAMS,
            default=False,
            help="Only sync context programs, and the countries that offices need",
        )
        parser.add_argument(
            "--only-context-geo",
            action="store_true",
            dest=ONLY_CONTEXT_GEO,
            default=False,
            help="Only sync context geo",
        )
        parser.add_argument(
            "--only-flex-fields",
            action="store_true",
            dest=ONLY_FLEX_FIELDS,
            default=False,
            help="Only refresh HOPE flex field lookups",
        )
        parser.add_argument(
            "--delta",
            action="store_true",
            dest="delta_sync",
            default=False,
            help="Use delta sync (fetch only records updated since the last sync) for programs and geo data",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        delta_sync: bool = options.get("delta_sync", False)
        with log_to(self.stdout, "root"):  # all logs, not only the hope_sync library's
            only_programs = options.get(ONLY_CONTEXT_PROGRAMS)
            only_geo = options.get(ONLY_CONTEXT_GEO)
            only_flex_fields = options.get(ONLY_FLEX_FIELDS)
            run_all = not (only_programs or only_geo or only_flex_fields)
            names: list[str] = []
            if run_all or only_programs:
                names.extend(PROGRAM_SYNCS)
            if run_all or only_geo:
                names.extend(GEO_SYNCS)
            if names:
                results = run_hope_sync(names, delta_sync=delta_sync)
                # the other errors are already logged
                if error := next((r.error for r in results.values() if r.error), None):
                    raise error
            if run_all or only_flex_fields:
                run_flex_fields_sync()
