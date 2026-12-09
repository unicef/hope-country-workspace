import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from django.contrib.contenttypes.models import ContentType
from mptt.exceptions import InvalidMove
from pytest_mock import MockerFixture
from testutils.factories import AreaFactory, AreaTypeFactory, CountryFactory, SyncLogFactory

from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.contrib.hope.sync.context_geo import sync_area_types, sync_areas, sync_countries
from country_workspace.models import Area, AreaType, Country


@pytest.fixture
def hope(mocker: MockerFixture) -> Mock:
    """Fake `HopeClient`: set `.records[path]`; requests are kept in `.calls`."""
    client = mocker.patch("country_workspace.contrib.hope.sync.context_geo.HopeClient").return_value
    client.records = {}
    client.calls = []

    def get(path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        client.calls.append((path, params))
        yield from client.records.get(path, [])

    client.get.side_effect = get
    return client


def _area_type(hope_id: str, country: str, parent: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": hope_id, "name": hope_id, "country": country, "parent": parent, **extra}


def _area(hope_id: str, area_type: str, parent: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": hope_id, "name": hope_id, "area_type": area_type, "parent": parent, **extra}


def test_params(db: Any, hope: Mock, delta_sync: bool) -> None:
    for model in (Country, AreaType, Area):
        SyncLogFactory(
            content_type=ContentType.objects.get_for_model(model), last_update_date=datetime(2025, 5, 5, tzinfo=UTC)
        )

    sync_countries(delta_sync)
    sync_area_types(delta_sync)
    sync_areas(delta_sync)

    params = {"format": "json", **({"updated_at_after": "2025-05-05"} if delta_sync else {})}
    assert hope.calls == [("lookups/country", params), ("areatypes", params), ("areas", params)]


def test_sync_countries(db: Any, hope: Mock) -> None:
    existing = CountryFactory(hope_id="c2", iso_code2="BB", iso_code3="BBB")
    hope.records["lookups/country"] = [
        {"id": "c1", "name": "Aland", "iso_code2": "AA", "iso_code3": "AAA", "short_name": "ignored"},
        {"id": "c2", "name": "Renamed", "iso_code2": "BB", "iso_code3": "BBB"},
    ]

    assert sync_countries() == {"errors": [], "add": 1, "upd": 1, "skip": 0}
    assert Country.objects.filter(hope_id="c1", name="Aland", iso_code2="AA", iso_code3="AAA").exists()
    existing.refresh_from_db()
    assert existing.name == "Renamed"


def test_sync_area_types(db: Any, hope: Mock) -> None:
    country = CountryFactory(hope_id="c1")
    hope.records["areatypes"] = [
        _area_type("child", "c1", parent="root", area_level=2, extras={"foo": "bar"}),  # parent arrives later
        _area_type("root", "c1"),
    ]

    assert sync_area_types() == {"errors": [], "add": 2, "upd": 0, "skip": 0}
    root, child = AreaType.objects.get(hope_id="root"), AreaType.objects.get(hope_id="child")
    assert (root.country, root.area_level, root.extras, root.parent) == (country, 1, {}, None)
    assert (child.country, child.area_level, child.extras, child.parent) == (country, 2, {"foo": "bar"}, root)
    assert list(child.get_ancestors()) == [root]  # the tree was rebuilt


def test_sync_area_types_unknown_country_fails(db: Any, hope: Mock) -> None:
    hope.records["areatypes"] = [_area_type("t1", "unknown")]

    with pytest.raises(HopeSyncError, match="'t1': country: Country not found"):
        sync_area_types()
    assert not AreaType.objects.exists()


def test_sync_areas(db: Any, hope: Mock) -> None:
    area_type = AreaTypeFactory(hope_id="t1")
    hope.records["areas"] = [
        _area("root", "t1", p_code="P0"),
        _area("child", "t1", parent="root", p_code="P1", valid_until="2030-01-01T00:00:00Z"),
    ]

    assert sync_areas() == {"errors": [], "add": 2, "upd": 0, "skip": 0}
    root, child = Area.objects.get(hope_id="root"), Area.objects.get(hope_id="child")
    assert (child.area_type, child.p_code, child.parent) == (area_type, "P1", root)
    assert child.valid_until == datetime(2030, 1, 1, tzinfo=UTC)
    assert list(root.get_descendants()) == [child]


def test_sync_areas_unknown_area_type_fails(db: Any, hope: Mock) -> None:
    hope.records["areas"] = [_area("a1", "unknown")]

    with pytest.raises(HopeSyncError, match="'a1': area_type: AreaType not found"):
        sync_areas()
    assert not Area.objects.exists()


def test_parent_kept_when_absent_or_unknown(db: Any, hope: Mock, caplog: pytest.LogCaptureFixture) -> None:
    area_type = AreaTypeFactory(hope_id="t1")
    parent = AreaFactory(hope_id="parent", area_type=area_type)
    AreaFactory(hope_id="no-parent-key", area_type=area_type, parent=parent)
    AreaFactory(hope_id="unknown-parent", area_type=area_type, parent=parent)
    no_key = _area("no-parent-key", "t1")
    del no_key["parent"]
    hope.records["areas"] = [no_key, _area("unknown-parent", "t1", parent="missing")]

    with caplog.at_level(logging.INFO):
        assert sync_areas() == {"errors": [], "add": 0, "upd": 2, "skip": 0}

    assert Area.objects.get(hope_id="no-parent-key").parent == parent
    assert Area.objects.get(hope_id="unknown-parent").parent == parent
    assert "area 'missing' not found to set 'parent'" in caplog.text


def test_invalid_move_is_logged(db: Any, hope: Mock, mocker: MockerFixture, caplog: pytest.LogCaptureFixture) -> None:
    AreaTypeFactory(hope_id="t1")
    hope.records["areas"] = [_area("root", "t1"), _area("child", "t1", parent="root")]
    original = Area.objects.bulk_update

    def bulk_update(objs: list[Area], fields: list[str], **kwargs: Any) -> int:
        if fields == ["parent"]:  # only the parent links; `rebuild()` uses bulk_update too
            raise InvalidMove("boom")
        return original(objs, fields, **kwargs)

    mocker.patch.object(Area.objects, "bulk_update", side_effect=bulk_update)

    with caplog.at_level(logging.ERROR):
        assert sync_areas() == {"errors": [], "add": 2, "upd": 0, "skip": 0}

    assert "Bulk update of 'area.parent' failed: boom" in caplog.text
    assert Area.objects.get(hope_id="child").parent is None


def test_missing_name_fails_the_sync(db: Any, hope: Mock) -> None:
    CountryFactory(hope_id="c1")
    hope.records["areatypes"] = [{"id": "t1", "country": "c1"}]

    with pytest.raises(HopeSyncError, match="Failed to sync DB record 't1'"):
        sync_area_types()
