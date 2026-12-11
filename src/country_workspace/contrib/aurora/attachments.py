"""Turn the files of an Aurora record into FlexFiles.

Aurora stores the files of a registration apart from its fields: the ``files``
of a record mirror the nesting of its ``fields`` and hold the base64 content of
every uploaded file, with no file name or mimetype. They come as the ``files``
part of a ``ser=encrypted`` payload, or from ``ser=files`` for a registration
that is not encrypted.
"""

from __future__ import annotations

import binascii
import io
import logging
import mimetypes
import zipfile
from base64 import b64decode
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from hope_flex_fields.references import DEFAULT_MIMETYPE
from PIL import Image, UnidentifiedImageError

from country_workspace.exceptions import RemoteError
from country_workspace.utils.flex_files import FlexFileContent, pending_marker

logger = logging.getLogger(__name__)

PDF_SIGNATURE = b"%PDF-"
PDF_MIMETYPE = "application/pdf"
ZIP_SIGNATURE = b"PK\x03\x04"
XLSX_MIMETYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLSX_WORKBOOK = "xl/workbook.xml"


def is_xlsx(content: bytes) -> bool:
    """Tell whether the ZIP archive `content` is an Excel workbook.

    Only the archive directory is read, nothing is decompressed.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            return XLSX_WORKBOOK in archive.namelist()
    except (zipfile.BadZipFile, ValueError):
        return False


def guess_mimetype(content: bytes) -> str:
    """Return the mimetype of `content`, sniffed from its bytes since Aurora sends none.

    Covers the types HOPE accepts as account attachments (PDF, XLSX, JPEG, PNG)
    and any other image Pillow reads. Raises `Image.DecompressionBombError` for
    an image too large to open safely.
    """
    if content.startswith(PDF_SIGNATURE):
        return PDF_MIMETYPE
    if content.startswith(ZIP_SIGNATURE):
        return XLSX_MIMETYPE if is_xlsx(content) else DEFAULT_MIMETYPE
    try:
        with Image.open(io.BytesIO(content)) as image:
            image_format = image.format
    except (UnidentifiedImageError, OSError, ValueError):
        return DEFAULT_MIMETYPE
    return Image.MIME.get(image_format or "") or DEFAULT_MIMETYPE


def decode_file(value: Any, name: str) -> FlexFileContent | None:
    """Return the file encoded in `value`, or `None` when it is empty, not valid base64 or a decompression bomb."""
    if not isinstance(value, str) or not (encoded := "".join(value.split())):
        return None
    try:
        content = b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    try:
        mimetype = guess_mimetype(content)
    except Image.DecompressionBombError:
        return None
    extension = mimetypes.guess_extension(mimetype) if mimetype != DEFAULT_MIMETYPE else None
    return FlexFileContent(content=content, mimetype=mimetype, filename=f"{name}{extension or ''}")


def extract_files(
    files: Mapping[str, Any], *, record_id: Any = None
) -> tuple[dict[str, Any], dict[str, FlexFileContent]]:
    """Replace every file in `files` with a pending marker, keeping its bytes aside.

    The marker key is the dotted path of the file (e.g. ``individuals.0.photo``),
    so it is unique within the record. The returned data keeps the nesting of
    `files`, ready to be merged into the record fields. A value that is not valid
    base64 is logged and emptied: one broken file must not block the record.
    Returns the marked data and the bytes keyed by marker.
    """
    contents: dict[str, FlexFileContent] = {}

    def mark(value: Any, path: tuple[str, ...]) -> Any:
        if isinstance(value, Mapping):
            return {key: mark(item, (*path, str(key))) for key, item in value.items()}
        if isinstance(value, list):
            return [mark(item, (*path, str(index))) for index, item in enumerate(value)]
        if value is None or value == "":
            return value
        key = ".".join(path)
        name = next((part for part in reversed(path) if not part.isdigit()), "file")
        if (item := decode_file(value, name=name)) is None:
            logger.warning("Aurora file skipped", extra={"record_id": record_id, "field": key})
            return ""
        contents[key] = item
        return pending_marker(key)

    marked = {key: mark(value, (str(key),)) for key, value in files.items()}
    return marked, contents


def overlay_files(data: Any, marked: Any) -> Any:
    """Return `data` with the values of `marked` (from :func:`extract_files`) put at the same paths.

    `data` is Aurora's merged data, where files sit inline as base64: each one is
    replaced by its marker, and every other value is kept. Lists are matched by
    index, so repeated groups and multi-file answers keep their order.
    """
    if isinstance(marked, Mapping) and isinstance(data, Mapping):
        result = dict(data)
        for key, value in marked.items():
            result[key] = overlay_files(data[key], value) if key in data else value
        return result
    if isinstance(marked, list) and isinstance(data, list):
        overlaid = [
            overlay_files(data[index], value) if index < len(data) else value for index, value in enumerate(marked)
        ]
        return overlaid + data[len(marked) :]
    return marked


class FilesByPk:
    """Find the ``ser=files`` record of each ``ser=full`` record of a registration.

    Aurora serves both ordered by pk, so the files stream is walked forward
    alongside the records, one page at a time. A record added or deleted between
    the two requests just has no files. If Aurora cannot serve the files (it
    fails on registrations encrypted with its own symmetric key), the failure is
    logged once and the remaining records keep their files inline, as when
    nothing was fetched.
    """

    def __init__(self, records: Iterable[Mapping[str, Any]], *, registration: Any = None) -> None:
        self._records: Iterator[Mapping[str, Any]] | None = iter(records)
        self._pending: Mapping[str, Any] | None = None
        self._registration = registration

    def get(self, pk: Any) -> dict[str, Any] | None:
        """Return the files of record `pk`, `{}` when it has none, or `None` when they are unavailable."""
        if self._records is None:
            return None
        try:
            target = int(pk)
        except (TypeError, ValueError):
            return {}
        try:
            while (record := self._next()) is not None:
                current = int(record["pk"])
                if current > target:
                    return {}
                self._pending = None
                if current == target:
                    files = record.get("files")
                    return dict(files) if isinstance(files, Mapping) else {}
        except (RemoteError, KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "Aurora files unavailable, keeping them inline",
                extra={"registration": self._registration, "record_id": pk, "error": str(exc)},
            )
            self._records = None
            return None
        return {}

    def _next(self) -> Mapping[str, Any] | None:
        if self._pending is None and self._records is not None:
            self._pending = next(self._records, None)
        return self._pending
