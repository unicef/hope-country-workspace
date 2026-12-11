import base64
import io
import zipfile

import pytest
from hope_flex_fields.references import DEFAULT_MIMETYPE
import openpyxl
from PIL import Image
from pytest_mock import MockerFixture

from country_workspace.contrib.aurora.attachments import (
    XLSX_MIMETYPE,
    FilesByPk,
    decode_file,
    extract_files,
    guess_mimetype,
    overlay_files,
)
from country_workspace.exceptions import RemoteError
from country_workspace.services.hope_blob import _attachment_extension
from country_workspace.utils.flex_files import FlexFileContent


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (1, 1), "red").save(buffer, format="PNG")
    return buffer.getvalue()


def _xlsx() -> bytes:
    buffer = io.BytesIO()
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "IBAN"
    workbook.save(buffer)
    return buffer.getvalue()


def _zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "not a workbook")
    return buffer.getvalue()


PNG = _png()
PDF = b"%PDF-1.4\n%fake\n"
XLSX = _xlsx()


def _b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(PNG, "image/png", id="png"),
        pytest.param(PDF, "application/pdf", id="pdf"),
        pytest.param(XLSX, XLSX_MIMETYPE, id="xlsx"),
        pytest.param(_zip(), DEFAULT_MIMETYPE, id="zip-not-xlsx"),
        pytest.param(b"PK\x03\x04 truncated archive", DEFAULT_MIMETYPE, id="broken-zip"),
        pytest.param(b"plain bytes", DEFAULT_MIMETYPE, id="unknown"),
    ],
)
def test_guess_mimetype(content: bytes, expected: str) -> None:
    assert guess_mimetype(content) == expected


@pytest.mark.parametrize(
    ("content", "expected_filename"),
    [
        pytest.param(PNG, "photo.png", id="png"),
        pytest.param(PDF, "photo.pdf", id="pdf"),
        pytest.param(XLSX, "photo.xlsx", id="xlsx"),
        pytest.param(b"plain bytes", "photo", id="unknown"),
    ],
)
def test_decode_file_names_file_after_field(content: bytes, expected_filename: str) -> None:
    item = decode_file(_b64(content), name="photo")

    assert item is not None
    assert item.content == content
    assert item.filename == expected_filename


def test_decode_file_ignores_whitespace_in_base64() -> None:
    encoded = _b64(PNG)
    wrapped = "\n".join(encoded[i : i + 10] for i in range(0, len(encoded), 10))

    assert decode_file(wrapped, name="photo") == decode_file(encoded, name="photo")


@pytest.mark.parametrize("value", ["", "   ", "not base64!", 42, ["x"]])
def test_decode_file_rejects_invalid_values(value: object) -> None:
    assert decode_file(value, name="photo") is None


def test_extract_files_marks_nested_files_by_path() -> None:
    files = {
        "photo": _b64(PNG),
        "household": {"doc": _b64(PDF)},
        "individuals": [{}, {"photo": _b64(PNG)}],
        "empty": "",
        "missing": None,
    }

    marked, contents = extract_files(files)

    assert marked == {
        "photo": "flexfile-pending:photo",
        "household": {"doc": "flexfile-pending:household.doc"},
        "individuals": [{}, {"photo": "flexfile-pending:individuals.1.photo"}],
        "empty": "",
        "missing": None,
    }
    assert contents == {
        "photo": FlexFileContent(content=PNG, mimetype="image/png", filename="photo.png"),
        "household.doc": FlexFileContent(content=PDF, mimetype="application/pdf", filename="doc.pdf"),
        "individuals.1.photo": FlexFileContent(content=PNG, mimetype="image/png", filename="photo.png"),
    }


def test_extract_files_names_list_files_after_their_field() -> None:
    _, contents = extract_files({"scans": [_b64(PDF), _b64(PDF)]})

    assert {key: item.filename for key, item in contents.items()} == {"scans.0": "scans.pdf", "scans.1": "scans.pdf"}


def test_extract_files_empties_invalid_file_and_logs(mocker: MockerFixture) -> None:
    logger = mocker.patch("country_workspace.contrib.aurora.attachments.logger")

    marked, contents = extract_files({"photo": "not base64!", "id_card": _b64(PNG)}, record_id=7)

    assert marked == {"photo": "", "id_card": "flexfile-pending:id_card"}
    assert set(contents) == {"id_card"}
    logger.warning.assert_called_once_with("Aurora file skipped", extra={"record_id": 7, "field": "photo"})


@pytest.fixture
def bomb_limit(mocker: MockerFixture) -> None:
    """Make a 160x100 image exceed twice Pillow's pixel limit, so opening it raises DecompressionBombError."""
    mocker.patch.object(Image, "MAX_IMAGE_PIXELS", 1_000)


def _large_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (160, 100), "red").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.usefixtures("bomb_limit")
def test_decode_file_rejects_decompression_bomb() -> None:
    with pytest.raises(Image.DecompressionBombError):
        guess_mimetype(_large_png())

    assert decode_file(_b64(_large_png()), name="photo") is None


@pytest.mark.usefixtures("bomb_limit")
def test_extract_files_skips_decompression_bomb_and_keeps_other_files(mocker: MockerFixture) -> None:
    logger = mocker.patch("country_workspace.contrib.aurora.attachments.logger")

    marked, contents = extract_files({"photo": _b64(_large_png()), "id_card": _b64(PDF)}, record_id=3)

    assert marked == {"photo": "", "id_card": "flexfile-pending:id_card"}
    assert set(contents) == {"id_card"}
    logger.warning.assert_called_once_with("Aurora file skipped", extra={"record_id": 3, "field": "photo"})


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(XLSX, ".xlsx", id="xlsx"),
        pytest.param(PDF, ".pdf", id="pdf"),
        pytest.param(PNG, ".png", id="png"),
    ],
)
def test_decoded_account_attachment_is_accepted_by_hope(mocker: MockerFixture, content: bytes, expected: str) -> None:
    item = decode_file(_b64(content), name="attachment_1")
    assert item is not None
    flex_file = mocker.MagicMock(
        size=len(item.content), original_filename=item.filename, mimetype=item.mimetype, reference="flexfile:x"
    )

    assert _attachment_extension(mocker.MagicMock(pk=1), "bank_attachments", flex_file) == expected


def test_overlay_files_replaces_inline_files_with_markers() -> None:
    data = {
        "name": "Alice",
        "photo": "b64-photo",
        "scans": ["b64-1", "b64-2"],
        "individuals": [{"name": "Bob", "photo": "b64-bob"}, {"name": "Eve"}],
    }
    marked = {"photo": "m:photo", "scans": ["m:scans.0", ""], "individuals": [{"photo": "m:bob"}, {}]}

    assert overlay_files(data, marked) == {
        "name": "Alice",
        "photo": "m:photo",
        "scans": ["m:scans.0", ""],
        "individuals": [{"name": "Bob", "photo": "m:bob"}, {"name": "Eve"}],
    }
    assert data["photo"] == "b64-photo"


def test_overlay_files_keeps_extra_items_and_adds_missing_keys() -> None:
    assert overlay_files({"items": [{"a": 1}, {"a": 2}]}, {"items": [{"f": "m"}], "doc": "m:doc"}) == {
        "items": [{"a": 1, "f": "m"}, {"a": 2}],
        "doc": "m:doc",
    }
    assert overlay_files({"items": []}, {"items": [{"f": "m"}]}) == {"items": [{"f": "m"}]}


def test_files_by_pk_walks_both_streams_in_pk_order() -> None:
    files = FilesByPk(iter([{"pk": 1, "files": {"a": "1"}}, {"pk": 3, "files": {"a": "3"}}, {"pk": 4, "files": None}]))

    assert files.get(1) == {"a": "1"}
    assert files.get(2) == {}
    assert files.get("3") == {"a": "3"}
    assert files.get(4) == {}
    assert files.get(5) == {}
    assert files.get(None) == {}


def test_files_by_pk_skips_files_of_records_missing_from_the_records_stream() -> None:
    files = FilesByPk(
        iter([{"pk": 1, "files": {"a": "1"}}, {"pk": 2, "files": {"a": "2"}}, {"pk": 5, "files": {"a": "5"}}])
    )

    assert files.get(5) == {"a": "5"}


def test_files_by_pk_gives_up_when_aurora_cannot_serve_files(mocker: MockerFixture) -> None:
    logger = mocker.patch("country_workspace.contrib.aurora.attachments.logger")

    def stream():
        yield {"pk": 1, "files": {"a": "1"}}
        raise RemoteError("500")

    files = FilesByPk(stream(), registration=29)

    assert files.get(1) == {"a": "1"}
    assert files.get(2) is None
    assert files.get(3) is None
    logger.warning.assert_called_once()
