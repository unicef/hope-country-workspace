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
from country_workspace.workspaces.admin.program.draft import new_draft
from country_workspace.workspaces.admin.program.forms import FieldTableForm
from country_workspace.workspaces.admin.program.save import prepare_review, save_configuration, suggested_names

pytestmark = pytest.mark.django_db


def _table(checker, data=None, *, step=None, columns=(), defaults=None):
    members = [(m, list(m.fieldset.get_fields())) for m in checker.members.select_related("fieldset")]
    return FieldTableForm(data, members=members, step=step or {}, columns=list(columns), defaults=defaults or {})


def _render(table):
    html = render_to_string("workspace/program/wizard/field_table.html", {"table": table})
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
    data = {"flex_fields__email_label": "Contact", "flex_fields__email_show": "on", "flex_fields__email_default": "on"}
    form = _table(checker, data)
    assert form.is_valid(), form.errors
    assert form.apply(step) == ["email"]
    assert step == {
        "fields": {"email": {"label": "Contact", "required": False}},
        "columns": {"flex_fields__email": True},
    }
    del data["flex_fields__email_default"]
    assert _data(_render(_table(checker, step=step))) == data
    reverted = _table(checker, original, step=step)
    assert reverted.is_valid(), reverted.errors
    reverted.apply(step)
    assert not step

    form.apply(step)
    names = suggested_names(program, prepare_review(program, draft))
    assert program.individual_checker_id == checker.pk
    save_configuration(program, json.loads(json.dumps(draft)), draft["review"]["id"], names, can_change=lambda p: True)
    program.refresh_from_db()
    assert program.individual_checker_id != checker.pk
    assert program.individual_columns == "name\nid\nflex_fields__email"
    assert program.individual_checker.fieldsets.get().fields.get().attrs["label"] == "Contact"
    assert checker.fieldsets.get().fields.get().attrs == {"required": True}


@pytest.mark.parametrize("group", [constants.DOCUMENT_FIELDSET_NAME, constants.ACCOUNT_FIELDSET_NAME])
def test_repeated_groups_are_read_only_with_independent_defaults_and_columns(group):
    checker = DataCheckerFactory()
    parent = FieldsetFactory()
    FlexFieldFactory(fieldset=parent, name="number", definition__field_type=forms.CharField)
    template = FieldsetFactory(name=group, extends=parent)
    for prefix in ["one_", "two_%s_alt"]:
        DataCheckerFieldsetFactory(checker=checker, fieldset=template, prefix=prefix)
    html = _render(_table(checker))
    assert len(html.select("tbody tr")) == 2
    assert not html.select('input[name$="_label"], input[name$="_required"]')
    data = {"flex_fields__one_number_show": "on", "flex_fields__two_number_alt_default": "on"}
    form = _table(checker, data)
    assert form.is_valid(), form.errors
    step = {}
    assert form.apply(step) == ["two_number_alt"]
    assert step == {"columns": {"flex_fields__one_number": True}}
    for key in ["label", "required", "type", "name"]:
        forged = _table(checker, {**data, f"flex_fields__one_number_{key}": "false"})
        assert not forged.is_valid()
        assert "read-only" in str(forged.non_field_errors())


def test_default_selection_never_writes_values():
    checker = DataCheckerFactory(
        fields=[("age", forms.IntegerField), ("active", forms.BooleanField), ("uid", IdentityField)]
    )
    step = {"set_defaults": {"active": False}, "clear_defaults": ["uid"]}
    defaults = {"active": True, "age": 0, "uid": "old"}
    html = _render(_table(checker, step=step, defaults=defaults))
    assert [row.select("td")[3].get_text(strip=True) for row in html.select("tbody tr")] == ["False", "0", "—"]
    assert not html.select('[name="flex_fields__uid_default"]')
    data = _data(html)
    form = _table(checker, data, step=step, defaults=defaults)
    assert form.is_valid(), form.errors
    assert not form.apply(step)
    assert step == {"set_defaults": {"active": False}, "clear_defaults": ["uid"]}
    assert not _table(checker, {**data, "flex_fields__uid_default": "on"}).is_valid()


@pytest.mark.parametrize("name", ["local_name", "Local Name"])
def test_new_field_is_edited_in_place(name):
    program = CountryProgramFactory()
    definition = FieldDefinitionFactory(field_type=forms.CharField)
    draft = new_draft()
    scope = BeneficiaryScope.INDIVIDUAL
    step = draft["beneficiaries"][scope] = {
        "new_fields": {name: {"definition_id": definition.pk, "member_id": None, "label": "Local", "required": False}}
    }
    (item,) = prepare_review(program, draft).beneficiaries[scope].fieldsets
    form = FieldTableForm(
        {"flex_fields__local_name_label": "Local name", "flex_fields__local_name_required": "on"},
        members=[(item.member, item.new_fields)],
        step=step,
        columns=[],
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


def test_noop_keeps_hidden_columns_and_undo_state():
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    step = {"removed_fieldsets": [11], "columns": {"flex_fields__removed_country": True}}
    columns = ["legacy", "flex_fields__email", "name"]
    data = _data(_render(_table(checker, step=step, columns=columns)))
    form = _table(checker, data, step=step, columns=columns)
    assert form.is_valid(), form.errors
    form.apply(step)
    assert step == {"removed_fieldsets": [11], "columns": {"flex_fields__removed_country": True}}
