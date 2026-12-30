from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django_select2.forms import Select2Widget  # type: ignore[import-untyped]
from hope_flex_fields.models import DataCheckerFieldset, FieldDefinition, Fieldset, FlexField  # type: ignore[import-untyped]
from hope_flex_fields.utils import namefy  # type: ignore[import-untyped]
from strategy_field.utils import fqn  # type: ignore[import-untyped]

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.account_attachments import AccountAttachmentsField
from country_workspace.contrib.hope.beneficiary_reference import BeneficiaryReferenceModelChoiceField
from country_workspace.contrib.hope.required_choice_field import SelectWithEmptyOption
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.utils.import_flow.records import split_ignored_fields
from country_workspace.utils.json import json_checksum
from country_workspace.validators.registry import beneficiary_validator_registry
from country_workspace.workspaces.models import CountryProgram

from .changes import prepare_fields, standard_checkers_for, standard_columns
from .constants import GROUPS, SCOPES
from .draft import (
    ProgramConfigurationDraft,
    alien_fields,
    check_settings,
    discard_field_settings,
    edit_draft,
    field_attributes,
    field_edit,
    new_draft,
    normalize_alien_fields,
    remove_fieldset,
    select_checker,
    set_default,
)
from .labels import beneficiary_label, column_label, format_value, group_label
from .validation import default_field, field_names, supports_default, validate_structure

if TYPE_CHECKING:
    from country_workspace.models.program import BeneficiaryScope

    from .changes import BeneficiaryChanges
    from .draft import BeneficiaryDraft, FieldEdit, Members


_CORRECT_ERRORS = gettext_lazy("Please correct the errors below.")
_UNAVAILABLE_CHECKER = gettext_lazy("The selected DataChecker is no longer available.")


class ProgramSettingsForm(forms.Form):
    version = forms.CharField(widget=forms.HiddenInput)
    beneficiary_validator = forms.ChoiceField(
        label=_("Beneficiary Validator"), choices=beneficiary_validator_registry.as_choices
    )
    alien_validation_enabled = forms.BooleanField(label=_("Alien Validation Enabled"), required=False)

    def __init__(self, *args: Any, program: CountryProgram, draft: ProgramConfigurationDraft, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.program = program
        self.draft = draft
        self.confirmations: dict[str, dict[str, Any]] = {}
        check_settings(program, draft)
        self.initial.update(version=draft["version"], alien_validation_enabled=program.alien_validation_enabled)
        if program.is_social_worker_program:
            del self.fields["beneficiary_validator"]
        else:
            self.initial["beneficiary_validator"] = fqn(program.beneficiary_validator or FullHouseholdValidator)
        self.initial.update(draft["settings"])
        self.settings_fields = self.visible_fields()
        self.checker_fields: list[forms.BoundField] = []
        self.checkers_changed = False
        self.base_ids: dict[BeneficiaryScope, int] = {}
        self.standards = standard_checkers_for(program)
        for scope, standard in self.standards.items():
            label = beneficiary_label(program, scope)
            current = program.get_checker_for(SCOPES[scope])
            base = current or standard
            if not base:
                raise forms.ValidationError(_("No available DataChecker for %(scope)s."), params={"scope": label})
            self.base_ids[scope] = base.pk
            choices = {base.pk: base.name}
            if standard and standard.pk != base.pk:
                choices[standard.pk] = _("%(name)s (default)") % {"name": standard.name}
            selected = draft["beneficiaries"].get(scope, {}).get("checker_id", base.pk)
            if selected not in choices:
                raise forms.ValidationError(_UNAVAILABLE_CHECKER)
            key = f"{scope}_checker"
            selectable = len(choices) > 1
            self.fields[key] = forms.TypedChoiceField(
                label=_("%(scope)s DataChecker") % {"scope": label},
                choices=choices,
                initial=selected,
                coerce=int,
                widget=forms.Select if selectable else forms.HiddenInput,
                error_messages={"invalid_choice": _UNAVAILABLE_CHECKER},
            )
            if selectable:
                self.checker_fields.append(self[key])
            if selected != base.pk:
                self.checkers_changed = True

    def _field_types(self, draft: ProgramConfigurationDraft, scope: "BeneficiaryScope") -> dict[str, type[forms.Field]]:
        change, members = prepare_fields(self.program, draft, scope, self.standards[scope])
        fields = validate_structure(members, change.removed_fields)
        return {name: field.definition.field_type for name, field in fields.items()}

    def _switch_checker(
        self, candidate: ProgramConfigurationDraft, scope: "BeneficiaryScope", selected: int
    ) -> list[str]:
        base_id = self.base_ids[scope]
        pending = candidate["beneficiaries"].get(scope, {}).get("set_defaults", {})
        if not pending:
            return select_checker(candidate, scope, base_id, selected)

        # Compare the active fields, including draft additions. Only carried settings keep their baselines.
        checksums = candidate["checksums"].copy()
        for setting in ("columns", "defaults", "alien_fields"):
            checksums.pop(f"{scope}:{setting}", None)
        source = self._field_types({**candidate, "checksums": checksums}, scope)
        target = new_draft()
        target["beneficiaries"][scope] = {"checker_id": selected}
        types = self._field_types(target, scope)
        kept = {name: value for name, value in pending.items() if name in types and types[name] is source.get(name)}
        discarded = select_checker(candidate, scope, base_id, selected, defaults=kept)
        if kept:
            # Pin the field types used for the transfer, even when going straight to Review.
            candidate["checksums"] = target["checksums"] | candidate["checksums"]
        return discarded

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if self.errors:
            return data
        candidate = edit_draft(self.draft, data["version"])
        candidate["settings"] = {"alien_validation_enabled": data["alien_validation_enabled"]}
        if "beneficiary_validator" in data:
            candidate["settings"]["beneficiary_validator"] = data["beneficiary_validator"]
        candidate["settings"] = check_settings(self.program, candidate)
        for scope in self.standards:
            key = f"{scope}_checker"
            selected = data[key]
            if selected == self.fields[key].initial:
                continue
            try:
                discarded = self._switch_checker(candidate, scope, selected)
            except forms.ValidationError as exc:
                raise forms.ValidationError(exc.messages) from exc
            if discarded:
                # The same target may now discard different defaults, even within the same category.
                kept = candidate["beneficiaries"].get(scope, {}).get("set_defaults", {})
                value = json_checksum((data["version"], scope, selected, discarded, sorted(kept)))
                self.confirmations[key] = {"categories": discarded, "value": value}
                if self.data.get(f"confirm_{key}") != value:
                    self.add_error(key, _("Discard these changes"))
        if not self.errors:
            self.draft = candidate
        return data


class FieldRowWidget(forms.MultiWidget):
    template_name = "workspace/program/wizard/field_row.html"

    def __init__(self, controls: dict[str, forms.Field], **context: Any) -> None:
        self.parts = tuple(controls)
        self.context = context
        super().__init__({key: control.widget for key, control in controls.items()})

    def get_context(self, name: str, value: Any, attrs: Any) -> dict[str, Any]:
        context = super().get_context(name, value, attrs)
        controls = dict(zip(self.parts, context["widget"]["subwidgets"], strict=True))
        return {**context, **self.context, "controls": controls}


class FieldRow(forms.MultiValueField):
    def __init__(self, name: str, field: "FlexField", initial: "FieldEdit", *, readonly: bool, default: Any) -> None:
        controls: dict[str, forms.Field] = {}
        if not readonly:
            controls["label"] = forms.CharField()
            controls["required"] = forms.BooleanField(required=False)
        for key, control in controls.items():
            control.widget.attrs["aria-label"] = f"{key.title()} {name}"
        widget = FieldRowWidget(controls, field_type=field.definition.name, **initial)
        self.parts = widget.parts
        self.initial_required = initial["required"]
        self.readonly = readonly
        self.default = default
        self.field_type = field.definition.field_type
        self.can_default = supports_default(field)
        super().__init__(
            fields=list(controls.values()),
            widget=widget,
            label=name,
            initial=[initial.get(key) for key in self.parts],
            required=not readonly,
            require_all_fields=False,
        )

    def default_display(self) -> str:
        return format_value(self.default, field_type=self.field_type)

    def alien_warning(self, values: list[Any], *, default: Any, changes_only: bool) -> str | None:
        # A bad label invalidates the whole row. Use the same checkbox value Django renders.
        required = values[self.parts.index("required")] if "required" in self.parts else self.initial_required
        if changes_only and required == self.initial_required and (default is None) == (self.default is None):
            return None
        message = (
            _("%(field)s is a required DataChecker field.") if required else _("%(field)s is a DataChecker field.")
        )
        warning = message % {"field": self.label}
        return warning if default is None else f"{warning} {_('It has a default value.')}"

    def compress(self, data_list: list[Any]) -> dict[str, Any]:
        return dict(zip(self.parts, data_list, strict=True))


class FieldTableForm(forms.Form):
    """Edit the active fields of one beneficiary type, keeping disabled groups intact for Undo."""

    def __init__(
        self,
        *args: Any,
        members: "Members",
        step: "BeneficiaryDraft",
        defaults: dict[str, Any],
        reserved: set[str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.added = {namefy(key): key for key in step.get("new_fields", {})}
        self.defaults: dict[str, FieldRow] = {}
        defaults = defaults | step.get("set_defaults", {})
        for name in step.get("clear_defaults", []):
            defaults.pop(name, None)
        self.flex_fields = validate_structure(members, reserved or set())
        self.groups = {
            i: (member, sorted(field_names(member, fields).values()))
            for i, (member, fields) in enumerate(members)
            if member.fieldset.name in GROUPS
        }
        readonly = {name for _, names in self.groups.values() for name in names}
        for name, field in sorted(self.flex_fields.items()):
            values = field_attributes(field)
            if name not in readonly:
                values.update(step.get("fields", {}).get(name, {}))
            row = self.fields[f"flex_fields__{name}"] = FieldRow(
                name,
                field,
                values,
                readonly=name in readonly,
                default=defaults.get(name),
            )
            if name in defaults:
                self.defaults[name] = row

    def default_row(self, name: str, *, clear: bool = False) -> FieldRow:
        row = self.fields.get(f"flex_fields__{name}")
        if isinstance(row, FieldRow) and (name in self.defaults if clear else row.can_default):
            return row
        raise forms.ValidationError(_("Cannot edit the default for %(name)s.") % {"name": name})

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        prefix = self.add_prefix("")
        for key in self.data:
            if key.startswith(f"{prefix}flex_fields__"):
                name, part = key.removeprefix(prefix).rsplit("_", 1)
                row = self.fields.get(name)
                if not isinstance(row, FieldRow) or part not in row.parts:
                    raise forms.ValidationError(_("Unknown or read-only field."))
        return data

    def apply(self, step: "BeneficiaryDraft") -> None:
        if not self.is_valid():
            raise ValueError("Cannot apply an invalid field table.")
        edits = step.setdefault("fields", {})
        new_fields = step.get("new_fields", {})
        for key, row in self.cleaned_data.items():
            if not row:
                continue
            name = key.removeprefix("flex_fields__")
            if draft_name := self.added.get(name):
                new_fields[draft_name] = {**new_fields[draft_name], **row}
            elif edit := field_edit(self.flex_fields[name], row):
                edits[name] = edit
            else:
                edits.pop(name, None)
        if not edits:
            del step["fields"]


class DefaultForm(forms.Form):
    prefix = "default"

    def __init__(self, *args: Any, table: FieldTableForm, name: str, office_id: int, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = name
        self.row = table.default_row(name)
        field = default_field(name, table.flex_fields[name], office_id)
        self.boolean = isinstance(field, forms.BooleanField)
        if self.boolean:
            field = forms.TypedChoiceField(
                choices=[("", _("No default")), ("True", _("Yes")), ("False", _("No"))],
                coerce=field.clean,
                empty_value=None,
                required=False,
            )
        field.label = name
        self.fields[name] = field
        self.initial[name] = self._initial_value(field, self.row.default)
        if isinstance(field, forms.ChoiceField):
            self._show_choices(name, field)

    @staticmethod
    def _initial_value(field: forms.Field, value: Any) -> Any:
        if value is not None and not isinstance(field, forms.JSONField):
            try:
                field.to_python(value)
            except (forms.ValidationError, TypeError, AttributeError):
                # The old value is still visible and can be cleared outside the editor.
                return None
        return value

    def _show_choices(self, name: str, field: forms.ChoiceField) -> None:
        choices = field.widget.choices
        if not isinstance(field, forms.MultipleChoiceField):
            field.widget = SelectWithEmptyOption()
        # Keep obsolete codes visible without making them valid choices.
        values = field.widget.format_value(self[name].value())
        missing = [(v, _("%(code)s (unavailable)") % {"code": v}) for v in values if v and not field.valid_value(v)]
        field.widget.choices = [*choices, *missing] if missing else choices

    def apply(self, step: "BeneficiaryDraft", original: dict[str, Any]) -> None:
        name = self.name
        if self.is_valid():
            value = self.cleaned_data[name]
            empty = value is None or (not isinstance(self.fields[name], forms.JSONField) and value in ("", []))
            if empty and self.row.default is not None and not self.boolean:
                self.add_error(name, _("Choose Cancel edit, then Clear to remove this default."))
            elif empty and (self.row.default is None or self[name].data is None):
                del self.cleaned_data[name]
            else:
                try:
                    set_default(step, original, name, value)
                except ValueError:
                    self.add_error(name, _("Enter a valid JSON value."))
        if self.errors:
            raise forms.ValidationError(_CORRECT_ERRORS)


class AddFieldForm(forms.Form):
    prefix = "add"
    name = FlexField._meta.get_field("name").formfield(label=_("Field Name"))
    definition = forms.ModelChoiceField(
        label=_("Type"),
        queryset=FieldDefinition.objects.exclude(
            field_type__in=(AccountAttachmentsField, BeneficiaryReferenceModelChoiceField)
        )
        .only("name")
        .order_by("name"),
        empty_label=_("Select type"),
        widget=Select2Widget(attrs={"data-width": "style"}),
    )
    label = forms.CharField(label=_("Label"))
    required = forms.BooleanField(label=_("Required"), required=False)

    def clean_name(self) -> str:
        return namefy(self.cleaned_data["name"])

    def apply(self, step: "BeneficiaryDraft", table: FieldTableForm, removing: str | None) -> None:
        if removing is not None:
            if removing not in table.added:
                raise forms.ValidationError(_("Only newly added fields can be removed."))
            del step["new_fields"][table.added[removing]]
            if not step["new_fields"]:
                del step["new_fields"]
            discard_field_settings(step, [removing])
            return
        if not self.is_valid():
            raise forms.ValidationError(_CORRECT_ERRORS)
        data = self.cleaned_data
        name = data["name"]
        if name in table.flex_fields:
            raise forms.ValidationError(_("Field %(name)s already exists.") % {"name": name})
        step.setdefault("new_fields", {})[name] = {
            "definition_id": data["definition"].pk,
            "label": data["label"],
            "required": data["required"],
        }


class GroupForm(forms.Form):
    field_prefix = DataCheckerFieldset._meta.get_field("prefix").formfield(required=True)

    def __init__(
        self,
        *args: Any,
        title: str,
        types: tuple[str, ...],
        fieldset: Fieldset | None,
        table: FieldTableForm,
        change: "BeneficiaryChanges",
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.title = title
        self.fieldset = fieldset
        field = self.fields["field_prefix"]
        if self.prefix == "documents":
            field.label, placeholder = _("Document type"), _("e.g. national_id")
        else:
            field.label, placeholder = _("Account type"), _("e.g. bank")
        field.widget.attrs.update(list=f"{self.prefix}-types", placeholder=placeholder)
        self.active = {}
        self.type_codes = {}
        for i, (member, names) in table.groups.items():
            if fieldset and member.fieldset_id == fieldset.pk:
                rows = [table[f"flex_fields__{name}"] for name in names]
                action = f"{self.prefix}:remove:{member.pk or f'new-{i}'}"
                self.active[action] = (member, rows)
                self.type_codes[action] = group_label(member.prefix)
        self.removed = {}
        for item in change.fieldsets:
            if item.action == "remove" and item.member.fieldset == fieldset:
                action = f"{self.prefix}:undo:{item.member.pk}"
                self.removed[action] = item
                self.type_codes[action] = group_label(item.member.prefix)
        self.used_codes = {code.lower() for code in self.type_codes.values()}
        self.types = [code for code in types if code.lower() not in self.used_codes]

    def clean_field_prefix(self) -> str:
        code = self.cleaned_data["field_prefix"].strip("_").lower()
        if not code or "%s" in code:
            raise forms.ValidationError(_("Enter a valid type."))
        if any(self.type_codes[action].lower() == code for action in self.removed):
            raise forms.ValidationError(_("Use Undo to restore this type."))
        if code in self.used_codes:
            raise forms.ValidationError(_("This type has already been added."))
        return f"{code}_"

    def apply(self, step: "BeneficiaryDraft", action: str) -> None:
        if action in self.active:
            remove_fieldset(step, self.active[action][0])
        elif action in self.removed:
            remove_fieldset(step, self.removed[action].member, undo=True)
        elif self.fieldset and self.is_bound:
            if not self.is_valid():
                raise forms.ValidationError(_CORRECT_ERRORS)
            step.setdefault("added_fieldsets", []).append(
                {"fieldset_id": self.fieldset.pk, "prefix": self.cleaned_data["field_prefix"]}
            )
        else:
            raise forms.ValidationError(_("Invalid document or account action."))


class BeneficiaryForm(forms.Form):
    show_all_columns = False
    version = forms.CharField(widget=forms.HiddenInput)
    new_alien_field = forms.CharField(label=_("Field name"), required=False)
    columns = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)
    alien_fields = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)

    def __init__(
        self,
        *args: Any,
        program: CountryProgram,
        draft: ProgramConfigurationDraft,
        scope: "BeneficiaryScope",
        editing: str | None = None,
        focus: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        check_settings(program, draft)
        self.program = program
        self.standard_checker = standard_checkers_for(program)[scope]
        change, members = prepare_fields(program, draft, scope, self.standard_checker)
        self.scope = scope
        self.draft = draft
        step = draft["beneficiaries"].get(scope, {})
        self.original_defaults = program.get_default_fields_for(SCOPES[scope])
        data = self.data if self.is_bound else None
        self.table = FieldTableForm(
            data,
            members=members,
            reserved=change.removed_fields,
            step=step,
            defaults=self.original_defaults,
        )
        self.action = self.data.get("action", "")
        self.initial["version"] = draft["version"]
        self._init_columns(step)
        self._init_alien_fields(step)
        self.default_rows = self.table.defaults.values()
        self.editor = None
        if editing:
            self.editor = DefaultForm(data, table=self.table, name=editing, office_id=program.country_office_id)
            self.default_input = self.editor[editing]
        self.applied_defaults: dict[str, Any] = {}
        self.removing = self.action.removeprefix("remove_field:") if self.action.startswith("remove_field:") else None
        self.add_field = None if editing else AddFieldForm(data if self.action == "add_field" else None)
        self._init_groups(change, editing or focus)
        self.active_names = self.table.flex_fields.keys()

    def _init_columns(self, step: "BeneficiaryDraft") -> None:
        columns = self.program.get_columns_for(SCOPES[self.scope])
        self.original_columns = set(columns)
        self.standard = standard_columns(self.program, self.scope, columns)
        self.column_keys = [*self.standard, *self.table.fields]
        field = cast("forms.MultipleChoiceField", self.fields["columns"])
        field.choices = [(key, column_label(self.program, key)) for key in self.column_keys]
        edits = step.get("columns", {})
        self.initial["columns"] = [key for key in self.column_keys if edits.get(key, key in self.original_columns)]

    def _init_alien_fields(self, step: "BeneficiaryDraft") -> None:
        self.fields["new_alien_field"].required = self.action == "add_alien_field"
        self.original_aliens = alien_fields(self.program, self.scope)
        ignored = step.get("alien_fields", self.original_aliens)
        names = normalize_alien_fields(self.original_aliens + ignored)
        field = cast("forms.MultipleChoiceField", self.fields["alien_fields"])
        field.choices = [(name, name) for name in names]
        self.initial["alien_fields"] = ignored
        self.ignored = self.previous_ignored = split_ignored_fields("\n".join(ignored))

    def _init_groups(self, change: "BeneficiaryChanges", focus: str | None) -> None:
        self.groups: dict[str, GroupForm] = {}
        self.focused_member = None
        if self.scope == "individual":
            self.focused_member = next((m for m, names in self.table.groups.values() if focus in names), None)
            templates = Fieldset.objects.filter(name__in=GROUPS).in_bulk(field_name="name")
            for key, title, name, types in (
                ("documents", _("Documents"), constants.DOCUMENT_FIELDSET_NAME, constants.DOCUMENT_TYPES),
                ("accounts", _("Accounts"), constants.ACCOUNT_FIELDSET_NAME, constants.ACCOUNT_TYPES),
            ):
                self.groups[key] = GroupForm(
                    self.data if self.action == f"{key}:add" else None,
                    prefix=key,
                    title=title,
                    types=types,
                    fieldset=templates.get(name),
                    table=self.table,
                    change=change,
                )
        self.focus_fields = bool(focus and not self.focused_member)
        self.group = self.groups.get(self.action.partition(":")[0])

    def field_rows(self) -> list[forms.BoundField]:
        if not self.groups:
            return list(self.table)
        return [row for row in self.table if isinstance(row.field, FieldRow) and not row.field.readonly]

    def clean_alien_fields(self) -> list[str]:
        new = self.cleaned_data.get("new_alien_field", "").replace(",", "\n")
        names = normalize_alien_fields(self.cleaned_data["alien_fields"] + new.splitlines())
        self.ignored = split_ignored_fields("\n".join(names))
        return names

    def _change_fields(self, candidate: ProgramConfigurationDraft, step: "BeneficiaryDraft") -> None:
        form: GroupForm | AddFieldForm
        try:
            if self.group:
                form = self.group
                form.apply(step, self.action)
            elif self.add_field and (self.add_field.is_bound or self.removing is not None):
                form = self.add_field
                form.apply(step, self.table, self.removing)
            else:
                return
            change, members = prepare_fields(self.program, candidate, self.scope, self.standard_checker)
            self.active_names = validate_structure(members, change.removed_fields).keys()
        except forms.ValidationError as exc:
            if form.is_bound and not form.errors and (not self.group or self.group.fieldset):
                form.add_error("field_prefix" if self.group else None, exc.messages)
                raise forms.ValidationError(_CORRECT_ERRORS) from exc
            raise forms.ValidationError(exc.messages) from exc

    def _change_default(self, step: "BeneficiaryDraft") -> None:
        if self.editor:
            if self.action != "cancel_defaults":
                self.editor.apply(step, self.original_defaults)
                self.applied_defaults = self.editor.cleaned_data
        elif self.action.startswith(("edit_default:", "clear_default:")):
            action, name = self.action.split(":", 1)
            self.table.default_row(name, clear=action == "clear_default")
            if action == "clear_default":
                set_default(step, self.original_defaults, name, None)
                self.applied_defaults[name] = None

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if not self.table.is_valid():
            raise forms.ValidationError(_CORRECT_ERRORS)
        if self.errors:
            return data
        candidate = edit_draft(self.draft, data["version"])
        steps = candidate["beneficiaries"]
        step = steps.setdefault(self.scope, {})
        changes = step.setdefault("columns", {})
        selected = set(data["columns"])
        # Keep the choices of temporarily removed groups for Undo.
        for key in self.column_keys:
            if (key in selected) != (key in self.original_columns):
                changes[key] = key in selected
            else:
                changes.pop(key, None)
        if not changes:
            del step["columns"]
        self.table.apply(step)
        self._change_fields(candidate, step)
        keys = (f"flex_fields__{name}" for name in self.active_names)
        if not selected.intersection(self.standard) and not any(
            changes.get(key, key in self.original_columns) for key in keys
        ):
            self.show_all_columns = True
            raise forms.ValidationError(_("Select at least one column."))
        self._change_default(step)
        if set(data["alien_fields"]) != set(self.original_aliens):
            step["alien_fields"] = data["alien_fields"]
        else:
            step.pop("alien_fields", None)
        if not step:
            del steps[self.scope]
        self.draft = candidate
        return data

    def alien_warnings(self, *, changes_only: bool = False) -> list[str]:
        only_changes = changes_only and self.ignored == self.previous_ignored
        warnings = []
        for name in sorted(self.ignored):
            if changes_only and name not in self.active_names:
                continue
            key = f"flex_fields__{name}"
            field = self.table.fields.get(key)
            if isinstance(field, FieldRow) and (
                warning := field.alien_warning(
                    self.table[key].value(),
                    default=self.applied_defaults.get(name, field.default),
                    changes_only=only_changes,
                )
            ):
                warnings.append(warning)
        return warnings
