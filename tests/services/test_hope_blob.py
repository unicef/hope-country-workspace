import base64
from uuid import uuid4

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.utils.functional import empty
from hope_flex_fields.registry import field_registry
from pytest_mock import MockerFixture

from country_workspace.exceptions import InvalidFlexFileValueError, MissingFlexFileError
from country_workspace.models.flex_file import FlexFieldFile
from country_workspace.services.hope_blob import (
    RECORD_SELECT_RELATED,
    decode_data_uri,
    image_field_names,
    invalid_image_values,
    is_data_uri,
    sync_record_blobs,
)
from country_workspace.storages import HOPE_STORAGE
from country_workspace.utils.flex_fields import Base64ImageField
from country_workspace.utils.flex_files import prefetch_flex_files, write_flex_file
from country_workspace.workspaces.models import CountryIndividual
from testutils.factories import (
    CountryIndividualFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)


@pytest.fixture(autouse=True)
def _reset_hope_storage():
    """Force HOPE_STORAGE to re-resolve from the current settings.STORAGES."""
    HOPE_STORAGE._wrapped = empty
    yield
    HOPE_STORAGE._wrapped = empty


PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
DATA_URI = f"data:image/png;base64,{PNG_B64}"
OTHER_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
OTHER_DATA_URI = f"data:image/png;base64,{OTHER_PNG_B64}"
FILE_CONTENT = b"\x89PNG\r\n\x1a\nfile-content"


# ------------------------------- helpers -------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (DATA_URI, True),
        ("plain-string", False),
        ("", False),
        (None, False),
        (123, False),
    ],
    ids=["data_uri", "plain_string", "empty", "none", "non_string"],
)
def test_is_data_uri(value: object, expected: bool) -> None:
    assert is_data_uri(value) is expected


def test_decode_data_uri() -> None:
    assert decode_data_uri(DATA_URI) == base64.b64decode(PNG_B64)


# --------------------------- image_field_names --------------------------


@pytest.fixture
def checker_with_image_field():
    field_registry.register(Base64ImageField)
    checker = DataCheckerFactory()

    plain_fieldset = FieldsetFactory()
    FlexFieldFactory(fieldset=plain_fieldset, name="full_name")
    DataCheckerFieldsetFactory(checker=checker, fieldset=plain_fieldset, prefix="")

    image_fieldset = FieldsetFactory()
    FlexFieldFactory(
        fieldset=image_fieldset,
        name="photo",
        definition=FieldDefinitionFactory(field_type=Base64ImageField),
    )
    DataCheckerFieldsetFactory(checker=checker, fieldset=image_fieldset, prefix="national_id_")

    return checker


def test_image_field_names_filters_by_type_and_applies_prefix(checker_with_image_field) -> None:
    assert image_field_names(checker_with_image_field) == {"national_id_photo"}


# ----------------------------- sync_record_blobs: legacy inline data-URI ----------


@pytest.fixture
def individual():
    return CountryIndividualFactory(household=None, flex_fields={"photo": DATA_URI})


def test_hope_blob_key_layout(individual) -> None:
    slug = individual.country_office.slug
    code = individual.program.code

    assert individual.hope_blob_key("photo") == f"2024/{slug}/{code}/CW_ind_{individual.pk}_photo.png"


def test_hope_blob_keys_sanitize_directory_segments_only(individual: CountryIndividual) -> None:
    individual.country_office.slug = "office.test_1"
    individual.program.code = "a.b-"
    file_id = uuid4()
    prefix = f"2024/office_test_1/a_b-/CW_ind_{individual.pk}_"

    assert individual.hope_blob_key("document.photo") == f"{prefix}document.photo.png"
    assert individual.hope_attachment_key(file_id, ".pdf") == f"{prefix}attachment_{file_id.hex}.pdf"


@pytest.mark.parametrize("missing", ["start_date", "slug"])
def test_hope_blob_key_requires_start_date_and_slug(individual, missing: str) -> None:
    target = individual.program if missing == "start_date" else individual.country_office
    setattr(target, missing, None)

    with pytest.raises(ImproperlyConfigured):
        individual.hope_blob_key("photo")


def test_sync_record_blobs_uploads_new_image(individual) -> None:
    key = individual.hope_blob_key("photo")

    paths = sync_record_blobs(individual, ["photo"])

    assert paths == {"photo": key}
    assert HOPE_STORAGE.exists(key)
    with HOPE_STORAGE.open(key) as fh:
        assert fh.read() == decode_data_uri(DATA_URI)

    individual.refresh_from_db()
    assert individual.blob_hashes.keys() == {"photo"}


def test_sync_record_blobs_reuses_unchanged_hash(individual, mocker: MockerFixture) -> None:
    sync_record_blobs(individual, ["photo"])
    individual.refresh_from_db()

    save_spy = mocker.patch.object(HOPE_STORAGE, "save")

    paths = sync_record_blobs(individual, ["photo"])

    save_spy.assert_not_called()
    assert paths == {"photo": individual.hope_blob_key("photo")}


def test_sync_record_blobs_reuploads_on_changed_content(individual) -> None:
    sync_record_blobs(individual, ["photo"])
    individual.refresh_from_db()
    key = individual.hope_blob_key("photo")
    old_hash = individual.blob_hashes["photo"]

    individual.flex_fields["photo"] = OTHER_DATA_URI
    paths = sync_record_blobs(individual, ["photo"])

    individual.refresh_from_db()
    assert individual.blob_hashes["photo"] != old_hash
    assert paths == {"photo": key}
    with HOPE_STORAGE.open(key) as fh:
        assert fh.read() == decode_data_uri(OTHER_DATA_URI)


def test_sync_record_blobs_deletes_blob_when_image_removed(individual) -> None:
    sync_record_blobs(individual, ["photo"])
    individual.refresh_from_db()
    key = individual.hope_blob_key("photo")
    assert HOPE_STORAGE.exists(key)

    individual.flex_fields["photo"] = ""
    paths = sync_record_blobs(individual, ["photo"])

    individual.refresh_from_db()
    assert paths == {}
    assert individual.blob_hashes == {}
    assert not HOPE_STORAGE.exists(key)


def test_sync_record_blobs_only_scopes_reconcile(individual) -> None:
    individual.flex_fields["national_id_photo"] = DATA_URI

    paths = sync_record_blobs(individual, ["photo", "national_id_photo"], only={"photo"})

    assert paths == {"photo": individual.hope_blob_key("photo")}
    assert not HOPE_STORAGE.exists(individual.hope_blob_key("national_id_photo"))


# ------------------------ sync_record_blobs: offloaded FlexFieldFile ------------------------


@pytest.fixture
def offloaded_individual():
    individual = CountryIndividualFactory(household=None, flex_fields={"photo": ""})
    reference = write_flex_file(individual, "photo", FILE_CONTENT, "image/png", "photo.png")
    individual.flex_fields = {"photo": reference}
    individual.save(update_fields=["flex_fields"])
    return individual


def test_sync_record_blobs_uploads_an_offloaded_reference(offloaded_individual) -> None:
    key = offloaded_individual.hope_blob_key("photo")

    paths = sync_record_blobs(offloaded_individual, ["photo"])

    assert paths == {"photo": key}
    with HOPE_STORAGE.open(key) as fh:
        assert fh.read() == FILE_CONTENT
    offloaded_individual.refresh_from_db()
    flex_file = FlexFieldFile.objects.get(pk=FlexFieldFile.parse_reference(offloaded_individual.flex_fields["photo"]))
    assert offloaded_individual.blob_hashes["photo"] == flex_file.checksum


def test_sync_record_blobs_reuses_unchanged_hash_for_a_reference(offloaded_individual, mocker: MockerFixture) -> None:
    sync_record_blobs(offloaded_individual, ["photo"])
    offloaded_individual.refresh_from_db()

    save_spy = mocker.patch.object(HOPE_STORAGE, "save")
    paths = sync_record_blobs(offloaded_individual, ["photo"])

    save_spy.assert_not_called()
    assert paths == {"photo": offloaded_individual.hope_blob_key("photo")}


def test_sync_record_blobs_reads_no_content_of_an_unchanged_prefetched_image(
    offloaded_individual, django_assert_num_queries
) -> None:
    sync_record_blobs(offloaded_individual, ["photo"])
    record = prefetch_flex_files(
        type(offloaded_individual).objects.select_related(RECORD_SELECT_RELATED).filter(pk=offloaded_individual.pk),
        with_content=False,
    ).get()

    with django_assert_num_queries(0):
        assert sync_record_blobs(record, ["photo"]) == {"photo": record.hope_blob_key("photo")}


def test_sync_record_blobs_does_not_reupload_after_migrating_to_a_reference(individual, mocker: MockerFixture) -> None:
    """The same bytes synced first as a data-URI and then as a reference keep the same hash."""
    sync_record_blobs(individual, ["photo"])
    individual.refresh_from_db()

    reference = write_flex_file(individual, "photo", decode_data_uri(DATA_URI), "image/png")
    individual.flex_fields = {"photo": reference}
    individual.save(update_fields=["flex_fields"])
    save_spy = mocker.patch.object(HOPE_STORAGE, "save")

    paths = sync_record_blobs(individual, ["photo"])

    save_spy.assert_not_called()
    assert paths == {"photo": individual.hope_blob_key("photo")}


def test_sync_record_blobs_raises_when_the_referenced_file_is_missing() -> None:
    individual = CountryIndividualFactory(household=None, flex_fields={"photo": "flexfile:%s" % uuid4()})

    with pytest.raises(MissingFlexFileError, match="field 'photo' references missing file"):
        sync_record_blobs(individual, ["photo"])


def test_sync_record_blobs_raises_for_a_reference_owned_by_someone_else(offloaded_individual) -> None:
    other = CountryIndividualFactory(household=None, flex_fields={"photo": offloaded_individual.flex_fields["photo"]})

    with pytest.raises(MissingFlexFileError, match="field 'photo' references missing file"):
        sync_record_blobs(other, ["photo"])


# ------------------------- values that are not images -------------------------


@pytest.mark.parametrize(
    "value",
    ["#VALUE!", "photo.jpg", "flexfile:not-a-uuid", "data:image/png,not-base64"],
    ids=["excel_error", "file_name", "malformed_reference", "data_uri_without_base64"],
)
def test_sync_record_blobs_raises_before_uploading_when_a_value_is_not_an_image(value: str) -> None:
    individual = CountryIndividualFactory(household=None, flex_fields={"photo": DATA_URI, "id_image": value})

    with pytest.raises(InvalidFlexFileValueError, match=r"field 'id_image' holds .* instead of a file$"):
        sync_record_blobs(individual, ["photo", "id_image"])

    assert not HOPE_STORAGE.exists(individual.hope_blob_key("photo"))


@pytest.mark.parametrize("value", ["", None], ids=["empty", "none"])
def test_sync_record_blobs_skips_an_empty_image(value: str | None) -> None:
    individual = CountryIndividualFactory(household=None, flex_fields={"photo": value})

    assert sync_record_blobs(individual, ["photo"]) == {}


def test_sync_record_blobs_empties_an_image_of_whitespace() -> None:
    individual = CountryIndividualFactory(household=None, flex_fields={"photo": " \n"})

    assert sync_record_blobs(individual, ["photo"]) == {"photo": ""}


def test_invalid_image_values_keeps_only_values_that_are_not_images() -> None:
    flex_fields = {
        "empty": "",
        "whitespace": " ",
        "none": None,
        "reference": "flexfile:%s" % uuid4(),
        "legacy": DATA_URI,
        "excel_error": "#VALUE!",
        "file_name": "photo.jpg",
        "text_field": "#VALUE!",
    }
    image_fields = {"empty", "whitespace", "none", "unset", "reference", "legacy", "excel_error", "file_name"}

    assert invalid_image_values(flex_fields, image_fields) == {"excel_error": "#VALUE!", "file_name": "photo.jpg"}
