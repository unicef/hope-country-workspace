import pytest
from django import forms
from django.urls import reverse
from django.utils import timezone
from hope_flex_fields.models import DataChecker
from testutils.factories import (
    CountryProgramFactory,
    DataCheckerFactory,
    HouseholdFactory,
    MappingImporterFactory,
    RdpFactory,
    SuperUserFactory,
)
from testutils.perms import user_grant_permissions
from testutils.utils import select_office

from country_workspace.contrib.hope import constants
from country_workspace.models import MappingImporter, Rdp, UserRole

pytestmark = pytest.mark.django_db


@pytest.fixture
def app(django_app_factory, settings):
    settings.CSRF_COOKIE_SECURE = False
    app = django_app_factory(csrf_checks=True)
    app.set_user(SuperUserFactory())
    return app


def _page(app, program, step=""):
    url = reverse("workspace:workspaces_countryprogram_setup_wizard", args=[program.pk])
    return app.get(f"{url}?step={step}").forms["programme-setup"]


def _next(form, action):
    return form.submit("action", value=action).follow().forms["programme-setup"]


@pytest.mark.parametrize("social", [False, True])
def test_review_skips_field_steps_and_only_saves_once(app, social):
    program = CountryProgramFactory(is_social_worker_program=social, individual_checker=None)
    checker = DataCheckerFactory(name=constants.PEOPLE_CHECKER_NAME if social else constants.INDIVIDUAL_CHECKER_NAME)
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        old = _next(settings, "review")
        review = _page(app, program, "review")
        assert old["review_id"].value != review["review_id"].value
        old.submit("action", value="cancel")
        old.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker is None
        assert program.alien_validation_enabled
        assert review.submit("action", value="save").location.endswith(program.get_change_url())
        program.refresh_from_db()
        assert program.individual_checker == checker
        assert not program.alien_validation_enabled
        page = _next(_page(app, program), "review")
        assert "No changes to save" in page.text
        assert not page.response.html.select_one('#programme-setup [value="save"]')


@pytest.fixture
def source():
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("age", forms.IntegerField)])
    program = CountryProgramFactory(individual_checker=checker)
    mapping = MappingImporterFactory(office=program.country_office, data_checker=checker, rules="years=age")
    return program, mapping


def _copy_review(app, program):
    fields = _page(app, program, "individual")
    fields["flex_fields__age_label"] = "Local age"
    return _next(fields, "review")


def test_edit_preserves_name_and_only_copies_selected_mapping(app, source):
    program, mapping = source
    MappingImporterFactory(office=program.country_office, data_checker=program.individual_checker, name="Z")
    foreign = MappingImporterFactory(data_checker=program.individual_checker, name="Foreign")
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        assert foreign.name not in review.text
        review["name-individual_checker"] = "Local checker"
        review.get("copy", index=0).checked = True
        review = _next(_next(review, "individual"), "review")
        assert review["name-individual_checker"].value == "Local checker"
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker.name == "Local checker"
        copy = program.individual_checker.mapping_importers.get()
        assert (copy.name, copy.rules, copy.description) == (f"{mapping.name} (2)", mapping.rules, mapping.description)
        assert copy.office == program.country_office
        assert copy.created_by_id
        assert mapping.data_checker.mapping_importers.filter(pk=mapping.pk).exists()


def test_changed_mapping_rolls_back_configuration(app, source):
    program, mapping = source
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        review["copy"] = True
        MappingImporter.objects.filter(pk=mapping.pk).update(rules="new=age")
        retry = review.submit("action", value="save").forms["programme-setup"]
        assert "Review the configuration again" in retry.text
        assert "new=age" in retry.text
        assert not retry["copy"].checked
        program.refresh_from_db()
        assert program.individual_checker == mapping.data_checker
        assert not DataChecker.objects.filter(name=review["name-individual_checker"].value).exists()


@pytest.mark.parametrize("view", [True, False])
def test_mapping_rights_are_independent_of_programme_changes(app, user, source, view):
    program, mapping = source
    permissions = ["workspaces.change_countryprogram"]
    if view:
        permissions.append("country_workspace.view_mappingimporter")
    app.set_user(user)
    with (
        user_grant_permissions(user, permissions, program),
        select_office(app, program.country_office, program),
    ):
        review = _copy_review(app, program)
        assert (mapping.name in review.text) is view
        assert (mapping.rules in review.text) is view
        assert "copy" not in review.fields
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker != mapping.data_checker
        assert not program.individual_checker.mapping_importers.exists()


def test_assignment_to_standard_warns_about_lost_targets_without_copy(app, source):
    _, mapping = source
    current = DataCheckerFactory(fields=[("legacy", forms.CharField)])
    program = CountryProgramFactory(country_office=mapping.office, individual_checker=current)
    MappingImporterFactory(office=mapping.office, data_checker=current, rules="external=legacy")
    with select_office(app, program.country_office, program):
        settings = _page(app, program)
        settings["individual_checker"] = str(mapping.data_checker_id)
        review = _next(settings, "review")
        assert "copy" not in review.fields
        assert "external=legacy" in review.response.html.select_one("#programme-setup .form-row p code").text
        review.submit("action", value="save")
        program.refresh_from_db()
        assert program.individual_checker == mapping.data_checker


def test_expired_change_role_cannot_save_with_active_view_role(app, user):
    program = CountryProgramFactory()
    app.set_user(user)
    with (
        user_grant_permissions(user, "workspaces.change_countryprogram", program) as editor,
        user_grant_permissions(user, "workspaces.view_countryprogram", program),
        select_office(app, program.country_office, program),
    ):
        settings = _page(app, program)
        settings["alien_validation_enabled"] = False
        review = _next(settings, "review")
        UserRole.objects.filter(group=editor.group).update(expires=timezone.localdate())
        review.submit("action", value="save", status=403)
        program.refresh_from_db()
        assert program.alien_validation_enabled


def test_new_rdp_blocks_save_and_keeps_edits(app, source):
    program, mapping = source
    HouseholdFactory(batch__program=program, last_checked=timezone.now())
    with select_office(app, program.country_office, program):
        review = _copy_review(app, program)
        assert "all checked active records" in review.text
        RdpFactory(program=program, status=Rdp.PushStatus.FAILURE)
        blocked = review.submit("action", value="save").forms["programme-setup"]
        assert "unfinished RDP" in blocked.text
        assert not blocked.response.html.select_one('#programme-setup [value="save"]')
        assert _next(blocked, "individual")["flex_fields__age_label"].value == "Local age"
        program.refresh_from_db()
        assert program.individual_checker == mapping.data_checker
