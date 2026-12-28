from collections.abc import Callable, Iterable, Iterator
from typing import Any, NamedTuple, Final

import json
from random import Random
from datetime import date, datetime, UTC
from io import BytesIO
from enum import StrEnum
from PIL import Image
from functools import partial
from itertools import cycle
from pathlib import Path

from django.core.files.storage import default_storage
from django.forms import BooleanField, Field
from django.utils.choices import flatten_choices

from hope_flex_fields.models import DataChecker
from hope_flex_fields.forms import FlexForm

from faker import Faker
from xlsxwriter import Workbook
from xlsxwriter.format import Format
from country_workspace.contrib.hope.constants import (
    ACCOUNT_FIELDSET_NAME,
    DOCUMENT_FIELDSET_NAME,
    HOUSEHOLD_CHECKER_NAME,
    INDIVIDUAL_CHECKER_NAME,
    PEOPLE_CHECKER_NAME,
)
from country_workspace.state import state
from country_workspace.models import Office
from country_workspace.models.household import RELATIONSHIP_FIELDNAME, RELATIONSHIP_HEAD, RELATIONSHIP_NON_BENEFICIARY
from xlsxwriter.worksheet import Worksheet
from xlsxwriter.utility import xl_rowcol_to_cell


type FieldGen = Callable[[Faker, Random], Any]
type FieldsetMap = tuple[str, dict[str, str]]
type FieldWriter = Callable[..., Any]
type Row = dict[str, Any]
type DataGenerator = Callable[..., list[Row]]


class GenerationMode(StrEnum):
    HH_IND = "households and individuals"
    PEOPLE = "people"

    def get_sheets(
        self, config: "GeneratorConfig", gen_data: Callable[[DataGenerator], DataGenerator], rng: Random
    ) -> list[tuple["SheetSpec", list[Row]]]:
        """Return list of (spec, data) tuples for this mode."""
        if self == GenerationMode.HH_IND:
            hh_form = get_form(HOUSEHOLD_CHECKER_NAME, config.office_slug)
            ind_form = get_form(INDIVIDUAL_CHECKER_NAME, config.office_slug)
            households = gen_data(generate_households_data)(hh_form)
            individuals = gen_data(generate_individuals_data)(households, ind_form)
            update_collectors(households, len(individuals), rng)
            return [(HOUSEHOLDS_SPEC, households), (INDIVIDUALS_SPEC, individuals)]
        if self == GenerationMode.PEOPLE:
            people_form = get_form(PEOPLE_CHECKER_NAME, config.office_slug)
            people = gen_data(generate_people_data)(people_form)
            return [(PEOPLE_SPEC, people)]
        raise ValueError(f"Unknown generation mode: {self}")


DISK_IMAGE_FIELDS: Final[frozenset[str]] = frozenset({"photo"})


class GeneratorConfig(NamedTuple):
    mode: GenerationMode = GenerationMode.PEOPLE
    office_slug: str = "afghanistan"
    locale: str = "en"
    hh_amount: int = 5
    inds_per_hh: tuple[int, int] = (3, 7)
    people: int = 20
    filename: str | None = None
    seed: int | None = None
    with_postfix: bool = False
    # these fields will be excluded by base name from sheet
    exclude_fields: tuple[str, ...] = ()
    image_dir: str | None = None
    generate_images: bool = True


class SheetName(StrEnum):
    HOUSEHOLDS = "Households"
    INDIVIDUALS = "Individuals"
    PEOPLE = "People"


class SheetSpec(NamedTuple):
    name: "SheetName"
    prefix: str = ""
    postfix: str = ""
    plain_fields: tuple[str, ...] = ()
    id_key: str | None = None
    parent_id_key: str | None = None
    exclude_from_export: tuple[str, ...] = ()

    def get_fields(self, row: Row) -> list[str]:
        """Extract field names from row, respecting exclude_from_export."""
        return [name for name in row if name not in self.exclude_from_export]


HOUSEHOLDS_SPEC = SheetSpec(
    name=SheetName.HOUSEHOLDS,
    postfix="_h_c",
    plain_fields=("household_id", "head_of_household_id", "primary_collector_id", "alternate_collector_id"),
    id_key="household_id",
    parent_id_key=None,
    exclude_from_export=("individuals_start", "individuals_count"),
)

INDIVIDUALS_SPEC = SheetSpec(
    name=SheetName.INDIVIDUALS,
    postfix="_i_c",
    plain_fields=("individual_id", "household_id"),
    id_key="individual_id",
    parent_id_key="household_id",
)

PEOPLE_SPEC = SheetSpec(
    name=SheetName.PEOPLE,
    prefix="pp_",
    postfix="_i_c",
    id_key="index_id",
)

SHEETS_BY_NAME: dict[SheetName, SheetSpec] = {
    HOUSEHOLDS_SPEC.name: HOUSEHOLDS_SPEC,
    INDIVIDUALS_SPEC.name: INDIVIDUALS_SPEC,
    PEOPLE_SPEC.name: PEOPLE_SPEC,
}


PROTECTED_FIELDS: Final[dict[SheetName, tuple[str | None, ...]]] = {
    SheetName.HOUSEHOLDS: (HOUSEHOLDS_SPEC.id_key,),
    SheetName.INDIVIDUALS: (INDIVIDUALS_SPEC.id_key, INDIVIDUALS_SPEC.parent_id_key),
    SheetName.PEOPLE: (PEOPLE_SPEC.id_key,),
}

KNOWN_PREFIXES: Final[tuple[str, ...]] = tuple(
    sorted((spec.prefix.lower() for spec in SHEETS_BY_NAME.values()), key=len, reverse=True)
)

KNOWN_POSTFIXES: Final[tuple[str, ...]] = tuple(
    sorted((spec.postfix.lower() for spec in SHEETS_BY_NAME.values()), key=len, reverse=True)
)

NAME_FIELD_KEYS = ("given_name", "family_name", "middle_name", "full_name")

FIELD_PATTERNS: dict[str, FieldGen] = {
    "address": lambda fake, _rng, /: fake.street_address(),
    "phone_no": lambda fake, _rng, /: _generate_phone_e164(rng=_rng),
    "phone_no_alternative": lambda fake, _rng, /: _generate_phone_e164(rng=_rng),
    "who_answers_phone": lambda fake, _rng, /: _generate_phone_e164(rng=_rng),
    "who_answers_alt_phone": lambda fake, _rng, /: _generate_phone_e164(rng=_rng),
    "payment_delivery_phone_no": lambda fake, _rng, /: _generate_phone_e164(rng=_rng),
    "birth_date": lambda fake, _rng, /: fake.date_between(start_date="-50y", end_date="-1y"),
    "estimated_birth_date": lambda _fake, rng, /: bool(rng.getrandbits(1)),
    "consent": lambda _fake, rng, /: bool(rng.getrandbits(1)),
    "photo": lambda _fake, rng, /: _generate_png_solid_square(rng=rng),
    "consent_sign": lambda _fake, rng, /: _generate_png_solid_square(rng=rng),
    "detail_id": lambda fake, _rng, /: fake.bothify("DTL-########"),
    "unhcr_id": lambda fake, _rng, /: fake.bothify("UNHCR-########"),
    "village": lambda fake, _rng, /: fake.city(),
    "zip_code": lambda fake, _rng, /: fake.postcode(),
    "name_enumerator": lambda fake, _rng, /: fake.name(),
    "disability_certificate_picture": lambda _fake, rng, /: _generate_png_solid_square(rng=rng),
    "wallet_address": lambda fake, _rng, /: fake.hexify("0x" + "^" * 40),
    "wallet_name": lambda fake, _rng, /: fake.bothify("Wallet-???##"),
    "blockchain_name": lambda fake, _rng, /: fake.cryptocurrency_name(),
    "email": lambda fake, _rng, /: fake.email(),
}

NON_NULLABLE_FIELD_PATTERNS = {"birth_date"}

FIELDSET_REQUIRED_FIELDS: Final[dict[str, tuple[str, str]]] = {
    DOCUMENT_FIELDSET_NAME: ("country", "document_number"),
    ACCOUNT_FIELDSET_NAME: ("number", "financial_institution"),
}

FIELDSET_PATTERNS: dict[str, dict[str, FieldGen]] = {
    DOCUMENT_FIELDSET_NAME: {
        "document_number": lambda fake, _rng, /: fake.bothify("DOC-########"),
        "issuance_date": lambda fake, _rng, /: fake.date_between(start_date="-15y", end_date="-1y"),
        "expiry_date": lambda fake, _rng, /: fake.date_between(start_date="today", end_date="+10y"),
        "image": lambda _fake, rng, /: _generate_png_solid_square(rng=rng),
    },
    ACCOUNT_FIELDSET_NAME: {
        "number": lambda fake, _rng, /: fake.bothify("ACC-########"),
        "data": lambda fake, rng, /: _generate_json_data(fake, rng),
    },
}


IMAGE_FIELDS: Final[frozenset[str]] = frozenset({"photo", "consent_sign", "disability_certificate_picture"})


NULLABLE_RATE: float = 0.25

MAX_XLSX_RECORDS: Final[int] = 1_048_575
MAX_XLSX_COLUMNS: Final[int] = 16_384


def _validate_config(config: GeneratorConfig) -> None:
    """Validate record counts and the individual range for the selected mode."""
    if config.mode == GenerationMode.PEOPLE:
        if config.people <= 0:
            raise ValueError("--people must be > 0")
        if config.people > MAX_XLSX_RECORDS:
            raise ValueError(f"People count exceeds the XLSX limit of {MAX_XLSX_RECORDS} records")
        return

    if config.mode != GenerationMode.HH_IND:
        raise ValueError(f"Unknown generation mode: {config.mode}")

    if config.hh_amount <= 0:
        raise ValueError("--households must be > 0")
    if config.hh_amount > MAX_XLSX_RECORDS:
        raise ValueError(f"Household count exceeds the XLSX limit of {MAX_XLSX_RECORDS} records")

    lo, hi = config.inds_per_hh
    if not 0 < lo <= hi:
        raise ValueError("--inds-min must be > 0 and <= --inds-max")
    if config.hh_amount * lo > MAX_XLSX_RECORDS:
        raise ValueError(f"Minimum total number of individuals exceeds the XLSX limit of {MAX_XLSX_RECORDS} records")


def get_form(dc_name: str, office_slug: str) -> FlexForm:
    """Instantiate a FlexForm for the given DataChecker within the Office tenant context."""
    dc = DataChecker.objects.get(name=dc_name)
    office = Office.objects.get(slug=office_slug)
    with state.set(tenant=office):
        form_class = dc.get_form_class()
    return form_class(prefix="flex_field")


def _get_fieldsets(form: FlexForm) -> list[FieldsetMap]:
    """Reuse validation maps and load connections for fieldsets without validation rules."""
    fieldsets = [
        (fs.name, mapping) for fs, mapping in getattr(form, "fieldset_specs", ()) if fs.name in FIELDSET_PATTERNS
    ]
    if checker := getattr(form, "datachecker", None):
        missing = FIELDSET_PATTERNS.keys() - {name for name, _ in fieldsets}
        members = checker.members.filter(fieldset__name__in=missing).select_related("fieldset")
        fieldsets.extend((m.fieldset.name, m.fieldset.get_prefixed_field_map(m.prefix)) for m in members)
    return fieldsets


def _field_basename(name: str) -> str:
    """Return column base name without known sheet prefix/postfix."""
    low = name.lower()
    if postfix := next((s for s in KNOWN_POSTFIXES if low.endswith(s)), ""):
        name = name[: -len(postfix)]
    if prefix := next((p for p in KNOWN_PREFIXES if low.startswith(p)), ""):
        name = name[len(prefix) :]
    return name


def _effective_exclude(field_names: Iterable[str], exclude_fields: Iterable[str], sheet: SheetName) -> list[str]:
    """Exclude fields by base name for the sheet, preserving protected IDs and order."""
    exclude = {_field_basename(n.lower()) for n in exclude_fields}
    exclude -= {n for n in PROTECTED_FIELDS.get(sheet, ()) if n}
    return [name for name in field_names if _field_basename(name.lower()) not in exclude]


def _generate_name_parts(fake: Faker) -> dict[str, str]:
    parts = fake.name().split()
    return {
        "given_name": parts[0] if parts else fake.first_name(),
        "middle_name": parts[1] if len(parts) >= 3 else "",
        "family_name": parts[-1] if len(parts) >= 2 else fake.last_name(),
        "full_name": " ".join(parts) if parts else fake.name(),
    }


def _generate_phone_e164(*, rng: Random) -> str:
    return f"+1202555{rng.randint(1000, 9999):04d}"


def _generate_json_data(fake: Faker, rng: Random) -> str | None:
    if (k := rng.randint(0, 3)) == 0:
        return None
    return json.dumps({fake.word(): fake.word() for _ in range(k)}, ensure_ascii=False)


def _generate_png_solid_square(side: int = 50, *, rng: Random) -> bytes | None:
    if rng.getrandbits(1):
        return None
    # solid RGB color rectangle (square) of the requested side
    color = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
    img = Image.new("RGB", (side, side), color)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _is_image(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.verify()
    except (OSError, ValueError):
        return False
    return True


def _load_disk_images(image_dir: str) -> tuple[Path, ...]:
    directory = Path(image_dir).expanduser()
    if not directory.is_dir():
        raise ValueError(f"Image directory does not exist: {directory}")

    images = tuple(path for path in sorted(directory.iterdir()) if path.is_file() and _is_image(path))
    if not images:
        raise ValueError(f"No readable images found in: {directory}")
    return images


def pick_from_choices(field: Field, rng: Random) -> Any:
    if not (choices := getattr(field, "choices", ())):
        return bool(rng.getrandbits(1)) if isinstance(field, BooleanField) else None

    non_empty = [value for value, _ in flatten_choices(choices) if value not in ("", None)]
    if not non_empty:
        return None

    if getattr(getattr(field, "widget", None), "allow_multiple_selected", False):
        count = rng.randint(1, min(3, len(non_empty)))
        return ", ".join(map(str, rng.sample(non_empty, count)))

    return rng.choice(non_empty)


def _fake_value(field_name: str, fake: Faker, field_patterns: dict[str, FieldGen], rng: Random) -> Any:
    base = _field_basename(field_name.lower())

    if base == "photo":
        while (value := field_patterns[base](fake, rng)) is None:
            pass
        return value

    if base in field_patterns:
        if base in NON_NULLABLE_FIELD_PATTERNS:
            return field_patterns[base](fake, rng)
        return None if rng.random() < NULLABLE_RATE else field_patterns[base](fake, rng)

    return None


def resolve_field_value(  # noqa: PLR0913
    field_name: str,
    django_field: Field,
    fake: Faker,
    rng: Random,
    image_iter: Iterator[Path] | None = None,
    fieldset_pattern: FieldGen | None = None,
) -> Any:
    if image_iter is not None and _field_basename(field_name.lower()) in DISK_IMAGE_FIELDS:
        return next(image_iter)

    if (value := pick_from_choices(django_field, rng)) is not None:
        return value
    if fieldset_pattern is not None:
        return fieldset_pattern(fake, rng)
    return _fake_value(field_name, fake, FIELD_PATTERNS, rng)


def _get_sheet_specific_handler(name: str, sheet_type: SheetName, rng: Random) -> Callable[..., Any] | None:
    """Return sheet-specific handler or None."""
    spec = SHEETS_BY_NAME[sheet_type]
    if sheet_type is SheetName.INDIVIDUALS:
        if name == spec.id_key:
            return lambda ind_id, _hh_id, **_: ind_id
        if name == spec.parent_id_key:
            return lambda _ind_id, hh_id, **_: hh_id
    elif sheet_type is SheetName.HOUSEHOLDS:
        if name in spec.plain_fields:
            return lambda **_: None
        if name.endswith("_count"):
            return lambda **_: rng.choice((None, 1, 2, 3))
    elif sheet_type is SheetName.PEOPLE:
        if name == spec.id_key:
            return lambda index, **_: index
    return None


def _prepare_sheet(  # noqa: PLR0913
    form: FlexForm,
    sheet: SheetName,
    config: GeneratorConfig,
    fake: Faker,
    rng: Random,
    image_iter: Iterator[Path] | None,
) -> tuple[dict[str, FieldWriter], list[FieldsetMap]]:
    fields = _effective_exclude(form.base_fields, config.exclude_fields, sheet)
    fields.extend(name for name in PROTECTED_FIELDS[sheet] if name and name not in fields)
    fieldsets = _get_fieldsets(form)
    patterns = {
        mapping[key]: (key, pattern)
        for kind, mapping in fieldsets
        for key, pattern in FIELDSET_PATTERNS[kind].items()
        if key in mapping
    }

    def writer_for(name: str) -> FieldWriter:
        key, pattern = patterns.get(name, (None, None))
        if not config.generate_images and (key == "image" or _field_basename(name.lower()) in IMAGE_FIELDS):
            return lambda *_, **__: None
        if handler := _get_sheet_specific_handler(name, sheet, rng):
            return handler
        if name in NAME_FIELD_KEYS:
            return lambda *_, name_parts=None, **__: name_parts.get(name, "") if name_parts else ""
        field = form.base_fields[name]
        if field is None:
            return lambda *_, **__: None
        return lambda *_, **__: resolve_field_value(name, field, fake, rng, image_iter, pattern)

    return {name: writer_for(name) for name in fields}, fieldsets


def _clear_incomplete_fieldsets(rows: list[Row], fieldsets: list[FieldsetMap]) -> list[Row]:
    """Clear optional fieldsets with missing required values."""
    if not rows:
        return rows

    for kind, mapping in fieldsets:
        required = FIELDSET_REQUIRED_FIELDS[kind]
        fields = set(required) | FIELDSET_PATTERNS[kind].keys()
        empty = {name: None for key, name in mapping.items() if key in fields and name in rows[0]}
        if not empty:
            continue
        required_names = [mapping.get(key) for key in required]
        for row in rows:
            if not all(name is not None and row.get(name) for name in required_names):
                row.update(empty)

    return rows


def generate_households_data(
    hh_form: FlexForm,
    config: GeneratorConfig,
    fake: Faker,
    rng: Random,
    image_iter: Iterator[Path] | None = None,
) -> list[Row]:
    writers, fieldsets = _prepare_sheet(hh_form, SheetName.HOUSEHOLDS, config, fake, rng, image_iter)

    households: list[Row] = []
    ind_counter = 1

    for hh_id in range(1, config.hh_amount + 1):
        individuals_count = rng.randint(*config.inds_per_hh)
        if ind_counter + individuals_count - 1 > MAX_XLSX_RECORDS:
            raise ValueError(f"Total number of individuals exceeds the XLSX limit of {MAX_XLSX_RECORDS} records")
        name_parts = _generate_name_parts(fake)
        hh_data = {name: writer(name_parts=name_parts) for name, writer in writers.items()}
        hh_data.update(
            {
                "household_id": hh_id,
                "size": individuals_count,
                "head_of_household_id": ind_counter + rng.randint(0, individuals_count - 1),
                "individuals_start": ind_counter,
                "individuals_count": individuals_count,
            }
        )
        households.append(hh_data)
        ind_counter += individuals_count

    return _clear_incomplete_fieldsets(households, fieldsets)


def generate_individuals_data(  # noqa: PLR0913
    households: list[Row],
    ind_form: FlexForm,
    config: GeneratorConfig,
    fake: Faker,
    rng: Random,
    image_iter: Iterator[Path] | None = None,
) -> list[Row]:
    individuals: list[Row] = []
    writers, fieldsets = _prepare_sheet(ind_form, SheetName.INDIVIDUALS, config, fake, rng, image_iter)
    member_relationships: list[str] = []
    if households and RELATIONSHIP_FIELDNAME in writers:
        field = ind_form.base_fields[RELATIONSHIP_FIELDNAME]
        choices = [value for value, _ in flatten_choices(getattr(field, "choices", ()))]
        if RELATIONSHIP_HEAD not in choices:
            raise ValueError("Relationship choices must include HEAD")
        member_relationships = [
            value for value in choices if value not in ("", None, RELATIONSHIP_HEAD, RELATIONSHIP_NON_BENEFICIARY)
        ]
        if not member_relationships and any(hh["individuals_count"] > 1 for hh in households):
            raise ValueError("No relationship choices for non-head household members")

    for hh_data in households:
        hh_id = hh_data["household_id"]
        start_ind = hh_data["individuals_start"]
        ind_count = hh_data["individuals_count"]

        for ind_id in range(start_ind, start_ind + ind_count):
            name_parts = _generate_name_parts(fake)
            ind_data: Row = {}
            for field_name, writer in writers.items():
                if field_name == RELATIONSHIP_FIELDNAME:
                    is_head = ind_id == hh_data["head_of_household_id"]
                    ind_data[field_name] = RELATIONSHIP_HEAD if is_head else rng.choice(member_relationships)
                else:
                    ind_data[field_name] = writer(ind_id, hh_id, name_parts=name_parts)
            individuals.append(ind_data)

    return _clear_incomplete_fieldsets(individuals, fieldsets)


def generate_people_data(
    pp_form: FlexForm,
    config: GeneratorConfig,
    fake: Faker,
    rng: Random,
    image_iter: Iterator[Path] | None = None,
) -> list[Row]:
    people: list[Row] = []
    writers, fieldsets = _prepare_sheet(pp_form, SheetName.PEOPLE, config, fake, rng, image_iter)

    for ppl_index in range(1, config.people + 1):
        name_parts = _generate_name_parts(fake)
        pp_data = {name: writer(index=ppl_index, name_parts=name_parts) for name, writer in writers.items()}
        pp_data["index_id"] = ppl_index
        people.append(pp_data)

    return _clear_incomplete_fieldsets(people, fieldsets)


def update_collectors(households: list[Row], total_individuals: int, rng: Random) -> None:
    if not total_individuals:
        return

    for hh_data in households:
        if "primary_collector_id" in hh_data:
            start = hh_data["individuals_start"]
            hh_data["primary_collector_id"] = rng.randrange(start, start + hh_data["individuals_count"])

        if "alternate_collector_id" in hh_data:
            primary = hh_data.get("primary_collector_id")
            candidate_count = total_individuals - int(primary is not None)
            if candidate_count and rng.randint(0, 1) == 1:
                alt = rng.randint(1, candidate_count)
                hh_data["alternate_collector_id"] = alt + 1 if primary is not None and alt >= primary else alt
            else:
                hh_data["alternate_collector_id"] = None


def _colname(spec: SheetSpec, field_name: str, *, with_postfix: bool = True) -> str:
    """Return the column name using the sheet postfix unless it is an id/parent id key."""
    postfix = spec.postfix if with_postfix and field_name not in {spec.id_key, spec.parent_id_key} else ""
    return f"{spec.prefix}{field_name}{postfix}"


def write_cell(ws: "Worksheet", row: int, col: int, value: Any, *, date_fmt: Format | None) -> None:
    if isinstance(value, date):
        result = ws.write_datetime(row, col, datetime(value.year, value.month, value.day, tzinfo=UTC), date_fmt)
    elif isinstance(value, Path):
        result = ws.insert_image(row, col, str(value), {"x_scale": 0.5, "y_scale": 0.5})
    elif isinstance(value, bytes | bytearray):
        result = ws.insert_image(
            row,
            col,
            f"image_{row}_{col}.png",
            {"image_data": BytesIO(value), "x_scale": 0.5, "y_scale": 0.5},
        )
    else:
        result = ws.write(row, col, value)

    if result:
        raise ValueError(f"Failed to write {ws.get_name()}!{xl_rowcol_to_cell(row, col)} (XlsxWriter error {result})")


def write_row(
    ws: "Worksheet",
    fields: list[str],
    rows: list[Row],
    *,
    cell_writer: Callable[[Worksheet, int, int, Any], None],
) -> None:
    """Write records to a worksheet by field order, starting at row index 1."""
    for r, row in enumerate(rows, start=1):
        get = row.get
        for c, name in enumerate(fields):
            cell_writer(ws, r, c, get(name))


def write_excel(
    sheets: list[tuple[SheetSpec, list[Row]]],
    filename: str,
    *,
    with_postfix: bool = True,
    exclude_fields: tuple[str, ...] = (),
) -> None:
    """Write sheets to Excel."""
    export_sheets: list[tuple[SheetSpec, list[Row], list[str]]] = []
    for spec, rows in sheets:
        if not rows:
            continue
        fields = _effective_exclude(spec.get_fields(rows[0]), exclude_fields, spec.name)
        if len(rows) > MAX_XLSX_RECORDS:
            raise ValueError(f"{spec.name} exceeds the XLSX limit of {MAX_XLSX_RECORDS} records")
        if len(fields) > MAX_XLSX_COLUMNS:
            raise ValueError(f"{spec.name} exceeds the XLSX limit of {MAX_XLSX_COLUMNS} columns")
        export_sheets.append((spec, rows, fields))

    if not export_sheets:
        raise ValueError("No data to export")

    buff = BytesIO()
    with Workbook(buff, {"use_zip64": True, "remove_timezone": True}) as wb:
        date_fmt = wb.add_format({"num_format": "yyyy-mm-dd"})
        cell_writer = partial(write_cell, date_fmt=date_fmt)

        for spec, rows, fields in export_sheets:
            ws = wb.add_worksheet(spec.name.value)
            for col, name in enumerate(fields):
                cell_writer(ws, 0, col, _colname(spec, name, with_postfix=with_postfix))
            write_row(ws, fields, rows, cell_writer=cell_writer)

    buff.seek(0)
    with default_storage.open(filename, "wb") as f:
        f.write(buff.getbuffer())


def _build_filename(cfg: GeneratorConfig) -> str:
    parts = ["rdi", cfg.office_slug]
    if cfg.mode is GenerationMode.PEOPLE:
        parts.append(f"pp{cfg.people}")
    else:
        lo, hi = cfg.inds_per_hh
        parts.append(f"hh{cfg.hh_amount}ind{lo}-{hi}")
    parts.append(cfg.locale.replace("_", ""))
    if cfg.seed is not None:
        parts.append(f"s{cfg.seed}")
    if cfg.exclude_fields:
        parts.append(f"excl{len(cfg.exclude_fields)}flds")
    if cfg.image_dir and cfg.generate_images:
        parts.append("img")
    if not cfg.generate_images:
        parts.append("noimg")
    parts.append(datetime.now(UTC).strftime("%Y%m%d%H%M%S"))
    return "_".join(parts) + ".xlsx"


def generate(config: GeneratorConfig | None = None) -> str:
    if config is None:
        config = GeneratorConfig()

    _validate_config(config)

    rng = Random(config.seed)  # noqa: S311
    fake = Faker(config.locale)
    if config.seed is not None:
        fake.seed_instance(config.seed)

    image_iter = cycle(_load_disk_images(config.image_dir)) if config.image_dir and config.generate_images else None

    def gen_data(func: DataGenerator) -> DataGenerator:
        return partial(func, config=config, fake=fake, rng=rng, image_iter=image_iter)

    sheets = config.mode.get_sheets(config, gen_data, rng)
    filename = config.filename or _build_filename(config)
    write_excel(sheets, filename, with_postfix=config.with_postfix, exclude_fields=config.exclude_fields)

    return filename
