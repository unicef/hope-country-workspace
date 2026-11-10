from decimal import Decimal

import pytest
from flags.state import disable_flag, enable_flag
from pytest_mock import MockerFixture

from country_workspace.models import Program, RdpOperation
from country_workspace.rdp.deduplication.biographic.forms import BiographicDeduplicationConfigForm
from country_workspace.rdp.deduplication.biometric.forms import BiometricDeduplicationConfigForm
from country_workspace.rdp.ocr.forms import OcrConfigForm
from country_workspace.rdp.operations.definitions import (
    RDP_OPERATION_DEFINITIONS,
    get_enabled_rdp_operation_definitions,
    get_rdp_operation_forms,
    get_validated_rdp_operation_configs,
)


pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("biometric_enabled", "ocr_enabled", "expected"),
    [
        (True, True, (RdpOperation.Type.BIOMETRIC_DEDUPLICATION, RdpOperation.Type.OCR)),
        (True, False, (RdpOperation.Type.BIOMETRIC_DEDUPLICATION,)),
        (False, True, (RdpOperation.Type.OCR,)),
        (False, False, ()),
    ],
)
def test_get_enabled_rdp_operation_definitions(
    program: Program,
    biometric_enabled: bool,
    ocr_enabled: bool,
    expected: tuple[RdpOperation.Type, ...],
) -> None:
    program.biometric_deduplication_enabled = biometric_enabled
    if ocr_enabled:
        enable_flag("OCR")

    definitions = get_enabled_rdp_operation_definitions(program)

    assert tuple(definition.operation_type for definition in definitions) == expected


@pytest.mark.parametrize(
    ("biometric", "biographic", "expected"),
    [
        (False, True, (RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION, RdpOperation.Type.OCR)),
        (
            True,
            True,
            (
                RdpOperation.Type.BIOMETRIC_DEDUPLICATION,
                RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION,
                RdpOperation.Type.OCR,
            ),
        ),
    ],
)
def test_get_enabled_rdp_operation_definitions_with_biographic(
    program,
    biometric: bool,
    biographic: bool,
    expected: tuple[RdpOperation.Type, ...],
) -> None:
    program.biometric_deduplication_enabled = biometric
    program.biographic_deduplication_enabled = biographic

    definitions = get_enabled_rdp_operation_definitions(program)

    assert tuple(definition.operation_type for definition in definitions) == expected


def test_biographic_operation_definition() -> None:
    definition = RDP_OPERATION_DEFINITIONS[RdpOperation.Type.BIOGRAPHIC_DEDUPLICATION]

    assert definition.config_form is BiographicDeduplicationConfigForm
    assert definition.short_label == "Biographic"
    assert definition.operation_id_label == "Dataset ID"
    assert definition.can_retry_while_running is False


def test_get_rdp_operation_forms(program: Program) -> None:
    program.biometric_deduplication_enabled = True
    enable_flag("OCR")

    forms = get_rdp_operation_forms(program=program)

    assert [definition.operation_type for definition, _ in forms] == [
        RdpOperation.Type.BIOMETRIC_DEDUPLICATION,
        RdpOperation.Type.OCR,
    ]
    assert isinstance(forms[0][1], BiometricDeduplicationConfigForm)
    assert isinstance(forms[1][1], OcrConfigForm)
    assert [form.prefix for _, form in forms] == [
        RdpOperation.Type.BIOMETRIC_DEDUPLICATION.value.lower(),
        RdpOperation.Type.OCR.value.lower(),
    ]

    disable_flag("OCR")

    assert [definition.operation_type for definition, _ in get_rdp_operation_forms(program=program)] == [
        RdpOperation.Type.BIOMETRIC_DEDUPLICATION,
    ]


def test_get_validated_rdp_operation_configs(mocker: MockerFixture) -> None:
    definition = RDP_OPERATION_DEFINITIONS[RdpOperation.Type.BIOMETRIC_DEDUPLICATION]
    form = mocker.MagicMock()
    form.is_valid.return_value = True
    form.cleaned_data = {
        "threshold_type": "count",
        "threshold_value": Decimal(2),
    }

    assert get_validated_rdp_operation_configs([(definition, form)]) == [
        {
            "operation_type": RdpOperation.Type.BIOMETRIC_DEDUPLICATION.value,
            "config": {
                "threshold_type": "count",
                "threshold_value": "2",
            },
        }
    ]


def test_get_validated_rdp_operation_configs_returns_none_for_invalid_form(
    mocker: MockerFixture,
) -> None:
    definition = RDP_OPERATION_DEFINITIONS[RdpOperation.Type.BIOMETRIC_DEDUPLICATION]
    form = mocker.MagicMock()
    form.is_valid.return_value = False

    assert get_validated_rdp_operation_configs([(definition, form)]) is None
