import hashlib
import math
from datetime import date

import pytest

from country_workspace.utils.json import json_checksum, stable_json


def test_stable_json_and_checksum() -> None:
    value = {"start": date(2026, 12, 21), "data": [False, 0]}
    expected = '{"data":[false,0],"start":"2026-12-21"}'
    assert stable_json(value) == expected
    assert json_checksum(value) == hashlib.sha256(expected.encode()).hexdigest()


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_stable_json_rejects_non_finite_numbers(value: float) -> None:
    with pytest.raises(ValueError, match="not JSON compliant"):
        stable_json(value)
