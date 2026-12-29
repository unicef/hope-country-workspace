from django.conf import settings
from django.urls import reverse


def test_reverse() -> None:
    assert reverse("admin:index") == f"/{settings.ADMIN_PANEL_URL}/"
    assert reverse("workspace:index") == "/"
