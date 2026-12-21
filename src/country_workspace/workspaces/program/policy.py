from dataclasses import dataclass
from enum import StrEnum, auto
from typing import TYPE_CHECKING

from django.utils.translation import gettext as _
from strategy_field.utils import fqn  # type: ignore[import-untyped]

from country_workspace.models.jobs import pending_jobs
from country_workspace.models.rdp import NON_TERMINAL_RDP_STATUSES, Rdp

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from country_workspace.models import Program


class ChangeKind(StrEnum):
    COLUMNS = auto()
    DEFAULTS = auto()
    VALIDATION = auto()


@dataclass(frozen=True, slots=True)
class ConfigurationCheck:
    allowed: bool
    reason: str | None = None
    blocking_job_id: int | None = None


class ProgramConfigurationPolicy:
    def __init__(self, program: "Program") -> None:
        self.program = program

    def check(self, kinds: "AbstractSet[ChangeKind]") -> ConfigurationCheck:
        if self.program.cleanup_in_progress:
            return ConfigurationCheck(False, _("Program cleanup is in progress."))
        if kinds <= {ChangeKind.COLUMNS}:
            return ConfigurationCheck(True)

        validation = ChangeKind.VALIDATION in kinds
        actions = _blocking_actions(validation=validation)
        job_id = pending_jobs(self.program).filter(action__in=actions).values_list("pk", flat=True).first()
        if job_id is not None:
            return ConfigurationCheck(False, _("A conflicting background job is queued or running."), job_id)
        if validation and Rdp.objects.filter(program=self.program, status__in=NON_TERMINAL_RDP_STATUSES).exists():
            return ConfigurationCheck(False, _("The programme has an unfinished RDP."))
        return ConfigurationCheck(True)


def _blocking_actions(*, validation: bool) -> set[str]:
    # Importing the tasks at module level would load Workspace admin during registration.
    from country_workspace.contrib.aurora.import_processing import import_data as import_from_aurora
    from country_workspace.contrib.kobo.sync import import_data as import_from_kobo
    from country_workspace.contrib.ona.import_processing import import_data as import_from_ona
    from country_workspace.datasources.rdi import import_from_rdi
    from country_workspace.workspaces.admin.batch.reprocessing import reprocess_batch

    imports = {
        fqn(import_from_rdi),
        fqn(import_from_aurora),
        fqn(import_from_kobo),
        fqn(import_from_ona),
        fqn(reprocess_batch),
    }
    if not validation:
        return imports

    from country_workspace.rdp import create_rdp_core
    from country_workspace.workspaces.admin.batch.picture_import import import_pictures_for_batch
    from country_workspace.workspaces.admin.batch.reprocessing import apply_batch_transformers
    from country_workspace.workspaces.admin.cleaners.bulk_update import (
        import_household_updates,
        import_individual_updates,
    )
    from country_workspace.workspaces.admin.cleaners.calculate_checksum import calculate_checksum_impl
    from country_workspace.workspaces.admin.cleaners.concatenate import concatenate_field_impl
    from country_workspace.workspaces.admin.cleaners.mass_update import mass_update_impl
    from country_workspace.workspaces.admin.cleaners.name_parser import name_parser_impl
    from country_workspace.workspaces.admin.cleaners.regex import regex_update_impl
    from country_workspace.workspaces.admin.cleaners.validate import validate_queryset

    return imports | {
        fqn(validate_queryset),
        fqn(import_pictures_for_batch),
        fqn(import_household_updates),
        fqn(import_individual_updates),
        fqn(mass_update_impl),
        fqn(name_parser_impl),
        fqn(regex_update_impl),
        fqn(concatenate_field_impl),
        fqn(apply_batch_transformers),
        fqn(calculate_checksum_impl),
        fqn(create_rdp_core),
    }
