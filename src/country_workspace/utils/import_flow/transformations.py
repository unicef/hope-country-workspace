from typing import TYPE_CHECKING

from country_workspace.models import Batch, Individual, Transformer
from country_workspace.utils.flex_fields import normalize_field_types
from country_workspace.utils.import_flow.normalization import get_normalizable_field_types
from country_workspace.utils.import_flow.structural_fields import enforce_locked_fields

if TYPE_CHECKING:
    from django import forms
    from django.db.models import QuerySet
    from country_workspace.types import Beneficiary  # pyright: ignore[reportMissingModuleSource]


def _get_transformer(batch: Batch, transformer_id: int | None) -> Transformer | None:
    if not transformer_id:
        return None
    return batch.country_office.transformers.filter(pk=transformer_id).first()


def _apply_transformer(
    qs: "QuerySet[Beneficiary]", transformer: Transformer | None, *, normalize_types: bool = False
) -> int:
    """Apply a transformer and optionally normalize changed records before saving."""
    if transformer is None:
        return 0

    field_types: dict[str, type[forms.Field]] | None = None
    count = 0
    for record in qs.only("pk", "flex_fields").iterator():
        current = record.flex_fields or {}
        transformed = transformer.apply(dict(current))

        if isinstance(record, Individual):
            # Transformers are for data cleanup: they must not rewrite structural
            # fields of external collectors (frozen, shared program-wide) nor turn
            # a member into a collector, or household/collector links would go stale.
            transformed = enforce_locked_fields(record, current, transformed)

        if normalize_types and isinstance(transformed, dict) and transformed != current:
            if field_types is None:
                field_types = get_normalizable_field_types(record.checker)
            if field_types:
                transformed = normalize_field_types(transformed, field_types)

        if transformed != current:
            record.flex_fields = transformed
            record.last_checked = None
            record.errors = {}
            record.save(update_fields=("flex_fields", "last_checked", "errors"))
            count += 1

    return count


def apply_batch_transformers(
    batch: Batch,
    *,
    household_transformer_id: int | None = None,
    individual_transformer_id: int | None = None,
    normalize_types: bool = False,
) -> dict[str, int]:
    """Apply configured batch transformers to active records."""
    households = batch.household_set.filter(removed=False)
    individuals = batch.individual_set.filter(removed=False)

    return {
        "transformed_households": (
            _apply_transformer(
                households,
                _get_transformer(batch, household_transformer_id),
                normalize_types=normalize_types,
            )
            if not batch.program.is_social_worker_program
            else 0
        ),
        "transformed_individuals": _apply_transformer(
            individuals,
            _get_transformer(batch, individual_transformer_id),
            normalize_types=normalize_types,
        ),
    }
