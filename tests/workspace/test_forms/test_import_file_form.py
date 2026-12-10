import pytest

from country_workspace.models import Program
from country_workspace.workspaces.admin.forms import ImportFileForm
from testutils.factories import ProgramFactory
from testutils.factories.program import BeneficiaryGroupFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(
    params=[(False, True), (True, True), (False, False), (True, False), None],
    ids=["master_detail", "people_only", "master_detail_no_group", "people_only_no_group", "no_program"],
)
def program(request: pytest.FixtureRequest) -> Program | None:
    if request.param is None:
        return None
    is_social_worker_program, has_group = request.param
    return ProgramFactory(
        is_social_worker_program=is_social_worker_program,
        beneficiary_group=BeneficiaryGroupFactory() if has_group else None,
        household_checker=None,
        individual_checker=None,
    )


def test_import_file_form_init(program: Program | None) -> None:
    form = ImportFileForm(program=program)
    beneficiary_field = form.fields["beneficiary_id_column"]

    if program is None:
        assert "household_id_column" in form.fields
        assert "household_label" in form.fields
        assert "people_prefix" in form.fields
        assert "beneficiary_id_column" in form.fields

    elif not program.is_social_worker_program:
        assert "household_id_column" in form.fields
        assert "household_label" in form.fields

        assert "people_prefix" not in form.fields

        assert "individual record" in beneficiary_field.help_text
        assert beneficiary_field.label == "Individual id column"
        assert beneficiary_field.initial == "individual_id"

    else:
        assert "household_id_column" not in form.fields
        assert "household_label" not in form.fields

        assert "people_prefix" in form.fields

        assert "people record" in beneficiary_field.help_text
        assert beneficiary_field.label == "People id column"
        assert beneficiary_field.initial == "pp_index_id"
