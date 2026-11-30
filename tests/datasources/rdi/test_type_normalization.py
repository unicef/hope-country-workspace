from pathlib import Path

import pytest
from django import forms
from django.core.files import File
from hope_flex_fields.fields import IdentityField
from openpyxl import Workbook
from pytest_mock import MockerFixture
from testutils.factories import BatchFactory, DataCheckerFactory, IndividualFactory, ProgramFactory
from testutils.factories.program import BeneficiaryGroupFactory

from country_workspace.constants import HOUSEHOLD_ROLE_REF_FIELDS
from country_workspace.contrib.hope.phone_numbers import PhoneNumberField
from country_workspace.datasources.rdi.config import SheetName
from country_workspace.datasources.rdi.processors import import_from_rdi
from country_workspace.models import User
from country_workspace.utils.import_flow.collector_identity import compute_collector_hash


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _mock_bitcaster_dispatch(mocker: MockerFixture):
    return mocker.patch("country_workspace.notifications.handlers.send_bitcaster_event_task.delay")


def test_rdi_people_import_normalizes_numeric_text_fields(tmp_path: Path, user: User, mocker: MockerFixture) -> None:
    program = ProgramFactory(
        beneficiary_group=BeneficiaryGroupFactory(master_detail=False),
        individual_checker=DataCheckerFactory(
            fields=[
                ("individual_id", forms.CharField),
                ("full_name", forms.CharField),
                ("phone_no", PhoneNumberField),
                ("age", forms.IntegerField),
                ("uid", IdentityField),
            ]
        ),
        system_fields={},
    )
    rows = [
        {"individual_id": 1, "pp_full_name": "Alice", "pp_phone_no": 9328772, "pp_age": 30, "pp_uid": 42},
        {"individual_id": 2, "pp_full_name": "Bob", "pp_phone_no": "00123", "pp_age": 31, "pp_uid": "42"},
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SheetName.PEOPLE
    sheet.append(list(rows[0]))
    for row in rows:
        sheet.append(list(row.values()))
    path = tmp_path / "people.xlsx"
    workbook.save(path)
    workbook.close()

    with path.open("rb") as stream:
        job = mocker.Mock(
            program=program,
            owner=user,
            file=File(stream),
            config={
                "batch_name": "People import",
                "master_detail": False,
                "beneficiary_id_column": "individual_id",
                "people_prefix": "pp_",
                "first_line": 2,
                "validate_after_import": False,
            },
        )
        assert import_from_rdi(job) == {"people": 2}

    alice, bob = job.batch.individual_set.order_by("pk")
    assert [alice.raw_data, bob.raw_data] == rows
    assert alice.flex_fields == {
        "individual_id": 1,
        "full_name": "Alice",
        "phone_no": "9328772",
        "age": 30,
        "uid": 42,
    }
    assert bob.flex_fields == {
        "individual_id": 2,
        "full_name": "Bob",
        "phone_no": "00123",
        "age": 31,
        "uid": "42",
    }
    assert alice.household_id is bob.household_id is None
    assert not job.batch.household_set.exists()
    assert not alice.errors
    assert not bob.errors
    assert alice.last_checked is bob.last_checked is None


def test_rdi_master_detail_import_preserves_reused_collector_reference(
    tmp_path: Path, user: User, mocker: MockerFixture
) -> None:
    refs = HOUSEHOLD_ROLE_REF_FIELDS
    program = ProgramFactory(
        beneficiary_group=BeneficiaryGroupFactory(master_detail=True),
        household_checker=DataCheckerFactory(
            fields=[(name, forms.CharField) for name in ("household_id", "household_name", "address", *refs)]
        ),
        individual_checker=DataCheckerFactory(
            fields=[
                ("household_id", forms.CharField),
                ("individual_id", forms.CharField),
                ("full_name", forms.CharField),
                ("phone_no", PhoneNumberField),
                ("relationship", forms.CharField),
                ("role", forms.CharField),
            ]
        ),
        system_fields={},
    )
    collector_fields = {
        "household_id": 0,
        "individual_id": 99,
        "full_name": "External Collector",
        "phone_no": 3456789,
        "relationship": "NON_BENEFICIARY",
        "role": "PRIMARY",
    }
    collector = IndividualFactory(
        batch=BatchFactory(program=program, country_office=program.country_office),
        household=None,
        flex_fields=collector_fields,
        raw_data=collector_fields,
        identity_hash=compute_collector_hash(collector_fields),
    )
    household_row = {
        "household_id": 7,
        "household_name": "Household",
        "address": 123,
        refs.head_of_household: "99",
        refs.primary_collector: "4",
    }
    member_row = {
        "household_id": 7,
        "individual_id": 99,
        "full_name": "Member",
        "phone_no": 9328772,
        "relationship": "HEAD",
        "role": "NO_ROLE",
    }
    workbook = Workbook()
    household_sheet = workbook.active
    household_sheet.title = SheetName.HOUSEHOLDS
    household_sheet.append(list(household_row))
    household_sheet.append(list(household_row.values()))
    individual_sheet = workbook.create_sheet(SheetName.INDIVIDUALS)
    individual_sheet.append(list(member_row))
    individual_sheet.append(list(member_row.values()))
    incoming_collector = {**collector_fields, "individual_id": 4}
    individual_sheet.append([incoming_collector[name] for name in member_row])
    path = tmp_path / "households.xlsx"
    workbook.save(path)
    workbook.close()

    with path.open("rb") as stream:
        job = mocker.Mock(
            program=program,
            owner=user,
            file=File(stream),
            config={
                "batch_name": "Household import",
                "master_detail": True,
                "household_id_column": "household_id",
                "household_label": "household_name",
                "beneficiary_id_column": "individual_id",
                "first_line": 2,
                "validate_after_import": False,
            },
        )
        assert import_from_rdi(job) == {"household": 1, "individual": 2}

    household = job.batch.household_set.get()
    member = job.batch.individual_set.get()
    collector.refresh_from_db()
    assert household.raw_data == household_row
    assert household.flex_fields == {
        **household_row,
        "address": "123",
        refs.head_of_household: member.pk,
        refs.primary_collector: collector.pk,
    }
    assert member.household_id == household.pk
    assert member.raw_data == member_row
    assert member.flex_fields == {**member_row, "phone_no": "9328772"}
    assert collector.household_id is None
    assert collector.flex_fields == collector.raw_data == collector_fields
    assert collector.identity_hash == compute_collector_hash(collector_fields)
    assert program.individuals.count() == 2
