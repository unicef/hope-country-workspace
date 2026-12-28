import pytest
import re
import json
import random

from collections.abc import Callable
from datetime import UTC, date, datetime
from uuid import uuid4
from faker import Faker
from pathlib import Path

from django import forms
from django.core.files.storage import FileSystemStorage
from hope_flex_fields.forms import FlexForm
from hope_flex_fields.models import DataCheckerFieldset, Fieldset, FlexField
from openpyxl import load_workbook
from PIL import Image
from pytest_mock import MockerFixture
from contextlib import nullcontext
import country_workspace.utils.gen_rdi as rdi


# ---------- fixtures ----------


@pytest.fixture
def rng() -> random.Random:
    return random.Random(123)


@pytest.fixture
def fake() -> Faker:
    f = Faker("en")
    f.seed_instance(123)
    return f


@pytest.fixture
def flexform_factory() -> Callable[[dict[str, forms.Field]], forms.Form]:
    def _make(fields: dict[str, forms.Field], *, prefix: str = "flex_field") -> forms.Form:
        form_class = type(f"FlexFormStub_{uuid4().hex}", (forms.Form,), dict(fields))
        return form_class(prefix=prefix)

    return _make


@pytest.fixture
def image_file_factory(tmp_path: Path) -> Callable[..., Path]:
    def _make(name: str = "image.png", *, valid: bool = True) -> Path:
        path = tmp_path / name
        if valid:
            Image.new("RGB", (1, 1), (255, 0, 0)).save(path, format="PNG")
        else:
            path.write_text("not an image")
        return path

    return _make


# ---------- GenerationMode.get_sheets ----------


@pytest.mark.parametrize(
    ("mode", "is_people"),
    [
        (rdi.GenerationMode.PEOPLE, True),
        (rdi.GenerationMode.HH_IND, False),
    ],
)
def test_generation_mode_get_sheets_min(
    mocker: MockerFixture, mode: rdi.GenerationMode, is_people: bool, rng: random.Random
) -> None:
    """Validate sheets assembly for PEOPLE and HH_IND modes with minimal stubs."""
    mocker.patch.object(rdi, "get_form", side_effect=[object(), object()])
    spy_uc = mocker.patch.object(rdi, "update_collectors")

    def gen_data(fn):
        match fn.__name__:
            case "generate_people_data":
                return lambda *_a, **_k: [{"index_id": 1}]
            case "generate_households_data":
                return lambda *_a, **_k: [{"household_id": 1, "individuals_start": 1, "individuals_count": 1}]
            case "generate_individuals_data":
                return lambda hh, *_a, **_k: [{"individual_id": 1, "household_id": hh[0]["household_id"]}]

    cfg = rdi.GeneratorConfig(mode=mode, office_slug="afghanistan", hh_amount=1, inds_per_hh=(1, 1), people=1)
    sheets = mode.get_sheets(cfg, gen_data, rng)

    if is_people:
        assert sheets == [(rdi.PEOPLE_SPEC, [{"index_id": 1}])]
        rdi.get_form.assert_called_once_with(rdi.PEOPLE_CHECKER_NAME, "afghanistan")
        spy_uc.assert_not_called()
    else:
        assert sheets[0][0] is rdi.HOUSEHOLDS_SPEC
        assert sheets[1][0] is rdi.INDIVIDUALS_SPEC
        assert sheets[0][1]
        assert sheets[1][1]
        spy_uc.assert_called_once()


def test_generation_mode_get_sheets_unknown_raises(rng: random.Random) -> None:
    cfg = rdi.GeneratorConfig(office_slug="afghanistan")

    class Unknown: ...

    with pytest.raises(ValueError, match="Unknown generation mode"):
        rdi.GenerationMode.get_sheets(Unknown(), cfg, gen_data=lambda *_: None, rng=rng)


# ---------- get_form ----------


def test_get_form_min(mocker: MockerFixture) -> None:
    """Fetch DC & Office, enter tenant ctx, return prefixed Form instance."""
    form_type = type("FlexFormStub", (forms.Form,), {})
    dc_stub = type("DC", (), {"get_form_class": lambda self: form_type})()

    dc_mgr = mocker.Mock(spec=["get"], **{"get.return_value": dc_stub})
    off_mgr = mocker.Mock(spec=["get"], **{"get.return_value": object()})

    mocker.patch.object(rdi.DataChecker, "objects", dc_mgr)
    mocker.patch.object(rdi.Office, "objects", off_mgr)
    mocker.patch.object(rdi.state, "set", side_effect=lambda **_: nullcontext())

    form = rdi.get_form(dc_name="PEOPLE_CHECKER", office_slug="afghanistan")

    assert isinstance(form, form_type)
    assert form.prefix == "flex_field"


# ---------- column spec / naming / exclude ----------


def test_sheet_spec_get_fields_excludes_runtime() -> None:
    spec = rdi.SheetSpec(
        name=rdi.SheetName.HOUSEHOLDS,
        exclude_from_export=("individuals_start", "individuals_count"),
    )
    row = {"a": 1, "individuals_start": 10, "b": 2, "individuals_count": 3}
    assert spec.get_fields(row) == ["a", "b"]  # excluded runtime fields


def test__colname_prefix_postfix_and_ids() -> None:
    spec = rdi.PEOPLE_SPEC  # prefix="pp_", postfix="_i_c", id_key="index_id"
    assert rdi._colname(spec, "index_id") == "pp_index_id"  # special case for ID field
    assert rdi._colname(spec, "given_name") == "pp_given_name_i_c"  # general case
    assert rdi._colname(spec, "given_name", with_postfix=False) == "pp_given_name"  # no-postfix mode


def test__effective_exclude_respects_protected_ids() -> None:
    names = ["index_id", "pp_given_name_i_c", "pp_wallet_address_i_c"]
    out = rdi._effective_exclude(names, exclude_fields=["index_id", "wallet_address"], sheet=rdi.SheetName.PEOPLE)
    # protected id (index_id) is kept, wallet_address is excluded
    assert out == ["index_id", "pp_given_name_i_c"]


@pytest.mark.parametrize(
    ("field_name", "excluded"),
    [("Photo", "photo"), ("photo", "PHOTO"), ("pp_Photo_i_c", "PP_PHOTO_I_C")],
)
def test__effective_exclude_is_case_insensitive(field_name: str, excluded: str) -> None:
    names = ["pp_index_id", field_name, "pp_given_name_i_c"]
    assert rdi._effective_exclude(names, ("PP_INDEX_ID", excluded), rdi.SheetName.PEOPLE) == [
        "pp_index_id",
        "pp_given_name_i_c",
    ]


# ---------- primitive generators (json/png/phone/disk images) ----------


def test__generate_json_data_none(fake: Faker, rng: random.Random, mocker: MockerFixture) -> None:
    """Returns None when randint picks 0."""
    mocker.patch.object(rng, "randint", return_value=0)
    assert rdi._generate_json_data(fake, rng) is None


def test__generate_json_data_object(fake: Faker, rng: random.Random, mocker: MockerFixture) -> None:
    """Returns JSON string with k key/value pairs when k>0."""
    mocker.patch.object(rng, "randint", return_value=2)
    mocker.patch.object(fake, "word", side_effect=["k1", "v1", "k2", "v2"])  # ensure unique keys
    out = rdi._generate_json_data(fake, rng)
    data = json.loads(out)
    assert data == {"k1": "v1", "k2": "v2"}


def test__generate_png_solid_square_none(rng: random.Random, mocker: MockerFixture) -> None:
    """Returns None when getrandbits signals skip."""
    mocker.patch.object(rng, "getrandbits", return_value=1)
    assert rdi._generate_png_solid_square(rng=rng) is None


def test__generate_png_solid_square_png(rng: random.Random, mocker: MockerFixture) -> None:
    """Returns PNG bytes with a valid header when generated."""
    mocker.patch.object(rng, "getrandbits", return_value=0)
    mocker.patch.object(rng, "randint", side_effect=[10, 20, 30])  # RGB
    blob = rdi._generate_png_solid_square(rng=rng)
    assert isinstance(blob, (bytes, bytearray))
    assert blob.startswith(b"\x89PNG")


def test__generate_phone_e164(rng: random.Random, mocker: MockerFixture) -> None:
    """Formats E.164 with fixed 4-digit tail."""
    mocker.patch.object(rng, "randint", return_value=1234)
    assert rdi._generate_phone_e164(rng=rng) == "+12025551234"


def test__load_disk_images_returns_only_valid_files(image_file_factory: Callable[..., Path]) -> None:
    """Returns sorted readable images only."""
    valid = image_file_factory("a.png")
    image_file_factory("b.txt", valid=False)

    assert rdi._load_disk_images(str(valid.parent)) == (valid,)


def test__load_disk_images_raises_for_missing_dir(tmp_path: Path) -> None:
    """Raises when image directory does not exist."""
    with pytest.raises(ValueError, match="Image directory does not exist"):
        rdi._load_disk_images(str(tmp_path / "missing"))


def test__load_disk_images_raises_when_no_readable_images(image_file_factory: Callable[..., Path]) -> None:
    """Raises when no readable image files are found."""
    invalid = image_file_factory("x.txt", valid=False)

    with pytest.raises(ValueError, match="No readable images found"):
        rdi._load_disk_images(str(invalid.parent))


# ---------- _fake_value patterns ----------


def test__fake_value_field_patterns_nullable_none(fake: Faker, rng: random.Random, mocker: MockerFixture) -> None:
    """Returns None when nullable branch triggers."""
    mocker.patch.object(rng, "random", return_value=0.1)  # < NULLABLE_RATE (0.25)
    assert rdi._fake_value("wallet_address", fake, rdi.FIELD_PATTERNS, rng) is None


def test__fake_value_field_patterns_value(fake: Faker, rng: random.Random, mocker: MockerFixture) -> None:
    """Returns generated value when not nullable."""
    mocker.patch.object(rng, "random", return_value=0.9)
    v = rdi._fake_value("wallet_address", fake, rdi.FIELD_PATTERNS, rng)
    assert isinstance(v, str)
    assert v.startswith("0x")
    assert len(v) >= 42


def test__fake_value_no_match_returns_none(fake: Faker, rng: random.Random) -> None:
    """Returns None when no pattern/prefix match found."""
    assert rdi._fake_value("some_unknown_field", fake, rdi.FIELD_PATTERNS, rng) is None


# ---------- choices / resolve / writers ----------


def test_pick_from_choices_single_and_multi(rng: random.Random) -> None:
    assert rdi.pick_from_choices(forms.ChoiceField(choices=[("", "—")]), rng) is None
    field = forms.ChoiceField(choices=[("", "—"), ("Group", [("A", "A"), ("B", "B")])])
    assert rdi.pick_from_choices(field, rng) in {"A", "B"}

    multi = forms.MultipleChoiceField(choices=[("Group", [("x", "x"), ("y", "y")]), ("z", "z")])
    values = rdi.pick_from_choices(multi, rng).split(", ")
    assert 1 <= len(values) == len(set(values)) <= 3
    assert set(values) <= {"x", "y", "z"}


def test_resolve_field_value_prefers_choices_over_patterns(fake: Faker, rng: random.Random) -> None:
    field = forms.ChoiceField(choices=[("A", "A")])
    assert rdi.resolve_field_value("wallet_address", field, fake, rng) == "A"
    assert isinstance(rdi.resolve_field_value("consent_i_c", forms.BooleanField(required=False), fake, rng), bool)


def test_resolve_field_value_uses_disk_image_iter(
    fake: Faker,
    rng: random.Random,
    image_file_factory: Callable[..., Path],
) -> None:
    field = forms.CharField(required=False)
    image = image_file_factory()

    got = rdi.resolve_field_value("photo_i_c", field, fake, rng, iter([image]))

    assert got == image


def test__get_sheet_specific_handler_count_branch(rng: random.Random) -> None:
    """HOUSEHOLDS: *_count should return a callable producing None|1|2|3."""
    h = rdi._get_sheet_specific_handler("individuals_count", rdi.SheetName.HOUSEHOLDS, rng)
    assert callable(h)
    vals = {h()} | {h()} | {h()}
    assert vals.issubset({None, 1, 2, 3})


def test_prepare_sheet_appends_missing_ids(fake: Faker, rng: random.Random) -> None:
    class Form(FlexForm):
        given_name = forms.CharField()
        household_id = forms.IntegerField()

    writers, _ = rdi._prepare_sheet(Form(), rdi.SheetName.INDIVIDUALS, rdi.GeneratorConfig(), fake, rng, None)
    row = {name: writer(123, 7, name_parts={"given_name": "John"}) for name, writer in writers.items()}
    assert list(row.items()) == [("given_name", "John"), ("household_id", 7), ("individual_id", 123)]


def test_prepare_sheet_none_field_returns_noop(fake: Faker, rng: random.Random) -> None:
    form = type("Stub", (), {"base_fields": {"ghost_field": None}})()
    writers, _ = rdi._prepare_sheet(form, rdi.SheetName.PEOPLE, rdi.GeneratorConfig(), fake, rng, None)
    assert writers["ghost_field"]() is None


# ---------- data generation (hh+ind / people) ----------


def test_generate_accounts_without_rules(fake: Faker, rng: random.Random, mocker: MockerFixture) -> None:
    account = Fieldset(name=rdi.ACCOUNT_FIELDSET_NAME)
    fields = [FlexField(name="number"), FlexField(name="financial_institution")]
    mocker.patch.object(account, "get_fields", return_value=fields)

    class Form(FlexForm):
        datachecker = mocker.Mock()
        cash_number = forms.CharField()
        cash_financial_institution = forms.ChoiceField(choices=[("FI", "Bank")])
        other_number = forms.CharField()
        other_financial_institution = forms.ChoiceField(choices=[("FI", "Bank")])

    Form.datachecker.members.filter.return_value.select_related.return_value = [
        DataCheckerFieldset(fieldset=account, prefix=prefix) for prefix in ("cash_", "other_")
    ]
    cfg = rdi.GeneratorConfig(people=1, exclude_fields=("other_financial_institution",))
    [row] = rdi.generate_people_data(Form(), cfg, fake, rng)
    assert row["cash_number"].startswith("ACC-")
    assert "other_financial_institution" not in row
    assert row["other_number"] is None


@pytest.mark.parametrize("generate_images", [True, False])
def test_generate_document(fake: Faker, rng: random.Random, mocker: MockerFixture, generate_images: bool) -> None:
    document = Fieldset(name=rdi.DOCUMENT_FIELDSET_NAME)
    mocker.patch.object(rdi, "_generate_png_solid_square", return_value=b"image")

    class Form(FlexForm):
        id_country = forms.ChoiceField(choices=[("AFG", "Afghanistan")])
        id_document_number = forms.CharField()
        id_image = forms.CharField()
        fieldset_specs = [(document, {key: f"id_{key}" for key in ("country", "document_number", "image")})]

    cfg = rdi.GeneratorConfig(people=1, generate_images=generate_images)
    [row] = rdi.generate_people_data(Form(), cfg, fake, rng)
    assert row["id_document_number"].startswith("DOC-")
    assert row["id_image"] == (b"image" if generate_images else None)


@pytest.mark.parametrize("ids", [(), ("individual_id",), ("household_id",), ("individual_id", "household_id")])
def test_generate_households_and_individuals_linkage(
    fake: Faker,
    rng: random.Random,
    flexform_factory: Callable[[dict[str, forms.Field]], forms.Form],
    ids: tuple[str, ...],
) -> None:
    hh_fields = {
        "household_id": forms.IntegerField(),
        "head_of_household_id": forms.IntegerField(required=False),
        "size": forms.IntegerField(required=False),
    }
    hh_form = flexform_factory(hh_fields)
    ind_form = flexform_factory({name: forms.IntegerField() for name in ids})

    cfg = rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=2, inds_per_hh=(2, 2))
    households = rdi.generate_households_data(hh_form, cfg, fake, rng)
    individuals = rdi.generate_individuals_data(households, ind_form, cfg, fake, rng)

    assert [row["household_id"] for row in households] == [1, 2]
    assert [(row["individual_id"], row["household_id"]) for row in individuals] == [(1, 1), (2, 1), (3, 2), (4, 2)]


@pytest.mark.parametrize("members_per_household", [1, 3])
@pytest.mark.parametrize("grouped_choices", [False, True])
def test_generate_individuals_relationship_matches_head(
    fake: Faker,
    rng: random.Random,
    flexform_factory: Callable[[dict[str, forms.Field]], forms.Form],
    members_per_household: int,
    grouped_choices: bool,
) -> None:
    hh_form = flexform_factory({"primary_collector_id": forms.IntegerField(required=False)})
    choices = [("", "Empty"), (rdi.RELATIONSHIP_HEAD, "Head"), (rdi.RELATIONSHIP_NON_BENEFICIARY, "External")]
    if members_per_household > 1:
        choices.extend([("CHILD", "Child"), ("SPOUSE", "Spouse")])
    relationship_choices = [("Group", choices)] if grouped_choices else choices
    ind_form = flexform_factory(
        {
            "individual_id": forms.IntegerField(),
            "household_id": forms.IntegerField(),
            rdi.RELATIONSHIP_FIELDNAME: forms.ChoiceField(choices=relationship_choices),
            "photo": forms.CharField(required=False),
        }
    )
    cfg = rdi.GeneratorConfig(
        mode=rdi.GenerationMode.HH_IND,
        hh_amount=4,
        inds_per_hh=(members_per_household, members_per_household),
        generate_images=False,
    )
    households = rdi.generate_households_data(hh_form, cfg, fake, rng)
    individuals = rdi.generate_individuals_data(households, ind_form, cfg, fake, rng)
    rdi.update_collectors(households, len(individuals), rng)

    for hh in households:
        members = [row for row in individuals if row["household_id"] == hh["household_id"]]
        assert len(members) == members_per_household
        heads = [row["individual_id"] for row in members if row[rdi.RELATIONSHIP_FIELDNAME] == rdi.RELATIONSHIP_HEAD]
        assert heads == [hh["head_of_household_id"]]
        assert all(row[rdi.RELATIONSHIP_FIELDNAME] in {rdi.RELATIONSHIP_HEAD, "CHILD", "SPOUSE"} for row in members)
        assert hh["primary_collector_id"] in {row["individual_id"] for row in members}
        assert all(row["photo"] is None for row in members)


def test_generate_individuals_excludes_relationship(
    fake: Faker, rng: random.Random, flexform_factory: Callable[[dict[str, forms.Field]], forms.Form]
) -> None:
    hh_form = flexform_factory({})
    ind_form = flexform_factory(
        {
            "individual_id": forms.IntegerField(),
            "household_id": forms.IntegerField(),
            rdi.RELATIONSHIP_FIELDNAME: forms.ChoiceField(choices=[("CHILD", "Child")]),
        }
    )
    cfg = rdi.GeneratorConfig(
        mode=rdi.GenerationMode.HH_IND, hh_amount=1, inds_per_hh=(2, 2), exclude_fields=(rdi.RELATIONSHIP_FIELDNAME,)
    )
    households = rdi.generate_households_data(hh_form, cfg, fake, rng)
    individuals = rdi.generate_individuals_data(households, ind_form, cfg, fake, rng)

    assert individuals == [{"individual_id": 1, "household_id": 1}, {"individual_id": 2, "household_id": 1}]


@pytest.mark.parametrize(
    ("choices", "error"),
    [
        ([("CHILD", "Child")], "Relationship choices must include HEAD"),
        (
            [(rdi.RELATIONSHIP_HEAD, "Head"), (rdi.RELATIONSHIP_NON_BENEFICIARY, "External"), ("", "Empty")],
            "No relationship choices for non-head household members",
        ),
    ],
)
def test_generate_individuals_rejects_invalid_relationship_choices(
    fake: Faker,
    rng: random.Random,
    flexform_factory: Callable[[dict[str, forms.Field]], forms.Form],
    choices: list[tuple[str, str]],
    error: str,
) -> None:
    hh_form = flexform_factory({})
    ind_form = flexform_factory({rdi.RELATIONSHIP_FIELDNAME: forms.ChoiceField(choices=choices)})
    cfg = rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=1, inds_per_hh=(2, 2))
    households = rdi.generate_households_data(hh_form, cfg, fake, rng)

    with pytest.raises(ValueError, match=error):
        rdi.generate_individuals_data(households, ind_form, cfg, fake, rng)


def test_generate_people_data_basic(
    fake: Faker, rng: random.Random, flexform_factory: Callable[[dict[str, forms.Field]], forms.Form]
) -> None:
    fields = {
        "index_id": forms.IntegerField(),
        "pp_given_name_i_c": forms.CharField(required=False),
        "birth_date": forms.DateField(required=False),
    }
    pp_form = flexform_factory(fields)
    cfg = rdi.GeneratorConfig(mode=rdi.GenerationMode.PEOPLE, people=3)
    rows = rdi.generate_people_data(pp_form, cfg, fake, rng)
    assert [r["index_id"] for r in rows] == [1, 2, 3]
    assert all(isinstance(row["birth_date"], date) for row in rows)


# ---------- collectors ----------


def test_update_collectors_primary_and_alternate_valid(rng: random.Random) -> None:
    households = [
        {
            "individuals_start": start,
            "individuals_count": count,
            "primary_collector_id": None,
            "alternate_collector_id": None,
        }
        for start, count in ((1, 3), (4, 3), (7, 4))
    ]
    rdi.update_collectors(households, total_individuals=10, rng=rng)
    for hh in households:
        members = range(hh["individuals_start"], hh["individuals_start"] + hh["individuals_count"])
        assert hh["primary_collector_id"] in members
        alt = hh["alternate_collector_id"]
        assert (alt is None) or (1 <= alt <= 10 and alt != hh["primary_collector_id"])

    assert households[1]["alternate_collector_id"] in {1, 2, 3, 7, 8, 9, 10}


def test_update_collectors_no_total_keeps_households_intact(rng: random.Random) -> None:
    households = [{"primary_collector_id": None, "alternate_collector_id": None} for _ in range(2)]
    snapshot = [h.copy() for h in households]
    rdi.update_collectors(households, total_individuals=0, rng=rng)
    assert households == snapshot  # no changes


def test_update_collectors_sets_alternate_none_when_total_lt_2(rng: random.Random) -> None:
    households = [
        {"individuals_start": 1, "individuals_count": 1, "primary_collector_id": None, "alternate_collector_id": None},
    ]
    rdi.update_collectors(households, total_individuals=1, rng=rng)
    assert households[0]["primary_collector_id"] == 1
    assert households[0]["alternate_collector_id"] is None


@pytest.mark.parametrize("total_individuals", [1, 2])
def test_update_collectors_alternate_without_primary_can_use_last_individual(total_individuals: int) -> None:
    households = [{"individuals_start": 1, "individuals_count": total_individuals, "alternate_collector_id": None}]
    rdi.update_collectors(households, total_individuals=total_individuals, rng=random.Random(0))
    assert households[0]["alternate_collector_id"] == total_individuals
    assert "primary_collector_id" not in households[0]


def test_update_collectors_does_not_add_excluded_fields(rng: random.Random) -> None:
    households = [
        {"individuals_start": 1, "individuals_count": 1, "primary_collector_id": None},
        {"individuals_start": 2, "individuals_count": 1},
    ]
    rdi.update_collectors(households, total_individuals=2, rng=rng)
    assert households == [
        {"individuals_start": 1, "individuals_count": 1, "primary_collector_id": 1},
        {"individuals_start": 2, "individuals_count": 1},
    ]


# ---------- writing (cell/row/excel) ----------


def test_write_cell_writes_date_and_bytes(mocker: MockerFixture) -> None:
    ws = mocker.MagicMock()
    ws.write_datetime.return_value = ws.insert_image.return_value = ws.write.return_value = 0
    date_fmt = mocker.Mock(spec=rdi.Format)
    rdi.write_cell(ws, 1, 2, date(2020, 5, 6), date_fmt=date_fmt)
    ws.write_datetime.assert_called_once_with(1, 2, datetime(2020, 5, 6, tzinfo=UTC), date_fmt)
    rdi.write_cell(ws, 0, 0, b"\x89PNG", date_fmt=None)
    ws.insert_image.assert_called_once()
    rdi.write_cell(ws, 0, 0, "x", date_fmt=None)
    ws.write.assert_called_once_with(0, 0, "x")


def test_write_cell_writes_path_image(mocker: MockerFixture) -> None:
    ws = mocker.MagicMock()
    ws.insert_image.return_value = 0
    image = Path("image.png")

    rdi.write_cell(ws, 1, 2, image, date_fmt=None)

    ws.insert_image.assert_called_once_with(1, 2, str(image), {"x_scale": 0.5, "y_scale": 0.5})


@pytest.mark.parametrize(
    ("value", "method"),
    [(date(2020, 5, 6), "write_datetime"), (Path("image.png"), "insert_image"), (b"\x89PNG", "insert_image")],
)
def test_write_cell_rejects_failed_write(mocker: MockerFixture, value: date | Path | bytes, method: str) -> None:
    ws = mocker.MagicMock()
    ws.get_name.return_value = "People"
    getattr(ws, method).return_value = -1

    with pytest.raises(ValueError, match=r"People!C2.*-1"):
        rdi.write_cell(ws, 1, 2, value, date_fmt=None)


def test_write_row_calls_cell_writer_in_field_order(mocker: MockerFixture) -> None:
    ws = mocker.MagicMock()
    fields = ["a", "b"]
    rows = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    cw = mocker.MagicMock()
    rdi.write_row(ws, fields, rows, cell_writer=cw)
    assert cw.call_args_list == [
        mocker.call(ws, 1, 0, 1),
        mocker.call(ws, 1, 1, 2),
        mocker.call(ws, 2, 0, 3),
        mocker.call(ws, 2, 1, 4),
    ]


@pytest.mark.parametrize("header", [False, True])
def test_write_excel_rejects_truncated_cell(mocker: MockerFixture, header: bool) -> None:
    storage = mocker.patch.object(rdi, "default_storage")
    text = "x" * 32_768
    row = {"index_id": 1, text if header else "value": "value" if header else text}
    cell = "B1" if header else "B2"

    with pytest.raises(ValueError, match=rf"People!{cell}.*-2"):
        rdi.write_excel([(rdi.PEOPLE_SPEC, [row])], filename="x.xlsx")

    storage.open.assert_not_called()


@pytest.mark.parametrize("sheets", [[], [(rdi.PEOPLE_SPEC, [])]])
def test_write_excel_no_sheets_raises(mocker: MockerFixture, sheets: list[tuple[rdi.SheetSpec, list[dict]]]) -> None:
    wb = mocker.patch.object(rdi, "Workbook")
    storage = mocker.patch.object(rdi, "default_storage")

    with pytest.raises(ValueError, match="No data to export"):
        rdi.write_excel(sheets, filename="x.xlsx")

    wb.assert_not_called()
    storage.open.assert_not_called()


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"index_id": 1}, {"index_id": 2}, {"index_id": 3}], "2 records"),
        ([{"index_id": 1, "a": 2, "b": 3}], "2 columns"),
    ],
)
def test_write_excel_rejects_oversized_sheets(mocker: MockerFixture, rows: list[dict[str, int]], message: str) -> None:
    mocker.patch.object(rdi, "MAX_XLSX_RECORDS", 2)
    mocker.patch.object(rdi, "MAX_XLSX_COLUMNS", 2)
    wb = mocker.patch.object(rdi, "Workbook")
    storage = mocker.patch.object(rdi, "default_storage")
    sheets = [(rdi.HOUSEHOLDS_SPEC, [{"household_id": 1}]), (rdi.PEOPLE_SPEC, rows)]

    with pytest.raises(ValueError, match=f"People exceeds the XLSX limit of {message}"):
        rdi.write_excel(sheets, filename="x.xlsx")

    wb.assert_not_called()
    storage.open.assert_not_called()


def test_write_excel_accepts_limits_after_exclude(mocker: MockerFixture, tmp_path: Path) -> None:
    mocker.patch.object(rdi, "MAX_XLSX_RECORDS", 2)
    mocker.patch.object(rdi, "MAX_XLSX_COLUMNS", 2)
    mocker.patch.object(rdi, "default_storage", FileSystemStorage(location=tmp_path))
    sheets = [
        (rdi.HOUSEHOLDS_SPEC, []),
        (rdi.PEOPLE_SPEC, [{"index_id": 1, "a": 2, "b": 3}, {"index_id": 2, "a": 4, "b": 5}]),
    ]
    rdi.write_excel(sheets, filename="x.xlsx", with_postfix=False, exclude_fields=("b",))

    workbook = load_workbook(tmp_path / "x.xlsx", read_only=True)
    try:
        assert workbook.sheetnames == ["People"]
        assert list(workbook["People"].values) == [("pp_index_id", "pp_a"), (1, 2), (2, 4)]
    finally:
        workbook.close()


# ---------- filename build ----------


@pytest.mark.parametrize(
    ("mode", "expected_token"),
    [
        (rdi.GenerationMode.PEOPLE, "pp5"),  # PEOPLE → pp{people}
        (rdi.GenerationMode.HH_IND, "hh3ind2-4"),  # HH_IND → hh{A}ind{lo}-{hi}
    ],
)
def test__build_filename_composition(mode: rdi.GenerationMode, expected_token: str) -> None:
    cfg = rdi.GeneratorConfig(
        mode=mode,
        office_slug="afghanistan",
        locale="en_US",
        people=5,
        hh_amount=3,
        inds_per_hh=(2, 4),
        seed=42,
        exclude_fields=("a", "b"),
    )
    pattern = rf"rdi_afghanistan_{expected_token}_enUS_s42_excl2flds_\d{{14}}\.xlsx"
    assert re.fullmatch(pattern, rdi._build_filename(cfg))


@pytest.mark.parametrize("generate_images", [True, False])
def test__build_filename_image_token(generate_images: bool) -> None:
    name = rdi._build_filename(rdi.GeneratorConfig(image_dir="/tmp/images", generate_images=generate_images))

    assert ("_img_" in name) is generate_images
    assert ("_noimg_" in name) is not generate_images


# ---------- end-to-end generate ----------


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (rdi.GeneratorConfig(people=0), "--people must be > 0"),
        (rdi.GeneratorConfig(people=-1), "--people must be > 0"),
        (rdi.GeneratorConfig(people=rdi.MAX_XLSX_RECORDS + 1), "People count exceeds"),
        (rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=0), "--households must be > 0"),
        (rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=-1), "--households must be > 0"),
        (
            rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=rdi.MAX_XLSX_RECORDS + 1),
            "Household count exceeds",
        ),
        (rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, inds_per_hh=(0, 2)), "--inds-min must be"),
        (rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, inds_per_hh=(3, 2)), "--inds-min must be"),
        (
            rdi.GeneratorConfig(mode=rdi.GenerationMode.HH_IND, hh_amount=rdi.MAX_XLSX_RECORDS, inds_per_hh=(2, 2)),
            "Minimum total number of individuals exceeds",
        ),
    ],
)
def test_generate_rejects_invalid_config(mocker: MockerFixture, config: rdi.GeneratorConfig, message: str) -> None:
    load_images = mocker.patch.object(rdi, "_load_disk_images")
    get_sheets = mocker.patch.object(rdi.GenerationMode, "get_sheets")
    write = mocker.patch.object(rdi, "write_excel")

    with pytest.raises(ValueError, match=message):
        rdi.generate(config._replace(image_dir="/tmp/images"))

    load_images.assert_not_called()
    get_sheets.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize(
    "config",
    [
        rdi.GeneratorConfig(people=rdi.MAX_XLSX_RECORDS, hh_amount=0, inds_per_hh=(0, 0)),
        rdi.GeneratorConfig(
            mode=rdi.GenerationMode.HH_IND, hh_amount=rdi.MAX_XLSX_RECORDS, inds_per_hh=(1, 2), people=0
        ),
    ],
)
def test_generate_accepts_limit_for_selected_mode(mocker: MockerFixture, config: rdi.GeneratorConfig) -> None:
    get_sheets = mocker.patch.object(
        rdi.GenerationMode, "get_sheets", return_value=[(rdi.PEOPLE_SPEC, [{"index_id": 1}])]
    )
    write = mocker.patch.object(rdi, "write_excel")

    assert rdi.generate(config._replace(filename="x.xlsx")) == "x.xlsx"
    get_sheets.assert_called_once()
    write.assert_called_once()


@pytest.mark.parametrize("first_count", [1, 2])
def test_generate_checks_actual_individual_count(
    mocker: MockerFixture,
    rng: random.Random,
    flexform_factory: Callable[[dict[str, forms.Field]], forms.Form],
    first_count: int,
) -> None:
    hh_form = flexform_factory({"household_id": forms.IntegerField()})
    ind_form = flexform_factory({"individual_id": forms.IntegerField(), "household_id": forms.IntegerField()})
    mocker.patch.object(rdi, "MAX_XLSX_RECORDS", 3)
    mocker.patch.object(rdi, "Random", return_value=rng)
    mocker.patch.object(rng, "randint", side_effect=[first_count, 0, 2, 0])
    mocker.patch.object(rdi, "get_form", side_effect=[hh_form, ind_form])
    generate_individuals = mocker.spy(rdi, "generate_individuals_data")
    write = mocker.patch.object(rdi, "write_excel")
    config = rdi.GeneratorConfig(
        mode=rdi.GenerationMode.HH_IND, hh_amount=2, inds_per_hh=(1, 2), filename="x.xlsx", generate_images=False
    )

    if first_count == 1:
        assert rdi.generate(config) == "x.xlsx"
        assert len(generate_individuals.spy_return) == 3
        write.assert_called_once()
    else:
        with pytest.raises(ValueError, match="Total number of individuals exceeds"):
            rdi.generate(config)
        generate_individuals.assert_not_called()
        write.assert_not_called()


def test_generate_raises_when_no_data(mocker: MockerFixture) -> None:
    mocker.patch.object(rdi.GenerationMode, "get_sheets", return_value=[(rdi.PEOPLE_SPEC, [])])
    storage = mocker.patch.object(rdi, "default_storage")

    with pytest.raises(ValueError, match="No data to export"):
        rdi.generate(rdi.GeneratorConfig(filename="x.xlsx"))

    storage.open.assert_not_called()


@pytest.mark.parametrize("with_postfix", [False, True])
def test_generate_excludes_fields_from_excel(
    mocker: MockerFixture,
    tmp_path: Path,
    flexform_factory: Callable[[dict[str, forms.Field]], forms.Form],
    with_postfix: bool,
) -> None:
    hh_form = flexform_factory(
        {
            "household_id": forms.IntegerField(),
            "size": forms.IntegerField(),
            "head_of_household_id": forms.IntegerField(),
            "primary_collector_id": forms.IntegerField(required=False),
        }
    )
    ind_form = flexform_factory(
        {
            "individual_id": forms.IntegerField(),
            "household_id": forms.IntegerField(),
            rdi.RELATIONSHIP_FIELDNAME: forms.ChoiceField(
                choices=[(rdi.RELATIONSHIP_HEAD, "Head"), ("CHILD", "Child")]
            ),
            "Photo": forms.CharField(required=False),
        }
    )
    mocker.patch.object(rdi, "get_form", side_effect=[hh_form, ind_form])
    mocker.patch.object(rdi, "default_storage", FileSystemStorage(location=tmp_path))
    spy_households = mocker.spy(rdi, "generate_households_data")
    cfg = rdi.GeneratorConfig(
        mode=rdi.GenerationMode.HH_IND,
        hh_amount=1,
        inds_per_hh=(2, 2),
        filename="output.xlsx",
        seed=123,
        with_postfix=with_postfix,
        exclude_fields=("SIZE", "head_of_household_id_h_c", "HOUSEHOLD_ID", "INDIVIDUAL_ID", "photo"),
        generate_images=False,
    )
    filename = rdi.generate(cfg)
    hh_data = spy_households.spy_return[0]
    workbook = load_workbook(tmp_path / filename, read_only=True)
    try:
        hh_rows = list(workbook["Households"].values)
        ind_rows = list(workbook["Individuals"].values)
    finally:
        workbook.close()

    hh_suffix = "_h_c" if with_postfix else ""
    ind_suffix = "_i_c" if with_postfix else ""
    assert hh_rows == [("household_id", f"primary_collector_id{hh_suffix}"), (1, hh_data["primary_collector_id"])]
    assert ind_rows[0] == ("individual_id", "household_id", f"relationship{ind_suffix}")
    assert [row[0] for row in ind_rows[1:]] == [1, 2]
    assert [row[0] for row in ind_rows[1:] if row[2] == rdi.RELATIONSHIP_HEAD] == [hh_data["head_of_household_id"]]
    assert hh_data["size"] == 2


def test_generate_defaults_min(mocker: MockerFixture) -> None:
    """generate(None) builds default config and runs the pipeline."""
    mocker.patch.object(rdi.GenerationMode, "get_sheets", return_value=[(rdi.PEOPLE_SPEC, [{"index_id": 1}])])
    w = mocker.patch.object(rdi, "write_excel")
    out = rdi.generate()  # config=None path
    assert re.fullmatch(r"rdi_afghanistan_pp20_en_\d{14}\.xlsx", out)
    rdi.GenerationMode.get_sheets.assert_called_once()
    w.assert_called_once()


@pytest.mark.parametrize("generate_images", [True, False])
def test_generate_loads_disk_images_only_when_enabled(mocker: MockerFixture, generate_images: bool) -> None:
    cfg = rdi.GeneratorConfig(image_dir="/tmp/images", filename="x.xlsx", generate_images=generate_images)
    load_images = mocker.patch.object(rdi, "_load_disk_images", return_value=(Path("/tmp/images/a.png"),))
    mocker.patch.object(rdi.GenerationMode, "get_sheets", return_value=[(rdi.PEOPLE_SPEC, [{"index_id": 1}])])
    w = mocker.patch.object(rdi, "write_excel")

    out = rdi.generate(cfg)

    assert out == "x.xlsx"
    if generate_images:
        load_images.assert_called_once_with("/tmp/images")
    else:
        load_images.assert_not_called()
    w.assert_called_once()
