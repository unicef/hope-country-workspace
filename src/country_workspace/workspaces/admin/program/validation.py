import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.text import slugify
from django.utils.translation import gettext as _
from hope_flex_fields.admin.datachecker import DataCheckerFieldsetFormset  # type: ignore[import-untyped]
from hope_flex_fields.fields import IdentityField  # type: ignore[import-untyped]
from hope_flex_fields.models import DataCheckerFieldset, Fieldset, FlexField  # type: ignore[import-untyped]

from country_workspace.contrib.hope.account_attachments import AccountAttachmentsField

if TYPE_CHECKING:
    from .draft import Members


def _fieldset(fields: list[FlexField]) -> SimpleNamespace:
    """Expose the effective fields, including unsaved additions, to hope-flex-fields."""
    return SimpleNamespace(get_fields=lambda: fields, get_fieldnames=lambda: [field.name for field in fields])


def field_names(member: DataCheckerFieldset, fields: list[FlexField]) -> dict[str, str]:
    try:
        member._meta.get_field("prefix").clean(member.prefix, member)
        return Fieldset.get_prefixed_field_map(_fieldset(fields), member.prefix)
    except ValidationError as exc:
        raise ValidationError({"prefix": exc}) from exc
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError({"prefix": _("Invalid field name format in prefix.")}) from exc


def validate_structure(members: "Members", reserved: set[str]) -> dict[str, FlexField]:
    inline_forms = []
    result: list[tuple[str, FlexField]] = []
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
        result.extend((names[f.name], f) for f in fields)
        inline_forms.append(SimpleNamespace(cleaned_data={"fieldset": _fieldset(fields), "prefix": member.prefix}))

    if conflicts := groups & root:
        raise ValidationError(_("Field %(name)s conflicts with an active group.") % {"name": min(conflicts)})
    DataCheckerFieldsetFormset.clean(SimpleNamespace(forms=inline_forms))
    return dict(result)


def supports_default(field: FlexField) -> bool:
    cls = field.definition.field_type
    if issubclass(cls, (IdentityField, forms.ModelChoiceField, AccountAttachmentsField, forms.FileField)):
        return False
    return cls is forms.IntegerField or issubclass(
        cls, (forms.CharField, forms.BooleanField, forms.DateField, forms.ChoiceField)
    )


def validate_defaults(fields: dict[str, FlexField], defaults: dict[str, Any], edited: set[str]) -> None:
    """Revalidate changed and transferred values with the current choices and validators."""
    errors = {}
    for name, value in defaults.items():
        field = fields[name]
        if not supports_default(field):
            if name in edited:
                errors[name] = [_("This field does not support defaults.")]
            continue
        form_field = field.get_field(required=False)
        try:
            form_field.clean(json.dumps(value) if isinstance(form_field, forms.JSONField) else value)
        except ValidationError as exc:
            errors[name] = exc.messages
    if errors:
        raise ValidationError(errors)
