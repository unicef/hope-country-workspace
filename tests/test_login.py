from typing import TYPE_CHECKING

import pytest
from django.contrib.auth import authenticate
from django.urls import reverse
from testutils.factories import SuperUserFactory, UserFactory
from testutils.perms import get_group

from country_workspace.config import env, settings as cw_settings
from country_workspace.models import User

if TYPE_CHECKING:
    from django_webtest import DjangoTestApp
    from django_webtest.pytest_plugin import MixinWithInstanceVariables
    from django.conf import LazySettings

    from responses import RequestsMock

pytestmark = [pytest.mark.django_db]


@pytest.fixture
def app(
    django_app_factory: "MixinWithInstanceVariables",
    mocked_responses: "RequestsMock",
    settings: "LazySettings",
) -> "DjangoTestApp":
    settings.SUPERUSERS = ["superuser"]
    UserFactory(username="superuser", is_staff=False, is_superuser=False)
    UserFactory(username="user", is_staff=False, is_superuser=False)
    return django_app_factory(csrf_checks=False)


def test_login_enable_superuser(app: "DjangoTestApp", settings: "LazySettings") -> None:
    settings.FLAGS = {"LOCAL_LOGIN": [("boolean", True)]}

    url = reverse("workspace:login")
    res = app.get(url)
    res.forms["login-form"]["username"] = "superuser"
    res.forms["login-form"]["password"] = "password"
    res.forms["login-form"].submit().follow()
    # check the pipeline
    assert User.objects.filter(
        is_staff=True,
        is_superuser=True,
        is_active=True,
        username="superuser",
    ).exists()


def test_login_usse(app: "DjangoTestApp", settings: "LazySettings") -> None:
    settings.FLAGS = {"LOCAL_LOGIN": [("boolean", True)]}

    url = reverse("workspace:login")
    res = app.get(url)
    res.forms["login-form"]["username"] = "user"
    res.forms["login-form"]["password"] = "password"
    res.forms["login-form"].submit().follow()
    # check the pipeline
    assert User.objects.filter(
        is_staff=False,
        is_superuser=False,
        is_active=True,
        username="user",
    ).exists()


def test_sso_login_uses_post(client, settings: "LazySettings") -> None:
    """social-auth-app-django >= 6 accepts `social:begin` only as a CSRF-protected POST."""
    settings.DEBUG = True
    begin = reverse("social:begin", kwargs={"backend": "azuread-tenant-oauth2"})
    assert client.get(begin).status_code == 405

    for url in (reverse("workspace:login"), reverse("admin:login")):
        response = client.get(url)
        assert response.status_code == 200
        content = response.content.decode()
        assert f'action="{begin}"' in content
        assert f'href="{begin}"' not in content


def test_default_authentication_backends(settings: "LazySettings") -> None:
    settings.AUTHENTICATION_BACKENDS = list(cw_settings.AUTHENTICATION_BACKENDS)
    for backend in env("EXTRA_AUTHENTICATION_BACKENDS"):
        settings.AUTHENTICATION_BACKENDS.remove(backend)

    staff = UserFactory(is_staff=True)
    permission = "hope_flex_fields.view_datachecker"
    staff.groups.add(get_group(permissions=[permission]))
    assert staff.has_perm(permission)

    for user in (staff, SuperUserFactory()):
        assert user.check_password(user._password)
        assert authenticate(username=user.username, password=user._password) is None
