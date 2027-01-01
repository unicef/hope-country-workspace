import pytest
from django.test import RequestFactory
from django.urls import reverse
from django_webtest import DjangoTestApp
from django_webtest.pytest_plugin import MixinWithInstanceVariables
from flags.state import enable_flag
from hope_flex_fields.models import DataChecker
from pytest_mock import MockerFixture
from strategy_field.utils import fqn

from country_workspace.models import AsyncJob, Office, RdpOperation
from country_workspace.rdp import create_rdp_core
from country_workspace.rdp.types import ThresholdType
from country_workspace.state import state
from country_workspace.workspaces.models import CountryHousehold, CountryIndividual, CountryProgram
from country_workspace.workspaces.options import WorkspaceModelAdmin
from country_workspace.workspaces.sites import workspace
from testutils.utils import select_office


pytestmark = [pytest.mark.admin, pytest.mark.smoke, pytest.mark.django_db]


@pytest.fixture
def office() -> Office:
    from testutils.factories import OfficeFactory

    office = OfficeFactory()
    state.tenant = office
    return office


@pytest.fixture(params=[True, False], ids=["master_detail", "people"])
def program(
    request: pytest.FixtureRequest,
    office: Office,
    force_migrated_records: None,
    household_checker: DataChecker,
    individual_checker: DataChecker,
) -> CountryProgram:
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        country_office=office,
        household_checker=household_checker,
        individual_checker=individual_checker,
        household_columns="__str__\nid\nxx",
        individual_columns="__str__\nid\nxx",
        is_social_worker_program=not request.param,
    )


@pytest.fixture
def beneficiary(program: CountryProgram) -> CountryHousehold | CountryIndividual:
    from testutils.factories import CountryHouseholdFactory, CountryIndividualFactory

    if program.is_social_worker_program:
        beneficiary = CountryIndividualFactory(
            household=None, batch__program=program, batch__country_office=program.country_office
        )
    else:
        beneficiary = CountryHouseholdFactory(batch__program=program, batch__country_office=program.country_office)
    beneficiary.rdp.clear()
    return beneficiary


@pytest.fixture
def app(django_app_factory: MixinWithInstanceVariables) -> DjangoTestApp:
    from testutils.factories import SuperUserFactory

    app = django_app_factory(csrf_checks=False)
    app._user = SuperUserFactory(username="superuser")
    app.set_user(app._user)
    return app


@pytest.fixture
def queue(mocker: MockerFixture):
    return mocker.patch.object(AsyncJob, "queue", autospec=True, return_value=None)


def create_rdp_job(
    app: DjangoTestApp,
    program: CountryProgram,
    beneficiary: CountryHousehold | CountryIndividual,
    *,
    ocr_enabled: bool,
    fields: dict[str, str] | None = None,
) -> AsyncJob:
    model_name = "countryhousehold" if not program.is_social_worker_program else "countryindividual"
    url = reverse(f"workspace:workspaces_{model_name}_changelist")

    with select_office(app, program.country_office, program):
        form = app.get(url).forms["changelist-form"]
        form.set("_selected_action", [str(beneficiary.pk)])
        form["action"].select("create_rdp")

        create_form = form.submit().forms["create-rdp-form"]
        assert any(name.startswith("ocr-") for name in create_form.fields if name) is ocr_enabled
        create_form["batch_name"] = "Test Batch"
        for name, value in (fields or {}).items():
            create_form[name] = value
        response = create_form.submit("_create")

    assert response.status_code == 302
    return program.jobs.latest("pk")


@pytest.mark.parametrize("has_beneficiary_group", [True, False])
def test_create_rdp_action_visibility(
    program: CountryProgram, rf: RequestFactory, mocker: MockerFixture, has_beneficiary_group: bool
) -> None:
    if not has_beneficiary_group:
        program.beneficiary_group = None
    mocker.patch.object(
        WorkspaceModelAdmin, "get_actions", side_effect=lambda request: {"create_rdp": mocker.sentinel.action}
    )

    expected_model = CountryIndividual if program.is_social_worker_program else CountryHousehold
    with state.set(program=program):
        for model in (CountryHousehold, CountryIndividual):
            actions = workspace.get_model_admin(model).get_actions(rf.get("/"))
            assert ("create_rdp" in actions) is (has_beneficiary_group and model is expected_model)


@pytest.mark.parametrize("ocr_enabled", [False, True])
def test_create_rdp_action(
    app: DjangoTestApp,
    program: CountryProgram,
    beneficiary: CountryHousehold | CountryIndividual,
    queue,
    ocr_enabled: bool,
) -> None:
    if ocr_enabled:
        enable_flag("OCR")

    job = create_rdp_job(app, program, beneficiary, ocr_enabled=ocr_enabled)

    queue.assert_called_once()
    assert queue.call_args.args[0].pk == job.pk
    assert job.type == AsyncJob.JobType.TASK
    assert job.action == fqn(create_rdp_core)
    assert job.config == {
        "pks": [beneficiary.pk],
        "master_detail": not program.is_social_worker_program,
        "batch_name": "Test Batch",
        "country_office_id": program.country_office.id,
        "program_id": program.id,
        "pushed_by_id": app._user.id,
        "operations": [
            {
                "operation_type": RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION,
                "config": {
                    "threshold_type": ThresholdType.COUNT,
                    "threshold_value": "0",
                },
            },
            *(
                [
                    {
                        "operation_type": RdpOperation.Type.OCR,
                        "config": {
                            "threshold_type": ThresholdType.COUNT,
                            "threshold_value": "0",
                        },
                    }
                ]
                if ocr_enabled
                else []
            ),
        ],
    }


@pytest.mark.parametrize("ocr_enabled", [False, True])
def test_create_rdp_action_with_biometric_deduplication(
    app: DjangoTestApp,
    program: CountryProgram,
    beneficiary: CountryHousehold | CountryIndividual,
    queue,
    ocr_enabled: bool,
) -> None:
    if ocr_enabled:
        enable_flag("OCR")
    program.biometric_deduplication_enabled = True
    program.save(update_fields=["biometric_deduplication_enabled"])

    job = create_rdp_job(
        app,
        program,
        beneficiary,
        ocr_enabled=ocr_enabled,
        fields={
            "biometric_deduplication-threshold_type": ThresholdType.COUNT,
            "biometric_deduplication-threshold_value": "1",
        },
    )

    expected_operations = [
        {
            "operation_type": RdpOperation.Type.BIOMETRIC_DEDUPLICATION,
            "config": {
                "threshold_type": ThresholdType.COUNT,
                "threshold_value": "1",
            },
        },
        {
            "operation_type": RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION,
            "config": {
                "threshold_type": ThresholdType.COUNT,
                "threshold_value": "0",
            },
        },
    ]
    if ocr_enabled:
        expected_operations.append(
            {
                "operation_type": RdpOperation.Type.OCR,
                "config": {
                    "threshold_type": ThresholdType.COUNT,
                    "threshold_value": "0",
                },
            }
        )
    assert job.config["operations"] == expected_operations


def test_create_rdp_action_rejects_invalid_biometric_config(
    app: DjangoTestApp,
    program: CountryProgram,
    beneficiary: CountryHousehold | CountryIndividual,
    queue,
) -> None:
    program.biometric_deduplication_enabled = True
    program.save(update_fields=["biometric_deduplication_enabled"])

    model_name = "countryhousehold" if not program.is_social_worker_program else "countryindividual"
    url = reverse(f"workspace:workspaces_{model_name}_changelist")

    with select_office(app, program.country_office, program):
        form = app.get(url).forms["changelist-form"]
        form.set("_selected_action", [str(beneficiary.pk)])
        form["action"].select("create_rdp")

        create_form = form.submit().forms["create-rdp-form"]
        create_form["batch_name"] = "Test Batch"
        create_form["biometric_deduplication-threshold_type"] = ThresholdType.COUNT
        create_form["biometric_deduplication-threshold_value"] = "1.5"

        response = create_form.submit("_create")

    assert response.status_code == 200
    assert program.jobs.count() == 0
    queue.assert_not_called()
