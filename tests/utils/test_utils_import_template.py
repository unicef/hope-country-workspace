from collections.abc import Callable
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from django import forms
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet
from pytest_mock import MockerFixture

from country_workspace.datasources.rdi.config import Config, SheetName
from country_workspace.datasources.rdi.processors import read_sheets
from country_workspace.models import BeneficiaryGroup, Program
from country_workspace.utils import import_template as tpl
from country_workspace.utils.flex_fields import CustomMultipleChoiceField
from country_workspace.workspaces.admin.forms import ImportFileForm

Checker = SimpleNamespace
Factory = Callable[..., Checker]


def _bare_checker(id_field: str) -> Checker:
    form_class = type("BareForm", (forms.Form,), {id_field: forms.CharField()})
    return SimpleNamespace(get_form_class=lambda: form_class)


# fill the other sheet of a master/detail programme, which cannot be exported with a single checker
BARE_HOUSEHOLD = _bare_checker("household_id")
BARE_INDIVIDUAL = _bare_checker("individual_id")


@pytest.fixture
def checker() -> Factory:
    def _make(**fields: forms.Field) -> Checker:
        form_class = type("StubForm", (forms.Form,), dict(fields))
        return SimpleNamespace(get_form_class=lambda: form_class)

    return _make


@pytest.fixture
def program(mocker: MockerFixture) -> Callable[..., Any]:
    def _make(
        *,
        master_detail: bool,
        household: Checker | None,
        individual: Checker | None,
        has_beneficiary_group: bool = True,
    ) -> Any:
        return mocker.Mock(
            spec=Program,
            is_social_worker_program=not master_detail,
            beneficiary_group=BeneficiaryGroup() if has_beneficiary_group else None,
            household_checker=household,
            individual_checker=individual,
            country_office=None,
            household_columns="",
            individual_columns="",
            hh_alien_columns_to_ignore="",
            ind_alien_columns_to_ignore="",
            alien_validation_enabled=False,
        )

    return _make


@pytest.fixture
def household_checker(checker: Factory) -> Checker:
    return checker(
        household_id=forms.CharField(),
        size=forms.IntegerField(min_value=1, max_value=50),
        head_of_household_id=forms.IntegerField(required=False),
        consent=forms.BooleanField(required=False),
        children_count=forms.IntegerField(required=False),
    )


@pytest.fixture
def individual_checker(checker: Factory) -> Checker:
    return checker(
        individual_id=forms.CharField(),
        household_id=forms.CharField(),
        full_name=forms.CharField(label="Full name", help_text="As written on the ID"),
        birth_date=forms.DateField(),
        gender=forms.ChoiceField(choices=[("MALE", "Male"), ("FEMALE", "Female")]),
        flags=forms.MultipleChoiceField(choices=[("A", "a"), ("B", "b")], required=False),
        weight=forms.DecimalField(required=False),
        phone_no=forms.CharField(required=False),
    )


def build(program: Any) -> Workbook:
    return load_workbook(tpl.build_import_template(program))


def headers(sheet: Worksheet) -> list[str]:
    return [cell.value for cell in sheet[1]]


def validations(sheet: Worksheet) -> dict[str, Any]:
    return {str(dv.sqref)[0]: dv for dv in sheet.data_validations.dataValidation}


@pytest.mark.parametrize(
    ("master_detail", "has_beneficiary_group", "household", "individual", "expected"),
    [
        (True, True, True, True, [SheetName.HOUSEHOLDS, SheetName.INDIVIDUALS]),
        (True, True, True, False, []),
        (True, True, False, True, []),
        (True, True, False, False, []),
        (False, True, True, True, [SheetName.PEOPLE]),
        (False, True, True, False, []),
        (True, False, True, True, [SheetName.HOUSEHOLDS, SheetName.INDIVIDUALS]),
        (False, False, True, True, [SheetName.PEOPLE]),
    ],
    ids=[
        "md-both",
        "md-household-only",
        "md-individual-only",
        "md-none",
        "people",
        "people-no-individual",
        "md-no-group",
        "people-no-group",
    ],
)
def test_sheets_follow_the_selected_data_checkers(
    program: Callable[..., Any],
    household_checker: Checker,
    individual_checker: Checker,
    master_detail: bool,
    has_beneficiary_group: bool,
    household: bool,
    individual: bool,
    expected: list[SheetName],
) -> None:
    prog = program(
        master_detail=master_detail,
        has_beneficiary_group=has_beneficiary_group,
        household=household_checker if household else None,
        individual=individual_checker if individual else None,
    )

    assert [plan.name for plan in tpl.get_sheet_plans(prog)] == expected


@pytest.mark.parametrize("with_household", [True, False], ids=["household-only", "none"])
def test_master_detail_needs_both_data_checkers(
    program: Callable[..., Any], household_checker: Checker, with_household: bool
) -> None:
    prog = program(master_detail=True, household=household_checker if with_household else None, individual=None)

    with pytest.raises(tpl.NoDataCheckerError, match="missing a data checker"):
        tpl.build_import_template(prog)


def test_master_detail_has_two_data_pages_and_a_choices_legend(
    program: Callable[..., Any], household_checker: Checker, individual_checker: Checker
) -> None:
    wb = build(program(master_detail=True, household=household_checker, individual=individual_checker))

    assert [(ws.title, ws.sheet_state) for ws in wb.worksheets] == [
        ("Households", "visible"),
        ("Individuals", "visible"),
        ("Choices", "visible"),
    ]


def test_people_only_has_one_data_page_with_prefixed_columns(
    program: Callable[..., Any], individual_checker: Checker
) -> None:
    wb = build(program(master_detail=False, household=None, individual=individual_checker))

    assert [ws.title for ws in wb.worksheets if ws.title != "Choices"] == ["People"]
    assert headers(wb["People"]) == [
        "pp_index_id",
        "pp_individual_id",
        "pp_household_id",
        "pp_full_name",
        "pp_birth_date",
        "pp_gender",
        "pp_flags",
        "pp_weight",
        "pp_phone_no",
    ]


def test_no_choices_sheet_without_choice_fields(program: Callable[..., Any], household_checker: Checker) -> None:
    wb = build(program(master_detail=True, household=household_checker, individual=BARE_INDIVIDUAL))

    assert wb.sheetnames == ["Households", "Individuals"]


def test_identifiers_come_first_and_are_not_duplicated(
    program: Callable[..., Any], household_checker: Checker, individual_checker: Checker
) -> None:
    wb = build(program(master_detail=True, household=household_checker, individual=individual_checker))

    assert headers(wb["Households"]) == [
        "household_id",
        "size",
        "head_of_household_id",
        "consent",
        "children_count",
    ]
    assert headers(wb["Individuals"])[:3] == ["individual_id", "household_id", "full_name"]
    assert headers(wb["Individuals"]).count("household_id") == 1


def test_header_notes_describe_the_field(
    program: Callable[..., Any], household_checker: Checker, individual_checker: Checker
) -> None:
    wb = build(program(master_detail=True, household=household_checker, individual=individual_checker))
    sheet = wb["Individuals"]

    note = sheet["C1"].comment.text
    assert "Full name" in note
    assert "As written on the ID" in note
    assert "0 for an individual without a household" in sheet["B1"].comment.text


def test_head_of_household_points_at_the_individuals_sheet(
    program: Callable[..., Any], household_checker: Checker
) -> None:
    sheet = build(program(master_detail=True, household=household_checker, individual=BARE_INDIVIDUAL))["Households"]

    assert "Individuals" in sheet["C1"].comment.text


def test_constraints_match_field_types(
    program: Callable[..., Any], household_checker: Checker, individual_checker: Checker
) -> None:
    wb = build(program(master_detail=True, household=household_checker, individual=individual_checker))

    hh = validations(wb["Households"])
    assert (hh["B"].type, hh["B"].operator, hh["B"].formula1, hh["B"].formula2) == ("whole", None, "1", "50")
    assert hh["E"].type == "whole"  # no bounds on the field, still has to be a number
    assert hh["D"].type == "list"
    assert set(hh["D"].formula1.strip('"').split(",")) == {"True", "False"}

    ind = validations(wb["Individuals"])
    assert ind["D"].type == "date"
    assert ind["G"].type == "decimal"


def test_single_choice_is_a_dropdown_and_multiple_choice_is_not(
    program: Callable[..., Any], individual_checker: Checker
) -> None:
    wb = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individual_checker))

    ind = validations(wb["Individuals"])
    assert ind["E"].type == "list"
    assert ind["E"].formula1 == "choices_0"
    assert "F" not in ind
    assert [c.value for c in wb["Choices"]["A"]][1:3] == ["MALE", "FEMALE"]
    assert "A, B" in wb["Individuals"]["F1"].comment.text
    assert "Choices sheet" in wb["Individuals"]["F1"].comment.text


def test_comma_separated_values_are_only_suggested_where_the_field_parses_them(
    program: Callable[..., Any], checker: Factory
) -> None:
    choices = [("A", "a"), ("B", "b")]
    individuals = checker(
        plain=forms.MultipleChoiceField(choices=choices),
        parsing=CustomMultipleChoiceField(choices=choices),
    )

    sheet = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individuals))["Individuals"]

    assert "separated by a comma" not in sheet["C1"].comment.text
    assert "separated by a comma" in sheet["D1"].comment.text


def test_pictures_are_to_be_placed_over_the_cell(program: Callable[..., Any], checker: Factory) -> None:
    individuals = checker(photo=forms.ImageField(required=False))

    sheet = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individuals))["Individuals"]

    assert "over the cell" in sheet["C1"].comment.text


def test_long_choice_lists_are_stored_on_the_choices_sheet(program: Callable[..., Any], checker: Factory) -> None:
    choices = [(f"AF{i:04d}", f"AF{i:04d} - A rather long area name {i}") for i in range(500)]
    individuals = checker(admin1=forms.ChoiceField(choices=[("", "None"), *choices]))

    wb = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individuals))

    dv = validations(wb["Individuals"])["C"]
    assert dv.formula1 == "choices_0"
    assert wb.defined_names["choices_0"].attr_text == "Choices!$A$2:$A$501"
    assert wb["Choices"].max_row == len(choices) + 1
    assert wb["Choices"]["A2"].value == "AF0000"
    assert wb["Choices"]["B2"].value == "AF0000 - A rather long area name 0"


def test_option_groups_are_flattened(program: Callable[..., Any], checker: Factory) -> None:
    individuals = checker(
        kind=forms.ChoiceField(choices=[("Group", [("A", "a"), ("B", "b")]), ("C", "c")]),
    )

    wb = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individuals))

    assert [c.value for c in wb["Choices"]["A"]][1:] == ["A", "B", "C"]


def test_text_columns_are_formatted_as_text(program: Callable[..., Any], individual_checker: Checker) -> None:
    sheet = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individual_checker))["Individuals"]

    assert sheet.column_dimensions["H"].number_format == "@"
    assert sheet.column_dimensions["A"].number_format == "General"


def test_header_is_frozen_and_required_columns_are_highlighted(
    program: Callable[..., Any], individual_checker: Checker
) -> None:
    sheet = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individual_checker))["Individuals"]

    assert sheet.freeze_panes == "A2"
    assert sheet["C1"].fill.fgColor.rgb != sheet["H1"].fill.fgColor.rgb


def test_references_to_other_sheets_accept_any_identifier(
    program: Callable[..., Any], household_checker: Checker
) -> None:
    sheet = build(program(master_detail=True, household=household_checker, individual=BARE_INDIVIDUAL))["Households"]

    assert "C" not in validations(sheet)  # head_of_household_id is an integer field, but ids may be text
    assert sheet.column_dimensions["C"].number_format == "General"


def test_header_text_is_never_interpreted_as_a_formula(program: Callable[..., Any], checker: Factory) -> None:
    individuals = checker(**{"=SUM(A1)": forms.CharField(required=False)})

    sheet = build(program(master_detail=True, household=BARE_HOUSEHOLD, individual=individuals))["Individuals"]

    assert sheet["C1"].value == "=SUM(A1)"
    assert sheet["C1"].data_type == "s"


@pytest.mark.parametrize("master_detail", [True, False], ids=["master_detail", "people"])
def test_default_import_form_values_match_the_template(program: Callable[..., Any], master_detail: bool) -> None:
    form = ImportFileForm(program=program(master_detail=master_detail, household=None, individual=None))

    assert form.fields["beneficiary_id_column"].initial == (
        tpl.INDIVIDUAL_ID_COLUMN if master_detail else tpl.PEOPLE_ID_COLUMN
    )
    if master_detail:
        assert form.fields["household_id_column"].initial == tpl.HOUSEHOLD_ID_COLUMN
        assert form.fields["household_label"].initial == tpl.HOUSEHOLD_ID_COLUMN
    else:
        assert form.fields["people_prefix"].initial == tpl.PEOPLE_PREFIX
    assert form.fields["first_line"].initial == 2


def test_filled_master_detail_template_is_read_by_the_importer(
    program: Callable[..., Any], household_checker: Checker, individual_checker: Checker, tmp_path: Any
) -> None:
    template = tpl.build_import_template(
        program(master_detail=True, household=household_checker, individual=individual_checker)
    )
    wb = load_workbook(template)
    wb["Households"].append([1, 3, 1, True])
    wb["Individuals"].append([1, 1, "John Doe", None, "MALE"])
    path = tmp_path / "filled.xlsx"
    wb.save(path)
    config: Config = {
        "master_detail": True,
        "household_id_column": tpl.HOUSEHOLD_ID_COLUMN,
        "beneficiary_id_column": tpl.INDIVIDUAL_ID_COLUMN,
        "first_line": 2,
        "batch_name": "b",
    }

    households, individuals = (list(s) for s in read_sheets(config, str(path), "Households", "Individuals"))

    assert households == [
        {"household_id": 1, "size": 3, "head_of_household_id": 1, "consent": True, "children_count": None}
    ]
    assert [i["full_name"] for i in individuals] == ["John Doe"]
    assert individuals[0]["household_id"] == households[0]["household_id"]


def test_configured_column_order_is_ignored_without_selected_program() -> None:
    from country_workspace.state import state
    from country_workspace.utils.import_template.columns import _configured_columns_order
    from country_workspace.utils.import_template.layout import HOUSEHOLDS, SheetPlan

    with state.set(program=None):
        assert _configured_columns_order(SheetPlan(HOUSEHOLDS, None)) == []


def test_configured_column_order_is_ignored_for_unknown_checker() -> None:
    from country_workspace.state import state
    from country_workspace.utils.import_template.columns import _configured_columns_order
    from country_workspace.utils.import_template.layout import HOUSEHOLDS, SheetPlan

    spec = HOUSEHOLDS._replace(checker_attr="people_checker")
    with state.set(program=SimpleNamespace(household_columns="size")):
        assert _configured_columns_order(SheetPlan(spec, None)) == []


def test_filled_people_template_is_read_by_the_importer(
    program: Callable[..., Any], individual_checker: Checker, tmp_path: Any
) -> None:
    template = tpl.build_import_template(program(master_detail=False, household=None, individual=individual_checker))
    wb = load_workbook(BytesIO(template.getvalue()))
    wb["People"].append([1, "p-1", None, "Jane Doe"])
    path = tmp_path / "people.xlsx"
    wb.save(path)
    config: Config = {
        "master_detail": False,
        "beneficiary_id_column": tpl.PEOPLE_ID_COLUMN,
        "people_prefix": tpl.PEOPLE_PREFIX,
        "first_line": 2,
        "batch_name": "b",
    }

    (people,) = (list(s) for s in read_sheets(config, str(path), "People"))

    assert people[0]["pp_index_id"] == 1
    assert people[0]["pp_full_name"] == "Jane Doe"
