import pytest
from django.utils import timezone

from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.models import Batch, Rdp
from country_workspace.rdp.validation import preflight_errors


pytestmark = pytest.mark.django_db


def test_preflight_errors_empty_selection() -> None:
    assert preflight_errors(pks=[], master_detail=False)


def test_preflight_errors_people() -> None:
    from testutils.factories import CountryIndividualFactory, CountryRdpFactory

    unchecked = CountryIndividualFactory(last_checked=None, errors={})
    invalid = CountryIndividualFactory(last_checked=timezone.now(), errors={"field": ["error"]})
    linked = CountryIndividualFactory(last_checked=timezone.now(), errors={})
    linked.rdp.add(CountryRdpFactory(status=Rdp.PushStatus.SUCCESS))

    errors = preflight_errors(
        pks=[unchecked.pk, invalid.pk, linked.pk],
        master_detail=False,
    )

    assert any(f"Ind #{unchecked.pk}" in error and "invalid" in error for error in errors)
    assert any(f"Ind #{invalid.pk}" in error and "invalid" in error for error in errors)
    assert any(f"Ind #{linked.pk}" in error and "another RDP" in error for error in errors)


def test_preflight_errors_ignores_cancelled_and_excluded_rdp() -> None:
    from testutils.factories import CountryIndividualFactory, CountryRdpFactory

    individual = CountryIndividualFactory(last_checked=timezone.now(), errors={})
    excluded = CountryRdpFactory(status=Rdp.PushStatus.SUCCESS)
    cancelled = CountryRdpFactory(status=Rdp.PushStatus.CANCELLED)
    individual.rdp.add(excluded, cancelled)

    assert (
        preflight_errors(
            pks=[individual.pk],
            master_detail=False,
            exclude_rdp_ids=(excluded.pk,),
        )
        == []
    )


def test_preflight_errors_master_detail_includes_households_members_and_collectors() -> None:
    from testutils.factories import CountryHouseholdFactory, CountryIndividualFactory

    household = CountryHouseholdFactory(individuals=0, last_checked=None, errors={})
    member = CountryIndividualFactory(household=household, last_checked=None, errors={})
    collector = CountryIndividualFactory(household=None, last_checked=None, errors={})
    household.flex_fields = {
        HOUSEHOLD_ROLE_REF_FIELDS.primary_collector: collector.pk,
    }
    household.save(update_fields=["flex_fields"])

    errors = preflight_errors(pks=[household.pk], master_detail=True)

    assert any(f"HH #{household.pk}" in error and "invalid" in error for error in errors)
    assert any(f"Ind #{member.pk}" in error and "invalid" in error for error in errors)
    assert any(f"Ind #{collector.pk}" in error and "invalid" in error for error in errors)


@pytest.fixture
def identity_batch() -> Batch:
    from hope_flex_fields.fields import IdentityField
    from testutils.factories import CountryBatchFactory, DataCheckerFactory

    checker = DataCheckerFactory(fields=[("uid", IdentityField)])
    return CountryBatchFactory(program__individual_checker=checker, program__household_checker=checker)


def test_preflight_checks_only_selected_people_across_batches(identity_batch: Batch) -> None:
    from testutils.factories import CountryBatchFactory, CountryIndividualFactory

    first, second = (
        CountryIndividualFactory(batch=batch, household=None, last_checked=timezone.now(), flex_fields={"uid": uid})
        for batch, uid in ((identity_batch, 42), (CountryBatchFactory(program=identity_batch.program), "42\u00a0"))
    )
    assert preflight_errors([first.pk], master_detail=False) == []
    errors = preflight_errors([first.pk, second.pk], master_detail=False)
    assert errors == [f"Ind #{person.pk}: duplicate 'uid' within this RDP" for person in (first, second)]
    for person in (first, second):
        person.refresh_from_db()
        assert person.errors == {}
        assert "identity_collision" not in person.system_fields


def test_preflight_checks_households_and_collectors_separately(identity_batch: Batch) -> None:
    from testutils.factories import CountryBatchFactory, CountryHouseholdFactory, CountryIndividualFactory

    other = CountryBatchFactory(program=identity_batch.program)
    collector = CountryIndividualFactory(
        batch=other, household=None, last_checked=timezone.now(), flex_fields={"uid": "A"}
    )
    first, second = (
        CountryHouseholdFactory(
            batch=batch,
            individuals=0,
            last_checked=timezone.now(),
            flex_fields={"uid": "A", HOUSEHOLD_ROLE_REF_FIELDS.primary_collector: collector.pk},
        )
        for batch in (identity_batch, other)
    )
    assert preflight_errors([first.pk], master_detail=True) == []
    member = CountryIndividualFactory(household=first, last_checked=timezone.now(), flex_fields={"uid": "A"})
    errors = preflight_errors([first.pk, second.pk], master_detail=True)
    for tag, record in (("HH", first), ("HH", second), ("Ind", member), ("Ind", collector)):
        assert any(f"{tag} #{record.pk}" in error and "uid" in error for error in errors)


@pytest.fixture
def photo_batch():
    """A batch whose Program has a 'photo' image field on both of its checkers."""
    from hope_flex_fields.fields import FlexImageField
    from testutils.factories import CountryBatchFactory, DataCheckerFactory

    checker = DataCheckerFactory(fields=[("photo", FlexImageField)])
    return CountryBatchFactory(program__individual_checker=checker, program__household_checker=checker)


def test_preflight_errors_reports_image_fields_that_hold_no_image(photo_batch) -> None:
    from testutils.factories import CountryIndividualFactory

    broken, *fine = (
        CountryIndividualFactory(
            household=None, batch=photo_batch, last_checked=timezone.now(), errors={}, flex_fields={"photo": value}
        )
        for value in (
            "#VALUE!",
            "",
            "flexfile:5b3f8c1e-6a7d-4b9e-9f3a-2c1d0e8f7a6b",
            "data:image/png;base64,iVBORw0KGgo=",
        )
    )

    errors = preflight_errors(pks=[broken.pk, *(ind.pk for ind in fine)], master_detail=False)

    assert errors == [f"Ind #{broken.pk}: field 'photo' holds '#VALUE!' instead of a file"]


def test_preflight_errors_reports_household_image_fields_that_hold_no_image(photo_batch) -> None:
    from testutils.factories import CountryHouseholdFactory

    household = CountryHouseholdFactory(
        individuals=0, batch=photo_batch, last_checked=timezone.now(), errors={}, flex_fields={"photo": "photo.jpg"}
    )

    errors = preflight_errors(pks=[household.pk], master_detail=True)

    assert errors == [f"HH #{household.pk}: field 'photo' holds 'photo.jpg' instead of a file"]


@pytest.mark.parametrize("with_image_field", [True, False], ids=["image_field", "no_image_field"])
def test_preflight_errors_loads_flex_fields_only_to_check_image_fields(with_image_field: bool) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from hope_flex_fields.fields import FlexImageField
    from testutils.factories import CountryBatchFactory, CountryIndividualFactory, DataCheckerFactory

    checker = DataCheckerFactory(fields=[("photo", FlexImageField)] if with_image_field else [])
    batch = CountryBatchFactory(program__individual_checker=checker)
    individual = CountryIndividualFactory(
        household=None, batch=batch, last_checked=timezone.now(), errors={}, flex_fields={"photo": "#VALUE!"}
    )

    with CaptureQueriesContext(connection) as queries:
        errors = preflight_errors(pks=[individual.pk], master_detail=False)

    assert bool(errors) is with_image_field
    assert any('"flex_fields"' in query["sql"] for query in queries.captured_queries) is with_image_field
