from itertools import batched
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Q
from django.db.models.fields.json import KeyTransform
from django.utils import timezone
from hope_flex_fields.fields import IdentityField

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from django.db.models import QuerySet
    from hope_flex_fields.forms import FlexForm
    from hope_flex_fields.models import DataChecker

    from country_workspace.models import Batch, Program
    from country_workspace.models.base import Validable


def get_identity_field(checker: "DataChecker | None") -> tuple[str, IdentityField] | None:
    """Build only the IdentityField, avoiding lookups for unrelated form fields."""
    if checker:
        for member, field in checker.get_fields():
            if issubclass(field.definition.field_type, IdentityField):
                name = (
                    member.fieldset.get_prefixed_field_map(member.prefix)[field.name] if member.prefix else field.name
                )
                return name, field.get_field()
    return None


def get_form_identity(form: "FlexForm") -> tuple[str, IdentityField] | None:
    """Use the already built form when editing or validating a single record."""
    return next(((name, field) for name, field in form.fields.items() if isinstance(field, IdentityField)), None)


def get_identity_field_name(checker: "DataChecker | None") -> str | None:
    """Return the unprefixed identity field name used by import normalization."""
    if identity := get_identity_field(checker):
        return identity[1].flex_field.name
    return None


def get_collision_ids(rows: "QuerySet", field_name: str, field: IdentityField) -> set[int]:
    """Find all participants in each collision using the DataChecker's conversion rules."""
    seen: dict[str, int] = {}
    duplicates: set[int] = set()
    values = rows.order_by().values_list("pk", KeyTransform(field_name, "flex_fields"))
    for pk, raw in values.iterator():
        value = field.to_python(raw)
        if value in field.empty_values:
            continue
        if (first := seen.setdefault(value, pk)) != pk:
            duplicates.update((first, pk))
    return duplicates


def identity_error(name: str, value: str) -> str:
    return f"Duplicate '{name}' value '{value}' found within the same batch."


def _mark_collisions(rows: "QuerySet", identity: tuple[str, IdentityField] | None) -> None:
    """Update only collision metadata, including for records outside a partial validation."""
    duplicates = get_collision_ids(rows, *identity) if identity else set()
    affected = rows.filter(
        Q(pk__in=duplicates) | Q(system_fields__has_key="identity_collision") | Q(errors__has_key="identity")
    )
    affected = affected.select_for_update().order_by("pk").only("checksum", "system_fields", "errors", "last_checked")
    if identity:
        name, field = identity
        affected = affected.annotate(identity_value=KeyTransform(name, "flex_fields"))
    now = timezone.now()
    for chunk in batched(affected.iterator(), 500):
        changed = []
        for record in chunk:
            if identity and record.pk in duplicates:
                message = identity_error(name, field.to_python(record.identity_value))
                if record.system_fields.get("identity_collision") and record.errors.get("identity") == message:
                    continue
                record.system_fields["identity_collision"] = True
                record.errors["identity"] = message
                record.last_checked = now
            else:
                record.system_fields.pop("identity_collision", None)
                record.errors.pop("identity", None)
                record.last_checked = None
            changed.append(record)
        if changed:
            rows.model.objects.bulk_update(changed, ["system_fields", "errors", "last_checked"])


def _ensure_checked(
    batch: "Batch", model: type["Validable"], identity: tuple[str, IdentityField] | None, *, force: bool = False
) -> None:
    """Recheck under the Batch lock so concurrent chunks share one completed calculation."""
    from country_workspace.models import Batch

    scope = model._meta.model_name
    config = {"name": identity[0], "strip": identity[1].strip} if identity else None

    def current(metadata: dict) -> bool:
        fields = metadata.get("identity_fields", {})
        return scope in fields and fields[scope] == config

    if not force and current(batch.system_fields):
        return
    with transaction.atomic():
        locked = Batch.objects.select_for_update().only("system_fields").get(pk=batch.pk)
        if not force and current(locked.system_fields):
            return
        _mark_collisions(model.objects.filter(batch_id=batch.pk, removed=False), identity)
        locked.system_fields.setdefault("identity_fields", {})[scope] = config
        Batch.objects.filter(pk=batch.pk).update(system_fields=locked.system_fields)
        batch.system_fields = locked.system_fields


def detect_and_mark_collisions_for_batch(batch: "Batch") -> None:
    """Recheck values after import or reprocessing even if the checker is unchanged."""
    from country_workspace.models import Household, Individual

    for model in (Household, Individual):
        _ensure_checked(batch, model, get_identity_field(batch.program.get_checker_for(model)), force=True)


def ensure_identity_checks(rows: "QuerySet", program: "Program") -> None:
    """Prepare active Batch flags before loading the selected records for validation."""
    from country_workspace.models import Batch, Household, Individual
    from country_workspace.rdp.repository import collector_pks_by_household_pks

    def prepare(selected: "QuerySet") -> None:
        model = selected.model._meta.concrete_model
        identity = get_identity_field(program.get_checker_for(model))
        batches = Batch.objects.filter(pk__in=selected.order_by().values("batch_id")).only("system_fields")
        for batch in batches:
            _ensure_checked(batch, model, identity)

    prepare(rows)
    if issubclass(rows.model, Household):
        household_ids = rows.order_by().values_list("pk", flat=True)
        collectors = collector_pks_by_household_pks(household_ids)
        prepare(Individual.objects.filter(Q(household_id__in=household_ids) | Q(household=None, pk__in=collectors)))


@transaction.atomic
def invalidate_identity_checks(
    model: type["Validable"],
    batch_ids: "Iterable[int]",
    *,
    fields: "Collection[str] | None" = None,
    removing: "QuerySet | None" = None,
) -> None:
    """Drop the saved check for the affected type, optionally restricted to edited fields."""
    from country_workspace.models import Batch

    scope = model._meta.concrete_model._meta.model_name
    batches = list(Batch.objects.select_for_update().filter(pk__in=batch_ids).order_by("pk").only("system_fields"))
    if removing is not None:
        # Read participation after locking the batches in case another job just recomputed it.
        marked = removing.filter(system_fields__identity_collision=True)
        affected = set(marked.order_by().values_list("batch_id", flat=True).distinct())
        batches = [batch for batch in batches if batch.pk in affected]
    changed = []
    for batch in batches:
        checked = batch.system_fields.get("identity_fields", {})
        if scope not in checked:
            continue
        if fields is not None and (not checked[scope] or checked[scope]["name"] not in fields):
            continue
        del checked[scope]
        changed.append(batch)
    if changed:
        Batch.objects.bulk_update(changed, ["system_fields"])


def invalidate_removed_identities(rows: "QuerySet") -> None:
    """Invalidate only when a removed record participated in a collision."""
    active = rows.filter(removed=False)
    invalidate_identity_checks(rows.model, active.order_by().values_list("batch_id", flat=True), removing=active)
