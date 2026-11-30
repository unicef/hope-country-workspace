"""Sync of Aurora projects and registrations, described as `hope-sync` mappings."""

from typing import Final
from urllib.parse import urlparse

from django.db.models import Model
from hope_sync import Endpoint, Field, ForeignKey, Stats, SyncMapping

from country_workspace.contrib.aurora.client import AuroraClient
from country_workspace.contrib.aurora.models import Project, Registration
from country_workspace.contrib.hope.exceptions import SkipRecordError
from country_workspace.utils.sync_engine import make_engine

MODELS: Final[tuple[type[Model], ...]] = (Project, Registration)
"""List of models to synchronize."""

SOURCE: Final = "Aurora"
DELTA_PARAM: Final = "modified_after"


def _extract_related_id(url: str) -> int:
    """Return the object ID at the end of an Aurora URL such as `https://aurora/api/project/12/`.

    Raises:
        SkipRecordError: the last path segment is not an integer.

    """
    try:
        return int(urlparse(url).path.rstrip("/").split("/")[-1])
    except (ValueError, IndexError) as e:
        raise SkipRecordError("Invalid project URL format.") from e


PROJECTS: Final = SyncMapping(
    name="aurora_projects",
    model=Project,
    endpoint=Endpoint("project", params={"format": "json"}, delta_param=DELTA_PARAM),
    reference_id="reference_pk",
    fields={"name": Field(required=True)},
)

REGISTRATIONS: Final = SyncMapping(
    name="aurora_registrations",
    model=Registration,
    endpoint=Endpoint("registration", params={"format": "json"}, delta_param=DELTA_PARAM),
    reference_id="reference_pk",
    depends_on=("aurora_projects",),
    fields={
        "name": Field(required=True),
        "project": ForeignKey(
            Project, source="project", lookup="reference_pk", transform=_extract_related_id, required=True
        ),
    },
)


def sync_projects(delta_sync: bool = False) -> Stats:
    """Fetch and process Project records from the Aurora system."""
    return make_engine(AuroraClient(), SOURCE).run(PROJECTS, delta=delta_sync)


def sync_registrations(delta_sync: bool = False) -> Stats:
    """Fetch and process Registration records from the Aurora system."""
    return make_engine(AuroraClient(), SOURCE).run(REGISTRATIONS, delta=delta_sync)
