"""Turn the files of an encrypted Aurora record into FlexFiles.

Aurora stores the files of a registration apart from its fields: the ``files``
part of a ``ser=encrypted`` payload mirrors the nesting of ``fields`` and holds
the base64 content of every uploaded file, with no file name or mimetype.
"""

from __future__ import annotations

import binascii
import io
import logging
import mimetypes
from base64 import b64decode
from collections.abc import Mapping
from typing import Any

from hope_flex_fields.references import DEFAULT_MIMETYPE
from PIL import Image, UnidentifiedImageError

from country_workspace.utils.flex_files import FlexFileContent, pending_marker

logger = logging.getLogger(__name__)

PDF_SIGNATURE = b"%PDF-"
PDF_MIMETYPE = "application/pdf"


def guess_mimetype(content: bytes) -> str:
    """Return the mimetype of `content`, sniffed from its bytes since Aurora sends none.

    Raises `Image.DecompressionBombError` for an image too large to open safely.
    """
    if content.startswith(PDF_SIGNATURE):
        return PDF_MIMETYPE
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
    if not content:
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
