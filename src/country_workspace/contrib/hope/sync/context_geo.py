"""Sync of HOPE countries, area types and areas, described as `hope-sync` mappings."""

from typing import Final

from django.db.models import Model
from hope_sync import SELF, Endpoint, Field, ForeignKey, Stats, SyncMapping, copy_fields

from country_workspace.contrib.hope.client import HopeClient
from country_workspace.models import Area, AreaType, Country
from country_workspace.utils.sync_engine import make_engine

MODELS: Final[tuple[type[Model], ...]] = (Country,)
"""List of models to synchronize."""

SOURCE: Final = "HOPE core"
DELTA_PARAM: Final = "updated_at_after"


def _endpoint(path: str) -> Endpoint:
    return Endpoint(path, params={"format": "json"}, delta_param=DELTA_PARAM)


def _parent() -> ForeignKey:
    """Tree parent, linked after the whole sync because it may arrive later in the same run.

    An empty parent makes a root; a parent that is not in HCW fails the sync after the other links are saved.
    """
    return ForeignKey(SELF, source="parent", lookup="hope_id", deferred=True)


_VALIDITY: Final = {
    **copy_fields("valid_from", "valid_until"),
    "extras": Field(default={}),
}

COUNTRIES: Final = SyncMapping(
    name="countries",
    model=Country,
    endpoint=_endpoint("lookups/country"),
    reference_id="hope_id",
    fields=copy_fields("name", "iso_code2", "iso_code3"),
)

AREA_TYPES: Final = SyncMapping(
    name="area_types",
    model=AreaType,
    endpoint=_endpoint("areatypes"),
    reference_id="hope_id",
    depends_on=("countries",),
    fields={
        "name": Field(required=True),
        "country": ForeignKey(Country, source="country", lookup="hope_id", required=True),
        "area_level": Field(default=1),
        **_VALIDITY,
        "parent": _parent(),
    },
    post_sync=lambda _stats: AreaType.objects.rebuild(),
)

AREAS: Final = SyncMapping(
    name="areas",
    model=Area,
    endpoint=_endpoint("areas"),
    reference_id="hope_id",
    depends_on=("area_types",),
    fields={
        "name": Field(required=True),
        "area_type": ForeignKey(AreaType, source="area_type", lookup="hope_id", required=True),
        "p_code": Field(),
        **_VALIDITY,
        "parent": _parent(),
    },
    post_sync=lambda _stats: Area.objects.rebuild(),
)


def sync_countries(delta_sync: bool = False) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(COUNTRIES, delta=delta_sync)


def sync_area_types(delta_sync: bool = False) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(AREA_TYPES, delta=delta_sync)


def sync_areas(delta_sync: bool = False) -> Stats:
    return make_engine(HopeClient(), SOURCE).run(AREAS, delta=delta_sync)
