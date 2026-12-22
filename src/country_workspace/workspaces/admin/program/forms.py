from typing import TYPE_CHECKING, Any

from django import forms
from django.utils.translation import gettext as _
from hope_flex_fields.exceptions import FlexFieldCreationError  # type: ignore[import-untyped]
from hope_flex_fields.models import DataCheckerFieldset, FieldDefinition, Fieldset, FlexField  # type: ignore[import-untyped]
from hope_flex_fields.utils import namefy  # type: ignore[import-untyped]
from strategy_field.utils import fqn  # type: ignore[import-untyped]

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.required_choice_field import SelectWithEmptyOption
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.models import Batch
from country_workspace.utils.import_flow.records import get_source_ignored_fields, split_ignored_fields
from country_workspace.validators.registry import NoopValidator, beneficiary_validator_registry
from country_workspace.workspaces.models import CountryProgram

from .changes import (
    GROUPS,
    can_modify_checker_in_place,
    can_modify_fieldset_in_place,
    field_targets,
    prepare_fields,
    standard_checkers_for,
    standard_columns,
)
from .draft import (
    SCOPES,
    ProgramConfigurationDraft,
    alien_fields,
    check_settings,
    discard_field_settings,
    edit_draft,
    field_attributes,
    field_edit,
    normalize_alien_fields,
    remove_fieldset,
    select_checker,
    set_default,
)
from .policy import ChangeKind, ProgramConfigurationPolicy
from .validation import field_names, supports_default, validate_structure

if TYPE_CHECKING:
    from hope_flex_fields.models import DataChecker

    from country_workspace.models.program import BeneficiaryScope

    from .changes import BeneficiaryChanges
    from .draft import BeneficiaryDraft, FieldEdit, Members


class SelectColumnsForm(forms.Form):
    columns = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple)
    model_core_fields = [("name", "name"), ("id", "id")]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.checker: "DataChecker" = kwargs.pop("checker")
        super().__init__(*args, **kwargs)
        columns: list[tuple[str, str]] = []
        checker_form_class = self.checker.get_form_class()
        for name, field in checker_form_class.base_fields.items():
            label = getattr(field, "label", "") or name
            suffix = " [file]" if isinstance(field, forms.FileField) else ""
            columns.append((f"flex_fields__{name}", f"{label} ({name}){suffix}"))
        self.fields["columns"].choices = self.model_core_fields + columns


class AlienColumnsForm(forms.Form):
    new_columns = forms.MultipleChoiceField(
        required=False,
        widget=forms.SelectMultiple(),
    )

    def __init__(self, data: list[str] | None = None, existing_columns: list | None = None, **kwargs: Any) -> None:
        super().__init__(data=data, **kwargs)

        if data and "new_columns" in data:
            choices = [(v, v) for v in data.get("new_columns")]
            self.fields["new_columns"].choices = choices
        elif existing_columns:
            choices = [(v, v) for v in existing_columns]
            self.fields["new_columns"].choices = choices
            self.initial["new_columns"] = existing_columns


class SelectIndividualColumnsForm(SelectColumnsForm):
    model_core_fields = [("name", "name"), ("id", "id"), ("household", "household")]


class ProgramForm(forms.ModelForm):
    class Meta:
        model = CountryProgram
        fields = (
            "name",
            "code",
            "status",
            "sector",
            "beneficiary_validator",
            "alien_validation_enabled",
            "household_checker",
            "individual_checker",
            "household_search",
            "individual_search",
            "household_columns",
            "individual_columns",
            "extra_fields",
            "serializer",
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # StrategyField stores an instance, but the form submits its dotted path.
        if field := self.fields.get("beneficiary_validator"):
            self.initial["beneficiary_validator"] = field.prepare_value(self.initial.get("beneficiary_validator"))

    def clean(self) -> dict[str, Any] | None:
        data = super().clean()
        if self.errors or not self.changed_data:
            return data

        validation_fields = {
            "household_checker",
            "individual_checker",
            "beneficiary_validator",
            "alien_validation_enabled",
        }
        kinds = {ChangeKind.VALIDATION} if validation_fields.intersection(self.changed_data) else set()
        check = ProgramConfigurationPolicy(self.instance).check(kinds)
        if not check.allowed:
            raise forms.ValidationError(check.reason or _("Action is not allowed."))
        return data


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
        self.confirmations: set[str] = set()
        self.base_ids: dict[BeneficiaryScope, int] = {}
        check_settings(program, draft)
        social = program.is_social_worker_program
        default_validator = NoopValidator if social else FullHouseholdValidator
        self.initial.update(
            version=draft["version"],
            beneficiary_validator=fqn(program.beneficiary_validator or default_validator),
            alien_validation_enabled=program.alien_validation_enabled,
        )
        self.initial.update(draft["settings"])
        for scope, standard in standard_checkers_for(program).items():
            label = _("People") if social else scope.title()
            current = program.get_checker_for(SCOPES[scope])
            base = current or standard
            if not base:
                raise forms.ValidationError(_("No available DataChecker for %(scope)s."), params={"scope": label})
            choices = {}
            if current and current != standard:
                choices[current.pk] = _("Current — %(name)s") % {"name": current.name}
            if standard:
                choices[standard.pk] = _("Standard — %(name)s") % {"name": standard.name}
            self.base_ids[scope] = base.pk
            selected = draft["beneficiaries"].get(scope, {}).get("checker_id", base.pk)
            if selected not in choices:
                raise forms.ValidationError(_("The selected DataChecker is no longer available."))
            self.fields[f"{scope}_checker"] = forms.TypedChoiceField(
                label=_("%(scope)s DataChecker") % {"scope": label},
                choices=choices,
                initial=selected,
                coerce=int,
            )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if self.errors:
            return data
        candidate = edit_draft(self.draft, data["version"])
        candidate["settings"] = {
            "beneficiary_validator": data["beneficiary_validator"],
            "alien_validation_enabled": data["alien_validation_enabled"],
        }
        candidate["settings"] = check_settings(self.program, candidate)
        for scope, base_id in self.base_ids.items():
            key = f"{scope}_checker"
            confirmed = self.data.get(f"confirm_{key}") == str(data[key])
            try:
                select_checker(candidate, scope, base_id, data[key], confirmed=confirmed)
            except forms.ValidationError as exc:
                self.add_error(key, exc)
            if confirmed or self.has_error(key, "confirm_checker"):
                self.confirmations.add(key)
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
    def __init__(self, name: str, field: "FlexField", initial: dict[str, Any], *, readonly: bool, default: Any) -> None:
        controls: dict[str, forms.Field] = {}
        if not readonly:
            controls["label"] = forms.CharField()
            controls["required"] = forms.BooleanField(required=False)
        if supports_default(field):
            controls["default"] = forms.BooleanField(required=False)
        controls["show"] = forms.BooleanField(required=False)
        for key, control in controls.items():
            label = _("Edit default for %(name)s") % {"name": name} if key == "default" else f"{key.title()} {name}"
            control.widget.attrs["aria-label"] = label
        widget = FieldRowWidget(controls, field_type=field.base_type(), default=default, **initial)
        self.parts = widget.parts
        self.initial_required = initial["required"]
        self.readonly = readonly
        self.default = default
        super().__init__(
            fields=list(controls.values()),
            widget=widget,
            label=name,
            initial=[initial.get(key, False) for key in self.parts],
            require_all_fields=False,
        )

    def alien_warning(self, values: list[Any], *, default: Any, changes_only: bool) -> str | None:
        # A bad label invalidates the whole row. Use the same checkbox value Django renders.
        required = values[self.parts.index("required")] if "required" in self.parts else self.initial_required
        if changes_only and required == self.initial_required and (default is None) == (self.default is None):
            return None
        flags = [_("Required")] if required else []
        if default is not None:
            flags.append(_("Default"))
        suffix = f" ({', '.join(flags)})" if flags else ""
        return _("%(field)s is a DataChecker field.") % {"field": f"{self.label}{suffix}"}

    def compress(self, data_list: list[Any]) -> dict[str, Any]:
        return dict(zip(self.parts, data_list, strict=True))


class FieldTableForm(forms.Form):
    """Edit the active fields of one beneficiary type, keeping disabled groups intact for Undo."""

    def __init__(
        self,
        *args: Any,
        members: "Members",
        step: "BeneficiaryDraft",
        columns: list[str],
        defaults: dict[str, Any],
        reserved: set[str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.columns = set(columns)
        self.flex_fields = validate_structure(members, reserved or set())
        readonly = {
            name
            for member, fields in members
            if member.fieldset.name in GROUPS
            for name in field_names(member, fields).values()
        }
        for name, field in sorted(self.flex_fields.items()):
            key = f"flex_fields__{name}"
            default = step.get("set_defaults", {}).get(name, defaults.get(name))
            values = field_attributes(field)
            if name not in readonly:
                values.update(step.get("fields", {}).get(name, {}))
            show = step.get("columns", {}).get(key, key in self.columns)
            self.fields[key] = FieldRow(
                name,
                field,
                {**values, "show": show},
                readonly=name in readonly,
                default=None if name in step.get("clear_defaults", []) else default,
            )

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

    def apply(self, step: "BeneficiaryDraft") -> list[str]:
        """Apply validated rows to a draft candidate and return the defaults selected for editing."""
        if not self.is_valid():
            raise ValueError("Cannot apply an invalid field table.")
        edits = step.setdefault("fields", {})
        columns = step.setdefault("columns", {})
        new_fields = step.get("new_fields", {})
        new_keys = {namefy(key): key for key in new_fields}
        selected = []
        for key, row in self.cleaned_data.items():
            name = key.removeprefix("flex_fields__")
            if "label" in row:
                values: FieldEdit = {"label": row["label"], "required": row["required"]}
                if draft_name := new_keys.get(name):
                    new_fields[draft_name] = {**new_fields[draft_name], **values}
                elif edit := field_edit(self.flex_fields[name], values):
                    edits[name] = edit
                else:
                    edits.pop(name, None)
            if row["show"] != (key in self.columns):
                columns[key] = row["show"]
            else:
                columns.pop(key, None)
            if row.get("default"):
                selected.append(name)
        if not edits:
            del step["fields"]
        if not columns:
            del step["columns"]
        return selected


class DefaultsForm(forms.Form):
    prefix = "default"

    def __init__(self, *args: Any, table: FieldTableForm, names: list[str], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clearable: set[str] = set()
        self.grouped = False
        for row in table.fields.values():
            if isinstance(row, FieldRow) and "default" in row.parts:
                checkbox = row.widget.widgets[row.parts.index("default")]
                checkbox.attrs.update(disabled=True, checked=row.label in names)
        for name in dict.fromkeys(names):
            row = table.fields.get(f"flex_fields__{name}")
            if not isinstance(row, FieldRow) or "default" not in row.parts:
                raise forms.ValidationError(_("Cannot edit the default for %(name)s.") % {"name": name})
            self.grouped |= row.readonly
            try:
                field = table.flex_fields[name].get_field(required=False)
            except FlexFieldCreationError as exc:
                raise forms.ValidationError(_("Cannot load the field %(name)s.") % {"name": name}) from exc
            if isinstance(field, forms.BooleanField):
                field = forms.TypedChoiceField(
                    choices=[("", _("No default")), ("True", _("Yes")), ("False", _("No"))],
                    coerce=field.clean,
                    empty_value=None,
                    required=False,
                )
            elif row.default is not None:
                self.clearable.add(name)
            field.label = name
            self.fields[name] = field
            self.initial[name] = row.default
            if isinstance(field, forms.ChoiceField):
                self._show_choices(name, field)
        self.cleared = {name for name in self.clearable if self.data.get(f"clear-{name}")}

    def _show_choices(self, name: str, field: forms.ChoiceField) -> None:
        choices = field.widget.choices
        if not isinstance(field, forms.MultipleChoiceField):
            field.widget = SelectWithEmptyOption()
        # Keep obsolete codes visible without making them valid choices.
        values = field.widget.format_value(self[name].value())
        missing = [(v, _("%(code)s (unavailable)") % {"code": v}) for v in values if v and not field.valid_value(v)]
        field.widget.choices = [*choices, *missing] if missing else choices

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        for name in self.cleared:
            # Clear also works when the previous value is no longer valid.
            self.errors.pop(name, None)
            data[name] = None
        for name in data.keys() - self.cleared:
            value = data[name]
            if value is None or (not isinstance(self.fields[name], forms.JSONField) and value in ("", [])):
                if name in self.clearable:
                    self.add_error(name, _("Use Clear to remove this default."))
                elif self.initial[name] is None or self[name].data is None:
                    del data[name]
        return data

    def apply(self, step: "BeneficiaryDraft", original: dict[str, Any]) -> None:
        if self.is_valid():
            for name, value in self.cleaned_data.copy().items():
                try:
                    set_default(step, original, name, value)
                except ValueError:
                    self.add_error(name, _("Enter a valid JSON value."))
        if self.errors:
            raise forms.ValidationError(_("Correct the errors in Defaults."))


class AddFieldForm(forms.Form):
    prefix = "add"
    name = FlexField._meta.get_field("name").formfield(label=_("Field name"))
    label = forms.CharField(label=_("Label"))
    definition = forms.ModelChoiceField(label=_("Type"), queryset=FieldDefinition.objects.only("name").order_by("name"))
    required = forms.BooleanField(label=_("Required"), required=False)

    def __init__(
        self,
        *args: Any,
        program: CountryProgram,
        change: "BeneficiaryChanges",
        members: "Members",
        step: "BeneficiaryDraft",
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        added = step.get("new_fields", {})
        self.added = {namefy(key): key for key in added}
        targets = field_targets(members)
        choices = [("", _("Custom (new fieldset)"))]
        if targets:
            copy_checker = not can_modify_checker_in_place(program, change.checker)
            copies = {item.member.pk for item in change.fieldsets if item.action == "copy"}
            for pk, member in targets.items():
                name = member.fieldset.name
                if copy_checker or pk in copies or not can_modify_fieldset_in_place(member):
                    name = _("%(name)s (copy)") % {"name": name}
                choices.append((str(pk), name))
        self.fields["member_id"] = forms.TypedChoiceField(
            label=_("Add to Fieldset"),
            choices=choices,
            coerce=int,
            empty_value=None,
            required=False,
            initial=next(reversed(added.values()))["member_id"] if added else None,
            widget=forms.Select if targets else forms.HiddenInput,
        )

    def apply(self, step: "BeneficiaryDraft", table: FieldTableForm, removing: str | None) -> None:
        if removing is not None:
            if removing not in self.added:
                raise forms.ValidationError(_("Only newly added fields can be removed."))
            del step["new_fields"][self.added[removing]]
            if not step["new_fields"]:
                del step["new_fields"]
            discard_field_settings(step, [removing])
            return
        if not self.is_valid():
            raise forms.ValidationError(_("Correct the errors in Add field."))
        data = self.cleaned_data
        name = namefy(data["name"])
        if name in table.flex_fields:
            raise forms.ValidationError(_("Field %(name)s already exists.") % {"name": name})
        step.setdefault("new_fields", {})[name] = {
            "definition_id": data["definition"].pk,
            "member_id": data["member_id"],
            "label": data["label"],
            "required": data["required"],
        }


class GroupForm(forms.Form):
    field_prefix = DataCheckerFieldset._meta.get_field("prefix").formfield(label=_("Prefix"))

    def __init__(
        self,
        *args: Any,
        title: str,
        types: tuple[str, ...],
        fieldset: Fieldset | None,
        members: "Members",
        change: "BeneficiaryChanges",
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.title = title
        self.types = types
        self.fieldset = fieldset
        self.fields["field_prefix"].widget.attrs["list"] = f"{self.prefix}-types"
        self.active = {
            f"{self.prefix}:remove:{member.pk or f'new-{i}'}": member
            for i, (member, _) in enumerate(members)
            if fieldset and member.fieldset_id == fieldset.pk
        }
        self.removed = {
            f"{self.prefix}:undo:{item.member.pk}": item
            for item in change.fieldsets
            if item.action == "remove" and item.member.fieldset == fieldset
        }

    def apply(self, step: "BeneficiaryDraft", action: str) -> None:
        if action in self.active:
            remove_fieldset(step, self.active[action])
        elif action in self.removed:
            remove_fieldset(step, self.removed[action].member, undo=True)
        elif self.fieldset and self.is_bound:
            if not self.is_valid():
                raise forms.ValidationError(_("Correct the prefix in %(group)s.") % {"group": self.title})
            prefix = self.cleaned_data["field_prefix"]
            if any(item.member.prefix == prefix for item in self.removed.values()):
                raise forms.ValidationError(_("Use Undo to restore this prefix."))
            step.setdefault("added_fieldsets", []).append({"fieldset_id": self.fieldset.pk, "prefix": prefix})
        else:
            raise forms.ValidationError(_("Invalid document or account action."))


class BeneficiaryForm(forms.Form):
    version = forms.CharField(widget=forms.HiddenInput)
    alien_fields = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=_(
            "These fields are excluded during import and Alien Field validation. Enter one field name per line."
        ),
    )

    def __init__(
        self,
        *args: Any,
        program: CountryProgram,
        draft: ProgramConfigurationDraft,
        scope: "BeneficiaryScope",
        editing: list[str] | None = None,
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
        columns = program.get_columns_for(SCOPES[scope])
        self.standard = standard_columns(program, scope, columns)
        self.fields["columns"] = forms.MultipleChoiceField(
            choices=[(key, key.title() if key != "id" else "ID") for key in self.standard],
            required=False,
            widget=forms.CheckboxSelectMultiple,
        )
        self.original_aliens = alien_fields(program, scope)
        self.initial.update(
            version=draft["version"],
            columns=[key for key in self.standard if step.get("columns", {}).get(key, key in columns)],
            alien_fields="\n".join(step.get("alien_fields", self.original_aliens)),
        )
        self.ignored = split_ignored_fields(self.initial["alien_fields"])
        self.original_defaults = program.get_default_fields_for(SCOPES[scope])
        data = self.data if self.is_bound else None
        self.table = FieldTableForm(
            data,
            members=members,
            reserved=change.removed_fields,
            step=step,
            columns=columns,
            defaults=self.original_defaults,
        )
        self.defaults = DefaultsForm(data, table=self.table, names=editing) if editing else None
        self.applied_defaults: dict[str, Any] = {}
        self.action = self.data.get("action", "")
        self.removing = self.action.removeprefix("remove_field:") if self.action.startswith("remove_field:") else None
        self.add_field = None
        self.groups: dict[str, GroupForm] = {}
        if not editing:
            self.add_field = AddFieldForm(
                data if self.action == "add_field" else None, program=program, change=change, members=members, step=step
            )
            if scope == "individual":
                templates = Fieldset.objects.filter(name__in=GROUPS).in_bulk(field_name="name")
                for key, title, name, types in (
                    ("documents", _("Documents"), constants.DOCUMENT_FIELDSET_NAME, constants.DOCUMENT_TYPES),
                    ("accounts", _("Accounts"), constants.ACCOUNT_FIELDSET_NAME, constants.ACCOUNT_TYPES),
                ):
                    self.groups[key] = GroupForm(
                        data if self.action == f"{key}:add" else None,
                        prefix=key,
                        title=title,
                        types=types,
                        fieldset=templates.get(name),
                        members=members,
                        change=change,
                    )
        self.group = self.groups.get(self.action.partition(":")[0])
        self.active_names = self.table.flex_fields.keys()

    def clean_alien_fields(self) -> list[str]:
        raw = self.cleaned_data["alien_fields"] if "alien_fields" in self.data else self.initial["alien_fields"]
        names = normalize_alien_fields(raw.splitlines())
        self.ignored = split_ignored_fields("\n".join(names))
        return names

    def _change_fields(self, candidate: ProgramConfigurationDraft, step: "BeneficiaryDraft") -> None:
        form = self.group or self.add_field
        if not form or (not self.group and self.removing is None and not form.is_bound):
            return
        try:
            if self.group:
                self.group.apply(step, self.action)
            elif self.add_field:
                self.add_field.apply(step, self.table, self.removing)
            change, members = prepare_fields(self.program, candidate, self.scope, self.standard_checker)
            self.active_names = validate_structure(members, change.removed_fields).keys()
        except forms.ValidationError as exc:
            if form.is_bound and not form.errors:
                if self.group:
                    form.add_error("field_prefix", exc.messages)
                    raise forms.ValidationError(
                        _("Correct the prefix in %(group)s.") % {"group": self.group.title}
                    ) from exc
                form.add_error(None, exc.messages)
                raise forms.ValidationError(_("Correct the errors in Add field.")) from exc
            raise forms.ValidationError(exc.messages) from exc

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if not self.table.is_valid():
            raise forms.ValidationError(_("Correct the errors in the field table."))
        if self.errors:
            return data
        candidate = edit_draft(self.draft, data["version"])
        steps = candidate["beneficiaries"]
        step = steps.setdefault(self.scope, {})
        changes = step.setdefault("columns", {})
        for key in self.standard:
            selected = key in data["columns"]
            if selected != (key in self.table.columns):
                changes[key] = selected
            else:
                changes.pop(key, None)
        self.selected = self.table.apply(step)
        self._change_fields(candidate, step)
        keys = (f"flex_fields__{name}" for name in self.active_names)
        if not data["columns"] and not any(changes.get(key, key in self.table.columns) for key in keys):
            raise forms.ValidationError(_("Select at least one column."))
        if self.action == "edit_defaults" and not self.selected:
            raise forms.ValidationError(_("Select at least one field to edit its default."))
        if self.defaults and self.action != "cancel_defaults":
            self.defaults.apply(step, self.original_defaults)
            self.applied_defaults = self.defaults.cleaned_data
        if data["alien_fields"] != self.original_aliens:
            step["alien_fields"] = data["alien_fields"]
        else:
            step.pop("alien_fields", None)
        if not step:
            del steps[self.scope]
        self.draft = candidate
        return data

    def alien_warnings(self, *, changes_only: bool = False) -> list[str]:
        previous = split_ignored_fields(self.initial["alien_fields"])
        only_changes = changes_only and self.ignored == previous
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
        if only_changes:
            return warnings

        names = self.ignored | previous | split_ignored_fields("\n".join(self.original_aliens))
        if names:
            warnings.extend(
                _("Constance will still exclude %(fields)s from %(source)s imports if removed here.")
                % {"source": source.label, "fields": ", ".join(sorted(overlap))}
                for source in Batch.BatchSource
                if (overlap := names & get_source_ignored_fields(SCOPES[self.scope], source))
            )
        return warnings


class MassDefaultsForm(forms.Form):
    def __init__(self, *args: Any, checker: "DataChecker", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        source_form = checker.get_form()()
        for field in source_form.fields.values():
            field.required = False
        self.fields.update(source_form.fields)


class DedupSettingsForm(forms.Form):
    def __init__(self, *args: Any, settings: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name, value in settings.items():
            self.fields[name] = forms.FloatField(
                min_value=0,
                max_value=1,
                required=True,
                initial=value,
                widget=forms.NumberInput(attrs={"step": "0.01"}),
            )

    def get_payload(self) -> dict[str, float]:
        return {name: float(value) for name, value in self.cleaned_data.items()}
