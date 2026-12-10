from functools import partial

import pytest

from country_workspace.contrib.dedup_engine import FindingStatusCode
from country_workspace.models import Individual, Rdp, RdpOperation
from country_workspace.rdp.deduplication.biographic.repository import qs_biographic_affected_individuals
from country_workspace.rdp.deduplication.repository import operation_for_rdp, qs_affected_individuals
from country_workspace.rdp.deduplication.biometric.repository import (
    biometric_operation_for_rdp,
    qs_biometric_affected_individuals,
)
from country_workspace.rdp.deduplication.repository import qs_operations_pending_approval
from country_workspace.rdp.deduplication.types import DeduplicationLogAction

pytestmark = pytest.mark.django_db


@pytest.fixture
def affected_individuals(
    people_rdp: tuple[Rdp, list[Individual]], biometric_operation: RdpOperation
) -> list[Individual]:
    from testutils.factories import (
        BiometricRdpOperationFindingFactory,
        IndividualFactory,
        OcrRdpOperationFindingFactory,
    )

    rdp, individuals = people_rdp
    outside = IndividualFactory(household=None, batch__program=rdp.program)
    unaffected = IndividualFactory(household=None, batch__program=rdp.program, rdps=[rdp])
    finding = partial(BiometricRdpOperationFindingFactory, operation=biometric_operation)
    finding(
        individual=individuals[0],
        related_individual=individuals[1],
        finding_type=FindingStatusCode.DUPLICATE.name,
    )
    finding(
        individual=individuals[0],
        related_individual=outside,
        finding_type=FindingStatusCode.DUPLICATE.name,
    )
    finding(individual=individuals[0])
    finding(individual=individuals[2])
    finding(individual=unaffected, finding_type=FindingStatusCode.GENERIC_ERROR.name)
    BiometricRdpOperationFindingFactory(
        individual=unaffected,
        operation__rdp__program=rdp.program,
        operation__rdp__status=Rdp.PushStatus.SUCCESS,
    )
    OcrRdpOperationFindingFactory(individual=unaffected, operation__rdp=rdp)
    return individuals


def test_biometric_operation_for_rdp(biometric_operation: RdpOperation) -> None:
    assert biometric_operation_for_rdp(rdp=biometric_operation.rdp) == biometric_operation


def test_biometric_operation_for_rdp_ignores_other_types(ocr_operation: RdpOperation) -> None:
    assert biometric_operation_for_rdp(rdp=ocr_operation.rdp) is None


APPROVE_SET = DeduplicationLogAction.APPROVE_SET.value
BIOMETRIC = RdpOperation.Type.BIOMETRIC_DEDUPLICATION


def _approval_log(*results: dict) -> list[dict]:
    return [{"action": APPROVE_SET, "result": result} for result in results]


@pytest.mark.parametrize(
    ("log", "pending"),
    [
        ([], True),
        (_approval_log({"success": False, "error": "down"}), True),
        (_approval_log({"success": False, "error": "down"}, {"success": True}), False),
        (_approval_log({"success": False, "abandoned": True, "error": "gone"}), False),
        ([{"action": DeduplicationLogAction.REJECT_SET.value, "result": {"success": True}}], True),
    ],
    ids=["never_attempted", "failed", "approved_after_retry", "abandoned", "other_action"],
)
def test_operations_pending_approval(successful_rdp: Rdp, log: list[dict], pending: bool) -> None:
    from testutils.factories import BiometricRdpOperationFactory

    operation = BiometricRdpOperationFactory(rdp=successful_rdp, status=RdpOperation.Status.SUCCESS, log=log)

    assert (
        operation in qs_operations_pending_approval(program=successful_rdp.program, operation_type=BIOMETRIC)
    ) is pending


def test_operations_pending_approval_ignores_other_rdps(successful_rdp: Rdp) -> None:
    from testutils.factories import (
        BiographicRdpOperationFactory,
        BiometricRdpOperationFactory,
        OcrRdpOperationFactory,
        RdpFactory,
    )

    program = successful_rdp.program
    OcrRdpOperationFactory(rdp=successful_rdp, status=RdpOperation.Status.SUCCESS)
    BiographicRdpOperationFactory(rdp=successful_rdp, status=RdpOperation.Status.SUCCESS)
    BiometricRdpOperationFactory(rdp=RdpFactory(program=program, status=Rdp.PushStatus.PENDING))
    BiometricRdpOperationFactory(rdp=RdpFactory(program=program, status=Rdp.PushStatus.CANCELLED))
    BiometricRdpOperationFactory(rdp=RdpFactory(status=Rdp.PushStatus.SUCCESS))

    assert not qs_operations_pending_approval(program=program, operation_type=BIOMETRIC).exists()


def test_operations_pending_approval_are_ordered_by_push_date(successful_rdp: Rdp) -> None:
    from datetime import timedelta

    from testutils.factories import BiometricRdpOperationFactory, RdpFactory

    program = successful_rdp.program
    newer = BiometricRdpOperationFactory(rdp=successful_rdp)
    older_rdp = RdpFactory(program=program, status=Rdp.PushStatus.SUCCESS)
    older = BiometricRdpOperationFactory(rdp=older_rdp)
    # `push_date` is `auto_now_add`, so it can only be moved back with an update.
    Rdp.objects.filter(pk=older_rdp.pk).update(push_date=successful_rdp.push_date - timedelta(days=1))

    assert list(qs_operations_pending_approval(program=program, operation_type=BIOMETRIC)) == [older, newer]


def test_biometric_affected_individuals(
    biometric_operation: RdpOperation, affected_individuals: list[Individual]
) -> None:
    assert list(qs_biometric_affected_individuals(operation=biometric_operation)) == affected_individuals


@pytest.mark.parametrize(
    ("fixture", "operation_type"),
    [
        ("biometric_operation", RdpOperation.Type.BIOMETRIC_DEDUPLICATION),
        ("biographic_operation", RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION),
    ],
)
def test_operation_for_rdp_finds_the_operation_of_the_type(
    request: pytest.FixtureRequest, fixture: str, operation_type: RdpOperation.Type
) -> None:
    operation = request.getfixturevalue(fixture)

    assert operation_for_rdp(rdp=operation.rdp, operation_type=operation_type) == operation
    assert operation_for_rdp(rdp=operation.rdp, operation_type=RdpOperation.Type.OCR) is None


def test_affected_individuals_of_one_type_ignore_the_findings_of_the_other(
    people_rdp: tuple[Rdp, list[Individual]],
) -> None:
    from testutils.factories import (
        BiographicRdpOperationFactory,
        BiographicRdpOperationFindingFactory,
        BiometricRdpOperationFactory,
    )

    rdp, individuals = people_rdp
    biographic = BiographicRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)
    BiographicRdpOperationFindingFactory(
        operation=biographic, individual=individuals[0], related_individual=individuals[1]
    )
    biometric = BiometricRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)

    assert set(qs_biographic_affected_individuals(operation=biographic)) == {individuals[0], individuals[1]}
    assert not qs_biometric_affected_individuals(operation=biometric).exists()
    assert not qs_affected_individuals(operation=biometric, finding_types=["DUPLICATE"]).exists()
