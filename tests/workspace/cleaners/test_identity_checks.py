from collections.abc import Callable
from typing import Any

import pytest
from pytest_mock import MockerFixture
from testutils.factories import CountryIndividualFactory

from country_workspace.workspaces.admin.cleaners.concatenate import concatenate_field_impl
from country_workspace.workspaces.admin.cleaners.mass_update import mass_update_impl
from country_workspace.workspaces.admin.cleaners.name_parser import name_parser_impl
from country_workspace.workspaces.admin.cleaners.regex import regex_update_impl
from country_workspace.workspaces.models import CountryIndividual

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("cleaner", "config"),
    [
        (mass_update_impl, {"uid": ("djangoformsfieldsfield_set_lambda", "A")}),
        (regex_update_impl, {"field": "uid", "regex": "^Z", "subst": "A"}),
        (concatenate_field_impl, {"destination_field": "uid", "pattern": "{name}"}),
        (name_parser_impl, {"source_field": "name", "given_name_field": "uid", "country_code": "us"}),
    ],
)
def test_cleaner_invalidates_only_targeted_identity(
    mocker: MockerFixture, cleaner: Callable, config: dict[str, Any]
) -> None:
    mocker.patch(
        "country_workspace.workspaces.admin.cleaners.name_parser.get_parser", return_value=lambda _: ["given_name"]
    )
    first, second = [
        CountryIndividualFactory(
            household=None,
            batch__system_fields={"identity_fields": {"household": None, "individual": {"name": key, "strip": True}}},
            flex_fields={"name": "Alex", "uid": "A"},
        )
        for key in ("uid", "name")
    ]
    original = second.batch.system_fields
    cleaner(CountryIndividual.objects.filter(pk__in=[first.pk, second.pk]), config)
    first.batch.refresh_from_db()
    second.batch.refresh_from_db()
    assert first.batch.system_fields == {"identity_fields": {"household": None}}
    assert second.batch.system_fields == original


def test_regex_preview_keeps_identity_check() -> None:
    checked = {"identity_fields": {"individual": {"name": "uid", "strip": True}}}
    record = CountryIndividualFactory(household=None, batch__system_fields=checked, flex_fields={"uid": "A"})
    regex_update_impl(
        CountryIndividual.objects.filter(pk=record.pk), {"field": "uid", "regex": "A", "subst": "B"}, save=False
    )
    record.batch.refresh_from_db()
    assert record.batch.system_fields == checked
