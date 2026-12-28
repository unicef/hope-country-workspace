# Getting started

## 1. Select an Office and Programme

1. Sign in to Country Workspace.
2. In the top bar, select your **Office**, then your **Programme**.
3. Open **Programme** in the left menu and check **Name** and **Code**.

![Programme page showing the Office and Programme selectors, beneficiary lists and FullHouseholdValidator](../img/step_by_step_guide/getting_started/programme.png)

Imports and pushes use the Programme selected in the top bar.

In the left menu, look between **Programme** and **Batches**.
This example has two lists, **Households** and **Individuals**.
A people-only Programme has one.

Your [Beneficiary Group](../program.md#beneficiary-structure) sets the
list names. Your [permissions](../config/user_roles.md) determine which
actions you can use.

## 2. Check the validation settings

Under **Validators**, make sure a [checker](../data_validation/datachecker_configuration.md)
is selected for each record type. It defines the fields and allowed values.

- For households and their members, look for **Household checker** and
  **Individual checker**.
- For people without households, only **Individual checker** is needed.

For households, also check **Beneficiary Validator**. In this example,
**FullHouseholdValidator** requires a head and a primary collector.
The head must belong to the household. If there is an alternate collector,
the two collectors must be different people.

**NoopValidator** skips these extra checks. The field checks still run.

When **Alien validation enabled** is ticked, Country Workspace also checks
for [unexpected fields](../data_validation/alien_fields.md).

If a checker is missing or you need to change fields, click
[**Configure Programme**](configure_programme.md). If the settings are
already correct, you can [start the import](data_import.md).

## How to check background jobs

The number beside the clock at the top right shows how many jobs are
queued or running for this Programme.
Click the clock to open **Async Jobs**, even when it says **No pending jobs**.
Click a job's description to see any errors.

Next, [import your data](data_import.md).
