from base64 import b64encode
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Prefetch
from hope_flex_fields.references import DATA_URI_FORMAT, DEFAULT_MIMETYPE

from country_workspace.exceptions import InvalidFlexFileValueError, MissingFlexFileError
from country_workspace.models.flex_file import FlexFieldFile

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from country_workspace.models.base import Validable


PREFETCH_NAME = "flex_field_files"
PENDING_PREFIX = "flexfile-pending:"
VALUE_PREVIEW_LENGTH = 50
# What openpyxl reads for a picture placed in a cell: Excel stores it as an error cell.
EXCEL_IN_CELL_PICTURE = "#VALUE!"


@dataclass(frozen=True, slots=True)
class FlexFileContent:
    """Raw file payload travelling from a producer to `write_flex_file`.

    Producers keep the bytes out of the data they build, since that data is
    stored as JSON, and pass these alongside it instead.
    """

    content: bytes
    mimetype: str = DEFAULT_MIMETYPE
    filename: str = ""


def as_data_uri(flex_file: FlexFieldFile) -> str:
    return DATA_URI_FORMAT.format(
        mimetype=flex_file.mimetype or DEFAULT_MIMETYPE,
        content=b64encode(flex_file_content(flex_file)).decode(),
    )


def write_flex_file(
    record: "Validable",
    field_name: str,
    content: bytes,
    mimetype: str = DEFAULT_MIMETYPE,
    filename: str = "",
) -> str:
    """Store `content` for `record.field_name` and return its reference.

    Rows are append-only: an existing row for the same content and file name is
    reused, any other row is left untouched, so previous references stay
    resolvable. The same content under another name gets its own row, so each
    reference keeps the name it was uploaded with.
    """
    checksum = hashlib.sha256(content).hexdigest()
    # proxy models resolve to their concrete model, so proxy and concrete rows never diverge
    content_type = ContentType.objects.get_for_model(record, for_concrete_model=True)
    existing = (
        FlexFieldFile.objects.filter(
            content_type=content_type,
            object_id=record.pk,
            field_name=field_name,
            checksum=checksum,
            original_filename=filename or "",
        )
        .order_by("created_at")
        .first()
    )
    if existing:
        return existing.reference

    flex_file = FlexFieldFile.objects.create(
        content_type=content_type,
        object_id=record.pk,
        field_name=field_name,
        content=content,
        mimetype=mimetype or DEFAULT_MIMETYPE,
        size=len(content),
        original_filename=filename or "",
        checksum=checksum,
    )
    return flex_file.reference


def attach_flex_files(
    record: "Validable",
    files: Mapping[str, FlexFileContent],
    *,
    update_raw_data: bool = True,
    save: bool = True,
) -> dict[str, str]:
    """Write file rows for an existing record and store their references.

    References go into `flex_fields` and, unless disabled, into `raw_data`, so
    that reprocessing from `raw_data` keeps the originally imported files.
    """
    if not files:
        return {}

    with transaction.atomic():
        references = {
            field_name: write_flex_file(record, field_name, item.content, item.mimetype, item.filename)
            for field_name, item in files.items()
        }
        record.flex_fields = {**(record.flex_fields or {}), **references}
        update_fields = ["flex_fields"]
        if update_raw_data:
            record.raw_data = {**(record.raw_data or {}), **references}
            update_fields.append("raw_data")
        if save:
            record.save(update_fields=update_fields)

    return references


def pending_marker(key: str) -> str:
    """Return a placeholder standing in for a file until the owning record exists.

    Importers put it in the payload that becomes `raw_data`, so that column
    mapping still applies to file-typed columns, and keep the bytes aside under
    the same `key`.
    """
    return "%s%s" % (PENDING_PREFIX, key)


def _parse_pending_marker(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith(PENDING_PREFIX):
        return value.removeprefix(PENDING_PREFIX)
    return None


def preview_value(value: Any) -> str:
    """Return `value` for an error message, cut short: a file field may hold a whole inline image."""
    text = repr(value)
    return text if len(text) <= VALUE_PREVIEW_LENGTH else f"{text[: VALUE_PREVIEW_LENGTH - 1]}…"


def is_blank_file_value(value: Any) -> bool:
    """Whether a file field holding `value` holds nothing: no value, or only whitespace."""
    return value is None or (isinstance(value, str) and not value.strip())


def _is_import_file_value(value: Any) -> bool:
    return (
        is_blank_file_value(value)
        or _parse_pending_marker(value) is not None
        or FlexFieldFile.parse_reference(value) is not None
    )


def invalid_import_file_values(data: Mapping[str, Any], file_field_names: Iterable[str]) -> dict[str, Any]:
    """Return the file fields of an imported record that hold something other than a file.

    An importer leaves a file field empty, or puts a pending marker there for a
    file it found. Anything else is source data that should have been a file but
    did not become one: an Excel picture placed in a cell is read as `#VALUE!`,
    and a Kobo or ONA answer whose attachment is not in the submission keeps the
    attachment name.
    """
    return {name: value for name in file_field_names if not _is_import_file_value(value := data.get(name))}


def ensure_import_file_values(data: Mapping[str, Any], file_field_names: Iterable[str]) -> None:
    """Raise InvalidFlexFileValueError when a file field of an imported record holds no file."""
    if not (invalid := invalid_import_file_values(data, file_field_names)):
        return
    problems = []
    for name, value in sorted(invalid.items()):
        problem = f"field {name!r} holds {preview_value(value)} instead of a file"
        if value == EXCEL_IN_CELL_PICTURE:
            problem += " (a picture placed in an Excel cell: place it over the cells instead)"
        problems.append(problem)
    raise InvalidFlexFileValueError("; ".join(problems))


def materialize_pending_files(
    record: "Validable",
    files: Mapping[str, FlexFileContent],
    *,
    save: bool = True,
) -> dict[str, Any]:
    """Replace the pending markers of a freshly imported record with references.

    Both `flex_fields` and `raw_data` are scanned, so a mapped file column ends
    up referenced under its flex field name and under its source column name.
    Markers are found at any depth, since importers keep nested groups and
    repeated rows as they are.
    """
    if not files:
        return {}

    flex_fields = dict(record.flex_fields or {})
    raw_data = dict(record.raw_data or {})
    references: dict[str, str] = {}

    with transaction.atomic():
        resolved_flex = _resolve_markers(record, flex_fields, files, references)
        resolved_raw = _resolve_markers(record, raw_data, files, references)
        if not resolved_flex and not resolved_raw:
            return {}

        update_fields = []
        if resolved_flex:
            record.flex_fields = {**flex_fields, **resolved_flex}
            update_fields.append("flex_fields")
        if resolved_raw:
            record.raw_data = {**raw_data, **resolved_raw}
            update_fields.append("raw_data")
        if save:
            record.save(update_fields=update_fields)

    return resolved_flex


def resolve_flex_files(record: "Validable", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return `payload` with references expanded into data-URIs.

    Legacy inline data-URIs are passed through untouched. A reference the record
    does not own raises, since incomplete data must not reach an external system.
    """
    data = dict(payload if payload is not None else (record.flex_fields or {}))
    references: dict[str, UUID] = {}
    for name, value in data.items():
        if (file_id := FlexFieldFile.parse_reference(value)) is not None:
            references[name] = file_id
    if not references:
        return data

    files = load_flex_files(record, set(references.values()))
    for name, file_id in references.items():
        if (flex_file := files.get(file_id)) is None:
            raise MissingFlexFileError(
                f"{type(record).__name__} #{record.pk}: field {name!r} references missing file {data[name]}"
            )
        data[name] = as_data_uri(flex_file)
    return data


def resolve_flex_file(record: "Validable", field_name: str) -> str | None:
    """Return one flex file value with its reference expanded into a data URI."""
    value = resolve_flex_files(record, {field_name: (record.flex_fields or {}).get(field_name)}).get(field_name)
    return value if isinstance(value, str) else None


def prefetch_flex_files(queryset: "QuerySet[Any]", *, prefix: str = "", with_content: bool = True) -> "QuerySet[Any]":
    """Prefetch the file rows of every record, with their content unless `with_content` is False.

    Without content each row costs a few bytes instead of its whole file, and
    `flex_file_content()` reads the bytes of only the rows that need them.
    """
    lookup = f"{prefix}__{PREFETCH_NAME}" if prefix else PREFETCH_NAME
    files = FlexFieldFile.objects.with_content() if with_content else FlexFieldFile.objects.all()
    return queryset.prefetch_related(Prefetch(lookup, queryset=files))


def flex_file_content(flex_file: FlexFieldFile) -> bytes:
    """Return the bytes of `flex_file`, reading deferred content without keeping it on the row.

    A prefetched row lives as long as its whole batch, so caching the bytes on
    it would hold every file of the batch in memory at once.
    """
    if "content" not in flex_file.get_deferred_fields():
        return flex_file.content_bytes
    content = FlexFieldFile.objects.with_content().filter(pk=flex_file.pk).values_list("content", flat=True).get()
    return bytes(content or b"")


def _resolve_markers(
    record: "Validable",
    payload: Mapping[str, Any],
    files: Mapping[str, FlexFileContent],
    references: dict[str, str],
) -> dict[str, Any]:
    """Return the top-level entries of `payload` that hold a marker, resolved."""
    resolved: dict[str, Any] = {}
    for name, value in payload.items():
        if (resolved_value := _resolve_value(record, name, value, files, references)) is not value:
            resolved[name] = resolved_value
    return resolved


def _resolve_value(
    record: "Validable",
    name: str,
    value: Any,
    files: Mapping[str, FlexFileContent],
    references: dict[str, str],
) -> Any:
    """Return `value` with its markers resolved, or `value` itself when it holds none.

    A file is stored under the key of the mapping that holds its marker.
    """
    if (key := _parse_pending_marker(value)) is not None:
        if key not in references:
            if (item := files.get(key)) is None:
                return ""
            references[key] = write_flex_file(record, name, item.content, item.mimetype, item.filename)
        return references[key]
    if isinstance(value, Mapping):
        mapping = {k: _resolve_value(record, str(k), v, files, references) for k, v in value.items()}
        return mapping if any(mapping[k] is not v for k, v in value.items()) else value
    if isinstance(value, list):
        items = [_resolve_value(record, name, item, files, references) for item in value]
        return items if any(new is not old for new, old in zip(items, value, strict=True)) else value
    return value


def load_flex_files(
    record: "Validable", file_ids: set[UUID], *, with_content: bool = True
) -> dict[UUID, FlexFieldFile]:
    """Load the requested rows owned by `record`, prefetched ones included.

    Prefetched rows are returned as they were prefetched, so callers that need
    the bytes read them through `flex_file_content()`.
    """
    if PREFETCH_NAME in getattr(record, "_prefetched_objects_cache", {}):
        return {flex_file.pk: flex_file for flex_file in record.flex_field_files.all() if flex_file.pk in file_ids}
    rows = FlexFieldFile.objects.with_content() if with_content else FlexFieldFile.objects.all()
    files = rows.filter(
        content_type=ContentType.objects.get_for_model(record, for_concrete_model=True),
        object_id=record.pk,
        pk__in=file_ids,
    )
    return {flex_file.pk: flex_file for flex_file in files}
