import io
from typing import TYPE_CHECKING

import pytest
import xlsxwriter
from django.urls import reverse
from webtest import Upload

from country_workspace.contrib.hope.geo import Admin2Choice

if TYPE_CHECKING:
    from django_webtest.pytest_plugin import MixinWithInstanceVariables
    from hope_flex_fields.models import DataChecker, Fieldset
    from testutils.types import CWTestApp

    from country_workspace.models import Office, User

pytestmark = [pytest.mark.admin, pytest.mark.django_db]


@pytest.fixture
def app(django_app_factory: "MixinWithInstanceVariables", admin_user: "User") -> "CWTestApp":
    django_app = django_app_factory(csrf_checks=False)
    django_app.set_user(admin_user)
    django_app._user = admin_user
    return django_app


def _office_with_area(p_code: str) -> "Office":
    from testutils.factories import AreaFactory, AreaTypeFactory, CountryFactory, OfficeFactory

    country = CountryFactory.create()
    office = OfficeFactory(countries=[country])
    area_type = AreaTypeFactory.create(country=country, area_level=2, name=f"Subregion {p_code}")
    AreaFactory.create(area_type=area_type, p_code=p_code, name=f"Area {p_code}")
    return office


@pytest.fixture
def office() -> "Office":
    return _office_with_area("AAA21")


@pytest.fixture
def other_office() -> "Office":
    return _office_with_area("ZZZ21")


@pytest.fixture
def fieldset() -> "Fieldset":
    from testutils.factories import FieldDefinitionFactory, FieldsetFactory, FlexFieldFactory

    fs = FieldsetFactory()
    FlexFieldFactory(
        fieldset=fs,
        name="admin2",
        definition=FieldDefinitionFactory(name="office-scoped-admin2", field_type=Admin2Choice),
        attrs={"required": False},
    )
    return fs


@pytest.fixture
def checker(fieldset: "Fieldset") -> "DataChecker":
    from testutils.factories import DataCheckerFactory

    dc = DataCheckerFactory()
    dc.fieldsets.add(fieldset)
    return dc


def _xlsx(rows: list[dict[str, str]]) -> bytes:
    out = io.BytesIO()
    workbook = xlsxwriter.Workbook(out, {"in_memory": True})
    sheet = workbook.add_worksheet()
    headers = list(rows[0])
    for col, header in enumerate(headers):
        sheet.write(0, col, header)
    for row_no, row in enumerate(rows, 1):
        for col, header in enumerate(headers):
            sheet.write(row_no, col, row[header])
    workbook.close()
    return out.getvalue()


@pytest.mark.parametrize(
    ("url_name", "obj_fixture"),
    [
        ("admin:hope_flex_fields_datachecker_test", "checker"),
        ("admin:hope_flex_fields_fieldset_test", "fieldset"),
    ],
)
def test_test_action_validates_admin_areas_against_selected_office(
    app: "CWTestApp",
    request: pytest.FixtureRequest,
    office: "Office",
    other_office: "Office",
    url_name: str,
    obj_fixture: str,
) -> None:
    obj = request.getfixturevalue(obj_fixture)
    url = reverse(url_name, args=[obj.pk])

    res = app.get(url)
    assert "office-form" in res.forms

    res = app.post(url, {"office-tenant": office.pk, "admin2": "AAA21"})
    assert "Valid" in res.text
    assert "Please correct the errors below" not in res.text
    assert "selected_tenant" not in app.cookies  # Workspace selection is unchanged

    res = app.post(url, {"office-tenant": other_office.pk, "admin2": "AAA21"})
    assert "Please correct the errors below" in res.text


def test_test_action_preselects_workspace_office(
    app: "CWTestApp", checker: "DataChecker", office: "Office", other_office: "Office"
) -> None:
    from django.core.signing import get_cookie_signer

    signed = get_cookie_signer().sign(office.slug)
    app.set_cookie("selected_tenant", signed)
    url = reverse("admin:hope_flex_fields_datachecker_test", args=[checker.pk])

    res = app.get(url)
    assert res.forms["office-form"]["office-tenant"].value == str(office.pk)
    assert res.forms["test"]["office-tenant"].value == str(office.pk)

    # Choosing another Office for the action does not change the Workspace selection.
    res = app.get(url, {"office-tenant": other_office.pk})
    assert res.forms["office-form"]["office-tenant"].value == str(other_office.pk)
    assert app.cookies["selected_tenant"].strip('"') == signed


def test_office_selector_hidden_without_admin_area_fields(app: "CWTestApp") -> None:
    from testutils.factories import DataCheckerFactory, FieldsetFactory, FlexFieldFactory

    fs = FieldsetFactory()
    FlexFieldFactory(fieldset=fs, name="address")
    dc = DataCheckerFactory()
    dc.fieldsets.add(fs)

    res = app.get(reverse("admin:hope_flex_fields_datachecker_test", args=[dc.pk]))
    assert "office-form" not in res.forms


def test_validate_file_uses_selected_office(
    app: "CWTestApp", checker: "DataChecker", office: "Office", other_office: "Office"
) -> None:
    url = reverse("admin:hope_flex_fields_datachecker_validate", args=[checker.pk])
    content = _xlsx([{"admin2": "AAA21"}])

    res = app.get(url)
    form = res.forms["validate-form"]
    form["office-tenant"] = str(office.pk)
    form["file"] = Upload("data.xlsx", content)
    res = form.submit()
    assert "Ok" in res.text

    res = app.get(url)
    form = res.forms["validate-form"]
    form["office-tenant"] = str(other_office.pk)
    form["file"] = Upload("data.xlsx", content)
    res = form.submit()
    assert "Select a valid choice" in res.text
