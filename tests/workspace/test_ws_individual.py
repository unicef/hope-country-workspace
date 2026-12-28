from typing import TYPE_CHECKING
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from pytest_mock import MockerFixture
from testutils.utils import select_office

from country_workspace.models import Rdp
from country_workspace.state import state
from country_workspace.workspaces.admin import individual as individual_admin_mod
from country_workspace.workspaces.admin.hh_ind import BeneficiaryBaseAdmin
from country_workspace.workspaces.admin.individual import CountryIndividualAdmin

if TYPE_CHECKING:
    from django_webtest import DjangoTestApp
    from django_webtest.pytest_plugin import MixinWithInstanceVariables

    from country_workspace.models import User
    from country_workspace.workspaces.models import CountryIndividual, CountryProgram

pytestmark = [pytest.mark.admin, pytest.mark.smoke, pytest.mark.django_db]

PHOTO = b"\x89PNG\r\n\x1a\nphoto"


@pytest.fixture
def office():
    from testutils.factories import OfficeFactory

    co = OfficeFactory()
    state.tenant = co
    return co


@pytest.fixture
def program(office, household_checker, individual_checker):
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        household_checker=household_checker,
        individual_checker=individual_checker,
        household_columns="name\nid\nxx",
        individual_columns="name\nid\nxx",
    )


@pytest.fixture
def individual(program):
    from testutils.factories import CountryIndividualFactory

    return CountryIndividualFactory(
        household__batch__program=program, household__batch__country_office=program.country_office
    )


@pytest.fixture
def individual_admin(mocker: MockerFixture) -> CountryIndividualAdmin:
    from country_workspace.workspaces.models import CountryIndividual

    return CountryIndividualAdmin(CountryIndividual, mocker.MagicMock())


@pytest.fixture
def app(django_app_factory: "MixinWithInstanceVariables") -> "DjangoTestApp":
    from testutils.factories import SuperUserFactory

    django_app = django_app_factory(csrf_checks=False)
    admin_user = SuperUserFactory(username="superuser")
    django_app.set_user(admin_user)
    django_app._user = admin_user
    return django_app


def test_ind_change_missing_record_redirects(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    url = reverse("workspace:workspaces_countryindividual_change", args=[9_999_999_999])
    changelist = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        assert res.status_code == 302
        assert res.location.endswith(changelist)
        res = res.follow()
        assert "9999999999" in res.text
        assert "exist" in res.text


def test_workspace_app_index_renders(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    from django.utils.text import capfirst

    url = reverse("workspace:app_list", kwargs={"app_label": individual._meta.app_label})
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        assert res.status_code == 200
        assert capfirst(str(individual._meta.verbose_name_plural)) in res.text


def test_ind_change(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        res = res.click(individual.name)
        assert res.status_code == 200, res.location
        res = res.forms["countryindividual_form"].submit()
        assert res.status_code == 302, res.location


def test_ind_change_form_shows_latin_name_under_name(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    individual.flex_fields = {**individual.flex_fields, "full_name_latin": "Zvezdana Petrovic"}
    individual.save(update_fields=["flex_fields"])

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        res = res.click(individual.name)

        assert res.status_code == 200, res.location
        assert "Zvezdana Petrovic" in res.text


def test_ind_change_form_hides_latin_name_when_absent(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    individual.flex_fields = {k: v for k, v in individual.flex_fields.items() if k != "full_name_latin"}
    individual.save(update_fields=["flex_fields"])

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        res = res.click(individual.name)

        assert res.status_code == 200, res.location
        assert "text-muted" not in res.text


def test_ind_validate(app: "DjangoTestApp", force_migrated_records, individual: "CountryIndividual") -> None:
    individual.flex_fields = {}
    individual.save()
    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        res = res.click(individual.name)
        assert res.status_code == 200
        res = res.click("Validate").follow()
        assert res.status_code == 200
        individual.refresh_from_db()
        assert individual.errors


@pytest.fixture
def other_program(office, household_checker, individual_checker):
    """A second program, to check that images are scoped to the selected one."""
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        household_checker=household_checker,
        individual_checker=individual_checker,
        household_columns="name\nid\nxx",
        individual_columns="name\nid\nxx",
    )


@pytest.fixture
def photo_url(individual: "CountryIndividual") -> str:
    """The url serving a photo stored for the individual."""
    from country_workspace.models.flex_file import FlexFieldFile
    from country_workspace.utils.flex_files import write_flex_file

    reference = write_flex_file(individual, "photo", PHOTO, "image/png", "photo.png")
    return reverse("workspace:flex_file", args=[FlexFieldFile.parse_reference(reference)])


def test_ind_photo_is_served_within_the_selected_program(
    app: "DjangoTestApp", individual: "CountryIndividual", photo_url: str
) -> None:
    with select_office(app, individual.country_office, individual.program):
        res = app.get(photo_url)

    assert res.status_code == 200
    assert res.body == PHOTO
    assert res.content_type == "image/png"


def test_ind_photo_is_not_served_from_another_program(
    app: "DjangoTestApp", individual: "CountryIndividual", photo_url: str, other_program
) -> None:
    with select_office(app, other_program.country_office, other_program):
        res = app.get(photo_url, expect_errors=True)

    assert res.status_code == 404


def test_ind_photo_of_an_unknown_file_is_not_found(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    url = reverse("workspace:flex_file", args=[uuid4()])

    with select_office(app, individual.country_office, individual.program):
        res = app.get(url, expect_errors=True)

    assert res.status_code == 404


@pytest.fixture
def unmanaged_photo_url(individual: "CountryIndividual") -> str:
    """The url of a file whose owning model has no admin in the workspace."""
    from django.contrib.contenttypes.models import ContentType

    from country_workspace.models.flex_file import FlexFieldFile

    flex_file = FlexFieldFile.objects.create(
        content_type=ContentType.objects.get_for_model(FlexFieldFile),
        object_id=individual.pk,
        field_name="photo",
        content=PHOTO,
        mimetype="image/png",
        size=len(PHOTO),
    )
    return reverse("workspace:flex_file", args=[flex_file.pk])


def test_ind_photo_of_an_unmanaged_owner_is_denied(
    app: "DjangoTestApp", individual: "CountryIndividual", unmanaged_photo_url: str
) -> None:
    with select_office(app, individual.country_office, individual.program):
        res = app.get(unmanaged_photo_url, expect_errors=True)

    assert res.status_code == 403


@pytest.fixture
def photo_checker():
    """A checker with one image field next to a required text field."""
    from django import forms
    from hope_flex_fields.fields import FlexImageField
    from testutils.factories import DataCheckerFactory

    return DataCheckerFactory(fields=[("photo", FlexImageField), ("family_name", forms.CharField)])


@pytest.fixture
def photo_program(office, photo_checker):
    from testutils.factories import CountryProgramFactory

    return CountryProgramFactory(
        country_office=office,
        individual_checker=photo_checker,
        # "name" must come first: the changelist links its first column to the change form,
        # and test_ind_change_form_attaches_an_uploaded_photo navigates via that link.
        individual_columns="name\nid\nfamily_name\nphoto",
        is_social_worker_program=True,
    )


@pytest.fixture
def individual_without_photo(photo_program):
    from testutils.factories import CountryIndividualFactory

    return CountryIndividualFactory(batch__program=photo_program, household=None, flex_fields={"family_name": "Smith"})


def test_ind_change_form_attaches_an_uploaded_photo(
    app: "DjangoTestApp", individual_without_photo: "CountryIndividual"
) -> None:
    from io import BytesIO

    from PIL import Image
    from webtest import Upload

    buffer = BytesIO()
    Image.new("RGB", (1, 1)).save(buffer, format="PNG")
    png_bytes = buffer.getvalue()

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual_without_photo.country_office, individual_without_photo.program):
        res = app.get(url)
        res = res.click(individual_without_photo.name)
        form = res.forms["countryindividual_form"]
        form["flex_field-family_name"] = "Smith"
        form["flex_field-photo"] = Upload("photo.png", png_bytes, "image/png")
        res = form.submit()
        assert res.status_code == 302, res.location

    individual_without_photo.refresh_from_db()
    flex_file = individual_without_photo.flex_field_files.get()
    assert individual_without_photo.flex_fields["photo"] == flex_file.reference
    assert flex_file.content_bytes == png_bytes
    # attach_flex_files runs with update_raw_data=False on this path
    assert "photo" not in individual_without_photo.raw_data


def test_ind_changelist(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)
        assert res.status_code == 200, res.location
        assert f"Add {individual._meta.verbose_name}" not in res.text
        # filter by program
        res = app.get(url)
        assert res.status_code == 200, res.location


def test_ind_changelist_shows_latin_name_under_name(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    individual.flex_fields = {**individual.flex_fields, "full_name_latin": "Zvezdana Petrovic"}
    individual.save(update_fields=["flex_fields"])

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)

        assert res.status_code == 200, res.location
        assert individual.name in res.text
        assert "Zvezdana Petrovic" in res.text


def test_ind_changelist_hides_latin_name_when_absent(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    individual.flex_fields = {k: v for k, v in individual.flex_fields.items() if k != "full_name_latin"}
    individual.save(update_fields=["flex_fields"])

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url)

        assert res.status_code == 200, res.location
        assert individual.name in res.text


def test_ind_changelist_search_by_latin_name(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    # Charset-agnostic search: matching on the Latin spelling must find the individual, even
    # when the term does not appear in the (local-script) `name`.
    individual.flex_fields = {**individual.flex_fields, "full_name_latin": "Zvezdana Petrovic"}
    individual.save(update_fields=["flex_fields"])

    url = reverse("workspace:workspaces_countryindividual_changelist")
    with select_office(app, individual.country_office, individual.program):
        res = app.get(url, params={"q": "Zvezdana"})

        assert res.status_code == 200, res.location
        assert individual.name in res.text


def test_get_object_without_object_id(
    individual_admin: CountryIndividualAdmin,
    rf,
    mocker: MockerFixture,
) -> None:
    base = mocker.patch.object(BeneficiaryBaseAdmin, "get_object")

    assert individual_admin.get_object(rf.get("/"), None) is None

    base.assert_not_called()


@pytest.mark.parametrize(
    "error_type",
    [ValidationError, ValueError],
    ids=["validation-error", "value-error"],
)
def test_get_object_invalid_object_id(
    individual_admin: CountryIndividualAdmin,
    rf,
    mocker: MockerFixture,
    error_type: type[Exception],
) -> None:
    mocker.patch.object(BeneficiaryBaseAdmin, "get_object", return_value=None)
    mocker.patch.object(individual_admin_mod, "get_rdp_context", return_value=mocker.sentinel.rdp)
    mocker.patch.object(individual_admin, "_can_view_operation_findings", return_value=True)
    mocker.patch.object(individual_admin.model._meta.pk, "to_python", side_effect=error_type("invalid"))

    assert individual_admin.get_object(rf.get("/"), "invalid") is None


def test_ind_change_missing_object_redirects(app: "DjangoTestApp", individual: "CountryIndividual") -> None:
    url = reverse("workspace:workspaces_countryindividual_change", args=[2**63 - 1])

    with select_office(app, individual.country_office, individual.program):
        response = app.get(url, status=302)

    assert response.status_code == 302


@pytest.mark.parametrize("removed", [False, True], ids=["active", "removed"])
@pytest.mark.parametrize(
    "rdp_status",
    [Rdp.PushStatus.SUCCESS, Rdp.PushStatus.REVIEW_PENDING],
    ids=["historical", "review-pending"],
)
def test_ind_change_opens_related_individual_from_rdp_finding(
    app: "DjangoTestApp",
    program: "CountryProgram",
    rdp_status: Rdp.PushStatus,
    removed: bool,
) -> None:
    from testutils.factories import (
        BiometricRdpOperationFactory,
        BiometricRdpOperationFindingFactory,
        CountryIndividualFactory,
        RdpFactory,
    )

    from country_workspace.contrib.dedup_engine import FindingStatusCode
    from country_workspace.models import Batch, RdpOperation

    program.is_social_worker_program = True
    program.save(update_fields=["is_social_worker_program"])

    current = CountryIndividualFactory(
        household=None,
        batch__program=program,
        batch__country_office=program.country_office,
        batch__status=Batch.BatchStatus.COMPLETE,
        removed=rdp_status == Rdp.PushStatus.SUCCESS,
    )
    duplicate = CountryIndividualFactory(
        household=None,
        batch__program=program,
        batch__country_office=program.country_office,
        batch__status=Batch.BatchStatus.COMPLETE,
        removed=removed,
    )
    unrelated = CountryIndividualFactory(
        household=None,
        batch__program=program,
        batch__country_office=program.country_office,
        batch__status=Batch.BatchStatus.COMPLETE,
        removed=True,
    )

    rdp = RdpFactory(program=program, pushed_by=app._user, status=rdp_status)
    rdp.individuals.add(current)

    operation = BiometricRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)
    BiometricRdpOperationFindingFactory(
        operation=operation,
        finding_type=FindingStatusCode.DUPLICATE.name,
        individual=current,
        related_individual=duplicate,
    )

    with select_office(app, program.country_office, program):
        current_url = reverse("workspace:workspaces_countryindividual_change", args=[current.pk])
        response = app.get(current_url, params={"rdp_id": rdp.pk})

        findings_response = app.get(response.context["operation_findings"][0]["url"])
        duplicate_response = app.get(findings_response.context["page"][0]["related_individual_url"])

        assert duplicate_response.status_code == 200
        assert duplicate_response.context["original"].pk == duplicate.pk
        assert duplicate_response.context["selected_rdp"].pk == rdp.pk

        if removed:
            assert duplicate_response.context["has_change_permission"] is False
            assert duplicate_response.context["show_save_invalid"] is False
            assert 'name="_save_invalid"' not in duplicate_response.text

        unrelated_url = reverse("workspace:workspaces_countryindividual_change", args=[unrelated.pk])
        app.get(
            unrelated_url,
            params={"_changelist_filters": urlencode({"rdp_id": rdp.pk})},
            status=302,
        )


@pytest.mark.parametrize(
    ("is_social_worker_program", "related_removed"),
    [(False, True), (True, True), (False, False)],
    ids=["households", "people", "active-related"],
)
def test_findings_renders_individual_photos_with_rdp_context(
    app: "DjangoTestApp",
    program: "CountryProgram",
    user: "User",
    is_social_worker_program: bool,
    related_removed: bool,
) -> None:
    from testutils.factories import (
        BatchFactory,
        BiometricRdpOperationFactory,
        BiometricRdpOperationFindingFactory,
        CountryIndividualFactory,
        CountryProgramFactory,
        HouseholdFactory,
        RdpFactory,
    )
    from testutils.perms import user_grant_permissions

    from country_workspace.contrib.dedup_engine import FindingStatusCode
    from country_workspace.models import RdpOperation
    from country_workspace.models.flex_file import FlexFieldFile
    from country_workspace.utils.flex_files import write_flex_file

    program.is_social_worker_program = is_social_worker_program
    program.save(update_fields=["is_social_worker_program"])
    batch = BatchFactory(program=program)
    current, related, unrelated = (
        CountryIndividualFactory(
            batch=batch,
            household=(
                None if is_social_worker_program else HouseholdFactory(batch=batch, removed=removed, individuals=[])
            ),
            removed=removed,
        )
        for removed in (True, related_removed, True)
    )
    previous_rdp = RdpFactory(program=program, status=Rdp.PushStatus.SUCCESS, pushed_by=app._user)
    previous_rdp.add_beneficiaries(
        [
            member.pk if is_social_worker_program else member.household_id
            for member in (related, unrelated)
            if member.removed
        ],
        is_household=not is_social_worker_program,
    )
    rdp = RdpFactory(program=program, status=Rdp.PushStatus.SUCCESS, pushed_by=app._user)
    rdp.add_beneficiaries(
        [current.pk if is_social_worker_program else current.household_id],
        is_household=not is_social_worker_program,
    )
    operation = BiometricRdpOperationFactory(rdp=rdp, status=RdpOperation.Status.SUCCESS)
    BiometricRdpOperationFindingFactory(
        operation=operation,
        finding_type=FindingStatusCode.DUPLICATE.name,
        individual=current,
        related_individual=related,
    )

    old_reference = write_flex_file(related, "photo", b"old photo", "image/png", "old.png")
    old_photo_url = reverse("workspace:flex_file", args=[FlexFieldFile.parse_reference(old_reference)])
    photo_urls = []
    for member in (current, related, unrelated):
        reference = write_flex_file(member, "photo", PHOTO, "image/png", "photo.png")
        member.flex_fields["photo"] = reference
        member.save(update_fields=["flex_fields"])
        photo_urls.append(reverse("workspace:flex_file", args=[FlexFieldFile.parse_reference(reference)]))
    query = {"rdp_id": rdp.pk}
    findings_url = reverse("workspace:workspaces_countryrdp_findings", args=[rdp.pk, operation.pk])

    with select_office(app, program.country_office, program):
        response = app.get(findings_url)
        for member, url in zip((current, related), photo_urls[:2], strict=True):
            src = f"{url}?{urlencode(query)}"
            assert f'<img src="{src}"' in response.text
            assert f'<a href="{src}"' in response.text
            assert app.get(src).body == PHOTO
            detail_url = reverse("workspace:workspaces_countryindividual_change", args=[member.pk], query=query)
            detail = app.get(detail_url)
            assert detail.context["has_change_permission"] is False
            assert f'<img src="{src}"' in detail.text
            assert f'<a href="{src}"' in detail.text
            if member.removed:
                app.get(url, status=404)
            else:
                assert app.get(url).body == PHOTO
        app.get(photo_urls[2], params=query, status=404)
        app.get(old_photo_url, params=query, status=404)

    other_program = CountryProgramFactory(country_office=program.country_office)
    with select_office(app, program.country_office, other_program):
        app.get(photo_urls[1], params=query, status=404)

    with user_grant_permissions(user, "workspaces.view_countryindividual", program):
        app.set_user(user)
        with select_office(app, program.country_office, program):
            app.get(photo_urls[1], params=query, status=404)


def test_save_flex_fields_rechecks_edited_identity(individual_admin, mocker: MockerFixture) -> None:
    from hope_flex_fields.fields import IdentityField
    from testutils.factories import CountryIndividualFactory, DataCheckerFactory

    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    checker = DataCheckerFactory(fields=[("uid", IdentityField)])
    first = CountryIndividualFactory(
        batch__program__individual_checker=checker, household=None, flex_fields={"uid": "A"}
    )
    second = CountryIndividualFactory(batch=first.batch, household=None, flex_fields={"uid": "B"})
    detect_and_mark_collisions_for_batch(first.batch)
    form = checker.get_form_class()(data={"uid": "B"}, initial=first.flex_fields)
    form.fields["uid"].disabled = False
    assert form.is_valid()
    mocker.patch("country_workspace.workspaces.admin.hh_ind.messages.success")
    assert individual_admin._save_flex_fields(mocker.Mock(), first, form, form_valid=True)
    second.refresh_from_db()
    assert first.errors["identity"] == second.errors["identity"]
