import pytest

from country_workspace.workspaces.admin.forms import BaseImportForm
from testutils.factories import CountryProgramFactory, TransformerFactory
from testutils.factories.program import BeneficiaryGroupFactory

pytestmark = pytest.mark.django_db


def test_base_import_form_includes_transformers_when_program_provided() -> None:
    program = CountryProgramFactory(is_social_worker_program=False)
    t1 = TransformerFactory(office=program.country_office)
    t2 = TransformerFactory(office=program.country_office)

    form = BaseImportForm(program=program)

    assert "household_transformer" in form.fields
    assert "individual_transformer" in form.fields

    ht_qs = form.fields["household_transformer"].queryset
    it_qs = form.fields["individual_transformer"].queryset

    assert list(ht_qs.order_by("id")) == [t1, t2]
    assert list(it_qs.order_by("id")) == [t1, t2]


@pytest.mark.parametrize("has_group", [True, False], ids=["with_group", "without_group"])
def test_base_import_form_hides_household_fields_for_people_program(
    household_checker, individual_checker, has_group: bool
) -> None:
    program = CountryProgramFactory(
        is_social_worker_program=True,
        beneficiary_group=BeneficiaryGroupFactory() if has_group else None,
        household_checker=household_checker,
        individual_checker=individual_checker,
    )
    TransformerFactory(office=program.country_office)

    form = BaseImportForm(program=program)

    assert "household_mapping" not in form.fields
    assert "household_transformer" not in form.fields
    assert "individual_mapping" in form.fields
    assert "individual_transformer" in form.fields


def test_base_import_form_pops_individual_mapping_when_no_individual_checker(household_checker) -> None:
    program = CountryProgramFactory(
        is_social_worker_program=True,
        household_checker=household_checker,
        individual_checker=None,
    )
    TransformerFactory(office=program.country_office)

    form = BaseImportForm(program=program)

    assert "household_mapping" not in form.fields
    assert "household_transformer" not in form.fields
    assert "individual_mapping" not in form.fields
    assert "individual_transformer" in form.fields


def test_base_import_form_pops_both_transformers_when_no_program() -> None:
    """When no program is passed, both transformer fields are removed."""
    form = BaseImportForm(program=None)

    assert "household_transformer" not in form.fields
    assert "individual_transformer" not in form.fields
