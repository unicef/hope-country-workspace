# mypy: disable-error-code="union-attr"
from typing import TYPE_CHECKING

import pytest
from constance import config
from django.test.client import RequestFactory
from django.urls import reverse
from django_webtest import DjangoTestApp
from django_webtest.pytest_plugin import MixinWithInstanceVariables
from testutils.factories import DataCheckerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import Group
    from django.http import HttpRequest


@pytest.fixture
def group() -> "Group":
    from testutils.factories import GroupFactory

    return GroupFactory()


@pytest.fixture
def app(django_app_factory: MixinWithInstanceVariables, rf: RequestFactory) -> DjangoTestApp:
    from testutils.factories import SuperUserFactory

    django_app = django_app_factory(csrf_checks=False)
    admin_user = SuperUserFactory(username="superuser")
    django_app.set_user(admin_user)
    django_app._user = admin_user
    request: HttpRequest = rf.get("/")
    request.user = admin_user
    return django_app


def test_save_constance(app: DjangoTestApp, group: "Group") -> None:
    url = reverse("admin:constance_config_changelist")
    res = app.get(url)
    res = res.forms["changelist-form"].submit()
    assert res.status_code == 302


def test_checker_defaults_preserve_missing_selection(app: DjangoTestApp, group: "Group") -> None:
    url = reverse("admin:constance_config_changelist")
    checker = DataCheckerFactory()
    pk = checker.pk
    key = "DEFAULT_INDIVIDUAL_DATACHECKER_PK"
    form = app.get(url).forms["changelist-form"]
    assert form[key].value == "0"
    form.select(key, text=checker.name)
    assert form.submit().status_code == 302
    assert pk == config.DEFAULT_INDIVIDUAL_DATACHECKER_PK

    checker.delete()
    form = app.get(url).forms["changelist-form"]
    assert form[key].value == str(pk)
    form["CHUNK_SIZE_FOR_VALIDATION_TASK"] = "101"
    assert form.submit().status_code == 302
    assert pk == config.DEFAULT_INDIVIDUAL_DATACHECKER_PK

    form = app.get(url).forms["changelist-form"]
    form.select(key, text="---------")
    assert form.submit().status_code == 302
    assert config.DEFAULT_INDIVIDUAL_DATACHECKER_PK == 0
