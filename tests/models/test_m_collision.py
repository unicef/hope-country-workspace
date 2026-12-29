import pytest

pytestmark = pytest.mark.django_db


def test_get_identity_field_name_no_checker():
    from country_workspace.contrib.hope.collision import get_identity_field_name

    assert get_identity_field_name(None) is None


def test_get_identity_field_name_checker_without_identity_field(plain_checker):
    from country_workspace.contrib.hope.collision import get_identity_field_name

    assert get_identity_field_name(plain_checker) is None


def test_get_identity_field_name_returns_field_name(identity_checker):
    from country_workspace.contrib.hope.collision import get_identity_field_name

    assert get_identity_field_name(identity_checker) == "uid"


def test_detect_and_mark_no_identity_field_is_noop(hh_no_checker):
    """When the program has no IdentityField checker, no records are marked."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    detect_and_mark_collisions_for_batch(hh_no_checker.batch)
    hh_no_checker.refresh_from_db()
    assert "identity" not in hh_no_checker.errors


def test_detect_and_mark_unique_values_in_batch_not_marked(batch, hh_unique_uid):
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    detect_and_mark_collisions_for_batch(batch)
    hh_unique_uid.refresh_from_db()
    assert "identity" not in hh_unique_uid.errors


def test_detect_and_mark_within_batch_duplicates(batch, hh_dup_pair):
    """Two records in the same batch sharing an identity value are both marked."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    hh1, hh2 = hh_dup_pair
    detect_and_mark_collisions_for_batch(batch)

    hh1.refresh_from_db()
    hh2.refresh_from_db()
    assert "identity" in hh1.errors
    assert "DUP" in hh1.errors["identity"]
    assert "identity" in hh2.errors
    assert "DUP" in hh2.errors["identity"]


def test_detect_and_mark_ignores_other_batches(hh_cross_batch_pair):
    """Cross-batch collisions belong to the RDP selection only."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    new_batch, incoming = hh_cross_batch_pair
    detect_and_mark_collisions_for_batch(new_batch)

    incoming.refresh_from_db()
    assert "identity" not in incoming.errors


def test_detect_and_mark_clears_stale_error_when_no_longer_duplicate(batch, hh_with_stale_error):
    """When a duplicate is resolved, the stale error is cleared on re-run."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    detect_and_mark_collisions_for_batch(batch)

    hh_with_stale_error.refresh_from_db()
    assert "identity" not in hh_with_stale_error.errors


def test_detect_and_mark_skips_empty_identity_values(batch, hh_empty_uid_pair):
    """Records with blank identity values are ignored."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    hh1, hh2 = hh_empty_uid_pair
    detect_and_mark_collisions_for_batch(batch)

    hh1.refresh_from_db()
    hh2.refresh_from_db()
    assert "identity" not in hh1.errors
    assert "identity" not in hh2.errors


def test_detect_and_mark_none_uid_is_noop(batch, hh_none_uid):
    """A null identity is ignored."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    detect_and_mark_collisions_for_batch(batch)

    hh_none_uid.refresh_from_db()
    assert "identity" not in hh_none_uid.errors


def test_detect_and_mark_unique_zero_uid(batch, hh_zero_uid):
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    detect_and_mark_collisions_for_batch(batch)

    hh_zero_uid.refresh_from_db()
    assert "identity" not in hh_zero_uid.errors


def test_detect_and_mark_skips_save_when_error_already_up_to_date(batch, hh_dup_pair):
    """An unchanged identity error does not trigger a second save."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    msg = "Duplicate 'uid' value 'DUP' found within the same batch."
    _, hh2 = hh_dup_pair

    detect_and_mark_collisions_for_batch(batch)
    hh2.refresh_from_db()
    assert hh2.errors.get("identity") == msg
    last_checked = hh2.last_checked

    # Second run: error already matches — record must not be saved again.
    detect_and_mark_collisions_for_batch(batch)
    hh2.refresh_from_db()
    assert hh2.errors.get("identity") == msg
    assert hh2.last_checked == last_checked


def test_detect_and_mark_individual_checker_marks_within_batch_duplicate(ind_batch, ind_dup_pair):
    """The individual_checker branch marks within-batch duplicate individuals."""
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch

    ind1, ind2 = ind_dup_pair
    detect_and_mark_collisions_for_batch(ind_batch)

    ind1.refresh_from_db()
    ind2.refresh_from_db()
    assert "identity" in ind1.errors
    assert "identity" in ind2.errors


def test_household_validation_clears_stale_identity_error(hh_with_identity_error) -> None:
    hh_with_identity_error.validate_with_checker()
    hh_with_identity_error.refresh_from_db()
    assert "identity" not in hh_with_identity_error.errors


def test_household_validation_detects_collision(hh_same_uid_pair_with_members) -> None:
    _, household = hh_same_uid_pair_with_members
    assert not household.validate_with_checker()
    household.refresh_from_db()
    assert "SAME" in household.errors["identity"]


def test_individual_validation_clears_stale_identity_error(ind_with_identity_error) -> None:
    assert ind_with_identity_error.validate_with_checker()
    ind_with_identity_error.refresh_from_db()
    assert "identity" not in ind_with_identity_error.errors


def test_individual_validation_detects_collision(ind_same_uid_second) -> None:
    assert not ind_same_uid_second.validate_with_checker()
    ind_same_uid_second.refresh_from_db()
    assert "IND-KEY" in ind_same_uid_second.errors["identity"]


@pytest.mark.parametrize(("left", "right"), [(42, "42"), (0, "0"), ("A", " A\t")])
def test_validation_checks_cleaned_identity_values(ind_batch, left, right, mocker) -> None:
    from testutils.factories import CountryIndividualFactory

    from country_workspace.contrib.hope import collision
    from country_workspace.workspaces.admin.cleaners.validate import validate_queryset

    mocker.patch("country_workspace.notifications.handlers.send_bitcaster_event_task.delay")
    lookup = mocker.spy(collision, "get_collision_ids")
    for value in (left, right):
        CountryIndividualFactory(batch=ind_batch, household=None, flex_fields={"uid": value})

    assert validate_queryset(ind_batch.individual_set.all(), chunk_size=1) == {"valid": 0, "invalid": 2}
    assert ind_batch.individual_set.filter(errors__has_key="identity").count() == 2
    lookup.assert_called_once()


def test_validation_after_checker_change_uses_entire_batch(ind_batch, ind_dup_pair, mocker) -> None:
    from country_workspace.contrib.hope import collision
    from country_workspace.workspaces.admin.cleaners.validate import validate_queryset

    mocker.patch("country_workspace.notifications.handlers.send_bitcaster_event_task.delay")
    first, second = ind_dup_pair
    collision.detect_and_mark_collisions_for_batch(ind_batch)
    lookup = mocker.spy(collision, "get_collision_ids")
    ind_batch.program.individual_checker.members.get().save()
    first.refresh_from_db()
    assert first.last_checked is None
    assert "identity" not in first.errors

    selected = ind_batch.individual_set.filter(pk=first.pk)
    assert validate_queryset(selected) == {"valid": 0, "invalid": 1}
    first.refresh_from_db()
    assert "IND-DUP" in first.errors["identity"]
    lookup.assert_not_called()

    removed = ind_batch.individual_set.filter(pk=second.pk)
    collision.invalidate_removed_identities(removed)
    removed.update(removed=True)
    assert validate_queryset(selected) == {"valid": 1, "invalid": 0}
    first.refresh_from_db()
    assert first.errors == {}
    lookup.assert_called_once()


def test_household_validation_checks_member_collisions(ind_dup_pair) -> None:
    first, second = ind_dup_pair
    household = first.household
    assert not household.validate_with_checker()
    assert "Some members did not validate" in household.errors["dct"]
    for member in (first, second):
        member.refresh_from_db()
        assert "IND-DUP" in member.errors["identity"]


def test_individual_validate_with_checker_no_identity_checker_no_error(ind_no_checker):
    """When there is no IdentityField checker, no identity error appears after validation."""
    ind_no_checker.validate_with_checker()
    ind_no_checker.refresh_from_db()
    assert "identity" not in ind_no_checker.errors


def test_changed_identity_prefix_clears_old_collisions(ind_batch, ind_dup_pair, identity_checker) -> None:
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch, ensure_identity_checks

    detect_and_mark_collisions_for_batch(ind_batch)
    member = identity_checker.members.get()
    member.prefix = "new_"
    member.save()
    ensure_identity_checks(ind_batch.individual_set.all(), ind_batch.program)
    assert not ind_batch.individual_set.filter(system_fields__has_key="identity_collision").exists()
    ind_batch.refresh_from_db()
    assert ind_batch.system_fields["identity_fields"]["individual"]["name"] == "new_uid"


def test_changed_strip_setting_rechecks_values(ind_batch, ind_dup_pair, identity_checker) -> None:
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch, ensure_identity_checks

    first, _ = ind_dup_pair
    rows = ind_batch.individual_set.all()
    rows.filter(pk=first.pk).update(flex_fields={"uid": " IND-DUP "})
    detect_and_mark_collisions_for_batch(ind_batch)
    assert rows.filter(system_fields__identity_collision=True).count() == 2
    uid = identity_checker.get_field("uid")
    uid.attributes = {"strip": False}
    uid.save()
    ensure_identity_checks(rows, ind_batch.program)
    assert not rows.filter(system_fields__has_key="identity_collision").exists()


def test_partial_validation_after_cleaning_clears_both_sides(ind_batch, ind_dup_pair) -> None:
    from country_workspace.contrib.hope.collision import detect_and_mark_collisions_for_batch
    from country_workspace.workspaces.admin.cleaners.regex import regex_update_impl

    first, second = ind_dup_pair
    second.system_fields = {"other": True}
    second.errors = {"other": "invalid"}
    second.save(update_fields=["system_fields", "errors"])
    detect_and_mark_collisions_for_batch(ind_batch)
    regex_update_impl(ind_batch.individual_set.filter(pk=second.pk), {"field": "uid", "regex": "DUP", "subst": "NEW"})
    assert first.validate_with_checker()
    second.refresh_from_db()
    assert second.system_fields == {"other": True}
    assert second.errors == {"other": "invalid"}
    assert second.last_checked is None


@pytest.mark.django_db(transaction=True)
def test_parallel_validation_jobs_share_one_batch_check(ind_batch, ind_dup_pair, mocker) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections

    from country_workspace.contrib.hope import collision
    from country_workspace.models import AsyncJob
    from country_workspace.workspaces.admin.cleaners import validate

    mocker.patch.object(validate, "config", CHUNK_SIZE_FOR_VALIDATION_TASK=1)
    mocker.patch.object(validate.validation_completed_signal, "send")
    mocker.patch.object(AsyncJob, "queue")
    lookup = mocker.spy(collision, "get_collision_ids")
    validate.create_validation_jobs(
        "Validate", ind_batch.imported_by, ind_batch.program, ind_batch.individual_set.all()
    )
    first, second = ind_batch.jobs.order_by("pk")
    ready = Barrier(2, timeout=10)

    def run(job: AsyncJob) -> dict[str, int]:
        try:
            ready.wait()
            return job.execute()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [first, second])) == [{"valid": 0, "invalid": 1}] * 2
    assert first.execute() == {"valid": 0, "invalid": 1}
    lookup.assert_called_once()
