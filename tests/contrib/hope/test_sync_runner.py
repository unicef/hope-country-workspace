from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from pytest_mock import MockerFixture

from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.contrib.hope.sync.runner import GEO_SYNCS, PROGRAM_SYNCS, run_hope_sync
from country_workspace.exceptions import RemoteError
from country_workspace.models import Area, AreaType, BeneficiaryGroup, Country, Office, Program, SyncLog

pytestmark = pytest.mark.django_db

ALL_MODELS = (Country, Office, BeneficiaryGroup, Program, AreaType, Area)


@pytest.fixture
def hope(mocker: MockerFixture) -> Mock:
    """Fake `HopeClient` serving one linked record per endpoint; requested paths are kept in `.calls`."""
    client = mocker.patch("country_workspace.contrib.hope.sync.runner.HopeClient").return_value
    client.calls = []
    client.records = {
        "lookups/country": [{"id": "c1", "name": "Afghanistan", "iso_code2": "AF", "iso_code3": "AFG"}],
        "business-areas": [
            {
                "id": "o1",
                "name": "AFG",
                "slug": "afg",
                "code": "AFG",
                "long_name": "AFG",
                "active": True,
                "countries": [{"iso_code2": "AF"}],
            }
        ],
        "beneficiary-groups": [
            {
                "id": "bg1",
                "name": "Group",
                "group_label": "Household",
                "group_label_plural": "Households",
                "member_label": "Individual",
                "member_label_plural": "Individuals",
            }
        ],
        "programs": [
            {
                "id": "p1",
                "business_area_code": "AFG",
                "beneficiary_group": "bg1",
                "biometric_deduplication_enabled": False,
                "code": "P1",
                "name": "Program",
                "start_date": "2025-01-01",
                "status": Program.ACTIVE,
                "sector": "EDUCATION",
                "is_social_worker_program": False,
            }
        ],
        "areatypes": [{"id": "t1", "name": "Province", "country": "c1", "parent": None}],
        "areas": [{"id": "a1", "name": "Kabul", "area_type": "t1", "parent": None}],
    }

    def get(path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        client.calls.append(path)
        records = client.records[path]
        if isinstance(records, Exception):
            raise records
        yield from records

    client.get.side_effect = get
    return client


def _synced(model: type) -> bool:
    return SyncLog.objects.filter(content_type=ContentType.objects.get_for_model(model)).exists()


def test_full_sync_on_empty_database(hope: Mock) -> None:
    results = run_hope_sync()

    assert all(r.stats == {"errors": [], "add": 1, "upd": 0, "skip": 0} for r in results.values())
    assert [m.objects.count() for m in ALL_MODELS] == [1] * len(ALL_MODELS)
    assert Office.objects.get().countries.get().iso_code2 == "AF"
    assert Program.objects.get().country_office == Office.objects.get()
    assert sorted(hope.calls) == sorted(hope.records)  # each fetched once


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (PROGRAM_SYNCS, {"countries", *PROGRAM_SYNCS}),
        (GEO_SYNCS, set(GEO_SYNCS)),
        (("areas",), set(GEO_SYNCS)),
    ],
)
def test_dependencies_are_included(hope: Mock, names: tuple[str, ...], expected: set[str]) -> None:
    assert run_hope_sync(names).keys() == expected


def test_failure_blocks_only_dependents(hope: Mock) -> None:
    hope.records["business-areas"][0]["countries"] = [{"iso_code2": "XX"}]

    results = run_hope_sync()

    assert isinstance(results["offices"].error, HopeSyncError)
    assert results["programs"].blocked_by == ("offices",)
    assert "programs" not in hope.calls
    assert not _synced(Program)  # the next delta sync still fetches them
    assert all(results[name].stats for name in (*GEO_SYNCS, "beneficiary_groups"))


def test_blocking_is_transitive(hope: Mock) -> None:
    hope.records["lookups/country"] = RemoteError("boom")

    results = run_hope_sync()

    assert "boom" in str(results["countries"].error)
    assert {name: r.blocked_by for name, r in results.items() if r.blocked_by} == {
        "offices": ("countries",),
        "programs": ("offices",),
        "area_types": ("countries",),
        "areas": ("area_types",),
    }
    assert results["beneficiary_groups"].stats


def test_unexpected_error_is_isolated(hope: Mock) -> None:
    error = hope.records["areas"] = RuntimeError("boom")

    results = run_hope_sync()

    assert results["areas"].error is error
    assert results["programs"].stats


def test_command_syncs_empty_database(hope: Mock) -> None:
    call_command("sync")

    assert [m.objects.count() for m in ALL_MODELS] == [1] * len(ALL_MODELS)


def test_command_fails_after_the_unrelated_syncs(hope: Mock) -> None:
    hope.records["business-areas"] = RemoteError("boom")

    with pytest.raises(HopeSyncError, match="boom"):
        call_command("sync")

    assert Area.objects.exists()
