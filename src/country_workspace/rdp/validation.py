from collections.abc import Iterable

from django.db.models import Exists, OuterRef, QuerySet
from hope_flex_fields.models import DataChecker

from country_workspace.contrib.hope.collision import get_collision_ids, get_identity_field
from country_workspace.rdp.constants import PUSH_BATCH_SIZE
from country_workspace.models import Rdp
from country_workspace.models.rdp import NON_TERMINAL_RDP_STATUSES
from country_workspace.workspaces.models import CountryHousehold, CountryIndividual
from country_workspace.rdp.repository import qs_individuals_for_push
from country_workspace.services.hope_blob import image_field_names, invalid_image_values
from country_workspace.utils.flex_files import describe_invalid_file_values


def _is_valid_row(*, last_checked: object, errors: object) -> bool | None:
    if last_checked is None:
        return None
    return not bool(errors)


def _collect_errors(rows: QuerySet, checker_path: str, tag: str) -> list[str]:
    errors: list[str] = []
    image_fields = {}
    checker_ids = rows.order_by().values_list(checker_path, flat=True).distinct()
    for checker in DataChecker.objects.filter(pk__in=checker_ids):
        image_fields[checker.pk] = image_field_names(checker)
        if identity := get_identity_field(checker):
            name, field = identity
            selected = rows.filter(**{checker_path: checker.pk})
            duplicates = get_collision_ids(selected, name, field)
            errors.extend(f"{tag} #{pk}: duplicate '{name}' within this RDP" for pk in sorted(duplicates))

    columns = ["pk", "last_checked", "errors", "has_rdp"]
    if any(image_fields.values()):
        # flex_fields is loaded only when there are image fields to check
        columns += ["flex_fields", checker_path]
    for pk, last_checked, obj_errors, has_rdp, *files in (
        rows.order_by("id").values_list(*columns).iterator(chunk_size=PUSH_BATCH_SIZE * 5)
    ):
        base = f"{tag} #{pk}"
        if not _is_valid_row(last_checked=last_checked, errors=obj_errors):
            errors.append(f"{base} invalid")
        if has_rdp:
            errors.append(f"{base} already in another RDP(s) (open/success)")
        if files and (invalid := invalid_image_values(files[0], image_fields.get(files[1], ()))):
            errors.append(f"{base}: {describe_invalid_file_values(invalid)}")
    return errors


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

    individuals = qs_individuals_for_push(pks) if master_detail else CountryIndividual.objects.filter(pk__in=pks)
    errors = _collect_errors(
        individuals.annotate(has_rdp=Exists(rdp_qs.filter(individuals=OuterRef("pk")))),
        "batch__program__individual_checker_id",
        "Ind",
    )
    if not master_detail:
        return errors

    households = CountryHousehold.objects.filter(pk__in=pks).annotate(
        has_rdp=Exists(rdp_qs.filter(households=OuterRef("pk")))
    )
    return _collect_errors(households, "batch__program__household_checker_id", "HH") + errors
