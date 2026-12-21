from typing import TYPE_CHECKING, Any

from django import forms
from django.utils.translation import gettext as _

from country_workspace.workspaces.models import CountryProgram

from .policy import ChangeKind, ProgramConfigurationPolicy

if TYPE_CHECKING:
    from hope_flex_fields.models import DataChecker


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
