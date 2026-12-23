from dataclasses import dataclass
from enum import StrEnum, auto
from typing import TYPE_CHECKING, cast

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from country_workspace.models import Program, UserRole
from country_workspace.models.jobs import pending_jobs
from country_workspace.models.rdp import NON_TERMINAL_RDP_STATUSES, Rdp
from country_workspace.workspaces.permissions import can_change_country_program

if TYPE_CHECKING:
    from collections.abc import Collection
    from collections.abc import Set as AbstractSet

    from django.http import HttpRequest

    from country_workspace.models import Office, User


def has_active_role(user: "User", obj: "Program | Office", permission: str) -> bool:
    """TenantBackend can include expired roles while another role keeps the office accessible."""
    if user.is_superuser:
        return True
    app, codename = permission.split(".")
    roles = UserRole.objects.filter(user=user).filter(Q(expires=None) | Q(expires__gt=timezone.localdate()))
    if isinstance(obj, Program):
        roles = roles.filter(Q(program=None) | Q(program=obj), country_office=obj.country_office)
    else:
        roles = roles.filter(country_office=obj)
    return roles.filter(group__permissions__content_type__app_label=app, group__permissions__codename=codename).exists()


def can_configure_program(request: "HttpRequest", obj: Program | None, **kwargs: object) -> bool:
    return can_change_country_program(request, obj) and (
        obj is None or has_active_role(cast("User", request.user), obj, "workspaces.change_countryprogram")
    )


def can_view_blocking_job(user: "User", program: Program) -> bool:
    return any(
        user.has_perm(permission, program) and has_active_role(user, program, permission)
        for permission in ("workspaces.view_countryasyncjob", "workspaces.change_countryasyncjob")
    )


class ChangeKind(StrEnum):
    COLUMNS = auto()
    FIELD_SETTINGS = auto()
    VALIDATION = auto()


def settings_change_kinds(fields: "Collection[str]") -> set[ChangeKind]:
    kinds = set()
    if {"household_checker", "individual_checker", "beneficiary_validator"}.intersection(fields):
        kinds.add(ChangeKind.VALIDATION)
    if "alien_validation_enabled" in fields:
        kinds.add(ChangeKind.FIELD_SETTINGS)
    return kinds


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

        job_id = pending_jobs(self.program).values_list("pk", flat=True).first()
        if job_id is not None:
            return ConfigurationCheck(False, _("A conflicting background job is queued or running."), job_id)
        if (
            ChangeKind.VALIDATION in kinds
            and Rdp.objects.filter(program=self.program, status__in=NON_TERMINAL_RDP_STATUSES).exists()
        ):
            return ConfigurationCheck(False, _("The programme has an unfinished RDP."))
        return ConfigurationCheck(True)
