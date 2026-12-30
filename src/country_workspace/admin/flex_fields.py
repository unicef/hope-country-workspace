from collections.abc import Callable, Iterable
from typing import Any

from admin_extra_buttons.decorators import button
from django.contrib import admin
from django.http import HttpRequest, HttpResponse

from hope_flex_fields.admin import DataCheckerAdmin, FieldsetAdmin, FlexFieldAdmin
from hope_flex_fields.models import DataChecker, Fieldset, FlexField

from country_workspace.contrib.hope.geo import AdminLevelChoice
from country_workspace.signals import collect_invalidations
from country_workspace.state import state
from country_workspace.workspaces.forms import SelectTenantForm

OFFICE_FORM_PREFIX = "office"
_OFFICE_FORM_ATTR = "_cw_office_form"

type ButtonView = Callable[[Any, HttpRequest, str], HttpResponse]


class CollectInvalidationsMixin:
    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method == "POST":
            with collect_invalidations():
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)


def has_admin_area_fields(fields: Iterable[FlexField]) -> bool:
    """Return True if any field is an admin area choice (its options depend on the Office)."""
    return any(
        isinstance(ft := field.definition.field_type, type) and issubclass(ft, AdminLevelChoice) for field in fields
    )


class OfficeScopedActionsMixin:
    """Let Staff Administration pick the Office used for admin area choices in Validate/Test actions.

    The Office is applied only while the action runs; the Workspace selection is not changed.
    """

    def _admin_area_fields_present(self, obj: Any) -> bool:
        raise NotImplementedError

    def _get_office_form(self, request: HttpRequest, obj: Any) -> SelectTenantForm | None:
        if not self._admin_area_fields_present(obj):
            return None
        field_name = f"{OFFICE_FORM_PREFIX}-tenant"
        data = request.POST if request.method == "POST" else request.GET
        initial = {"tenant": getattr(state.tenant, "pk", None)}
        if field_name in data:
            return SelectTenantForm(data, prefix=OFFICE_FORM_PREFIX, initial=initial, request=request)
        return SelectTenantForm(prefix=OFFICE_FORM_PREFIX, initial=initial, request=request)

    def run_with_office(self, request: HttpRequest, pk: str, view: ButtonView) -> HttpResponse:
        obj = self.get_object(request, pk)  # type: ignore[attr-defined]
        if not (form := self._get_office_form(request, obj)):
            return view(self, request, pk)
        setattr(request, _OFFICE_FORM_ATTR, form)
        if form.is_bound:
            office = form.cleaned_data["tenant"] if form.is_valid() else None
        else:
            office = state.tenant
        with state.set(tenant=office):
            return view(self, request, pk)

    def get_common_context(self, request: HttpRequest, pk: str | None = None, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_common_context(request, pk, **kwargs)  # type: ignore[misc]
        ctx["office_form"] = getattr(request, _OFFICE_FORM_ATTR, None)
        return ctx


admin.site.unregister(DataChecker)
admin.site.unregister(Fieldset)
admin.site.unregister(FlexField)


@admin.register(DataChecker)
class CWDataCheckerAdmin(OfficeScopedActionsMixin, CollectInvalidationsMixin, DataCheckerAdmin):
    def _admin_area_fields_present(self, obj: DataChecker) -> bool:
        return has_admin_area_fields(field for __, field in obj.get_fields())

    @button()
    def validate(self, request: HttpRequest, pk: str) -> HttpResponse:
        return self.run_with_office(request, pk, DataCheckerAdmin.validate.func)

    @button()
    def test(self, request: HttpRequest, pk: str) -> HttpResponse:
        return self.run_with_office(request, pk, DataCheckerAdmin.test.func)


@admin.register(Fieldset)
class CWFieldsetAdmin(OfficeScopedActionsMixin, CollectInvalidationsMixin, FieldsetAdmin):
    def _admin_area_fields_present(self, obj: Fieldset) -> bool:
        return has_admin_area_fields(obj.get_fields())

    @button()
    def test(self, request: HttpRequest, pk: str) -> HttpResponse:
        return self.run_with_office(request, pk, FieldsetAdmin.test.func)

    @button(label="Fields")
    def all_fields(self, request: HttpRequest, pk: str) -> HttpResponse:
        impl = FieldsetAdmin.all_fields.func
        if request.method == "POST":
            with collect_invalidations():
                return impl(self, request, pk)
        return impl(self, request, pk)


@admin.register(FlexField)
class CWFlexFieldAdmin(CollectInvalidationsMixin, FlexFieldAdmin):
    pass
