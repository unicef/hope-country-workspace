import pytest
from django.utils import timezone

from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.models import Rdp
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


def _with_image_field(checker) -> None:
    from hope_flex_fields.fields import FlexImageField
    from testutils.factories import (
        DataCheckerFieldsetFactory,
        FieldDefinitionFactory,
        FieldsetFactory,
        FlexFieldFactory,
    )

    fieldset = FieldsetFactory()
    FlexFieldFactory(fieldset=fieldset, name="photo", definition=FieldDefinitionFactory(field_type=FlexImageField))
    DataCheckerFieldsetFactory(checker=checker, fieldset=fieldset, prefix="")


def test_preflight_errors_reports_image_fields_that_hold_no_image() -> None:
    from testutils.factories import CountryIndividualFactory

    broken = CountryIndividualFactory(household=None, last_checked=timezone.now(), errors={})
    _with_image_field(broken.program.individual_checker)
    type(broken).objects.filter(pk=broken.pk).update(
        flex_fields={"photo": "#VALUE!"}, last_checked=timezone.now(), errors={}
    )
    fine = []
    for value in ("", "flexfile:5b3f8c1e-6a7d-4b9e-9f3a-2c1d0e8f7a6b", "data:image/png;base64,iVBORw0KGgo="):
        ind = CountryIndividualFactory(household=None, batch=broken.batch)
        type(ind).objects.filter(pk=ind.pk).update(flex_fields={"photo": value}, last_checked=timezone.now(), errors={})
        fine.append(ind)

    errors = preflight_errors(pks=[broken.pk, *(ind.pk for ind in fine)], master_detail=False)

    assert errors == [f"Ind #{broken.pk} has an invalid image: field 'photo' holds '#VALUE!'"]


def test_preflight_errors_reports_household_image_fields_that_hold_no_image() -> None:
    from testutils.factories import CountryHouseholdFactory

    household = CountryHouseholdFactory(individuals=0, last_checked=timezone.now(), errors={})
    _with_image_field(household.program.household_checker)
    type(household).objects.filter(pk=household.pk).update(
        flex_fields={"photo": "photo.jpg"}, last_checked=timezone.now(), errors={}
    )

    errors = preflight_errors(pks=[household.pk], master_detail=True)

    assert errors == [f"HH #{household.pk} has an invalid image: field 'photo' holds 'photo.jpg'"]
