import json
from copy import deepcopy

import pytest
from constance.test import override_config
from django.core.exceptions import ValidationError
from strategy_field.utils import fqn
from testutils.factories import CountryProgramFactory, DataCheckerFactory

from country_workspace.contrib.hope import constants
from country_workspace.contrib.hope.validators import FullHouseholdValidator
from country_workspace.models.program import BeneficiaryScope
from country_workspace.validators.registry import NoopValidator
from country_workspace.workspaces.admin.program.wizard.draft import new_draft
from country_workspace.workspaces.admin.program.wizard.forms import ProgramSettingsForm
from country_workspace.workspaces.admin.program.wizard.save import prepare_review, save_configuration

pytestmark = pytest.mark.django_db
HH = BeneficiaryScope.HOUSEHOLD
IND = BeneficiaryScope.INDIVIDUAL


def _initial(program, draft):
    form = ProgramSettingsForm(program=program, draft=draft)
    return {field.name: field.value() for field in form}


@pytest.mark.parametrize("social", [False, True])
def test_unassigned_settings_reach_save_only_after_review(social):
    household = DataCheckerFactory(name=constants.HOUSEHOLD_CHECKER_NAME)
    individual = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    people = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME)
    program = CountryProgramFactory(
        is_social_worker_program=social, beneficiary_validator=None, household_checker=None, individual_checker=None
    )
    draft = new_draft()
    data = _initial(program, draft)
    assert ("household_checker" in data) is not social
    assert ("beneficiary_validator" in data) is not social
    form = ProgramSettingsForm(data, program=program, draft=draft)
    assert form.is_valid(), form.errors
    assert not form.checker_fields
    assert form.draft["settings"] == ({} if social else {"beneficiary_validator": fqn(FullHouseholdValidator)})
    assert not form.draft["beneficiaries"]

    draft = json.loads(json.dumps(form.draft))
    changes = prepare_review(program, draft)
    assert changes.beneficiaries[IND].checker == (people if social else individual)
    if not social:
        assert changes.beneficiaries[HH].checker == household
    program.refresh_from_db()
    assert program.individual_checker_id is None
    assert program.household_checker_id is None
    assert program.beneficiary_validator is None
    save_configuration(program, draft, draft["review"]["id"], can_change=lambda p: p.pk == program.pk)
    program.refresh_from_db()
    assert program.individual_checker.name == f"{program.unicef_id} {'People' if social else 'Individual'}"
    if social:
        assert program.beneficiary_validator is None
        assert program.household_checker is None
    else:
        assert isinstance(program.beneficiary_validator, FullHouseholdValidator)
        assert program.household_checker.name == f"{program.unicef_id} Household"


def test_current_settings_and_reverting_changes():
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    program = CountryProgramFactory(individual_checker=standard)
    draft = new_draft()
    form = ProgramSettingsForm(program=program, draft=draft)
    assert form["beneficiary_validator"].value() == fqn(NoopValidator)
    assert not form.checker_fields
    assert form["individual_checker"].is_hidden

    data = _initial(program, draft)
    del data["alien_validation_enabled"]
    edited = ProgramSettingsForm(data, program=program, draft=draft)
    assert edited.is_valid(), edited.errors
    assert edited.draft["settings"] == {"alien_validation_enabled": False}
    data = _initial(program, edited.draft)
    assert data["alien_validation_enabled"] is False
    reverted = ProgramSettingsForm({**data, "alien_validation_enabled": "on"}, program=program, draft=edited.draft)
    assert reverted.is_valid(), reverted.errors
    assert not reverted.draft["settings"]


def test_switch_requires_confirmation_for_the_selected_checker_only():
    program = CountryProgramFactory()
    standard = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    draft = new_draft()
    draft["beneficiaries"] = {
        HH: {"columns": {"id": False}},
        IND: {"fields": {"email": {"required": False}}, "alien_fields": ["source"]},
    }
    data = _initial(program, draft)
    assert data["individual_checker"] == program.individual_checker_id
    before = deepcopy(draft)
    data["individual_checker"] = str(standard.pk)
    form = ProgramSettingsForm(data, program=program, draft=draft)
    assert list(form.fields["individual_checker"].choices) == [
        (program.individual_checker_id, program.individual_checker.name),
        (standard.pk, f"{standard.name} (default)"),
    ]
    assert not form.is_valid()
    assert form.confirmations.keys() == {"individual_checker"}
    assert form.confirmations["individual_checker"]["categories"] == ["Fields"]
    assert draft == before

    data["confirm_individual_checker"] = form.confirmations["individual_checker"]["value"]
    confirmed = ProgramSettingsForm(data, program=program, draft=draft)
    assert confirmed.is_valid(), confirmed.errors
    assert confirmed.draft["beneficiaries"] == {
        HH: before["beneficiaries"][HH],
        IND: {"checker_id": standard.pk, "alien_fields": ["source"]},
    }
    assert _initial(program, confirmed.draft)["individual_checker"] == standard.pk


def test_deleted_default_keeps_current_but_invalidates_an_explicit_switch():
    program = CountryProgramFactory()
    current = program.individual_checker
    DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME)
    default = DataCheckerFactory()
    with override_config(DEFAULT_INDIVIDUAL_DATACHECKER_PK=default.pk):
        draft = new_draft()
        data = _initial(program, draft)
        assert data["individual_checker"] == current.pk
        data["individual_checker"] = str(default.pk)
        form = ProgramSettingsForm(data, program=program, draft=draft)
        assert form.is_valid(), form.errors
        default.delete()

        fresh = ProgramSettingsForm(program=program, draft=new_draft())
        assert list(fresh.fields["individual_checker"].choices) == [(current.pk, current.name)]
        with pytest.raises(ValidationError, match="No available DataChecker"):
            prepare_review(program, form.draft)


def test_reject_foreign_checker_and_stale_submissions():
    program = CountryProgramFactory()
    draft = new_draft()
    data = _initial(program, draft)
    foreign = ProgramSettingsForm({**data, "individual_checker": DataCheckerFactory().pk}, program=program, draft=draft)
    assert foreign.has_error("individual_checker", "invalid_choice")
    stale = ProgramSettingsForm({**data, "version": "old"}, program=program, draft=draft)
    assert stale.has_error("__all__", "stale_form")
