import json
from typing import Any

from django import forms
from django.utils.translation import gettext as _

from country_workspace.models.program import BeneficiaryScope, Program


def beneficiary_label(program: Program, scope: str) -> str:
    bg = program.beneficiary_group
    if scope == BeneficiaryScope.HOUSEHOLD:
        return (bg and bg.group_label) or _("Household")
    return (bg and bg.member_label) or (_("People") if program.is_social_worker_program else _("Individual"))


def column_label(program: Program, name: str) -> str:
    if name == "household":
        return beneficiary_label(program, name)
    return {"name": _("Name"), "id": _("ID")}.get(name, name.removeprefix("flex_fields__"))


def group_label(prefix: str) -> str:
    return prefix.strip("_") or _("No prefix")


def format_value(value: Any, *, field_type: type[forms.Field] = forms.Field, as_json: bool = False) -> str:
    if not as_json and not issubclass(field_type, forms.JSONField):
        if isinstance(value, bool):
            return _("Yes") if value else _("No")
        if isinstance(value, str) and value.strip():
            return value
        if (
            isinstance(value, list)
            and value
            and issubclass(field_type, forms.MultipleChoiceField)
            and all(isinstance(code, str) and code.strip() and "," not in code for code in value)
        ):
            return ", ".join(value)
    return json.dumps(value, ensure_ascii=False)
