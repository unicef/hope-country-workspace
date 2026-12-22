import re
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from typing import Any

from constance import config as constance_config
from django import forms
from hope_flex_fields.models import DataChecker

from country_workspace.models import Batch, Household, Individual, Program
from country_workspace.utils.fields import TO_UPPERCASE_FIELDS, clean_field_names
from country_workspace.utils.flex_fields import normalize_field_types
from country_workspace.utils.flex_files import validate_import_file_values
from .account_columns import expand_account_columns
from .document_columns import expand_document_columns
from .normalization import get_normalizable_field_types

Processor = Callable[[dict[str, Any]], dict[str, Any]]
type FieldTypes = dict[str, type[forms.Field]]

_field_types_cache: ContextVar[dict[int, tuple[DataChecker | None, FieldTypes]] | None] = ContextVar(
    "import_field_types_cache", default=None
)


@contextmanager
def import_processor_context(*, reuse: bool = False) -> Generator[None]:
    """Share field metadata within an import operation."""
    if reuse and _field_types_cache.get() is not None:
        yield
        return
    token = _field_types_cache.set({})
    try:
        yield
    finally:
        _field_types_cache.reset(token)


def _get_field_types(checker: DataChecker | None) -> FieldTypes:
    """Reuse field metadata for the same checker instance within the active context."""
    if (field_types_cache := _field_types_cache.get()) is None:
        return get_normalizable_field_types(checker)
    key = id(checker)
    if key not in field_types_cache:
        field_types_cache[key] = checker, get_normalizable_field_types(checker)
    return field_types_cache[key][1]


def split_ignored_fields(value: str | None) -> set[str]:
    if not value or not isinstance(value, str):
        return set()
    return {part.strip() for part in re.split(r"[,\n]", value) if part.strip()}


def _normalize_source(source: str | None) -> str | None:
    if not source:
        return None

    if source in (Batch.BatchSource.RDI, "RDI"):
        return "XLS"
    if source in (Batch.BatchSource.KOBO, "KOBO"):
        return "KOBO"
    if source in (Batch.BatchSource.AURORA, "AURORA"):
        return "AURORA"
    return source


def get_source_ignored_fields(model: type[Household | Individual], source: str | None) -> set[str]:
    if not (key := _normalize_source(source)):
        return set()
    entity = "HH" if issubclass(model, Household) else "IND"
    ignored = split_ignored_fields(getattr(constance_config, f"{key}_{entity}_FIELDS_TO_IGNORE", ""))
    if key == "KOBO":
        ignored |= split_ignored_fields(getattr(constance_config, "KOBO_FIELDS_TO_IGNORE", ""))
    return ignored


def get_ignored_fields(
    program: Program,
    model: type[Household | Individual],
    source: str | None = None,
) -> set[str]:
    fields = program.hh_alien_columns_to_ignore if issubclass(model, Household) else program.ind_alien_columns_to_ignore
    return split_ignored_fields(fields) | get_source_ignored_fields(model, source)


def process_import_record(  # noqa: PLR0913
    raw: Mapping[str, Any],
    *,
    program: Program,
    model: type[Household | Individual],
    mapping_id: int | None = None,
    fields_to_uppercase: Iterable[str] | None = None,
    pre_processors: Iterable[Processor] | None = None,
    post_processors: Iterable[Processor] | None = None,
    apply_defaults: bool = True,
    apply_mapping: bool = True,
    source: str | None = None,
    ignored_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = dict(raw)

    for processor in pre_processors or ():
        data = processor(data)

    data = dict(clean_field_names(data, fields_to_uppercase=fields_to_uppercase or TO_UPPERCASE_FIELDS))
    if apply_mapping:
        data = program.apply_mapping_importer(model, data, mapping_id=mapping_id)

    data = expand_document_columns(data)
    data = expand_account_columns(data)

    for processor in post_processors or ():
        data = processor(data)

    if apply_defaults:
        data = program.apply_default_fields(model, data)

    ignore_set = set(ignored_fields) if ignored_fields is not None else get_ignored_fields(program, model, source)
    if ignore_set:
        data = {key: value for key, value in data.items() if key not in ignore_set}

    return data


def build_import_processor(  # noqa: PLR0913
    *,
    program: Program,
    model: type[Household | Individual],
    mapping_id: int | None = None,
    fields_to_uppercase: Iterable[str] | None = None,
    pre_processors: Iterable[Processor] | None = None,
    post_processors: Iterable[Processor] | None = None,
    apply_defaults: bool = True,
    apply_mapping: bool = True,
    source: str | None = None,
    ignored_fields: Iterable[str] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Build a record processor with final type normalization and cached field metadata."""
    get_field_types = cache(lambda: _get_field_types(program.get_checker_for(model)))

    def processor(raw: Mapping[str, Any]) -> dict[str, Any]:
        data = process_import_record(
            raw,
            program=program,
            model=model,
            mapping_id=mapping_id,
            fields_to_uppercase=fields_to_uppercase,
            pre_processors=pre_processors,
            post_processors=post_processors,
            apply_defaults=apply_defaults,
            apply_mapping=apply_mapping,
            source=source,
            ignored_fields=ignored_fields,
        )
        field_types = get_field_types()
        return normalize_field_types(data, field_types) if field_types else data

    return processor


def validate_import_files(program: Program, model: type[Household | Individual], data: Mapping[str, Any]) -> None:
    """Raise InvalidFlexFileValueError when a file field of a record about to be created holds something else.

    Importers that turn source files into pending markers call it just before
    they create a record, so that a file the source lost fails the record the
    way its other errors do. A reused external collector is not created, and the
    values of its new occurrence are not checked: they are never stored.
    """
    if checker := program.get_checker_for(model):
        validate_import_file_values(data, checker.get_file_field_names())
