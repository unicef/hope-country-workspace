from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from testutils.factories import DataCheckerFactory, ProgramFactory

from country_workspace.models.program import BeneficiaryScope
from country_workspace.workspaces.admin.program.draft import new_draft
from country_workspace.workspaces.admin.program.save import prepare_review, save_configuration, suggested_names


@pytest.mark.django_db(transaction=True)
def test_shared_checker_requires_new_review_after_concurrent_copy() -> None:
    checker = DataCheckerFactory(fields=[("email", forms.CharField)])
    first, second = (ProgramFactory(individual_checker=checker) for _ in range(2))

    def review(program):
        draft = new_draft()
        draft["beneficiaries"][BeneficiaryScope.INDIVIDUAL] = {"fields": {"email": {"label": program.name}}}
        changes = prepare_review(program, draft)
        assert changes.beneficiaries[BeneficiaryScope.INDIVIDUAL].action == "copy"
        names = suggested_names(program, changes)
        return program, draft, draft["review"]["id"], {k: f"{v} {program.pk}" for k, v in names.items()}

    first_args, second_args = review(first), review(second)

    def save_second():
        try:
            save_configuration(*second_args, can_change=lambda p: True)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            save_configuration(*first_args, can_change=lambda p: True)
            pending = pool.submit(save_second)
            # Keep the first copy uncommitted until PostgreSQL confirms the second save is waiting.
            deadline = monotonic() + 5
            while monotonic() < deadline and not pending.done():
                cursor.execute(
                    "SELECT 1 FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                )
                if cursor.fetchone():
                    break
            else:
                pytest.fail("The second save did not wait for the first transaction")
        with pytest.raises(ValidationError) as error:
            pending.result(timeout=5)
    assert error.value.code == "review_changed"
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.individual_checker_id != checker.pk
    assert second.individual_checker_id == checker.pk
    assert not checker.fieldsets.get().fields.get().attrs
