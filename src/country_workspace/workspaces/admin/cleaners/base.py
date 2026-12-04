from collections.abc import Iterable
from typing import TYPE_CHECKING

from django import forms

if TYPE_CHECKING:
    from country_workspace.types import Beneficiary


def update_checksum(records: Iterable["Beneficiary"], initial_fields: set[str]) -> set[str]:
    """Update checksums for the records and return the fields to persist."""
    fields = set(initial_fields)
    for record in records:
        if update_fields := record.update_checksum(initial_fields):
            fields.update(update_fields)
    return fields


class BaseActionForm(forms.Form):
    action = forms.CharField(widget=forms.HiddenInput)
    select_across = forms.BooleanField(widget=forms.HiddenInput, required=False)
    _selected_action = forms.CharField(widget=forms.MultipleHiddenInput)
