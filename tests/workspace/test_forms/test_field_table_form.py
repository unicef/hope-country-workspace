import json

import pytest
from bs4 import BeautifulSoup
from django import forms
from django.template.loader import render_to_string
from hope_flex_fields.fields import IdentityField
from testutils.factories import (
    CountryProgramFactory,
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)

from country_workspace.contrib.hope import constants
from country_workspace.models.program import BeneficiaryScope
from country_workspace.workspaces.admin.program.wizard.draft import new_draft
from country_workspace.workspaces.admin.program.wizard.forms import FieldTableForm
from country_workspace.workspaces.admin.program.wizard.save import prepare_review, save_configuration

pytestmark = pytest.mark.django_db


def _table(checker, data=None, *, step=None, defaults=None):
    members = [(m, list(m.fieldset.get_fields())) for m in checker.members.select_related("fieldset")]
    return FieldTableForm(data, members=members, step=step or {}, defaults=defaults or {})


def _render(table):
    html = render_to_string("workspace/program/wizard/field_table.html", {"table": table, "form": {"table": table}})
    return BeautifulSoup(html, "html.parser")


def _data(html):
    return {i["name"]: i.get("value", "on") for i in html.select('input[type="text"], input[checked]')}


def test_changes_are_reversible_and_only_saved_after_review():
    checker = DataCheckerFactory(name=constants.INDIVIDUAL_CHECKER_NAME, fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": True})
    program = CountryProgramFactory(individual_checker=checker)
    draft = new_draft()
    step = draft["beneficiaries"][BeneficiaryScope.INDIVIDUAL] = {}
    original = _data(_render(_table(checker)))
    data = {"flex_fields__email_label": "Contact"}
    form = _table(checker, data)
    assert form.is_valid(), form.errors
    form.apply(step)
    assert step == {"fields": {"email": {"label": "Contact", "required": False}}}
    assert _data(_render(_table(checker, step=step))) == data
    reverted = _table(checker, original, step=step)
    assert reverted.is_valid(), reverted.errors
    reverted.apply(step)
    assert not step

    form.apply(step)
    prepare_review(program, draft)
    assert program.individual_checker_id == checker.pk
    save_configuration(program, json.loads(json.dumps(draft)), draft["review"]["id"], can_change=lambda p: True)
    program.refresh_from_db()
    assert program.individual_checker_id != checker.pk
    assert program.individual_columns == "name\nid"
    assert program.individual_checker.fieldsets.get().fields.get().attrs["label"] == "Contact"
    assert checker.fieldsets.get().fields.get().attrs == {"required": True}


@pytest.mark.parametrize("group", [constants.DOCUMENT_FIELDSET_NAME, constants.ACCOUNT_FIELDSET_NAME])
def test_repeated_groups_are_read_only_with_independent_defaults(group):
    checker = DataCheckerFactory()
    parent = FieldsetFactory()
    FlexFieldFactory(fieldset=parent, name="number", definition__field_type=forms.CharField)
    template = FieldsetFactory(name=group, extends=parent)
    for prefix in ["one_", "two_%s_alt"]:
        DataCheckerFieldsetFactory(checker=checker, fieldset=template, prefix=prefix)
    form = _table(checker, {}, defaults={"two_number_alt": "123"})
    assert form.is_valid(), form.errors
    html = _render(form)
    assert len(html.select("tbody tr")) == 2
    assert not html.select('input[name$="_label"], input[name$="_required"]')
    assert "Set" in html.select_one('#default-one_number [value="edit_default:one_number"]').text
    assert "123" in html.select_one('#default-two_number_alt [value="edit_default:two_number_alt"]').text
    step = {}
    form.apply(step)
    assert not step
    for key in ["label", "required", "type", "name", "show"]:
        forged = _table(checker, {f"flex_fields__one_number_{key}": "false"})
        assert not forged.is_valid()
        assert "read-only" in str(forged.non_field_errors())


def test_table_edits_leave_defaults_unchanged():
    checker = DataCheckerFactory(
        fields=[
            ("age", forms.IntegerField),
            ("active", forms.BooleanField),
            ("uid", IdentityField),
            ("city", forms.CharField),
        ]
    )
    step = {"set_defaults": {"active": False}, "clear_defaults": ["city"]}
    defaults = {"active": True, "age": 0, "uid": "old", "city": "Santiago"}
    table = _table(checker, step=step, defaults=defaults)
    assert table.defaults["active"].default is False
    assert table.defaults["age"].default == 0
    assert not table.defaults["uid"].can_default
    html = _render(table)
    assert len(html.select("thead th")) == 5
    assert "Set" in html.select_one('#default-city [value="edit_default:city"]').text
    assert not html.select_one('[value="clear_default:city"]')
    assert not html.select('[name$="_default"]')
    data = _data(html)
    form = _table(checker, data, step=step, defaults=defaults)
    assert form.is_valid(), form.errors
    form.apply(step)
    assert step == {"set_defaults": {"active": False}, "clear_defaults": ["city"]}
    assert not _table(checker, {**data, "flex_fields__age_default": "on"}).is_valid()


@pytest.mark.parametrize("name", ["local_name", "Local Name"])
def test_new_field_is_edited_in_place(name):
    program = CountryProgramFactory()
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    draft = new_draft()
    scope = BeneficiaryScope.INDIVIDUAL
    step = draft["beneficiaries"][scope] = {
        "new_fields": {name: {"definition_id": definition.pk, "label": "Local", "required": False}}
    }
    (item,) = prepare_review(program, draft).beneficiaries[scope].fieldsets
    form = FieldTableForm(
        {"flex_fields__local_name_label": "Local name", "flex_fields__local_name_required": "on"},
        members=[(item.member, item.new_fields)],
        step=step,
        defaults={},
    )
    assert form.is_valid(), form.errors
    form.apply(step)
    (item,) = prepare_review(program, draft).beneficiaries[scope].fieldsets
    assert item.new_fields[0].attrs == {"label": "Local name", "required": True}


@pytest.mark.parametrize("required", [0, None, ""])
def test_unchanged_optional_field_does_not_create_an_edit(required):
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    checker.fieldsets.get().fields.update(attrs={"required": required})
    data = _data(_render(_table(checker)))
    assert "flex_fields__email_required" not in data
    step = {}
    _table(checker, data).apply(step)
    assert not step
