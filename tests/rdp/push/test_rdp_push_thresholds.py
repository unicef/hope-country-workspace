from decimal import Decimal
from functools import partial
from typing import cast

import pytest
from pytest_mock import MockerFixture

from country_workspace.models import Rdp, RdpOperation
from country_workspace.rdp.deduplication.biographic.repository import qs_biographic_affected_individuals
from country_workspace.rdp.deduplication.biometric.types import BiometricFindingType
from country_workspace.rdp.exceptions import RdpWorkflowError
from country_workspace.rdp.ocr.types import OcrFindingType
from country_workspace.rdp.push import thresholds
from country_workspace.rdp.types import ThresholdType


pytestmark = pytest.mark.django_db


@pytest.fixture(params=[True, False], ids=["households", "people"])
def finding_selection(
    successful_biometric_operation: RdpOperation,
    request: pytest.FixtureRequest,
) -> tuple[bool, list[int]]:
    from testutils.factories import BiometricRdpOperationFindingFactory, HouseholdFactory, IndividualFactory

    rdp = successful_biometric_operation.rdp
    master_detail: bool = request.param
    rdp.program.is_social_worker_program = not master_detail
    rdp.program.save(update_fields=["is_social_worker_program"])
    if master_detail:
        households = HouseholdFactory.create_batch(2, batch__program=rdp.program, individuals=[])
        individuals = [IndividualFactory(household=household) for household in reversed(households)]
        rdp.households.set(households)
        pks = [individual.household_id for individual in individuals]
    else:
        individuals = IndividualFactory.create_batch(2, household=None, batch__program=rdp.program)
        rdp.individuals.set(individuals)
        pks = [individual.pk for individual in individuals]

    first, second = individuals
    external = IndividualFactory(household=None, batch=first.batch)
    create_finding = partial(BiometricRdpOperationFindingFactory, operation=successful_biometric_operation)
    create_finding(individual=first)
    create_finding(individual=second)
    for related in (second, external):
        create_finding(individual=first, related_individual=related, finding_type=BiometricFindingType.DUPLICATE)
    return master_detail, pks


@pytest.mark.parametrize(
    ("findings_count", "total_count", "threshold_type", "threshold_value", "expected"),
    [
        (2, 10, ThresholdType.COUNT, Decimal(1), True),
        (1, 10, ThresholdType.COUNT, Decimal(1), False),
        (2, 4, ThresholdType.RATE, Decimal(49), True),
        (2, 4, ThresholdType.RATE, Decimal(50), False),
    ],
)
def test_threshold_exceeded(
    findings_count: int,
    total_count: int,
    threshold_type: ThresholdType,
    threshold_value: Decimal,
    expected: bool,
) -> None:
    assert (
        thresholds._threshold_exceeded(
            findings_count=findings_count,
            total_count=total_count,
            threshold_type=threshold_type,
            threshold_value=threshold_value,
        )
        is expected
    )


@pytest.mark.parametrize(
    ("findings_count", "total_count", "threshold_type", "threshold_value"),
    [
        (-1, 1, ThresholdType.COUNT, Decimal(0)),
        (0, 0, ThresholdType.COUNT, Decimal(0)),
        (0, 1, ThresholdType.COUNT, Decimal(-1)),
        (0, 1, cast("ThresholdType", "invalid"), Decimal(0)),
    ],
)
def test_threshold_exceeded_rejects_invalid_input(
    findings_count: int,
    total_count: int,
    threshold_type: ThresholdType,
    threshold_value: Decimal,
) -> None:
    with pytest.raises(ValueError, match="Invalid"):
        thresholds._threshold_exceeded(
            findings_count=findings_count,
            total_count=total_count,
            threshold_type=threshold_type,
            threshold_value=threshold_value,
        )


def test_evaluate_review_thresholds_requires_biometric_individuals(
    successful_biometric_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    individuals = mocker.patch.object(thresholds, "qs_individuals_for_rdp")
    individuals.return_value.count.return_value = 0

    with pytest.raises(RdpWorkflowError, match="no individuals"):
        thresholds.evaluate_review_thresholds(rdp=successful_biometric_operation.rdp)


def test_ocr_threshold_uses_operation_units(
    successful_ocr_operation: RdpOperation,
) -> None:
    from testutils.factories import OcrRdpOperationFindingFactory, OcrRdpOperationUnitFactory

    successful_ocr_operation.config = {
        "threshold_type": ThresholdType.RATE.value,
        "threshold_value": "49",
    }
    successful_ocr_operation.save(update_fields=["config"])
    units = OcrRdpOperationUnitFactory.create_batch(4, operation=successful_ocr_operation)
    create_finding = partial(OcrRdpOperationFindingFactory, operation=successful_ocr_operation)
    create_finding(individual=units[0].individual)
    create_finding(individual=units[1].individual, finding_type=OcrFindingType.OCR_ERROR)

    result, review_required = thresholds.evaluate_review_thresholds(rdp=successful_ocr_operation.rdp)

    assert result[RdpOperation.Type.OCR.value] == {
        "threshold_type": ThresholdType.RATE.value,
        "threshold_value": "49",
        "findings_count": 2,
        "total_count": 4,
        "findings_rate": "50.00",
        "threshold_exceeded": True,
    }
    assert review_required is True


def test_ocr_threshold_with_no_units(
    successful_ocr_operation: RdpOperation,
) -> None:
    successful_ocr_operation.config = {
        "threshold_type": ThresholdType.RATE.value,
        "threshold_value": "0",
    }
    successful_ocr_operation.save(update_fields=["config"])

    result, review_required = thresholds.evaluate_review_thresholds(rdp=successful_ocr_operation.rdp)

    assert result[RdpOperation.Type.OCR.value] == {
        "threshold_type": ThresholdType.RATE.value,
        "threshold_value": "0",
        "findings_count": 0,
        "total_count": 0,
        "findings_rate": None,
        "threshold_exceeded": False,
    }
    assert review_required is False


def test_evaluate_review_thresholds_without_operations(rdp: Rdp) -> None:
    assert thresholds.evaluate_review_thresholds(rdp=rdp) == ({}, False)


def test_evaluate_review_thresholds_combines_operations(
    rdp: Rdp,
    successful_biometric_operation: RdpOperation,
    successful_ocr_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    from testutils.factories import (
        BiometricRdpOperationFindingFactory,
        OcrRdpOperationFindingFactory,
        OcrRdpOperationUnitFactory,
    )

    successful_biometric_operation.config = {
        "threshold_type": ThresholdType.COUNT.value,
        "threshold_value": "1",
    }
    successful_biometric_operation.save(update_fields=["config"])
    successful_ocr_operation.config = {
        "threshold_type": ThresholdType.COUNT.value,
        "threshold_value": "1",
    }
    successful_ocr_operation.save(update_fields=["config"])

    BiometricRdpOperationFindingFactory(operation=successful_biometric_operation)
    OcrRdpOperationFindingFactory.create_batch(2, operation=successful_ocr_operation)
    OcrRdpOperationUnitFactory.create_batch(2, operation=successful_ocr_operation)

    individuals = mocker.patch.object(thresholds, "qs_individuals_for_rdp")
    individuals.return_value.count.return_value = 10

    result, review_required = thresholds.evaluate_review_thresholds(rdp=rdp)

    assert set(result) == {
        RdpOperation.Type.BIOMETRIC_DEDUPLICATION.value,
        RdpOperation.Type.OCR.value,
    }
    assert result[RdpOperation.Type.BIOMETRIC_DEDUPLICATION.value]["threshold_exceeded"] is False
    assert result[RdpOperation.Type.OCR.value]["threshold_exceeded"] is True
    assert review_required is True
    assert [operation for operation, _ in thresholds.exceeded_operation_thresholds(rdp=rdp)] == [
        successful_ocr_operation
    ]


def test_threshold_findings_count_for_selection(
    successful_biometric_operation: RdpOperation,
    finding_selection: tuple[bool, list[int]],
) -> None:
    master_detail, pks = finding_selection
    count = partial(
        thresholds.threshold_findings_count_for_selection,
        operation=successful_biometric_operation,
        master_detail=master_detail,
    )

    assert count(pks=pks) == 4
    assert count(pks=pks[:1]) == 2
    assert count(pks=pks[1:]) == 1
    assert count(pks=[]) == 0


def _biographic_operation(rdp: Rdp, threshold_value: str = "1") -> RdpOperation:
    from testutils.factories import BiographicRdpOperationFactory

    return BiographicRdpOperationFactory(
        rdp=rdp,
        status=RdpOperation.Status.SUCCESS,
        config={"threshold_type": ThresholdType.COUNT.value, "threshold_value": threshold_value},
    )


def _biographic_finding(operation: RdpOperation, individual, related=None):
    from testutils.factories import BiographicRdpOperationFindingFactory

    return BiographicRdpOperationFindingFactory(operation=operation, individual=individual, related_individual=related)


def _biographic_findings_count(rdp: Rdp) -> int:
    result, _ = thresholds.evaluate_review_thresholds(rdp=rdp)
    return result[RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION.value]["findings_count"]


def test_biographic_threshold_counts_individuals_not_findings(
    people_rdp: tuple[Rdp, list],
) -> None:
    rdp, individuals = people_rdp
    operation = _biographic_operation(rdp)
    # One person matched by two others, and one match reported from both sides.
    _biographic_finding(operation, individuals[0], individuals[1])
    _biographic_finding(operation, individuals[0], individuals[2])
    _biographic_finding(operation, individuals[1], individuals[0])

    result, review_required = thresholds.evaluate_review_thresholds(rdp=rdp)

    assert result[RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION.value] == {
        "threshold_type": ThresholdType.COUNT.value,
        "threshold_value": "1",
        "findings_count": 3,
        "total_count": 3,
        "findings_rate": "100.00",
        "threshold_exceeded": True,
    }
    assert review_required is True


def test_biographic_threshold_counts_a_person_matched_from_one_side_only(people_rdp: tuple[Rdp, list]) -> None:
    """DedupEngine searches each person on its own, so the matched person may have no finding of their own."""
    rdp, individuals = people_rdp
    operation = _biographic_operation(rdp, threshold_value="1")
    _biographic_finding(operation, individuals[0], individuals[1])

    assert _biographic_findings_count(rdp) == 2
    assert qs_biographic_affected_individuals(operation=operation).count() == 2
    assert thresholds.evaluate_review_thresholds(rdp=rdp)[1] is True


def test_biographic_threshold_counts_only_individuals_of_the_rdp(people_rdp: tuple[Rdp, list]) -> None:
    from testutils.factories import IndividualFactory

    rdp, individuals = people_rdp
    operation = _biographic_operation(rdp)
    outside = IndividualFactory(household=None, batch__program=rdp.program)
    _biographic_finding(operation, individuals[0], outside)
    _biographic_finding(operation, individuals[1], None)

    assert _biographic_findings_count(rdp) == 2


def test_biographic_threshold_matches_the_affected_individuals(people_rdp: tuple[Rdp, list]) -> None:
    rdp, individuals = people_rdp
    operation = _biographic_operation(rdp)
    _biographic_finding(operation, individuals[2], individuals[0])
    _biographic_finding(operation, individuals[1], None)

    assert _biographic_findings_count(rdp) == qs_biographic_affected_individuals(operation=operation).count() == 3


def test_biographic_threshold_findings_count_for_selection(people_rdp: tuple[Rdp, list]) -> None:
    rdp, individuals = people_rdp
    operation = _biographic_operation(rdp)
    # 0 and 1 match each other (reported from one side), 2 matches somebody outside the RDP.
    _biographic_finding(operation, individuals[0], individuals[1])
    _biographic_finding(operation, individuals[2], None)
    count = partial(thresholds.threshold_findings_count_for_selection, operation=operation, master_detail=False)

    assert count(pks=[i.pk for i in individuals]) == 3
    # Without 0, nobody is left to match 1, but 2 still matches somebody outside the RDP.
    assert count(pks=[individuals[1].pk, individuals[2].pk]) == 1
    # Without 1, 0 is no longer a duplicate either.
    assert count(pks=[individuals[0].pk, individuals[2].pk]) == 1
    assert count(pks=[individuals[0].pk, individuals[1].pk]) == 2
    assert count(pks=[]) == 0


def test_biographic_threshold_ignores_other_finding_types(people_rdp: tuple[Rdp, list]) -> None:
    from testutils.factories import BiographicRdpOperationFactory, BiographicRdpOperationFindingFactory

    rdp, individuals = people_rdp
    operation = BiographicRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)
    BiographicRdpOperationFindingFactory(operation=operation, individual=individuals[0], finding_type="OTHER")

    result, review_required = thresholds.evaluate_review_thresholds(rdp=rdp)

    assert result[RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION.value]["findings_count"] == 0
    assert review_required is False


def test_biographic_threshold_requires_individuals(
    biographic_operation: RdpOperation,
    mocker: MockerFixture,
) -> None:
    individuals = mocker.patch.object(thresholds, "qs_individuals_for_rdp")
    individuals.return_value.count.return_value = 0

    with pytest.raises(RdpWorkflowError, match="no individuals"):
        thresholds.evaluate_review_thresholds(rdp=biographic_operation.rdp)
