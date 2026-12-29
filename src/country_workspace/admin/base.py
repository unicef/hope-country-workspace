from admin_extra_buttons.mixins import ExtraButtonsMixin
from adminfilters.mixin import AdminAutoCompleteSearchMixin, AdminFiltersMixin
from django.contrib import admin
from django import forms
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest

from adminactions import actions

from ..contrib.hope.collision import invalidate_identity_checks, invalidate_removed_identities
from ..models import Household, Individual


class BaseModelAdmin(ExtraButtonsMixin, AdminAutoCompleteSearchMixin, AdminFiltersMixin, admin.ModelAdmin):
    @property
    def media(self) -> forms.Media:
        base = super().media
        return base + forms.Media(
            js=[],
            css={
                "screen": [
                    "admin/admin_extra.css",
                ],
            },
        )


class BeneficiaryAdmin(BaseModelAdmin):
    exclude = ("system_fields",)

    def save_model(
        self, request: HttpRequest, obj: Household | Individual, form: forms.ModelForm, change: bool
    ) -> None:
        if not change or {"batch", "removed", "flex_fields"}.intersection(form.changed_data):
            batch_ids = set() if obj.removed else {obj.batch_id}
            if change and not form.initial["removed"] and obj.system_fields.get("identity_collision"):
                batch_ids.add(form.initial["batch"])
            invalidate_identity_checks(self.model, batch_ids)
        super().save_model(request, obj, form, change)

    def _invalidate_deleted(self, queryset: QuerySet) -> None:
        invalidate_removed_identities(queryset)
        if self.model is Household:
            invalidate_removed_identities(Individual.objects.filter(household__in=queryset))

    def delete_model(self, request: HttpRequest, obj: Household | Individual) -> None:
        self._invalidate_deleted(self.model.objects.filter(pk=obj.pk))
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet) -> None:
        self._invalidate_deleted(queryset)
        super().delete_queryset(request, queryset)


actions.add_to_site(admin.site)
