from typing import Any

from constance.admin import Config, ConstanceAdmin
from constance.forms import ConstanceForm
from django.conf import settings
from django.contrib import admin
from django.forms import TypedChoiceField
from hope_flex_fields.models import DataChecker

from country_workspace.contrib.hope.constants import CHECKER_DEFAULTS

admin.site.unregister([Config])


class ConfigForm(ConstanceForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        checkers = dict(DataChecker.objects.order_by("name").values_list("pk", "name"))
        for key, _ in CHECKER_DEFAULTS.values():
            choices = {0: "---------", **checkers}
            # Prevent accidental reset if the configured DataChecker was deleted.
            if pk := self.initial.get(key):
                choices.setdefault(pk, f"Missing DataChecker (#{pk})")
            self.fields[key] = TypedChoiceField(
                label=key, choices=choices, coerce=int, disabled=self.fields[key].disabled
            )


class MaskedDefaultsConstanceAdmin(ConstanceAdmin):
    """Constance admin that masks defaults for configured secret keys."""

    change_list_form = ConfigForm

    def get_config_value(
        self,
        name: str,
        options: tuple[Any, ...],
        form: Any,
        initial: dict[str, Any],
    ) -> dict[str, Any]:
        config_value = super().get_config_value(name, options, form, initial)

        masked = set(getattr(settings, "CONSTANCE_MASKED_DEFAULTS", ()))
        if name not in masked:
            return config_value

        mask = getattr(settings, "CONSTANCE_DEFAULTS_MASK", "***")
        config_value["default"] = config_value["raw_default"] = mask
        config_value["value"] = config_value["initial"] = ""
        return config_value


admin.site.register([Config], MaskedDefaultsConstanceAdmin)
