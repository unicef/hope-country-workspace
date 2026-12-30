# Configure a Programme

Open **Programme** and click **Configure Programme** to change the fields,
validation rules and import settings for the selected Programme.
If the [current settings](getting_started.md#2-check-the-validation-settings)
already meet your needs, go straight to [Data import](data_import.md).

**Next** and **Back** keep your edits in a draft. **Review** takes you
straight to the proposed changes, including any steps you skipped.
Only **Save changes** updates the Programme. **Cancel** discards the whole draft.

## Check Programme Settings

Check **Beneficiary Validator** and **Alien Validation Enabled**.
For example, **FullHouseholdValidator** checks household roles.
**NoopValidator** skips these extra checks. Both still use a
[DataChecker](../data_validation/datachecker_configuration.md) for each record type.

The wizard starts from the assigned DataChecker. If none is assigned, it uses
the [default for that record type](../config/constance.md#datachecker-defaults).

Expand **DataCheckers** if you want to start from a different template.
This section appears only when a different **(default)** is available.
Choose it before editing fields. If you switch later, read the list of
unsaved changes you would lose before ticking **Discard these changes**.
New defaults carry over only to fields with the same name and type.
Check them again on **Review & Save**.

In this example, **School Meals** already has a DataChecker for each record type. Keep both selections and click **Next**.

![Programme Settings with DataCheckers expanded to show the assigned School and Student checkers](../img/step_by_step_guide/configure_programme/programme_settings.png)

## Configure each record type

Household-based Programmes have two steps, one for the group
and one for its members. People-only Programmes have one.
Your [Beneficiary Group](../program.md#beneficiary-structure) determines the labels.

On **School**, check **Columns** and **Defaults**. The school list already includes `district` and `school_code`. If the country is missing during import, Country Workspace uses `NE` (Niger).

Expand **Alien Fields to Ignore**. This Programme skips `audit` and `deviceid` during import and Alien Field validation. Leave the school settings unchanged and click **Next**.

![School step showing the selected list columns, the country default and two checked fields under Alien Fields to Ignore](../img/step_by_step_guide/configure_programme/school.png)

On **Student**, first make the date of birth required and show it in the student list.

1. Click **Show all** under **Columns** and tick `birth_date`.
2. Click **Show selected only** to check the list. Keep at least one column selected.
3. Expand **Fields** and tick **Required** for `birth_date`.

### Add a field

Some schools record each student's class, such as `5A`. Add an optional text field for it.

1. Under **Fields**, expand **Add field**.
2. Enter `class_name` in **Field Name**, select **CharField** under **Type** and enter `Class name` in **Label**.
3. Leave **Required** unticked and click **Add**.

![Student step with birth_date required and the Add field form filled in for the optional class_name field](../img/step_by_step_guide/configure_programme/student.png)

Check that `class_name` appears in **Fields**. You can click **Remove** beside it before saving.
After saving, the Excel template includes `class_name` on the **Individuals** sheet even if you leave it unticked under **Columns**.

If **Review & Save** warns that a new field has no choices, you can still save the Programme.
After saving, [configure the choices in Staff Administration](../data_validation/datachecker_configuration.md#configuring-choices-for-a-new-field) before validating records.

### Fields and defaults

- **Label** changes the displayed text. Imports still use **Field Name**.
- In **Default**, click **Set** or the current value, enter a value and click
  **Apply**. **Cancel edit** cancels that edit. **Clear** removes the default.
  The **Defaults** summary above the table shows the values in your draft.

A default fills a missing or null value during import. It leaves values such as
`0` and `False` intact. Only supported field types offer **Set**.
A required checkbox must be ticked to pass validation. Leave its default unset if users must tick it themselves.

### Documents and Accounts

On the member or People step, **Documents** adds all the fields for a document type at once.
The prefix tells Country Workspace which fields [belong to the same document](../data_validation/datachecker_configuration.md#groups) when sending data to HOPE.

1. On **Student**, expand **Documents** and look for `national_id_`. The **HOPE Individual core** DataChecker already includes it.
2. If the group is missing, enter `national_id_` in **Full prefix**, including the final underscore, and click **Add**. Our **Student template** needs this step.
3. Expand `national_id_` to check the fields for the number, country, dates and image. You can set defaults where **Set** appears. Labels and required settings are fixed for the group.

![Student step with the new national_id_ group expanded under Documents](../img/step_by_step_guide/configure_programme/documents.png)

We leave the default for `national_id_country` unset because it would also apply to students without an ID. See the [document validation example](../data_validation/datachecker_configuration.md#validation).

After saving, use these [fields in the Excel template](data_import.md#national-ids-in-excel). You only need to tick them under **Columns** if you want to see them in the student list.

For a bank account, follow the same steps under **Accounts**. Expand `bank_` to find `bank_number`.

**Remove** takes the whole group out of the draft. For a saved group,
**Undo** restores its fields, column choices and defaults. For a group
marked **New**, add it again if you removed it by mistake.

### Alien Fields to Ignore

Enter the field name after mapping and click **Add**. Clear its checkbox to remove it from the Programme's ignore list.
If **Review & Save** lists **Ignored DataChecker fields**, check that you intend to discard those values during import, even when they have defaults.
[Import sources can also exclude fields](../data_validation/alien_fields.md#fields-to-ignore).

## Review and save

Click **Review** and check each section. Use **Edit** beside a section to go back.

- **Create and assign** gives the Programme its own DataChecker. Check **Based on**
  to see the source. A shared or default checker can trigger a copy even when
  you leave its fields unchanged.
- **Update** applies field changes to the Programme's own DataChecker.
- Under [**Mapping Importers**](../data_import/mapping_transformers.md#keep-mappings-when-changing-datacheckers),
  expand each mapping to check its rules.
  Tick the ones you need for the new checker. **Only selected mappings are copied.**

In our example, **Programme Settings** and **School** show **No changes**. Under **Student**, check both changes to `birth_date` and the new `national_id_` group. The `class_name` row should show **New field · CharField · Optional** and **Label · Class name**.

Our original spreadsheet uses `dob`. We tick **Student register** to copy the rule `dob=birth_date`. When importing that spreadsheet, select the copy (**Student register (2)** in this example). The exported template already uses `birth_date`.

If a mapping you need is missing or you cannot select it, check your [permissions](../config/user_roles.md#mapping-importers-in-the-wizard) before saving.

![Review shows the new class_name field, the national ID group, both birth_date changes and the selected Student register mapping](../img/step_by_step_guide/configure_programme/review.png)

If **Removed fields** appears, check the affected mappings and Transformers
before saving. Saving keeps existing values, but validation or reprocessing
may remove them or report unexpected fields. If you remove an image field,
a later push may delete previously uploaded images from HOPE Storage.

Click **Save changes**. If the wizard warns that validation results will reset,
open a beneficiary list, clear any row selection and run
[**Validate Programme**](data_preparation.md#2-validate-records).
For a new Programme, continue to [Data import](data_import.md).

## If you cannot save

[What blocks saving](../program.md#when-can-i-save) depends on the whole draft.
If you only need to change list columns and the record type already has a DataChecker, use **Configure Columns** on the Programme page when available.

| What you see | What to do |
| --- | --- |
| No available DataChecker | Ask an administrator to check the [default DataChecker](../config/constance.md#datachecker-defaults) for that record type. |
| An error beside a default | Click **Edit** for that record type. Correct or clear the default and review again. |
| A queued or running job | Use **View job** if available, or check **Async Jobs**. When the job finishes, click **Check again**. |
| An unfinished Registration Data Push (RDP) | Check its [status](../rdp/lifecycle.md#statuses). **Failure** also counts as unfinished. Resolve the RDP before changing validation rules. |
| Programme cleanup in progress | Wait for cleanup to finish, then click **Check again**. |
| A request to cancel and reopen | Note your edits first. **Cancel** discards the draft. Reopen the wizard and check the current settings. |
