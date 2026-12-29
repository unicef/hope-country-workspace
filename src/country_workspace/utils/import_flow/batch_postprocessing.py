from collections.abc import Callable

from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch
from country_workspace.models import Batch
from .collector_linkage import sync_collector_links
from .transformations import apply_batch_transformers


type HouseholdRefsSyncer = Callable[[Batch], None]


def run_batch_postprocessing(
    batch: Batch,
    *,
    household_transformer_id: int | None = None,
    individual_transformer_id: int | None = None,
    sync_household_refs: HouseholdRefsSyncer | None = None,
) -> dict[str, int]:
    """Resolve links, apply transformers and check the resulting identities."""
    if sync_household_refs and not batch.program.is_social_worker_program:
        sync_household_refs(batch)

    result = {
        "collector_links": sync_collector_links(batch.individual_set.filter(removed=False), program=batch.program),
        **apply_batch_transformers(
            batch,
            household_transformer_id=household_transformer_id,
            individual_transformer_id=individual_transformer_id,
            normalize_types=True,
        ),
    }
    detect_and_mark_collisions_for_batch(batch)
    return result
