from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from django.contrib.contenttypes.models import ContentType
from pytest_mock import MockerFixture
from testutils.factories import ProjectFactory, RegistrationFactory, SyncLogFactory

from country_workspace.contrib.aurora.context_aurora import sync_projects, sync_registrations
from country_workspace.contrib.aurora.models import Project, Registration
from country_workspace.contrib.hope.exceptions import HopeSyncError
from country_workspace.exceptions import RemoteError
from country_workspace.models import SyncLog

LAST_SYNC = datetime(2025, 5, 5, 10, 30, tzinfo=UTC)


@pytest.fixture
def aurora(mocker: MockerFixture) -> Mock:
    """Fake `AuroraClient`: set `.records[path]`; requests are kept in `.calls`."""
    client = mocker.patch("country_workspace.contrib.aurora.context_aurora.AuroraClient").return_value
    client.records = {}
    client.calls = []

    def get(path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        client.calls.append((path, params))
        yield from client.records.get(path, [])

    client.get.side_effect = get
    return client


def _register(model: type, when: datetime = LAST_SYNC) -> None:
    SyncLogFactory(content_type=ContentType.objects.get_for_model(model), last_update_date=when)


def _last_sync(model: type) -> datetime | None:
    ct = ContentType.objects.get_for_model(model)
    return (
        SyncLog.objects.filter(content_type=ct, name=None, object_id=None)
        .values_list("last_update_date", flat=True)
        .first()
    )


@pytest.mark.parametrize(
    ("delta_sync", "registered", "expected_params"),
    [
        (False, True, {"format": "json"}),
        (True, False, {"format": "json"}),
        (True, True, {"format": "json", "modified_after": "2025-05-05"}),
    ],
    ids=["full", "delta-never-synced", "delta"],
)
def test_params(db: Any, aurora: Mock, delta_sync: bool, registered: bool, expected_params: dict) -> None:
    if registered:
        _register(Project)
        _register(Registration)

    sync_projects(delta_sync)
    sync_registrations(delta_sync)

    assert aurora.calls == [("project", expected_params), ("registration", expected_params)]


def test_sync_projects_creates_and_updates(db: Any, aurora: Mock) -> None:
    existing = ProjectFactory(reference_pk=2, name="Old name")
    aurora.records["project"] = [{"id": 1, "name": "New"}, {"id": 2, "name": "Renamed"}]

    stats = sync_projects()

    assert stats == {"errors": [], "add": 1, "upd": 1, "skip": 0}
    assert Project.objects.get(reference_pk=1).name == "New"
    existing.refresh_from_db()
    assert existing.name == "Renamed"
    assert existing.program is not None  # fields not in the mapping are left alone
    assert _last_sync(Project) is not None


def test_sync_registrations_links_project(db: Any, aurora: Mock) -> None:
    project = ProjectFactory(reference_pk=7)
    aurora.records["registration"] = [{"id": 3, "name": "Reg", "project": "https://aurora.org/api/project/7/"}]

    stats = sync_registrations()

    assert stats == {"errors": [], "add": 1, "upd": 0, "skip": 0}
    registration = Registration.objects.get(reference_pk=3)
    assert (registration.name, registration.project) == ("Reg", project)


@pytest.mark.parametrize(
    ("project_url", "error"),
    [
        ("https://aurora.org/api/project/99/", r"project: Project not found \(reference_pk=99\)"),
        (None, "project: empty reference, but the field is not nullable"),
    ],
    ids=["unknown-project", "null"],
)
def test_sync_registrations_without_project_fails(db: Any, aurora: Mock, project_url: str | None, error: str) -> None:
    aurora.records["registration"] = [{"id": 3, "name": "Reg", "project": project_url}]

    with pytest.raises(HopeSyncError, match=error):
        sync_registrations()

    assert not Registration.objects.exists()
    assert _last_sync(Registration) is None  # not registered, so the next delta sync fetches it again


def test_sync_registrations_skips_invalid_project_url(db: Any, aurora: Mock) -> None:
    aurora.records["registration"] = [{"id": 3, "name": "Reg", "project": "not-a-valid-url"}]

    assert sync_registrations() == {"errors": [], "add": 0, "upd": 0, "skip": 1}
    assert not Registration.objects.exists()
    assert _last_sync(Registration) is not None


@pytest.mark.parametrize(
    "record",
    [{"id": 3, "project": "https://aurora.org/api/project/7/"}, {"id": 3, "name": "Reg"}],
    ids=["no-name", "no-project"],
)
def test_sync_registrations_missing_key_fails(db: Any, aurora: Mock, record: dict) -> None:
    ProjectFactory(reference_pk=7)
    aurora.records["registration"] = [record, {"id": 4, "name": "Ok", "project": "https://aurora.org/api/project/7/"}]

    with pytest.raises(HopeSyncError, match="Failed to sync DB record '3'"):
        sync_registrations()

    assert Registration.objects.filter(reference_pk=4).exists()  # the other records are still synced
    assert _last_sync(Registration) is None


def test_record_without_id_fails_the_sync(db: Any, aurora: Mock) -> None:
    aurora.records["project"] = [{"name": "No id"}, {"id": 7, "name": "Ok"}]

    with pytest.raises(HopeSyncError, match="Record without 'id' cannot be synced"):
        sync_projects()

    assert list(Project.objects.values_list("reference_pk", flat=True)) == [7]
    assert _last_sync(Project) is None  # not registered, so the next delta sync fetches it again


def test_remote_error(db: Any, aurora: Mock) -> None:
    aurora.get.side_effect = RemoteError("boom")

    with pytest.raises(HopeSyncError, match="API Error fetching 'project': boom"):
        sync_projects()

    assert _last_sync(Project) is None


def test_existing_registration_is_moved_to_new_project(db: Any, aurora: Mock) -> None:
    registration = RegistrationFactory(reference_pk=3)
    target = ProjectFactory(reference_pk=8)
    aurora.records["registration"] = [{"id": 3, "name": "Reg", "project": "https://aurora.org/api/project/8"}]

    assert sync_registrations() == {"errors": [], "add": 0, "upd": 1, "skip": 0}
    registration.refresh_from_db()
    assert registration.project == target
