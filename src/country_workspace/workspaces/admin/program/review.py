from typing import TYPE_CHECKING, Any

from django import forms
from django.utils.choices import flatten_choices
from django.utils.translation import gettext as _
from hope_flex_fields.attributes.default import DefaultAttributeHandler  # type: ignore[import-untyped]

from country_workspace.contrib.hope.constants import ACCOUNT_FIELDSET_NAME, DOCUMENT_FIELDSET_NAME
from country_workspace.models import Batch
from country_workspace.utils.import_flow.records import get_source_ignored_fields, split_ignored_fields
from country_workspace.validators.registry import beneficiary_validator_registry

from .draft import SCOPES, alien_fields, field_attributes
from .labels import column_label, format_value
from .mappings import can_access_mappings, mapping_checksum, review_mappings
from .validation import supports_default

if TYPE_CHECKING:
    from collections.abc import Callable

    from hope_flex_fields.models import FlexField  # type: ignore[import-untyped]

    from country_workspace.models import Program, User
    from country_workspace.models.program import BeneficiaryScope

    from .changes import BeneficiaryChanges, ProgramConfigurationChanges
    from .draft import ProgramConfigurationDraft


def _list_edits(added: list[str], removed: list[str]) -> list[str]:
    actions = ((_("Added"), added), (_("Removed"), removed))
    return [f"{action} · {', '.join(names)}" for action, names in actions if names]


def _list_changes(previous: list[str], current: list[str], label: "Callable[[str], str]") -> list[str]:
    return _list_edits(
        added=[label(name) for name in current if name not in previous],
        removed=[label(name) for name in previous if name not in current],
    )


def _choice_label(field: "FlexField", value: Any) -> str | None:
    definition = field.definition
    if (
        issubclass(definition.field_type, forms.ChoiceField)
        and not issubclass(definition.field_type, forms.MultipleChoiceField)
        and isinstance(definition.attributes_strategy, DefaultAttributeHandler)
        and "choices" in field.get_merged_attrs()
    ):
        choice = field.get_field(required=False)
        code = str(choice.prepare_value(value))
        return next((label for key, label in flatten_choices(choice.choices) if str(key) == code), None)
    return None


def _defaults(change: "BeneficiaryChanges", original: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    values = {}
    warnings = []
    for name in sorted(change.set_defaults.keys() | change.clear_defaults):
        field = change.default_fields.get(name)
        previous = change.previous_fields.get(name, field) if name in original else None
        old_type = previous.definition.field_type if previous else forms.Field
        new_type = field.definition.field_type if field else forms.Field
        as_json = issubclass(old_type, forms.JSONField) or issubclass(new_type, forms.JSONField)
        before = format_value(original[name], field_type=old_type, as_json=as_json) if name in original else None
        if name in change.clear_defaults:
            if field and not supports_default(field):
                warnings.append(
                    _("The new type of %(name)s does not support a default. It will be cleared.") % {"name": name}
                )
            values[name] = f"{before} → {_('Cleared')}"
            continue

        after = change.set_defaults[name]
        value = format_value(after, field_type=new_type, as_json=as_json)
        if before == value:
            before = format_value(original[name], as_json=True)
            value = format_value(after, as_json=True)
        if field and after is not None and name not in change.default_errors:
            label = _choice_label(field, after)
            if label and str(label) not in (value, str(after)):
                value += f" ({label})"
        values[name] = f"{before} → {value}" if before is not None else value
    return values, warnings


def _field_rows(change: "BeneficiaryChanges", defaults: dict[str, str]) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for item in change.fieldsets:
        source = item.source_fields if change.current == change.checker else change.previous_fields
        for name, edit in item.fields.items():
            previous = dict(field_attributes(source[name])) if name in source else {}
            for key, value in edit.items():
                if previous.get(key) == value:
                    continue
                label = _("Label") if key == "label" else _("Required")
                before = f"{format_value(previous[key])} → " if key in previous else ""
                rows.setdefault(name, []).append(f"{label} · {before}{format_value(value)}")
        for field in item.new_fields:
            state = _("Required") if field.attrs["required"] else _("Optional")
            rows[field.name] = [
                f"{_('New field')} · {field.definition.name} · {state}",
                f"{_('Label')} · {field.attrs['label']}",
            ]
    for name, value in defaults.items():
        rows.setdefault(name, []).append(f"{_('Default')} · {value}")
    return rows


def _checker_action(change: "BeneficiaryChanges") -> str:
    if change.action == "assign":
        return _("Switch to") if change.current else _("Assign")
    if change.action == "copy":
        return _("Create and assign")
    return _("Update") if change.action == "update" else ""


def _section(
    program: "Program", scope: "BeneficiaryScope", change: "BeneficiaryChanges", *, active: bool
) -> dict[str, Any]:
    model = SCOPES[scope]
    defaults, warnings = _defaults(change, program.get_default_fields_for(model))
    section: dict[str, Any] = {
        "change": change,
        "checker_action": _checker_action(change),
        "removed_fields": sorted(change.removed_fields),
        "default_errors": sorted(change.default_errors.items()),
        "warnings": warnings,
    }
    if active and change.removed_fields:
        warnings.append(
            _(
                "Saving keeps existing values. Validation or reprocessing may remove them or report Alien Fields. "
                "Check affected transformers."
            )
        )
    if active and change.removed_images:
        warnings.append(_("A later push may delete previously uploaded images from HOPE Storage."))
    rows = []
    if change.columns is not None:
        columns = _list_changes(
            program.get_columns_for(model), change.columns, lambda name: column_label(program, name)
        )
        rows.append((_("Columns"), columns))
    for title, template in ((_("Documents"), DOCUMENT_FIELDSET_NAME), (_("Accounts"), ACCOUNT_FIELDSET_NAME)):
        groups = [item for item in change.fieldsets if item.member.fieldset.name == template]
        edits = _list_edits(
            added=[item.member.prefix or _("No prefix") for item in groups if item.action == "reuse"],
            removed=[item.member.prefix or _("No prefix") for item in groups if item.action == "remove"],
        )
        rows.append((title, edits))
    rows.extend(_field_rows(change, defaults).items())
    if change.alien_fields is not None:
        previous = alien_fields(program, scope)
        alien = _list_changes(previous, change.alien_fields, lambda n: f'"{n}"' if "," in n else n)
        rows.append((_("Alien Fields to Ignore"), alien))
        removed_names = split_ignored_fields("\n".join(previous)) - split_ignored_fields("\n".join(change.alien_fields))
        info = []
        for source in Batch.BatchSource:
            if removed_names and (overlap := removed_names & get_source_ignored_fields(model, source)):
                label = "XLS" if source == Batch.BatchSource.RDI else source.label
                info.append(
                    _("%(source)s imports will still ignore %(names)s.")
                    % {"source": label, "names": ", ".join(sorted(overlap))}
                )
        section["info"] = info
    section["rows"] = [(name, edits) for name, edits in rows if edits]
    if change.ignored:
        warnings.append(_("Ignored DataChecker fields: %(names)s") % {"names": ", ".join(sorted(change.ignored))})
    return section


def _settings(program: "Program", changes: "ProgramConfigurationChanges") -> dict[str, list[str]]:
    settings = {}
    if "beneficiary_validator" in changes.settings:
        choices = dict(beneficiary_validator_registry.as_choices())
        old = type(program.beneficiary_validator).__name__ if program.beneficiary_validator else "—"
        settings[_("Beneficiary Validator")] = [f"{old} → {choices[changes.settings['beneficiary_validator']]}"]
    if "alien_validation_enabled" in changes.settings:
        enabled = changes.settings["alien_validation_enabled"]
        settings[_("Alien Validation Enabled")] = [
            f"{format_value(program.alien_validation_enabled)} → {format_value(enabled)}"
        ]
    return settings


def review_context(
    program: "Program", draft: "ProgramConfigurationDraft", changes: "ProgramConfigurationChanges", user: "User"
) -> dict[str, Any]:
    review = draft["review"]
    review["mappings"] = {}
    mappings = review_mappings(program, changes, user)
    copy_scopes = {scope for scope in mappings if changes.beneficiaries[scope].action == "copy"}
    if copy_scopes and not can_access_mappings(user, program, "add"):
        copy_scopes.clear()
    sections: dict[str, Any] = {}
    settings = _settings(program, changes)
    # Checker selection is edited in Programme Settings and shown under the beneficiary.
    if settings or any(change.current != change.checker for change in changes.beneficiaries.values()):
        sections["settings"] = {"rows": settings.items()}
    for scope, change in changes.beneficiaries.items():
        section = sections[scope] = _section(program, scope, change, active=changes.risks.get(f"{scope}_active", False))
        section["mappings"] = mappings.get(scope, [])
        if scope in copy_scopes:
            section["can_copy"] = True
            for key, mapping, _missing in section["mappings"]:
                review["mappings"][key] = mapping_checksum(mapping)
    if "copies" in draft:
        draft["copies"] = {k: v for k, v in draft["copies"].items() if review["mappings"].get(k) == v}
    return {
        "sections": sections,
        "reset": any(k.endswith("_reset") for k in changes.risks),
        "no_changes": not changes.kinds,
    }
