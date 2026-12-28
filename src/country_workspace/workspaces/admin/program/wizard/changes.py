from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.text import slugify
from django.utils.translation import gettext as _
from hope_flex_fields.models import (  # type: ignore[import-untyped]
    DataChecker,
    DataCheckerFieldset,
    FieldDefinition,
    Fieldset,
    FlexField,
)

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.sync.context_programs import get_default_checkers
from country_workspace.models.program import BeneficiaryScope, Program
from country_workspace.utils.import_flow.records import split_ignored_fields

from ..policy import ChangeKind, settings_change_kinds
from .draft import (
    SCOPES,
    BeneficiaryDraft,
    FieldEdit,
    ProgramConfigurationDraft,
    SettingsEdit,
    alien_fields,
    check_fields,
    check_settings,
    custom_fieldsets,
    field_edit,
    normalize_alien_fields,
)
from .labels import beneficiary_label
from .validation import field_names, supports_default, validate_defaults, validate_structure

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..policy import ConfigurationCheck
    from .draft import Members, NewField


BUILTIN_CHECKER_NAMES = {name for _, name in constants.CHECKER_DEFAULTS.values()}
GROUPS = {constants.DOCUMENT_FIELDSET_NAME, constants.ACCOUNT_FIELDSET_NAME}
TEMPLATES = GROUPS | {
    constants.HOUSEHOLD_FIELDSET_NAME,
    constants.INDIVIDUAL_BASE_FIELDSET_NAME,
    constants.INDIVIDUAL_FIELDSET_NAME,
    constants.PEOPLE_FIELDSET_NAME,
    constants.ADMINAREAS_FIELDSET_NAME,
}


@dataclass
class FieldsetChange:
    member: DataCheckerFieldset
    action: Literal["remove", "reuse", "create", "update", "copy"]
    fields: dict[str, FieldEdit] = field(default_factory=dict)
    new_fields: list[FlexField] = field(default_factory=list)
    source_fields: dict[str, FlexField] = field(default_factory=dict, repr=False)
    new_name: str = ""


@dataclass
class BeneficiaryChanges:
    current: DataChecker | None
    checker: DataChecker
    is_standard: bool = False
    action: Literal["keep", "update", "copy"] = "keep"
    new_checker_name: str = ""
    custom_member: DataCheckerFieldset | None = None
    fieldsets: list[FieldsetChange] = field(default_factory=list)
    reused_members: list[DataCheckerFieldset] = field(default_factory=list, repr=False)
    removed_fields: set[str] = field(default_factory=set)
    removed_from_base: set[str] = field(default_factory=set)
    removed_images: set[str] = field(default_factory=set)
    previous_fields: dict[str, FlexField] = field(default_factory=dict, repr=False)
    default_fields: dict[str, FlexField] = field(default_factory=dict, repr=False)
    ignored: set[str] = field(default_factory=set)
    columns: list[str] | None = None
    set_defaults: dict[str, Any] = field(default_factory=dict)
    clear_defaults: set[str] = field(default_factory=set)
    default_errors: dict[str, list[str]] = field(default_factory=dict)
    alien_fields: list[str] | None = None

    @property
    def is_unchanged_copy(self) -> bool:
        return self.action == "copy" and self.current == self.checker and not self.fieldsets

    @property
    def kinds(self) -> set[ChangeKind]:
        kinds = set()
        if self.action != "keep":
            kinds.add(ChangeKind.FIELD_SETTINGS if self.is_unchanged_copy else ChangeKind.VALIDATION)
        if self.columns is not None:
            kinds.add(ChangeKind.COLUMNS)
        if self.set_defaults or self.clear_defaults or self.alien_fields is not None:
            kinds.add(ChangeKind.FIELD_SETTINGS)
        return kinds


@dataclass
class ProgramConfigurationChanges:
    settings: SettingsEdit
    beneficiaries: dict[BeneficiaryScope, BeneficiaryChanges] = field(default_factory=dict)
    risks: dict[str, bool] = field(default_factory=dict)
    blocker: "ConfigurationCheck | None" = None

    @property
    def has_default_errors(self) -> bool:
        return any(change.default_errors for change in self.beneficiaries.values())

    @property
    def kinds(self) -> set[ChangeKind]:
        kinds = settings_change_kinds(self.settings)
        for change in self.beneficiaries.values():
            kinds.update(change.kinds)
        return kinds


def can_modify_checker_in_place(program: Program, change: BeneficiaryChanges) -> bool:
    if change.is_standard:
        return False
    checker = change.checker
    if (program.household_checker_id, program.individual_checker_id).count(checker.pk) != 1:
        return False
    return (
        not Program.objects.exclude(pk=program.pk)
        .filter(Q(household_checker=checker) | Q(individual_checker=checker))
        .exists()
    )


def can_modify_fieldset_in_place(member: DataCheckerFieldset) -> bool:
    # A template ancestor always has a child, and a shared template has another membership.
    return (
        member.fieldset.name not in TEMPLATES
        and not DataCheckerFieldset.objects.filter(fieldset_id=member.fieldset_id).exclude(pk=member.pk).exists()
        and not Fieldset.objects.filter(extends_id=member.fieldset_id).exists()
    )


def _new_field(name: str, spec: "NewField", definition: FieldDefinition, fieldset: Fieldset) -> FlexField:
    attrs = {"label": spec["label"], "required": spec["required"]}
    new = FlexField(name=name, fieldset=fieldset, definition=definition, attrs=attrs)
    new.full_clean(exclude={"fieldset", "definition"})
    new.slug = slugify(new.name)
    new._meta.get_field("slug").clean(new.slug, new)
    if not new.name:
        raise ValidationError(_("Enter a valid field name."))
    return new


def _members(checker: DataChecker, step: BeneficiaryDraft) -> "Members":
    members = list(checker.members.select_related("fieldset").order_by("order", "pk"))
    added = step.get("added_fieldsets", [])
    if added:
        templates = Fieldset.objects.filter(name__in=GROUPS).in_bulk()
        order = members[-1].order + 1 if members else 0
        for i, item in enumerate(added):
            if item["fieldset_id"] not in templates:
                raise ValidationError(_("The selected document or account fieldset is unavailable."), code="stale")
            members.append(
                DataCheckerFieldset(
                    checker=checker,
                    fieldset=templates[item["fieldset_id"]],
                    prefix=item["prefix"],
                    order=order + i,
                )
            )
    # Repeated documents and accounts share the fields, but have separate prefixes and edits.
    fields: dict[int, list[FlexField]] = {}
    for member in members:
        if member.fieldset_id not in fields:
            fields[member.fieldset_id] = list(member.fieldset.get_fields())
    return [(m, fields[m.fieldset_id]) for m in members]


def _custom_member(members: "Members", fieldset_id: int | None) -> DataCheckerFieldset | None:
    if type(fieldset_id) is not int:
        return None
    for member, _fields in members:
        if member.fieldset_id == fieldset_id and not member.prefix and member.fieldset.name not in TEMPLATES:
            return member
    return None


def _plan_fields(
    change: BeneficiaryChanges,
    step: BeneficiaryDraft,
    members: "Members",
    definitions: dict[int, FieldDefinition],
) -> "Members":
    removed = set(step.get("removed_fieldsets", []))
    edits = step.get("fields", {}).copy()
    active = []
    reserved: set[str] = set()
    for member, fields in members:
        names = field_names(member, fields)
        source = {names[f.name]: f for f in fields}
        fieldset = member.fieldset
        grouped = fieldset.name in GROUPS
        if member.pk in removed and grouped:
            removed.remove(member.pk)
            reserved.update(source)
            change.fieldsets.append(FieldsetChange(member, "remove", source_fields=source))
            continue
        updates = {}
        inherited = False
        for name, f in source.items():
            if name in edits and (edit := field_edit(f, edits.pop(name))):
                if grouped:
                    raise ValidationError(_("Document and account fields cannot be modified."))
                updates[name] = edit
                inherited |= f.fieldset_id != member.fieldset_id
        added = []
        if member is change.custom_member:
            added = [
                _new_field(name, spec, definitions[spec["definition_id"]], fieldset)
                for name, spec in step.get("new_fields", {}).items()
            ]
        active.append((member, fields + added))
        if not member.pk:
            change.fieldsets.append(
                FieldsetChange(member, "reuse" if grouped else "create", new_fields=added, source_fields=source)
            )
        elif updates or added:
            change.fieldsets.append(FieldsetChange(member, "copy" if inherited else "update", updates, added, source))

    if removed or edits:
        raise ValidationError(_("Unknown field or fieldset for this DataChecker."))
    change.removed_fields = reserved
    return active


def _defaults(
    change: BeneficiaryChanges,
    step: BeneficiaryDraft,
    fields: dict[str, FlexField],
    original: dict[str, Any],
    office_id: int,
) -> None:
    change.set_defaults = {name: value for name, value in step.get("set_defaults", {}).items() if name in fields}
    cleared = set(step.get("clear_defaults", []))
    change.clear_defaults = original.keys() & (change.removed_fields | (cleared & fields.keys()))

    required_overrides = {
        name: edit["required"] for item in change.fieldsets for name, edit in item.fields.items() if "required" in edit
    }
    if change.current != change.checker:
        incoming = set(fields)
    else:
        incoming = {field.name for item in change.fieldsets for field in item.new_fields}
        incoming.update(name for item in change.fieldsets if item.action == "reuse" for name in item.source_fields)

    carried = {}
    affected = original.keys() & (incoming | required_overrides.keys())
    for name in affected - change.clear_defaults:
        field = fields[name]
        if supports_default(field):
            carried[name] = original[name]
        elif name in incoming:
            previous = change.previous_fields.get(name)
            if previous is None or previous.definition.field_type != field.definition.field_type:
                change.clear_defaults.add(name)
                change.default_fields[name] = field
    change.default_errors = validate_defaults(
        fields, carried | change.set_defaults, required_overrides, office_id, incoming=incoming
    )
    for name in change.set_defaults:
        change.default_fields[name] = fields[name]


def standard_columns(program: Program, scope: BeneficiaryScope, original: list[str]) -> list[str]:
    columns = ["name", "id"]
    if scope == BeneficiaryScope.INDIVIDUAL and (not program.is_social_worker_program or "household" in original):
        columns.append("household")
    return columns


def _dependent_settings(
    program: Program,
    scope: BeneficiaryScope,
    step: BeneficiaryDraft,
    change: BeneficiaryChanges,
    fields: dict[str, FlexField],
) -> None:
    model = SCOPES[scope]
    original = program.get_columns_for(model)
    available = standard_columns(program, scope, original) + [f"flex_fields__{name}" for name in sorted(fields)]
    selected = step.get("columns", {})
    removed = {f"flex_fields__{name}" for name in change.removed_fields}
    columns = [c for c in original if c not in removed and selected.get(c, True)]
    columns += [c for c in available if c not in original and selected.get(c)]
    if not set(columns).intersection(available):
        raise ValidationError(
            _("Select at least one column for %(scope)s."), params={"scope": beneficiary_label(program, scope)}
        )
    if columns != original:
        change.columns = columns

    _defaults(change, step, fields, program.get_default_fields_for(model), program.country_office_id)
    original_aliens = alien_fields(program, scope)
    names = normalize_alien_fields(step.get("alien_fields", original_aliens))
    if names != original_aliens:
        change.alien_fields = names
    change.ignored = split_ignored_fields("\n".join(names)) & fields.keys()


def prepare_fields(
    program: Program, draft: ProgramConfigurationDraft, scope: BeneficiaryScope, standard: DataChecker | None
) -> tuple[BeneficiaryChanges, "Members"]:
    """Resolve the active fieldsets before validating dependent settings or deciding what to copy."""
    step = draft["beneficiaries"].get(scope, {})
    current = program.get_checker_for(SCOPES[scope])
    checker = current or standard
    if "checker_id" in step:
        checker = next((c for c in (current, standard) if c and c.pk == step["checker_id"]), None)
    if checker is None:
        raise ValidationError(
            _("No available DataChecker for %(scope)s."), params={"scope": beneficiary_label(program, scope)}
        )
    if scope == BeneficiaryScope.HOUSEHOLD and (step.get("added_fieldsets") or step.get("removed_fieldsets")):
        raise ValidationError(
            _("Documents and accounts are only available on the %(step)s step."),
            params={"step": beneficiary_label(program, BeneficiaryScope.INDIVIDUAL)},
        )

    members = _members(checker, step)
    definitions = check_fields(program, draft, scope, checker, members)
    custom = _custom_member(members, custom_fieldsets(program).get(scope))
    if custom is None and step.get("new_fields"):
        order = members[-1][0].order + 1 if members else 0
        custom = DataCheckerFieldset(checker=checker, fieldset=Fieldset(), order=order)
        members.append((custom, []))
    change = BeneficiaryChanges(current, checker, custom_member=custom)
    return change, _plan_fields(change, step, members, definitions)


def _beneficiary_changes(
    program: Program,
    draft: ProgramConfigurationDraft,
    scope: BeneficiaryScope,
    standard: DataChecker | None,
    default_ids: set[int],
) -> BeneficiaryChanges:
    change, members = prepare_fields(program, draft, scope, standard)
    fields = validate_structure(members, change.removed_fields)
    current, checker = change.current, change.checker
    change.is_standard = checker.name in BUILTIN_CHECKER_NAMES or checker.pk in default_ids
    change.removed_from_base = change.removed_fields
    if current != checker:
        original = _members(current, {}) if current else []
        previous = {}
        for member, source in original:
            names = field_names(member, source)
            previous.update({names[f.name]: f for f in source})
        change.removed_fields = previous.keys() - fields.keys()
        change.previous_fields = previous
    else:
        previous = {n: f for item in change.fieldsets if item.action == "remove" for n, f in item.source_fields.items()}
    change.removed_images = {
        name for name, f in previous.items() if f.is_file and (name not in fields or not fields[name].is_file)
    }
    if not can_modify_checker_in_place(program, change):
        change.action = "copy"
        touched = {item.member.pk for item in change.fieldsets}
        change.reused_members = [m for m, _fields in members if m.pk and m.pk not in touched]
    elif change.fieldsets:
        change.action = "update"
    for item in change.fieldsets:
        if item.action == "update" and (change.action == "copy" or not can_modify_fieldset_in_place(item.member)):
            item.action = "copy"
    _dependent_settings(program, scope, draft["beneficiaries"].get(scope, {}), change, fields)
    if current == checker:
        change.previous_fields = {name: fields.get(name) or previous[name] for name in change.clear_defaults}
    return change


def standard_checkers_for(
    program: Program, standards: "Mapping[str, DataChecker | None] | None" = None
) -> dict[BeneficiaryScope, DataChecker | None]:
    if standards is None:
        standards = get_default_checkers()
    if program.is_social_worker_program:
        return {BeneficiaryScope.INDIVIDUAL: standards["ppl"]}
    return {BeneficiaryScope.HOUSEHOLD: standards["hh"], BeneficiaryScope.INDIVIDUAL: standards["ind"]}


def build_configuration_changes(program: Program, draft: ProgramConfigurationDraft) -> ProgramConfigurationChanges:
    """Calculate the Review and Save decisions on fresh objects, without writing to the database."""
    result = ProgramConfigurationChanges(check_settings(program, draft))
    defaults = get_default_checkers()
    # A default is protected even if the programme uses it in a different role.
    default_ids = {checker.pk for checker in defaults.values() if checker}
    standards = standard_checkers_for(program, defaults)
    if draft["beneficiaries"].keys() - standards.keys():
        raise ValidationError(_("The selected beneficiary type is unavailable."))
    for scope, standard in standards.items():
        change = _beneficiary_changes(program, draft, scope, standard, default_ids)
        if change.kinds:
            result.beneficiaries[scope] = change
    return result
