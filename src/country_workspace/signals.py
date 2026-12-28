import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from django.db import connection
from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from hope_flex_fields.models import DataChecker, DataCheckerFieldset, Fieldset, FlexField

from country_workspace.models import Program
from country_workspace.workspaces.models import CountryProgram

_invalidation_state = threading.local()


@contextmanager
def collect_invalidations() -> Generator[set[int]]:
    outer = getattr(_invalidation_state, "deferred_program_pks", None)
    program_pks: set[int] = set()
    _invalidation_state.deferred_program_pks = program_pks
    try:
        yield program_pks
    finally:
        _invalidation_state.deferred_program_pks = outer
        if not connection.needs_rollback:
            if outer is not None:
                outer.update(program_pks)
            else:
                for program in Program.objects.filter(pk__in=program_pks):
                    _process_program(program=program)


def _get_dc_associated_programs(dc: DataChecker) -> Any:
    return Program.objects.filter(Q(household_checker=dc) | Q(individual_checker=dc))


def _invalidate_qs(qs: Any) -> None:
    qs.filter(last_checked__isnull=False).update(
        errors={"data_checker": "Invalidated due to DataChecker change."},
        last_checked=None,
    )


def _process_program(program: Program) -> None:
    _invalidate_qs(qs=program.households.filter(removed=False))
    _invalidate_qs(qs=program.individuals.filter(removed=False))


def invalidate_program(program: Program) -> None:
    deferred = getattr(_invalidation_state, "deferred_program_pks", None)
    if deferred is not None:
        deferred.add(program.pk)
    else:
        _process_program(program=program)


def _process_datachecker_change(dc: DataChecker) -> None:
    programs = _get_dc_associated_programs(dc=dc)

    deferred = getattr(_invalidation_state, "deferred_program_pks", None)
    if deferred is not None:
        deferred.update(programs.values_list("pk", flat=True))
        return

    for program in programs:
        _process_program(program=program)

    return


@receiver(post_save, sender=Fieldset, dispatch_uid="cw_on_fieldset_change")
@receiver(post_save, sender=FlexField, dispatch_uid="cw_on_flexfield_change")
@receiver(post_save, sender=DataCheckerFieldset, dispatch_uid="cw_on_dcfieldset_change")
@receiver(pre_save, sender=Program, dispatch_uid="cw_on_program_change")
@receiver(pre_save, sender=CountryProgram, dispatch_uid="cw_on_country_program_change")
def invalidate_entities_on_datachecker_change(
    sender: type[Fieldset | FlexField | DataCheckerFieldset | Program],
    instance: Fieldset | FlexField | DataCheckerFieldset | Program,
    update_fields: frozenset[str] | None = None,
    **kwargs: Any,
) -> None:
    if isinstance(instance, Fieldset | FlexField):
        fieldset = instance.fieldset if isinstance(instance, FlexField) else instance
        for dc in fieldset.datachecker_set.all().distinct():
            _process_datachecker_change(dc=dc)
    elif isinstance(instance, DataCheckerFieldset):
        _process_datachecker_change(dc=instance.checker)
    elif isinstance(instance, Program):
        if not instance.pk:
            return

        fields = {"household_checker_id", "individual_checker_id", "beneficiary_validator"}
        if update_fields is not None:
            fields = {name for name in fields if name in update_fields or name.removesuffix("_id") in update_fields}
        if not fields:
            return
        values = {name: getattr(instance, name) for name in fields}
        if Program.objects.filter(pk=instance.pk).exclude(**values).exists():
            invalidate_program(instance)
