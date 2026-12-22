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

from .draft import (
    SCOPES,
    BeneficiaryDraft,
    FieldEdit,
    ProgramConfigurationDraft,
    SettingsEdit,
    alien_fields,
    check_fields,
    check_settings,
    field_edit,
    set_default,
)
from .policy import ChangeKind
from .validation import field_names, validate_defaults, validate_structure

if TYPE_CHECKING:
    from .draft import Members, NewField


STANDARD_CHECKERS = {constants.HOUSEHOLD_CHECKER_NAME, constants.INDIVIDUAL_CHECKER_NAME, constants.PEOPLE_CHECKER_NAME}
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


@dataclass
class BeneficiaryChanges:
    current: DataChecker | None
    checker: DataChecker
    action: Literal["keep", "assign", "update", "copy"] = "keep"
    fieldsets: list[FieldsetChange] = field(default_factory=list)
    reused_members: list[DataCheckerFieldset] = field(default_factory=list, repr=False)
    removed_fields: set[str] = field(default_factory=set)
    columns: list[str] | None = None
    set_defaults: dict[str, Any] = field(default_factory=dict)
    clear_defaults: set[str] = field(default_factory=set)
    alien_fields: list[str] | None = None

    @property
    def kinds(self) -> set[ChangeKind]:
        kinds = set()
        if self.action != "keep" or self.alien_fields is not None:
            kinds.add(ChangeKind.VALIDATION)
        if self.columns is not None:
            kinds.add(ChangeKind.COLUMNS)
        if self.set_defaults or self.clear_defaults:
            kinds.add(ChangeKind.DEFAULTS)
        return kinds


@dataclass
class ProgramConfigurationChanges:
    settings: SettingsEdit
    beneficiaries: dict[BeneficiaryScope, BeneficiaryChanges] = field(default_factory=dict)

    @property
    def kinds(self) -> set[ChangeKind]:
        kinds = {ChangeKind.VALIDATION} if self.settings else set()
        for change in self.beneficiaries.values():
            kinds.update(change.kinds)
        return kinds


def can_modify_checker_in_place(program: Program, checker: DataChecker) -> bool:
    if checker.name in STANDARD_CHECKERS:
        return False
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
                raise ValidationError(_("The selected document or account fieldset is unavailable."))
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


def _add_fields(
    checker: DataChecker,
    step: BeneficiaryDraft,
    members: "Members",
    definitions: dict[int, FieldDefinition],
) -> dict[int | None, list[FlexField]]:
    targets = {m.pk: m for m, _fields in members if m.pk and not m.prefix and m.fieldset.name not in GROUPS}
    additions: dict[int | None, list[FlexField]] = {}
    for name, spec in step.get("new_fields", {}).items():
        pk = spec["member_id"]
        if pk is None and pk not in targets:
            targets[pk] = DataCheckerFieldset(
                checker=checker, fieldset=Fieldset(), order=members[-1][0].order + 1 if members else 0
            )
            members.append((targets[pk], []))
        if pk not in targets:
            raise ValidationError(_("This fieldset cannot accept new fields."))
        new = _new_field(name, spec, definitions[spec["definition_id"]], targets[pk].fieldset)
        additions.setdefault(pk, []).append(new)
    return additions


def _plan_fields(
    change: BeneficiaryChanges,
    step: BeneficiaryDraft,
    members: "Members",
    definitions: dict[int, FieldDefinition],
) -> dict[str, FlexField]:
    removed = set(step.get("removed_fieldsets", []))
    edits = step.get("fields", {}).copy()
    active = []
    reserved: set[str] = set()
    additions = _add_fields(change.checker, step, members, definitions)
    for member, fields in members:
        names = field_names(member, fields)
        grouped = member.fieldset.name in GROUPS
        if member.pk in removed and grouped:
            removed.remove(member.pk)
            reserved.update(names.values())
            change.fieldsets.append(FieldsetChange(member, "remove"))
            continue
        updates = {}
        inherited = False
        for f in fields:
            name = names[f.name]
            if name in edits and (edit := field_edit(f, edits.pop(name))):
                if grouped:
                    raise ValidationError(_("Document and account fields cannot be modified."))
                updates[name] = edit
                inherited |= f.fieldset_id != member.fieldset_id
        added = additions.get(member.pk, []) if not grouped else []
        active.append((member, fields + added))
        if not member.pk:
            change.fieldsets.append(FieldsetChange(member, "reuse" if grouped else "create", new_fields=added))
        elif updates or added:
            source = {names[f.name]: f for f in fields}
            change.fieldsets.append(FieldsetChange(member, "copy" if inherited else "update", updates, added, source))

    if removed or edits:
        raise ValidationError(_("Unknown field or fieldset for this DataChecker."))
    change.removed_fields = reserved
    return validate_structure(active, reserved)


def _defaults(
    change: BeneficiaryChanges,
    step: BeneficiaryDraft,
    fields: dict[str, FlexField],
    original: dict[str, Any],
) -> None:
    changes: BeneficiaryDraft = {}
    for name, value in step.get("set_defaults", {}).items():
        if name in fields:
            set_default(changes, original, name, value)
    change.set_defaults = changes.get("set_defaults", {})
    cleared = set(step.get("clear_defaults", [])) | set(changes.get("clear_defaults", []))
    change.clear_defaults = original.keys() & (change.removed_fields | (cleared & fields.keys()))
    affected = {name for item in change.fieldsets for name in item.fields}
    if change.current != change.checker:
        affected = original.keys() & fields.keys()
    carried = {n: original[n] for n in (affected & original.keys()) - change.clear_defaults}
    validate_defaults(fields, carried | change.set_defaults, set(change.set_defaults))


def _dependent_settings(
    program: Program,
    scope: BeneficiaryScope,
    step: BeneficiaryDraft,
    change: BeneficiaryChanges,
    fields: dict[str, FlexField],
) -> None:
    model = SCOPES[scope]
    original = program.get_columns_for(model)
    standard = ["name", "id"]
    if scope == BeneficiaryScope.INDIVIDUAL and (not program.is_social_worker_program or "household" in original):
        standard.append("household")
    available = standard + [f"flex_fields__{name}" for name in sorted(fields)]
    selected = step.get("columns", {})
    removed = {f"flex_fields__{name}" for name in change.removed_fields}
    columns = [c for c in original if c not in removed and selected.get(c, True)]
    columns += [c for c in available if c not in original and selected.get(c)]
    if not columns:
        raise ValidationError(_("Select at least one column for %(scope)s."), params={"scope": scope})
    if columns != original:
        change.columns = columns

    _defaults(change, step, fields, program.get_default_fields_for(model))
    if "alien_fields" in step:
        names = list(dict.fromkeys(s.strip() for s in step["alien_fields"] if s.strip()))
        if names != alien_fields(program, scope):
            change.alien_fields = names


def _beneficiary_changes(
    program: Program, draft: ProgramConfigurationDraft, scope: BeneficiaryScope, standard: DataChecker | None
) -> BeneficiaryChanges:
    step = draft["beneficiaries"].get(scope, {})
    current = program.get_checker_for(SCOPES[scope])
    checker = current or standard
    if "checker_id" in step:
        checker = next((c for c in (current, standard) if c and c.pk == step["checker_id"]), None)
    if checker is None:
        raise ValidationError(_("No available DataChecker for %(scope)s."), params={"scope": scope})
    if scope == BeneficiaryScope.HOUSEHOLD and (step.get("added_fieldsets") or step.get("removed_fieldsets")):
        raise ValidationError(_("Documents and accounts are only available for individuals and people."))

    members = _members(checker, step)
    definitions = check_fields(program, draft, scope, checker, members)
    change = BeneficiaryChanges(current, checker)
    fields = _plan_fields(change, step, members, definitions)
    if current != checker:
        change.action = "assign"
        original = _members(current, {}) if current else []
        change.removed_fields = {n for m, fs in original for n in field_names(m, fs).values()} - fields.keys()
    if change.fieldsets:
        change.action = "update" if can_modify_checker_in_place(program, checker) else "copy"
        if change.action == "copy":
            touched = {item.member.pk for item in change.fieldsets}
            change.reused_members = [m for m, _fields in members if m.pk and m.pk not in touched]
        for item in change.fieldsets:
            if item.action == "update" and (change.action == "copy" or not can_modify_fieldset_in_place(item.member)):
                item.action = "copy"
    _dependent_settings(program, scope, step, change, fields)
    return change


def build_configuration_changes(program: Program, draft: ProgramConfigurationDraft) -> ProgramConfigurationChanges:
    """Calculate the Review and Save decisions on fresh objects, without writing to the database."""
    result = ProgramConfigurationChanges(check_settings(program, draft))
    standards = get_default_checkers()
    if program.is_social_worker_program:
        scopes = {BeneficiaryScope.INDIVIDUAL: "ppl"}
    else:
        scopes = {BeneficiaryScope.HOUSEHOLD: "hh", BeneficiaryScope.INDIVIDUAL: "ind"}
    if draft["beneficiaries"].keys() - scopes.keys():
        raise ValidationError(_("The selected beneficiary type is unavailable."))
    for scope, key in scopes.items():
        change = _beneficiary_changes(program, draft, scope, standards[key])
        if change.kinds:
            result.beneficiaries[scope] = change
    return result
