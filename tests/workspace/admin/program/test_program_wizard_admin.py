from types import SimpleNamespace

import pytest
from django import forms

from country_workspace.workspaces.admin.program import CountryProgramAdmin
from country_workspace.workspaces.admin.program_wizard import get_wizard_scopes
from testutils.factories import (
    DataCheckerFactory,
    DataCheckerFieldsetFactory,
    FieldDefinitionFactory,
    FieldsetFactory,
    FlexFieldFactory,
)

pytestmark = pytest.mark.django_db


def _checker_with_field(name: str = "field"):
    checker = DataCheckerFactory()
    fs = FieldsetFactory()
    fd = FieldDefinitionFactory(field_type=forms.CharField)
    FlexFieldFactory(fieldset=fs, name=name, definition=fd)
    DataCheckerFieldsetFactory(checker=checker, fieldset=fs, prefix="")
    return checker


def test_can_configure_returns_false_without_original():
    button = SimpleNamespace(context={})
    assert CountryProgramAdmin._can_configure(button, object()) is False


def test_get_or_clone_checker_reuses_program_specific_checker(program_admin, program):
    scope = get_wizard_scopes(program)[0]
    template = DataCheckerFactory()
    own_checker = DataCheckerFactory()
    setattr(program, scope.checker_attr, own_checker)

    result = program_admin._get_or_clone_checker(program=program, scope=scope, template=template)

    assert result.pk == own_checker.pk


def test_get_or_clone_checker_clones_checker_shared_with_template(program_admin, program):
    scope = get_wizard_scopes(program)[0]
    template = _checker_with_field()
    setattr(program, scope.checker_attr, template)

    result = program_admin._get_or_clone_checker(program=program, scope=scope, template=template)

    assert result.pk != template.pk
    program.refresh_from_db()
    assert getattr(program, scope.checker_attr).pk == result.pk
    template.refresh_from_db()
    assert template.members.count() == 1


def test_get_or_clone_checker_clones_when_program_has_no_checker(program_admin, program):
    scope = get_wizard_scopes(program)[0]
    template = _checker_with_field()
    setattr(program, scope.checker_attr, None)

    result = program_admin._get_or_clone_checker(program=program, scope=scope, template=template)

    assert result.pk != template.pk
    program.refresh_from_db()
    assert getattr(program, scope.checker_attr).pk == result.pk
