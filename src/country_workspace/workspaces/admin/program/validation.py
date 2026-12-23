from functools import partial
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.text import slugify
from django.utils.translation import gettext as _
from hope_flex_fields.exceptions import FlexFieldCreationError  # type: ignore[import-untyped]
from hope_flex_fields.fields import IdentityField  # type: ignore[import-untyped]

from country_workspace.contrib.hope.account_attachments import AccountAttachmentsField
from country_workspace.contrib.hope.geo import AdminLevelChoice

from .draft import field_attributes

if TYPE_CHECKING:
    from hope_flex_fields.models import DataCheckerFieldset, FlexField  # type: ignore[import-untyped]

    from .draft import Members


def field_names(member: "DataCheckerFieldset", fields: list["FlexField"]) -> dict[str, str]:
    prefix = member.prefix
    try:
        member._meta.get_field("prefix").clean(prefix, member)
        if "%s" in prefix:
            return {f.name: prefix % f.name for f in fields}
        return {f.name: f"{prefix}{f.name}" for f in fields}
    except ValidationError as exc:
        raise ValidationError({"prefix": exc}) from exc
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError({"prefix": _("Invalid field name format in prefix.")}) from exc


def validate_structure(members: "Members", reserved: set[str]) -> dict[str, "FlexField"]:
    result: dict[str, FlexField] = {}
    has_duplicate_names = False
    identity_count = 0
    groups: set[str] = set()
    root: set[str] = set()
    for member, fields in members:
        names = field_names(member, fields)
        if len(names) != len(fields) or len({f.slug or slugify(f.name) for f in fields}) != len(fields):
            raise ValidationError(_("Field names and slugs must be unique within a fieldset."))
        if conflicts := reserved.intersection(names.values()):
            raise ValidationError(_("Undo the removal to restore field %(name)s.") % {"name": min(conflicts)})

        # Match FlexFieldGroupingMixin.get_grouping_info(), including explicit empty groups.
        group = member.fieldset.group if member.group is None else member.group
        if member.prefix and group:
            groups.add(group)
        else:
            root.update(names.values())

        # Report checker-wide errors only after fieldset and group conflicts.
        if not result.keys().isdisjoint(names.values()):
            has_duplicate_names = True
        for field in fields:
            result[names[field.name]] = field
            identity_count += issubclass(field.definition.field_type, IdentityField)

    if conflicts := groups & root:
        raise ValidationError(_("Field %(name)s conflicts with an active group.") % {"name": min(conflicts)})
    if has_duplicate_names:
        raise ValidationError(_("Field names are not unique"))
    if identity_count > 1:
        raise ValidationError(_("Only one IdentityField is allowed per DataChecker."))
    return result


def supports_default(field: "FlexField") -> bool:
    return not issubclass(
        field.definition.field_type, (IdentityField, forms.ModelChoiceField, AccountAttachmentsField, forms.FileField)
    )


def default_field(name: str, field: "FlexField", office_id: int) -> forms.Field:
    try:
        result = field.get_field(required=False)
    except FlexFieldCreationError as exc:
        raise ValidationError(_("Cannot load the field %(name)s.") % {"name": name}) from exc
    if isinstance(result, AdminLevelChoice):
        result.validators.append(partial(result.validate_with_parent, office_id))
    return result


def validate_defaults(
    fields: dict[str, "FlexField"],
    defaults: dict[str, Any],
    required_overrides: dict[str, bool],
    office_id: int,
    *,
    incoming: set[str],
) -> dict[str, list[str]]:
    """Collect errors per field so Review can show all affected defaults."""
    errors = {}
    for name, value in defaults.items():
        field = fields[name]
        if not supports_default(field):
            errors[name] = [_("This field does not support defaults.")]
            continue
        try:
            form_field = default_field(name, field, office_id)
            boolean = isinstance(form_field, forms.BooleanField)
            # BooleanField.clean("0") returns False, but CheckboxInput reads the same string as True.
            if name in incoming and boolean and value is not None and not isinstance(value, bool):
                errors[name] = [_("Choose Yes or No, or clear this default.")]
                continue
            # On import, JSONField parses strings again and converts empty containers to None.
            if isinstance(form_field, forms.JSONField) and (isinstance(value, str) or value in ({}, [])):
                errors[name] = [_("Use a non-empty JSON object or array, a number, true or false.")]
                continue
            if required_overrides.get(name, field_attributes(field)["required"]):
                form_field.required = True
                form_field.error_messages["required"] = (
                    _('This field is required and only accepts "Yes". Change or clear the default.')
                    if boolean
                    else _("This field is required. Change or clear the default.")
                )
            form_field.clean(value)
        except ValidationError as exc:
            errors[name] = exc.messages
        except (TypeError, AttributeError):
            errors[name] = [_("This default is incompatible with the field type. Change or clear it.")]
    return errors
