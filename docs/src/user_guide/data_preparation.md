# Data preparation

## 1. Find and select beneficiary records

Open the records from a completed Batch or use **Households**,
**Individuals**, or **People** in the left menu.

Use **Search** to find a record by name or ID. To limit the list to
one import, select a **Batch** and click **Apply**.

- To review one record, click its name. From a Household, you can also
  open the list of its members.
- To validate or update several records, select their checkboxes.
  Check the count next to **Go** before choosing an **Action**.

![Two of five Households selected for a bulk action](../img/user_guide/data_preparation/households.png)

## 2. Validate records

If **Validate after import** was selected, check **Related jobs** on the
Batch page. Wait for any running validation jobs to finish.

- **One record** — open it and click **Validate**.
- **Selected records** — select the rows, choose **Validate selected records**
  under **Action**, and click **Go**.
- **Entire Programme** — clear the row selection and click **Validate Programme**.
  This checks all active beneficiaries regardless of the list filters.

Household validation includes members and linked external collectors.
It also runs the Beneficiary Validator.

Monitor background checks in **Async Jobs**. If a job stops because of
unexpected fields in the processed data, see [Alien Fields](../data_validation/alien_fields.md).

Even if the job succeeds, some records may be invalid. Check **Is valid**
or set **Valid** to **Invalid** and click **Apply**. Open a record to
see its errors.

![Individual with an invalid Relationship value](../img/user_guide/data_preparation/individual_validation.png)

## 3. Correct import processing if needed

**Reprocessing rebuilds records from stored source data.** It can overwrite
manual and bulk edits and remove pictures added after import.

- To [reprocess a Batch](../data_import/batches.md#reprocessing), open it
  and select **Batch actions** > **Reprocess Batch**. Select any required
  Mapping Importers and Transformers again, then click **Confirm**.
  Country Workspace schedules validation automatically.
- To [apply a Transformer to current values](../data_import/mapping_transformers.md#run-a-transformer-on-existing-records),
  open it under **Transformers** and click **Run Formula on Existing Records**.
  Select the **Batch**, choose the record types under **Apply formula to**,
  and confirm. For People, use **Individuals only**.

## 4. Correct and update records

### Edit a single record

Correct the fields and save. Saving runs DataChecker validation.
Use **History** to review changes or **View Raw Data** to see the stored
source values.

### Update multiple records

Select the rows, choose **Mass update record fields** under **Action**,
and click **Go**.

![Mass update record fields](../img/user_guide/data_preparation/mass_update.png)

Choose an operation for each field you want to change, enter a value
where required, and click **Apply**.

For RegEx, concatenation, and name parsing, see
[Bulk actions](../data_cleaning_updates.md#bulk-actions).

### Update records in Excel

1. Select the rows, choose **Export records as .xlsx for bulk updates**,
   and click **Go**. Choose the columns and click **Export**.
2. Edit the workbook you receive by email. Keep `id` and `version` unchanged.
3. Open **Programme** > **Update Records**. Select the correct **Target**
   (**Individual** for People), upload the workbook, and click **Import**.

See [Excel updates](../data_cleaning_updates.md#bulk-data-export-offline-editing-and-reimport).

### Add or replace pictures

[Upload a picture](../images.md#replace-or-clear-an-image) on the record's
edit form. For multiple Individuals or People, open the Batch and select
**Batch actions** > [Import pictures](../data_import/picture_import.md).

## 5. Verify the results

Check **Async Jobs** for errors. Once updates finish, run
[validation](../data_validation/index.md) again in the following cases.

- After mass updates, RegEx, concatenation, or name parsing, revalidate
  even records marked **Valid**. The previous status can remain visible.
- After Excel updates or **Run Formula on Existing Records**, revalidate
  changed records. Their previous results are cleared.
- After editing members, revalidate their Households.

Use the **Valid** filter to find **Invalid** or **Not Verified** records.
Resolve any remaining issues in your selection before [creating an RDP](../rdp/create.md).
