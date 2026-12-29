from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING

from django import forms

from country_workspace.contrib.hope.collision import invalidate_identity_checks

if TYPE_CHECKING:
    from country_workspace.types import Beneficiary


def update_checksum(records: Iterable["Beneficiary"], initial_fields: set[str]) -> set[str]:
    """Update checksums for the records and return the fields to persist."""
    fields = set(initial_fields)
    for record in records:
        if update_fields := record.update_checksum(initial_fields):
            fields.update(update_fields)
    return fields


def bulk_update_flex_fields(
    model: type["Beneficiary"], records: Collection["Beneficiary"], targets: Collection[str]
) -> None:
    """Persist cleaned fields and invalidate the affected batch identity checks."""
    invalidate_identity_checks(model, {record.batch_id for record in records}, fields=targets)
    fields = update_checksum(records, {"flex_fields"})
    model.objects.bulk_update(records, fields, batch_size=1000)


class BaseActionForm(forms.Form):
    action = forms.CharField(widget=forms.HiddenInput)
    select_across = forms.BooleanField(widget=forms.HiddenInput, required=False)
    _selected_action = forms.CharField(widget=forms.MultipleHiddenInput)
