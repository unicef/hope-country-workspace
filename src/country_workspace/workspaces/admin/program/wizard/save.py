import re
from itertools import count
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify
from django.utils.translation import gettext as _
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, Fieldset, FlexField  # type: ignore[import-untyped]
from hope_flex_fields.models.flexfield import _attrs_mapping  # type: ignore[import-untyped]

from country_workspace.models.program import BeneficiaryScope, Program
from country_workspace.signals import collect_invalidations, invalidate_program
from country_workspace.utils.json import json_checksum
from country_workspace.validators.registry import beneficiary_validator_registry
from country_workspace.workspaces.models import CountryProgram

from ..policy import ChangeKind, ProgramConfigurationPolicy
from .changes import build_configuration_changes
from .constants import BUILTIN_CHECKER_NAMES, SCOPES, TEMPLATES
from .draft import custom_fieldsets
from .mappings import copy_mappings, selected_mappings

if TYPE_CHECKING:
    from collections.abc import Callable

    from country_workspace.models import User

    from .changes import BeneficiaryChanges, FieldsetChange, ProgramConfigurationChanges
    from .draft import ProgramConfigurationDraft


_LOCK_ORDER = (DataChecker, Fieldset, DataCheckerFieldset, FlexField)


def _lock_ids(changes: "ProgramConfigurationChanges") -> dict[str, list[int]]:
    """Keep only IDs required to repeat the reviewed decisions under row locks."""
    ids: dict[str, set[int]] = {model.__name__: set() for model in _LOCK_ORDER}
    for change in changes.beneficiaries.values():
        if change.action != "keep" and not change.is_standard:
            ids["DataChecker"].add(change.checker.pk)
        if change.action != "update":
            continue
        for item in change.fieldsets:
            if item.member.pk:
                ids["DataCheckerFieldset"].add(item.member.pk)
            if item.action == "update":
                ids["Fieldset"].add(item.member.fieldset_id)
                ids["FlexField"].update(item.source_fields[name].pk for name in item.fields)
    return {model: sorted(pks) for model, pks in ids.items() if pks}


def _review_risks(program: Program, changes: "ProgramConfigurationChanges") -> dict[str, bool]:
    if ChangeKind.VALIDATION not in changes.kinds:
        return {}
    risks = {}
    for scope, records in (
        (BeneficiaryScope.HOUSEHOLD, program.households),
        (BeneficiaryScope.INDIVIDUAL, program.individuals),
    ):
        active = records.filter(removed=False)
        change = changes.beneficiaries.get(scope)
        if checked := active.filter(last_checked__isnull=False).exists():
            risks[f"{scope}_reset"] = True
        if change and (change.removed_fields or change.removed_images) and (checked or active.exists()):
            risks[f"{scope}_active"] = True
    return risks


def _review_checksum(draft: "ProgramConfigurationDraft", changes: "ProgramConfigurationChanges") -> str:
    actions = {
        scope: (
            change.action,
            change.new_checker_name,
            [(item.member.pk, item.action, item.new_name) for item in change.fieldsets],
            sorted(change.removed_fields),
            sorted(change.removed_images),
            sorted(change.clear_defaults),
        )
        for scope, change in changes.beneficiaries.items()
    }
    return json_checksum(
        (draft["version"], draft["settings"], draft["beneficiaries"], draft["checksums"], actions, changes.risks)
    )


def _checked_changes(program: Program, draft: "ProgramConfigurationDraft") -> "ProgramConfigurationChanges":
    changes = build_configuration_changes(program, draft)
    check = ProgramConfigurationPolicy(program).check(changes.kinds)
    if not check.allowed:
        changes.blocker = check
    if "beneficiary_validator" in changes.settings and changes.settings["beneficiary_validator"] not in dict(
        beneficiary_validator_registry.as_choices()
    ):
        raise ValidationError(_("Choose a valid beneficiary validator."))
    try:
        _set_names(program, changes)
    except ImproperlyConfigured as exc:
        raise ValidationError(
            _("A programme code and office slug are required to name a DataChecker or Fieldset.")
        ) from exc
    changes.risks = _review_risks(program, changes)
    return changes


def prepare_review(program: Program, draft: "ProgramConfigurationDraft") -> "ProgramConfigurationChanges":
    draft.pop("review", None)
    changes = _checked_changes(program, draft)
    blocked = changes.blocker or changes.has_default_errors
    draft["review"] = {
        "id": uuid4().hex,
        "checksum": "" if blocked else _review_checksum(draft, changes),
        "locks": {} if blocked else _lock_ids(changes),
    }
    return changes


def _available_name(model: type[DataChecker] | type[Fieldset], base: str, used: set[str]) -> str:
    field = model._meta.get_field("name")
    name = base[: field.max_length]
    stem = re.sub(r" \(\d+\)$", "", base)
    suffixes = count(2)
    while name in used or model.objects.filter(name=name).exists():
        suffix = f" ({next(suffixes)})"
        name = stem[: field.max_length - len(suffix)] + suffix
    field.clean(name, None)
    used.add(name)
    return name


def _set_names(program: Program, changes: "ProgramConfigurationChanges") -> None:
    checkers = set(BUILTIN_CHECKER_NAMES)
    fieldsets = set(TEMPLATES)
    for scope, change in changes.beneficiaries.items():
        label = "People" if program.is_social_worker_program else scope.title()
        if change.action == "copy":
            change.new_checker_name = _available_name(DataChecker, f"{program.unicef_id} {label}", checkers)
        for item in change.fieldsets:
            if item.action == "create":
                base = f"{program.unicef_id} {label} Custom"
            elif item.action == "copy":
                base = item.member.fieldset.name
                if base in TEMPLATES:
                    base = base.replace("HOPE", program.unicef_id, 1)
            else:
                continue
            item.new_name = _available_name(Fieldset, base, fieldsets)


def _create_named(model: type[DataChecker] | type[Fieldset], name: str, **kwargs: Any) -> Any:
    try:
        return model.objects.create(name=name, **kwargs)
    except IntegrityError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "23505":
            raise
        raise ValidationError(_("A name was taken. Review the configuration again."), code="review_changed") from exc


def _copy_fields(item: "FieldsetChange", target: Fieldset) -> None:
    copies = {}
    masters = {}
    for name, original in item.source_fields.items():
        attrs = original.attrs
        if name in item.fields:
            attrs = _attrs_mapping(attrs) | item.fields[name]
        copies[original.name] = FlexField(
            fieldset=target,
            name=original.name,
            definition_id=original.definition_id,
            attrs=attrs,
            slug=original.slug or slugify(original.name),
            validation=original.validation,
            description=original.description,
            regex=original.regex,
        )
        if original.master_id:
            masters[original.name] = original.master

    # A local override can replace an inherited master. Resolve it by name within this chain only.
    for name, master in masters.items():
        source = item.member.fieldset
        while source and source.pk != master.fieldset_id:
            source = source.extends
        if not source or master.name not in copies:
            raise ValidationError(_("Cannot copy field %(name)s with an external master."), params={"name": name})
    FlexField.objects.bulk_create(list(copies.values()))
    for name, master in masters.items():
        copies[name].master = copies[master.name]
    if masters:
        FlexField.objects.bulk_update([copies[name] for name in masters], ["master"])


def _save_fieldset(item: "FieldsetChange") -> Fieldset:
    target = item.member.fieldset
    if item.action in {"create", "copy"}:
        target = _create_named(
            Fieldset,
            item.new_name,
            group=target.group,
            validation=target.validation,
            description=target.description,
            content_type_id=target.content_type_id,
        )
        if item.action == "copy":
            _copy_fields(item, target)
    elif item.action == "update":
        for name, edit in item.fields.items():
            field = item.source_fields[name]
            field.attrs = _attrs_mapping(field.attrs) | edit
            field.save(update_fields=["attrs", "last_modified"])
    for new in item.new_fields:
        new.fieldset = target
        new.save()
    return target


def _new_member(checker: DataChecker, member: DataCheckerFieldset, fieldset: Fieldset) -> DataCheckerFieldset:
    return DataCheckerFieldset(
        checker=checker,
        fieldset=fieldset,
        prefix=member.prefix,
        order=member.order,
        group=member.group,
        override_group_default_value=member.override_group_default_value,
    )


def _save_checker(program: Program, change: "BeneficiaryChanges") -> tuple[DataChecker, int | None]:
    checker = change.checker
    custom_id = None
    if change.action == "copy":
        checker = _create_named(DataChecker, change.new_checker_name, description=checker.description)
    pending = [(m, m.fieldset) for m in change.reused_members]
    for item in change.fieldsets:
        member = item.member
        if item.action == "remove":
            if change.action == "update":
                member.delete()
            continue
        target = _save_fieldset(item)
        if member is change.custom_member and item.action in {"create", "copy"}:
            custom_id = target.pk
        if change.action == "copy" or not member.pk:
            pending.append((member, target))
        elif item.action == "copy":
            member.fieldset = target
            member.save(update_fields=["fieldset", "last_modified"])
    # Many existing memberships share order=0. Preserve the original PK order on ties.
    pending.sort(key=lambda pair: (pair[0].order, pair[0].pk or 0))
    DataCheckerFieldset.objects.bulk_create([_new_member(checker, member, target) for member, target in pending])
    if change.action == "update":
        invalidate_program(program)
    return checker, custom_id


def _apply(program: Program, changes: "ProgramConfigurationChanges") -> None:
    updates: dict[str, Any] = dict(changes.settings)
    for scope, change in changes.beneficiaries.items():
        checker, custom_id = _save_checker(program, change)
        if checker != change.current:
            updates[f"{scope}_checker"] = checker
        if custom_id is not None:
            program.system_fields["custom_fieldsets"] = {**custom_fieldsets(program), scope: custom_id}
            updates["system_fields"] = program.system_fields
        if change.columns is not None:
            updates[f"{scope}_columns"] = "\n".join(change.columns)
        if change.alien_fields is not None:
            prefix = "hh" if scope == BeneficiaryScope.HOUSEHOLD else "ind"
            updates[f"{prefix}_alien_columns_to_ignore"] = "\n".join(change.alien_fields) or None
        if change.set_defaults or change.clear_defaults:
            defaults = program.get_default_fields_for(SCOPES[scope])
            for name in change.clear_defaults:
                defaults.pop(name, None)
            defaults.update(change.set_defaults)
            by_scope = dict(program.system_fields.get("default_fields") or {})
            by_scope[scope] = defaults
            program.system_fields["default_fields"] = by_scope
            updates["system_fields"] = program.system_fields

    if updates:
        for key, value in updates.items():
            setattr(program, key, value)
        program.save(update_fields=[*updates, "version", "last_modified"])


@transaction.atomic
def save_configuration(
    program: Program,
    draft: "ProgramConfigurationDraft",
    review_id: str,
    *,
    can_change: "Callable[[CountryProgram], bool]",
    user: "User | None" = None,
) -> Program:
    review = draft.get("review")
    if not review or not review["checksum"] or review["id"] != review_id:
        raise ValidationError(_("Open the latest review."), code="stale_review")
    locked = cast(
        "CountryProgram | None",
        CountryProgram.objects.select_for_update()
        .filter(pk=program.pk, country_office_id=program.country_office_id, enabled=True)
        .first(),
    )
    if locked is None or not can_change(locked):
        raise PermissionDenied

    for model in _LOCK_ORDER:
        if ids := review["locks"].get(model.__name__):
            list(model.objects.select_for_update().filter(pk__in=ids).order_by("pk").values_list("pk", flat=True))

    changes = _checked_changes(locked, draft)
    if changes.blocker:
        raise ValidationError(changes.blocker.reason or _("Configuration change is not allowed."), code="blocked")
    if changes.has_default_errors:
        raise ValidationError(_("Some defaults are no longer valid. Review the highlighted fields."), code="blocked")
    if review["locks"] != _lock_ids(changes) or review["checksum"] != _review_checksum(draft, changes):
        raise ValidationError(_("The programme has changed. Review the configuration again."), code="review_changed")
    copies = draft.get("copies", {})
    if not copies.items() <= review.get("mappings", {}).items():
        raise ValidationError(_("Review the selected mappings again."), code="review_changed")
    selected = selected_mappings(locked, changes, copies, user)
    with collect_invalidations() as pending:
        _apply(locked, changes)
        # The programme signal sees a new checker ID even when the rules are unchanged.
        if ChangeKind.VALIDATION not in changes.kinds and any(
            change.is_unchanged_copy for change in changes.beneficiaries.values()
        ):
            pending.discard(locked.pk)
        copy_mappings(locked, selected, user)
    return locked
