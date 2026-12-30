import re
from itertools import count
from typing import TYPE_CHECKING, cast

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils.translation import gettext as _

from country_workspace.models import MappingImporter
from country_workspace.utils.import_flow.account_columns import expand_account_columns
from country_workspace.utils.json import json_checksum

from ..policy import has_active_role
from .constants import SCOPES

if TYPE_CHECKING:
    from country_workspace.models import Program, User
    from country_workspace.models.program import BeneficiaryScope

    from .changes import BeneficiaryChanges, ProgramConfigurationChanges


def can_access_mappings(user: "User", program: "Program", action: str) -> bool:
    permission = f"country_workspace.{action}_mappingimporter"
    return user.has_perm(permission) and has_active_role(user, program.country_office, permission)


def mapping_checksum(mapping: MappingImporter) -> str:
    return json_checksum(
        (mapping.pk, mapping.office_id, mapping.data_checker_id, mapping.name, mapping.description, mapping.rules)
    )


def _sources(change: "BeneficiaryChanges") -> dict[int, set[str]]:
    sources = {change.checker.pk: change.removed_from_base}
    if change.current:
        sources[change.current.pk] = change.removed_fields
    return sources


def _missing_rules(mapping: MappingImporter, removed: set[str]) -> list[str]:
    if not removed:
        return []
    try:
        rules = mapping.rules_as_dict
    except ValueError:
        return []

    missing = []
    pending = set(rules)
    for source, target in rules.items():
        pending.remove(source)
        if target in pending:  # A later rule renames this column before account expansion.
            continue
        try:
            # Use a non-empty value because import skips empty account columns.
            columns = expand_account_columns({target: True})
        except ValueError:
            continue
        if not removed.isdisjoint(columns):
            missing.append(f"{source}={target}")
    return missing


def review_mappings(
    program: "Program", changes: "ProgramConfigurationChanges", user: "User"
) -> dict["BeneficiaryScope", list[tuple[str, MappingImporter, list[str]]]]:
    affected = {
        scope: change
        for scope, change in changes.beneficiaries.items()
        if change.action == "copy" or change.removed_fields
    }
    if not affected or not can_access_mappings(user, program, "view"):
        return {}
    result: dict[BeneficiaryScope, list[tuple[str, MappingImporter, list[str]]]] = {}
    for scope, change in affected.items():
        sources = _sources(change)
        for mapping in program.country_office.mapping_importers.filter(data_checker_id__in=sources).order_by("name"):
            missing = _missing_rules(mapping, sources[mapping.data_checker_id])
            if change.action == "copy" or missing:
                result.setdefault(scope, []).append((f"{scope}:{mapping.pk}", mapping, missing))
    return result


def _copy_name(name: str, used: set[str]) -> str:
    stem = re.sub(r" \(\d+\)$", "", name)
    limit = cast("int", MappingImporter._meta.get_field("name").max_length)
    suffixes = count(2)
    while True:
        suffix = f" ({next(suffixes)})"
        candidate = stem[: limit - len(suffix)] + suffix
        if candidate not in used:
            used.add(candidate)
            return candidate


def selected_mappings(
    program: "Program", changes: "ProgramConfigurationChanges", selected: dict[str, str], user: "User | None"
) -> list[tuple["BeneficiaryScope", MappingImporter]]:
    if not selected:
        return []
    stale = ValidationError(_("Mapping importers changed. Review the configuration again."), code="review_changed")
    if not user or not can_access_mappings(user, program, "view") or not can_access_mappings(user, program, "add"):
        raise stale
    ids = [int(pk) for key in selected if (pk := key.partition(":")[2]).isdecimal()]
    rows = program.country_office.mapping_importers.select_for_update().filter(pk__in=ids).order_by("pk")
    available = {
        f"{scope}:{mapping.pk}": (scope, mapping)
        for mapping in rows
        for scope, change in changes.beneficiaries.items()
        if change.action == "copy" and mapping.data_checker_id in _sources(change)
    }
    if any(key not in available or mapping_checksum(available[key][1]) != digest for key, digest in selected.items()):
        raise stale
    return [available[key] for key in selected]


def copy_mappings(
    program: "Program", selected: list[tuple["BeneficiaryScope", MappingImporter]], user: "User | None"
) -> None:
    if not selected:
        return
    used = set(program.country_office.mapping_importers.values_list("name", flat=True))
    for scope, mapping in selected:
        try:
            MappingImporter.objects.create(
                office=program.country_office,
                data_checker=program.get_checker_for(SCOPES[scope]),
                name=_copy_name(mapping.name, used),
                description=mapping.description,
                rules=mapping.rules,
                created_by=user,
            )
        except IntegrityError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != "23505":
                raise
            raise ValidationError(
                _("A mapping name was taken. Review the configuration again."), code="review_changed"
            ) from exc
