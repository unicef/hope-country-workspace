from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.choices import flatten_choices
from django.utils.translation import gettext as _
from hope_flex_fields.attributes.default import DefaultAttributeHandler  # type: ignore[import-untyped]
from hope_flex_fields.exceptions import FlexFieldCreationError  # type: ignore[import-untyped]

from country_workspace.models import Batch
from country_workspace.utils.import_flow.records import get_source_ignored_fields, split_ignored_fields
from country_workspace.validators.registry import beneficiary_validator_registry

from .changes import GROUPS
from .draft import SCOPES, alien_fields, field_attributes
from .mappings import can_access_mappings, mapping_checksum, review_mappings
from .save import name_targets, suggested_names

if TYPE_CHECKING:
    from country_workspace.models import Program, User
    from country_workspace.models.program import BeneficiaryScope

    from .changes import BeneficiaryChanges, ProgramConfigurationChanges
    from .draft import ProgramConfigurationDraft


type Rows = list[tuple[str, Any, Any]]


def _defaults(change: "BeneficiaryChanges", original: dict[str, Any]) -> tuple[Rows, list[str]]:
    rows, warnings = [], []
    for name in sorted(change.set_defaults.keys() | change.clear_defaults | change.default_fields.keys()):
        before = original.get(name)
        after = None if name in change.clear_defaults else change.set_defaults.get(name, before)
        field = change.default_fields.get(name)
        if field and after is not None:
            if field.fieldset.name in GROUPS:
                warnings.append(_("%(name)s can create an incomplete document or account.") % {"name": name})
            definition = field.definition
            if (
                issubclass(definition.field_type, forms.ChoiceField)
                and isinstance(definition.attributes_strategy, DefaultAttributeHandler)
                and "choices" in field.get_merged_attrs()
            ):
                try:
                    choice = field.get_field(required=False)
                    choice.clean(after)
                    if not isinstance(after, list):
                        label = dict(flatten_choices(choice.choices)).get(choice.prepare_value(after))
                        if label is not None:
                            after = f"{after} ({label})"
                except (ValidationError, FlexFieldCreationError):
                    warnings.append(_("Check the existing default for %(name)s.") % {"name": name})
        if name in change.set_defaults or name in change.clear_defaults:
            rows.append((_("Default for %(name)s") % {"name": name}, before, after))
    return rows, warnings


def _section(program: "Program", scope: "BeneficiaryScope", change: "BeneficiaryChanges") -> dict[str, Any]:
    model = SCOPES[scope]
    rows, warnings = _defaults(change, program.get_default_fields_for(model))
    if change.columns is not None:
        old = program.get_columns_for(model)
        rows.append((_("Columns"), ", ".join(old), ", ".join(change.columns)))
        dropped = [c for c in old if c.removeprefix("flex_fields__") in change.removed_fields]
        if dropped:
            warnings.append(_("Columns removed with their fields: %(names)s") % {"names": ", ".join(dropped)})
    if cleared := change.clear_defaults & change.removed_fields:
        warnings.append(_("Defaults removed with their fields: %(names)s") % {"names": ", ".join(sorted(cleared))})
    if change.alien_fields is not None:
        previous = alien_fields(program, scope)
        rows.append((_("Alien Fields to Ignore"), ", ".join(previous), ", ".join(change.alien_fields)))
        names = split_ignored_fields("\n".join(previous + change.alien_fields))
        for source in Batch.BatchSource:
            if overlap := names & get_source_ignored_fields(model, source):
                warnings.append(
                    _("%(source)s imports also ignore %(names)s via Constance.")
                    % {"source": source.label, "names": ", ".join(sorted(overlap))}
                )
    if change.ignored:
        warnings.append(_("Ignored DataChecker fields: %(names)s") % {"names": ", ".join(sorted(change.ignored))})
    rows.extend(_field_rows(change))
    return {"rows": rows, "warnings": warnings, "change": change, "removed": sorted(change.removed_fields)}


def _field_rows(change: "BeneficiaryChanges") -> Rows:
    rows: Rows = []
    for item in change.fieldsets:
        if item.action in {"reuse", "remove"}:
            prefix = item.member.prefix or _("No prefix")
            before, after = (prefix, None) if item.action == "remove" else (None, prefix)
            rows.append((item.member.fieldset.name, before, after))
        for name, edit in item.fields.items():
            source = item.source_fields if change.current == change.checker else change.previous_fields
            previous = dict(field_attributes(source[name])) if name in source else {}
            for key, value in edit.items():
                rows.append((f"{name} · {key.title()}", previous.get(key), value))
        for new in item.new_fields:
            state = _("Required") if new.attrs["required"] else _("Optional")
            rows.append((new.name, None, f"{new.attrs['label']} · {new.definition.name} · {state}"))
    return rows


def _settings(program: "Program", changes: "ProgramConfigurationChanges") -> Rows:
    settings: Rows = []
    if "beneficiary_validator" in changes.settings:
        choices = dict(beneficiary_validator_registry.as_choices())
        old = type(program.beneficiary_validator).__name__ if program.beneficiary_validator else None
        settings.append((_("Beneficiary Validator"), old, choices.get(changes.settings["beneficiary_validator"])))
    if "alien_validation_enabled" in changes.settings:
        settings.append(
            (
                _("Alien Validation Enabled"),
                program.alien_validation_enabled,
                changes.settings["alien_validation_enabled"],
            )
        )
    return settings


def review_context(
    program: "Program", draft: "ProgramConfigurationDraft", changes: "ProgramConfigurationChanges", user: "User"
) -> dict[str, Any]:
    names = suggested_names(program, changes)
    review = draft["review"]
    review["names"] = list(names)
    review["mappings"] = {}
    mappings = review_mappings(program, changes, user)
    sections: dict[str, Any] = {}
    if settings := _settings(program, changes):
        sections["settings"] = {"title": _("Programme Settings"), "rows": settings}
    for scope, change in changes.beneficiaries.items():
        section = sections[scope] = _section(program, scope, change)
        section["title"] = _("People") if program.is_social_worker_program else scope.title()
        section["active"] = changes.risks.get(f"{scope}_active")
        section["names"] = []
        section["mappings"] = mappings.get(scope, [])
        if change.action == "copy" and section["mappings"] and can_access_mappings(user, program, "add"):
            section["can_copy"] = True
            for key, mapping, _missing in section["mappings"]:
                review["mappings"][key] = mapping_checksum(mapping)
    for key, scope, item in name_targets(changes):
        label = _("New DataChecker name")
        if item:
            source = item.member.fieldset.name or _("Custom")
            label = _("New Fieldset name for %(source)s") % {"source": f"{source} {item.member.prefix}".strip()}
        sections[scope]["names"].append((key, label, draft.get("names", {}).get(key, names[key])))
    if "names" in draft:
        draft["names"] = {k: v for k, v in draft["names"].items() if k in names and v != names[k]}
    if "copies" in draft:
        draft["copies"] = {k: v for k, v in draft["copies"].items() if review["mappings"].get(k) == v}
    reset = any(k.endswith("_reset") for k in changes.risks)
    return {
        "sections": sections,
        "reset": reset,
        "alien_only": bool(changes.risks)
        and "beneficiary_validator" not in changes.settings
        and all(c.action == "keep" for c in changes.beneficiaries.values()),
        "no_changes": not changes.kinds,
    }
