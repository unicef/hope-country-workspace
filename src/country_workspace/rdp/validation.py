from collections.abc import Callable, Iterable

from django.db.models import Exists, OuterRef, QuerySet
from hope_flex_fields.models import DataChecker

from country_workspace.rdp.constants import PUSH_BATCH_SIZE
from country_workspace.models import Rdp
from country_workspace.models.rdp import NON_TERMINAL_RDP_STATUSES
from country_workspace.workspaces.models import CountryHousehold, CountryIndividual
from country_workspace.rdp.repository import qs_individuals_for_push
from country_workspace.services.hope_blob import describe_invalid_image_values, image_field_names, invalid_image_values


def _is_valid_row(*, last_checked: object, errors: object) -> bool | None:
    if last_checked is None:
        return None
    return not bool(errors)


def _image_fields_by_checker() -> Callable[[int | None], set[str]]:
    """Return a lookup of the image field names of a checker, loading each checker once."""
    cache: dict[int | None, set[str]] = {}

    def lookup(checker_id: int | None) -> set[str]:
        if checker_id not in cache:
            checker = DataChecker.objects.filter(pk=checker_id).first() if checker_id else None
            cache[checker_id] = image_field_names(checker) if checker else set()
        return cache[checker_id]

    return lookup


def preflight_errors(
    pks: list[int],
    master_detail: bool,
    exclude_rdp_ids: Iterable[int] = (),
) -> list[str]:
    """Return preflight validation errors for the given selection."""
    if not pks:
        return ["RDP: no beneficiaries selected"]

    rdp_qs = Rdp.objects.filter(status__in=[*NON_TERMINAL_RDP_STATUSES, Rdp.PushStatus.SUCCESS])
    if excluded := tuple(exclude_rdp_ids):
        rdp_qs = rdp_qs.exclude(pk__in=excluded)

    image_fields = _image_fields_by_checker()

    def collect(rows: QuerySet, tag: str) -> list[str]:
        errors: list[str] = []
        for pk, last_checked, obj_errors, has_rdp, flex_fields, checker_id in rows.iterator(
            chunk_size=PUSH_BATCH_SIZE * 5
        ):
            base = f"{tag} #{pk}"
            if not _is_valid_row(last_checked=last_checked, errors=obj_errors):
                errors.append(f"{base} invalid")
            if has_rdp:
                errors.append(f"{base} already in another RDP(s) (open/success)")
            # Validation accepts any text in an image field; pushed, HOPE would read it as a storage name.
            if invalid := invalid_image_values(flex_fields, image_fields(checker_id)):
                errors.append(f"{base} has an invalid image: {describe_invalid_image_values(invalid)}")
        return errors

    def individual_rows() -> QuerySet:
        qs = qs_individuals_for_push(pks) if master_detail else CountryIndividual.objects.filter(pk__in=pks)
        return (
            qs.order_by("id")
            .annotate(has_rdp=Exists(rdp_qs.filter(individuals=OuterRef("pk"))))
            .values_list(
                "pk", "last_checked", "errors", "has_rdp", "flex_fields", "batch__program__individual_checker_id"
            )
        )

    errors = collect(individual_rows(), "Ind")
    if not master_detail:
        return errors

    household_rows = (
        CountryHousehold.objects.filter(pk__in=pks)
        .order_by("id")
        .annotate(has_rdp=Exists(rdp_qs.filter(households=OuterRef("pk"))))
        .values_list("pk", "last_checked", "errors", "has_rdp", "flex_fields", "batch__program__household_checker_id")
    )
    return collect(household_rows, "HH") + errors
