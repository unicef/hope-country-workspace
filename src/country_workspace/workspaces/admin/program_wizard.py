from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from constance import config as constance_config
from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, FieldDefinition, Fieldset, FlexField

from country_workspace.validators.registry import NoopValidator, beneficiary_validator_registry

if TYPE_CHECKING:
    from country_workspace.models import Program


class ProgramWizardStep1Form(forms.Form):
    """Step 1 of programme configuration wizard."""

    beneficiary_validator = forms.ChoiceField(
        required=False,
        label=_("Beneficiary validator"),
        choices=[],
        help_text=_("Validator to use to validate the whole beneficiary/household."),
    )

    def __init__(self, *args: Any, program: Program, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.program = program
        self._validator_by_name = {v.__name__: v for v in beneficiary_validator_registry}
        self.fields["beneficiary_validator"].choices = [(name, name) for name in self._validator_by_name]

        current = program.beneficiary_validator
        if not current:
            current_name = NoopValidator.__name__
        else:
            current_name = current.__name__ if isinstance(current, type) else type(current).__name__
        if current_name in self._validator_by_name:
            self.fields["beneficiary_validator"].initial = current_name

    def clean_beneficiary_validator(self) -> str:
        value = (self.cleaned_data.get("beneficiary_validator") or "").strip()
        if value and value not in self._validator_by_name:
            raise forms.ValidationError(_("Select a valid beneficiary validator."))
        return value

    def save(self) -> None:
        program = self.program
        key = self.cleaned_data.get("beneficiary_validator")
        validator = self._validator_by_name.get(key, NoopValidator)
        program.beneficiary_validator = validator
        program.save(update_fields=["beneficiary_validator"])


@dataclass
class WizardScope:
    key: str
    label: str
    checker_attr: str
    columns_attr: str
    alien_attr: str
    default_setting: str


def get_wizard_scopes(program: Program) -> list[WizardScope]:
    """Return wizard scopes (household/individual) for the given program."""
    bg = program.beneficiary_group
    hh_label = (bg.group_label if bg else None) or _("Household")
    ind_label = (bg.member_label if bg else None) or _("Individual")
    scopes: list[WizardScope] = []
    if not program.is_social_worker_program:
        scopes.append(
            WizardScope(
                key="household",
                label=str(hh_label),
                checker_attr="household_checker",
                columns_attr="household_columns",
                alien_attr="hh_alien_columns_to_ignore",
                default_setting="DEFAULT_HOUSEHOLD_DATACHECKER_PK",
            )
        )
    scopes.append(
        WizardScope(
            key="individual",
            label=str(ind_label),
            checker_attr="individual_checker",
            columns_attr="individual_columns",
            alien_attr="ind_alien_columns_to_ignore",
            default_setting=(
                "DEFAULT_PEOPLE_DATACHECKER_PK"
                if program.is_social_worker_program
                else "DEFAULT_INDIVIDUAL_DATACHECKER_PK"
            ),
        )
    )
    return scopes


def get_scope_for_program(program: Program, scope_key: str) -> WizardScope:
    for scope in get_wizard_scopes(program):
        if scope.key == scope_key:
            return scope
    raise ValueError(f"Unknown scope: {scope_key}")


def get_default_checker(scope: WizardScope) -> DataChecker:
    pk = int(getattr(constance_config, scope.default_setting, 0) or 0)
    if pk <= 0:
        raise ValueError(_("Default DataChecker is not configured for %(scope)s.") % {"scope": scope.label})
    checker = DataChecker.objects.filter(pk=pk).first()
    if not checker:
        raise ValueError(_("Configured default DataChecker (%(pk)s) was not found.") % {"pk": pk})
    return checker


def _unique_name(model: type, field: str, base: str, max_length: int = 200) -> str:
    name = (base or "checker")[:max_length]
    candidate = name
    n = 1
    while model.objects.filter(**{field: candidate}).exists():
        suffix = f" ({n})"
        candidate = f"{name[: max_length - len(suffix)]}{suffix}"
        n += 1
    return candidate


@transaction.atomic
def clone_checker_for_program(  # noqa: C901
    *, program: Program, scope: WizardScope, source: DataChecker, selected_fields: list[str] | None = None
) -> DataChecker:
    """Clone a datachecker into a programme-specific checker.

    All fields are cloned so the checker is fully editable/independent; selection
    is handled by program columns (display/usage), not by dropping fields.
    """
    base_name = f"{program.name} - {scope.label} checker"
    checker = DataChecker.objects.create(name=_unique_name(DataChecker, "name", base_name))
    memberships = source.members.select_related("fieldset").order_by("order", "id").all()
    for membership in memberships:
        source_fs = membership.fieldset
        fields = list(source_fs.fields.select_related("definition", "master").order_by("id").all())
        if not fields:
            continue
        cloned_fs = Fieldset.objects.create(
            name=_unique_name(Fieldset, "name", f"{source_fs.name} - {program.pk}"),
            description=getattr(source_fs, "description", "") or "",
            extends=getattr(source_fs, "extends", None),
            content_type=getattr(source_fs, "content_type", None),
            group=getattr(source_fs, "group", "") or "",
            validation=getattr(source_fs, "validation", "") or "",
        )
        # copy fields, remap masters
        old_to_new: dict[int, FlexField] = {}
        for field in fields:
            new_field = FlexField.objects.create(
                name=field.name,
                description=getattr(field, "description", "") or "",
                attrs=getattr(field, "attrs", {}) or {},
                regex=getattr(field, "regex", "") or "",
                validation=getattr(field, "validation", "") or "",
                fieldset=cloned_fs,
                definition=field.definition,
                master=None,
            )
            old_to_new[field.pk] = new_field
        # second pass for master links
        for field in fields:
            if field.master_id and field.master_id in old_to_new:
                new_field = old_to_new.get(field.pk)
                new_master = old_to_new.get(field.master_id)
                if new_field and new_master and new_field.master_id != new_master.pk:
                    new_field.master = new_master
                    new_field.save(update_fields=["master"])

        dcf_kwargs: dict[str, Any] = {
            "checker": checker,
            "fieldset": cloned_fs,
            "prefix": getattr(membership, "prefix", "") or "",
        }
        # optional fields depending on hope_flex_fields version
        if hasattr(membership, "group"):
            dcf_kwargs["group"] = membership.group
        if hasattr(membership, "override_group_default_value"):
            dcf_kwargs["override_group_default_value"] = membership.override_group_default_value
        elif hasattr(membership, "override_group_default"):
            dcf_kwargs["override_group_default"] = membership.override_group_default
        if hasattr(membership, "order"):
            dcf_kwargs["order"] = membership.order
        DataCheckerFieldset.objects.create(**dcf_kwargs)
    return checker


def _field_type_choices() -> list[tuple[str, str]]:
    from hope_flex_fields.registry import field_registry

    return [(field_registry.get_name(entry), field_registry.get_name(entry)) for entry in field_registry]


class AddFieldForm(forms.Form):
    name = forms.CharField(label=_("Field name"), max_length=100)
    label = forms.CharField(label=_("Label"), max_length=200, required=False)
    field_type = forms.ChoiceField(label=_("Type"), choices=[])
    required = forms.BooleanField(label=_("Required"), required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["field_type"].choices = _field_type_choices()


def add_custom_field(*, checker: DataChecker, name: str, label: str, field_type: str, required: bool) -> FlexField:
    from hope_flex_fields.registry import field_registry

    membership = checker.members.select_related("fieldset").order_by("order", "id").first()
    if not membership:
        fs = Fieldset.objects.create(name=_unique_name(Fieldset, "name", f"{checker.name} custom"))
        DataCheckerFieldset.objects.create(checker=checker, fieldset=fs, prefix="")
        membership = checker.members.select_related("fieldset").get(fieldset=fs)

    try:
        field_cls = field_registry.get(field_type)
    except Exception:  # noqa: BLE001
        field_cls = forms.CharField

    # Reuse an existing FieldDefinition for this field type; do not create new type definitions.
    definition = FieldDefinition.objects.filter(field_type=field_cls).first()
    if not definition:
        raise ValueError(f"No existing FieldDefinition found for field type {field_type}.")

    safe_name = name.strip().replace(" ", "_").lower()
    final_name = safe_name
    n = 1
    while FlexField.objects.filter(fieldset=membership.fieldset, name=final_name).exists():
        final_name = f"{safe_name}_{n}"
        n += 1

    return FlexField.objects.create(
        name=final_name,
        description="",
        attrs={"label": label or final_name, "required": bool(required)},
        regex="",
        validation="",
        fieldset=membership.fieldset,
        definition=definition,
    )


def get_checker_field_rows(checker: DataChecker) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for fs in checker.members.select_related("fieldset").order_by("order", "id").all():
        for field in fs.fieldset.fields.select_related("definition").order_by("id").all():
            full_name = f"{fs.prefix}{field.name}"
            attrs = field.attrs or {}
            label = attrs.get("label") or field.name
            definition = field.definition
            type_name = getattr(definition.field_type, "__name__", str(definition.field_type))
            rows.append(
                {
                    "name": full_name,
                    "label": str(label),
                    "type": type_name,
                    "required": bool(attrs.get("required")),
                    "field_id": field.pk,
                    "prefix": fs.prefix or "",
                    "field_name": field.name,
                }
            )
    # dedupe while preserving order
    seen: set[str] = set()
    result = []
    for row in rows:
        if row["name"] in seen:
            continue
        seen.add(row["name"])
        result.append(row)
    return result


def apply_field_edits(*, checker: DataChecker, post_data: Any) -> dict[str, str]:  # noqa: C901
    """Apply inline edits (name/label/required) from the wizard table.

    Returns a mapping of old full field name -> new full field name.
    """
    rename_map: dict[str, str] = {}
    selected = set(post_data.getlist("columns"))
    for membership in checker.members.select_related("fieldset").order_by("order", "id").all():
        prefix = membership.prefix or ""
        for field in membership.fieldset.fields.all():
            old_full = f"{prefix}{field.name}"
            posted_name = post_data.get(f"field_name__{old_full}")
            posted_label = post_data.get(f"field_label__{old_full}")
            posted_required = post_data.get(f"field_required__{old_full}")

            # Skip untouched/unposted rows (e.g. fields not cloned/visible in form)
            if posted_name is None and posted_label is None and posted_required is None:
                continue

            new_name = (posted_name or old_full).strip()
            if prefix and new_name.startswith(prefix):
                new_name = new_name[len(prefix) :]
            new_name = new_name.replace(" ", "_")
            if not new_name:
                new_name = field.name

            # ensure uniqueness within fieldset
            candidate = new_name
            n = 1
            while FlexField.objects.filter(fieldset=field.fieldset, name=candidate).exclude(pk=field.pk).exists():
                candidate = f"{new_name}_{n}"
                n += 1
            new_name = candidate

            attrs = dict(field.attrs or {})
            attrs["label"] = (posted_label or "").strip() or new_name
            # required is editable only for selected rows; unchecked/disabled posts nothing
            if old_full in selected:
                attrs["required"] = posted_required == "on"

            updates = []
            if field.name != new_name:
                field.name = new_name
                updates.append("name")
            if field.attrs != attrs:
                field.attrs = attrs
                updates.append("attrs")
            if updates:
                field.save(update_fields=updates)

            rename_map[old_full] = f"{prefix}{new_name}"

    return rename_map
