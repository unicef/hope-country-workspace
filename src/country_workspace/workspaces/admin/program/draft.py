import hashlib
import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.translation import gettext as _
from hope_flex_fields.attributes.default import DefaultAttributeHandler  # type: ignore[import-untyped]
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, FieldDefinition, FlexField  # type: ignore[import-untyped]
from hope_flex_fields.models.flexfield import _attrs_mapping  # type: ignore[import-untyped]
from strategy_field.utils import fqn  # type: ignore[import-untyped]

from country_workspace.models import Household, Individual
from country_workspace.models.program import BeneficiaryScope

from .labels import beneficiary_label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import Model

    from country_workspace.models import Program


type Members = list[tuple[DataCheckerFieldset, list[FlexField]]]
SCOPES: dict[BeneficiaryScope, type[Household] | type[Individual]] = {
    BeneficiaryScope.HOUSEHOLD: Household,
    BeneficiaryScope.INDIVIDUAL: Individual,
}


class SettingsEdit(TypedDict, total=False):
    beneficiary_validator: str | None
    alien_validation_enabled: bool


class FieldEdit(TypedDict, total=False):
    label: str
    required: bool


class NewField(TypedDict):
    definition_id: int
    label: str
    required: bool


class NewMember(TypedDict):
    fieldset_id: int
    prefix: str


class BeneficiaryDraft(TypedDict, total=False):
    checker_id: int
    fields: dict[str, FieldEdit]
    new_fields: dict[str, NewField]
    added_fieldsets: list[NewMember]
    removed_fieldsets: list[int]
    columns: dict[str, bool]
    set_defaults: dict[str, Any]
    clear_defaults: list[str]
    alien_fields: list[str]


class Review(TypedDict):
    id: str
    checksum: str
    locks: dict[str, list[int]]
    mappings: NotRequired[dict[str, str]]


class ProgramConfigurationDraft(TypedDict):
    review: NotRequired[Review]
    copies: NotRequired[dict[str, str]]
    version: str
    checksums: dict[str, str]
    settings: SettingsEdit
    beneficiaries: dict[BeneficiaryScope, BeneficiaryDraft]


def new_draft() -> ProgramConfigurationDraft:
    return {"version": uuid4().hex, "checksums": {}, "settings": {}, "beneficiaries": {}}


def edit_draft(draft: ProgramConfigurationDraft, version: str) -> ProgramConfigurationDraft:
    """Edit a private candidate. Replace the session draft only after the step validates."""
    if draft["version"] != version:
        raise ValidationError(_("This form is out of date. Reopen the wizard."), code="stale_form")
    candidate = deepcopy(draft)
    candidate.pop("review", None)
    candidate["version"] = uuid4().hex
    return candidate


def select_checker(
    draft: ProgramConfigurationDraft,
    scope: BeneficiaryScope,
    initial_id: int,
    selected_id: int,
    *,
    defaults: dict[str, Any] | None = None,
) -> list[str]:
    """Switch the candidate draft and report edits that need confirmation before committing it to the session."""
    step = draft["beneficiaries"].get(scope, {})
    if step.get("checker_id", initial_id) == selected_id:
        return []

    replacement = step.copy()
    if selected_id == initial_id:
        replacement.pop("checker_id", None)
    else:
        replacement["checker_id"] = selected_id
    fields = replacement.pop("fields", None)
    new_fields = replacement.pop("new_fields", None)
    added = replacement.pop("added_fieldsets", None)
    removed = replacement.pop("removed_fieldsets", None)
    dropped = replacement.pop("set_defaults", {}).keys() - (defaults or {}).keys()
    if defaults:
        replacement["set_defaults"] = defaults

    copies = draft.get("copies", {})
    selected = [key for key in copies if key.startswith(f"{scope}:")]
    for key in selected:
        del copies[key]

    draft.pop("review", None)
    if replacement:
        draft["beneficiaries"][scope] = replacement
    else:
        draft["beneficiaries"].pop(scope, None)
    # Keep the original baseline only for settings carried to the new checker.
    keep = {f"{scope}:{key}" for key in ("columns", "alien_fields") if key in replacement}
    if "set_defaults" in replacement or "clear_defaults" in replacement:
        keep.add(f"{scope}:defaults")
    for key in draft["checksums"].keys() - keep:
        if key == scope or key.startswith(f"{scope}:"):
            del draft["checksums"][key]
    discarded = (
        (_("Fields"), fields),
        (_("New fields"), new_fields),
        (_("Documents and Accounts"), added or removed),
        (_("Defaults"), dropped),
        (_("Mapping Importers"), selected),
    )
    return [label for label, edits in discarded if edits]


def remove_fieldset(step: BeneficiaryDraft, member: DataCheckerFieldset, *, undo: bool = False) -> None:
    if member.pk:
        removed = step.setdefault("removed_fieldsets", [])
        if undo:
            removed.remove(member.pk)
            if not removed:
                del step["removed_fieldsets"]
        elif member.pk not in removed:
            removed.append(member.pk)
        return

    # Unsaved connections have no Undo. Discard only the settings of their own fields.
    step["added_fieldsets"].remove({"fieldset_id": member.fieldset_id, "prefix": member.prefix})
    if not step["added_fieldsets"]:
        del step["added_fieldsets"]
    discard_field_settings(step, member.fieldset.get_prefixed_field_map(member.prefix).values())


def discard_field_settings(step: BeneficiaryDraft, names: "Iterable[str]") -> None:
    for name in names:
        step.get("columns", {}).pop(f"flex_fields__{name}", None)
        set_default(step, {}, name, None)
    if not step.get("columns"):
        step.pop("columns", None)


def field_attributes(field: FlexField) -> FieldEdit:
    """Read the editable attributes without triggering remote choice lookups."""
    definition = field.definition
    attrs = definition.attrs if isinstance(definition.attributes_strategy, DefaultAttributeHandler) else {}
    attrs = attrs | _attrs_mapping(field.attrs)
    return {
        "label": str(attrs.get("label") or "").strip() or field.name,
        "required": bool(attrs.get("required", True)),
    }


def field_edit(field: FlexField, values: FieldEdit) -> FieldEdit:
    original = field_attributes(field)
    edit: FieldEdit = {}
    if "label" in values and values["label"] != original["label"]:
        edit["label"] = values["label"]
    if "required" in values and values["required"] != original["required"]:
        edit["required"] = values["required"]
    return edit


def set_default(step: BeneficiaryDraft, original: dict[str, Any], name: str, value: Any) -> None:
    """None clears a default. Compare JSON so that false and 0 stay distinct."""
    values = step.setdefault("set_defaults", {})
    cleared = step.setdefault("clear_defaults", [])
    values.pop(name, None)
    if name in cleared:
        cleared.remove(name)
    if value is None:
        if name in original:
            cleared.append(name)
    else:
        encoded = configuration_json(value)
        if name not in original or encoded != configuration_json(original[name]):
            values[name] = json.loads(encoded)
    if not values:
        del step["set_defaults"]
    if not cleared:
        del step["clear_defaults"]


def configuration_json(value: Any) -> str:
    return json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _snapshot(obj: "Model") -> dict[str, Any]:
    data = {
        field.attname: field.get_prep_value(field.value_from_object(obj))
        for field in obj._meta.concrete_fields
        if field.name not in {"last_modified", "validated", "description"}
    }
    if isinstance(data.get("attrs"), dict):
        data["attrs"] = {k: v for k, v in data["attrs"].items() if k != "choices"}
    return data


def configuration_checksum(data: Any) -> str:
    return hashlib.sha256(configuration_json(data).encode()).hexdigest()


def _check(program: "Program", draft: ProgramConfigurationDraft, step: str, data: Any) -> None:
    checksum = configuration_checksum(data)
    if draft["checksums"].setdefault(step, checksum) != checksum:
        scope = step.partition(":")[0]
        label = scope if scope == "settings" else beneficiary_label(program, scope)
        raise ValidationError(_("Configuration changed on step %(label)s."), code="stale", params={"label": label})


def check_settings(program: "Program", draft: ProgramConfigurationDraft) -> SettingsEdit:
    validator = fqn(program.beneficiary_validator) if program.beneficiary_validator else None
    enabled = program.alien_validation_enabled
    _check(
        program,
        draft,
        "settings",
        (
            program.pk,
            program.is_social_worker_program,
            program.household_checker_id,
            program.individual_checker_id,
            validator,
            enabled,
        ),
    )
    changes: SettingsEdit = {}
    settings = draft["settings"]
    if "beneficiary_validator" in settings and settings["beneficiary_validator"] != validator:
        changes["beneficiary_validator"] = settings["beneficiary_validator"]
    if "alien_validation_enabled" in settings and settings["alien_validation_enabled"] != enabled:
        changes["alien_validation_enabled"] = settings["alien_validation_enabled"]
    return changes


def custom_fieldsets(program: "Program") -> dict[str, int]:
    ids = program.system_fields.get("custom_fieldsets")
    return ids if isinstance(ids, dict) else {}


def check_fields(
    program: "Program",
    draft: ProgramConfigurationDraft,
    scope: BeneficiaryScope,
    checker: DataChecker,
    members: Members,
) -> dict[int, FieldDefinition]:
    step = draft["beneficiaries"].get(scope, {})
    ids = {spec["definition_id"] for spec in step.get("new_fields", {}).values()}
    definitions = FieldDefinition.objects.in_bulk(ids)
    if ids - definitions.keys():
        raise ValidationError(_("A selected field definition is unavailable."), code="stale")
    model = SCOPES[scope]
    data = []
    extras: dict[str, Any] = {f"{scope}:definition:{pk}": _snapshot(d) for pk, d in definitions.items()}
    extras[f"{scope}:custom_fieldset"] = custom_fieldsets(program).get(scope)
    extras[f"{scope}:columns"] = program.get_columns_for(model)
    extras[f"{scope}:defaults"] = program.get_default_fields_for(model)
    extras[f"{scope}:alien_fields"] = alien_fields(program, scope)
    for member, fields in members:
        state = (
            _snapshot(member.fieldset),
            [(_snapshot(f), _snapshot(f.definition)) for f in sorted(fields, key=lambda f: f.pk)],
        )
        if member.pk:
            data.append((_snapshot(member), state))
        else:
            extras[f"{scope}:fieldset:{member.fieldset_id}"] = state
    _check(program, draft, scope, (_snapshot(checker), data))
    # New dependencies are pinned when first selected, without resetting the step's baseline.
    for key, value in extras.items():
        _check(program, draft, key, value)
    for key in list(draft["checksums"]):
        if key.startswith(f"{scope}:") and key not in extras:
            del draft["checksums"][key]
    return definitions


def normalize_alien_fields(lines: list[str]) -> list[str]:
    return list(dict.fromkeys(line.strip() for line in lines if line.strip()))


def alien_fields(program: "Program", scope: BeneficiaryScope) -> list[str]:
    raw = (
        program.hh_alien_columns_to_ignore
        if scope == BeneficiaryScope.HOUSEHOLD
        else program.ind_alien_columns_to_ignore
    )
    return normalize_alien_fields((raw or "").splitlines())
