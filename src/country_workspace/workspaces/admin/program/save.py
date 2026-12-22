import re
from itertools import count
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify
from django.utils.translation import gettext as _
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, Fieldset, FlexField  # type: ignore[import-untyped]
from hope_flex_fields.models.flexfield import _attrs_mapping  # type: ignore[import-untyped]

from country_workspace.models.program import BeneficiaryScope, Program
from country_workspace.signals import collect_invalidations, invalidate_program
from country_workspace.validators.registry import beneficiary_validator_registry
from country_workspace.workspaces.models import CountryProgram

from .changes import STANDARD_CHECKERS, TEMPLATES, build_configuration_changes
from .draft import SCOPES, configuration_checksum
from .mappings import copy_mappings, selected_mappings
from .policy import ChangeKind, ProgramConfigurationPolicy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from country_workspace.models import User

    from .changes import BeneficiaryChanges, FieldsetChange, ProgramConfigurationChanges
    from .draft import ProgramConfigurationDraft


_LOCK_ORDER = (DataChecker, Fieldset, DataCheckerFieldset, FlexField)


def _lock_ids(changes: "ProgramConfigurationChanges") -> dict[str, list[int]]:
    """Keep only IDs required to repeat the reviewed decisions under row locks."""
    ids: dict[str, set[int]] = {model.__name__: set() for model in _LOCK_ORDER}
    for change in changes.beneficiaries.values():
        if change.fieldsets and change.checker.name not in STANDARD_CHECKERS:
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
    reset = "beneficiary_validator" in changes.settings or any(
        change.action != "keep" for change in changes.beneficiaries.values()
    )
    risks = {}
    for scope, records in (
        (BeneficiaryScope.HOUSEHOLD, program.households),
        (BeneficiaryScope.INDIVIDUAL, program.individuals),
    ):
        active = records.filter(removed=False)
        change = changes.beneficiaries.get(scope)
        if reset and active.filter(last_checked__isnull=False).exists():
            risks[f"{scope}_reset"] = True
        if (not reset or (change and change.removed_fields)) and active.exists():
            risks[f"{scope}_active"] = True
    return risks


def _review_checksum(draft: "ProgramConfigurationDraft", changes: "ProgramConfigurationChanges") -> str:
    actions = {
        scope: (
            change.action,
            [(item.member.pk, item.action) for item in change.fieldsets],
            sorted(change.removed_fields),
            sorted(change.removed_images),
        )
        for scope, change in changes.beneficiaries.items()
    }
    return configuration_checksum(
        (draft["version"], draft["settings"], draft["beneficiaries"], draft["checksums"], actions, changes.risks)
    )


def _checked_changes(program: Program, draft: "ProgramConfigurationDraft") -> "ProgramConfigurationChanges":
    changes = build_configuration_changes(program, draft)
    check = ProgramConfigurationPolicy(program).check(changes.kinds)
    if not check.allowed:
        raise ValidationError(check.reason or _("Configuration change is not allowed."), code="blocked")
    if "beneficiary_validator" in changes.settings and changes.settings["beneficiary_validator"] not in dict(
        beneficiary_validator_registry.as_choices()
    ):
        raise ValidationError(_("Choose a valid beneficiary validator."))
    changes.risks = _review_risks(program, changes)
    return changes


def prepare_review(program: Program, draft: "ProgramConfigurationDraft") -> "ProgramConfigurationChanges":
    draft.pop("review", None)
    changes = _checked_changes(program, draft)
    draft["review"] = {
        "id": uuid4().hex,
        "checksum": _review_checksum(draft, changes),
        "locks": _lock_ids(changes),
    }
    return changes


def _fieldset_key(scope: BeneficiaryScope, item: "FieldsetChange") -> str:
    return f"{scope}_fieldset_{item.member.pk or 'custom'}"


def name_targets(
    changes: "ProgramConfigurationChanges",
) -> "Iterator[tuple[str, BeneficiaryScope, FieldsetChange | None]]":
    for scope, change in changes.beneficiaries.items():
        if change.action == "copy":
            yield f"{scope}_checker", scope, None
        for item in change.fieldsets:
            if item.action in {"copy", "create"}:
                yield _fieldset_key(scope, item), scope, item


def _names(program: Program, changes: "ProgramConfigurationChanges", supplied: dict[str, str] | None) -> dict[str, str]:
    used = {DataChecker: set(STANDARD_CHECKERS), Fieldset: set(TEMPLATES)}
    names = {}
    for key, scope, item in name_targets(changes):
        model = Fieldset if item else DataChecker
        field = model._meta.get_field("name")
        if supplied is not None:
            base = field.clean(supplied.get(key, "").strip(), None)
        elif item and item.action == "copy":
            base = item.member.fieldset.name
            if base in TEMPLATES:
                base = base.replace("HOPE", program.unicef_id, 1)
        else:
            label = "People" if program.is_social_worker_program else scope.title()
            base = f"{program.unicef_id} {label}" + (" Custom" if item else "")

        name = base[: field.max_length]
        stem = re.sub(r" \(\d+\)$", "", base)
        suffixes = count(2)
        while name in used[model] or model.objects.filter(name=name).exists():
            if supplied is not None:
                raise ValidationError({key: _("This name is already taken or reserved.")})
            suffix = f" ({next(suffixes)})"
            name = stem[: field.max_length - len(suffix)] + suffix
        used[model].add(name)
        names[key] = name
    if supplied is not None and supplied.keys() != names.keys():
        raise ValidationError(_("The requested names do not match the review."))
    return names


def suggested_names(program: Program, changes: "ProgramConfigurationChanges") -> dict[str, str]:
    return _names(program, changes, None)


def _create_named(model: type[DataChecker] | type[Fieldset], key: str, names: dict[str, str], **kwargs: Any) -> Any:
    try:
        return model.objects.create(name=names[key], **kwargs)
    except IntegrityError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "23505":
            raise
        raise ValidationError({key: _("This name is already taken.")}) from exc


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


def _save_fieldset(scope: BeneficiaryScope, item: "FieldsetChange", names: dict[str, str]) -> Fieldset:
    target = item.member.fieldset
    if item.action in {"create", "copy"}:
        target = _create_named(
            Fieldset,
            _fieldset_key(scope, item),
            names,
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


def _attach(checker: DataChecker, member: DataCheckerFieldset, fieldset: Fieldset) -> None:
    DataCheckerFieldset.objects.create(
        checker=checker,
        fieldset=fieldset,
        prefix=member.prefix,
        order=member.order,
        group=member.group,
        override_group_default_value=member.override_group_default_value,
    )


def _save_checker(
    program: Program, scope: BeneficiaryScope, change: "BeneficiaryChanges", names: dict[str, str]
) -> DataChecker:
    checker = change.checker
    if change.action == "copy":
        checker = _create_named(DataChecker, f"{scope}_checker", names, description=checker.description)
    pending = [(m, m.fieldset) for m in change.reused_members]
    for item in change.fieldsets:
        member = item.member
        if item.action == "remove":
            if change.action == "update":
                member.delete()
                invalidate_program(program)
            continue
        target = _save_fieldset(scope, item, names)
        if change.action == "copy" or not member.pk:
            pending.append((member, target))
        elif item.action == "copy":
            member.fieldset = target
            member.save(update_fields=["fieldset", "last_modified"])
    # Many existing memberships share order=0. Preserve the original PK order on ties.
    for member, target in sorted(pending, key=lambda pair: (pair[0].order, pair[0].pk or 0)):
        _attach(checker, member, target)
    return checker


def _apply(program: Program, changes: "ProgramConfigurationChanges", names: dict[str, str]) -> None:
    updates: dict[str, Any] = dict(changes.settings)
    for scope, change in changes.beneficiaries.items():
        checker = _save_checker(program, scope, change, names)
        if checker != change.current:
            updates[f"{scope}_checker"] = checker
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
def save_configuration(  # noqa: PLR0913
    program: Program,
    draft: "ProgramConfigurationDraft",
    review_id: str,
    names: dict[str, str],
    *,
    can_change: "Callable[[CountryProgram], bool]",
    user: "User | None" = None,
) -> Program:
    review = draft.get("review")
    if not review or not review["checksum"] or review["id"] != review_id:
        raise ValidationError(_("Open the latest review."), code="stale_review")
    try:
        locked = cast(
            "CountryProgram",
            CountryProgram.objects.select_for_update().get(
                pk=program.pk,
                country_office_id=program.country_office_id,
                enabled=True,
            ),
        )
    except CountryProgram.DoesNotExist as exc:
        raise PermissionDenied from exc
    if not can_change(locked):
        raise PermissionDenied

    for model in _LOCK_ORDER:
        if ids := review["locks"].get(model.__name__):
            list(model.objects.select_for_update().filter(pk__in=ids).order_by("pk").values_list("pk", flat=True))

    changes = _checked_changes(locked, draft)
    if review["locks"] != _lock_ids(changes) or review["checksum"] != _review_checksum(draft, changes):
        raise ValidationError(_("The programme has changed. Review the configuration again."), code="review_changed")
    checked_names = _names(locked, changes, names)
    copies = draft.get("copies", {})
    if not copies.items() <= review.get("mappings", {}).items():
        raise ValidationError(_("Review the selected mappings again."), code="review_changed")
    selected = selected_mappings(locked, changes, copies, user)
    with collect_invalidations():
        _apply(locked, changes, checked_names)
        copy_mappings(locked, selected, user)
    return locked
