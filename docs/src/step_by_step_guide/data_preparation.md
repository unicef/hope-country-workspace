# Data preparation

## 1. Find and select beneficiary records

Open a completed batch and click the button for the records you need.
The list is already filtered to that batch.

You can also use the left menu. Your [Beneficiary Group](../program.md#beneficiary-structure)
may use names such as **Households**, **Individuals** or **People**.
For one import, choose its name in **Batch** and click **Apply**.

- **Open a record.** Use **Search** to find it by name or ID, then click the link in its row.
- **Select records for an action.** Tick the small box at the far left of each row you want.

Here, the rows named **2** and **3** are ticked. Beside **Go** you can see
**2 of 5 selected**.

![Households 2 and 3 selected using the boxes on the left](../img/step_by_step_guide/data_preparation/households.png)

## 2. Validate records

If you selected **Validate after import**, wait for the validation jobs
under **Related jobs** on the batch page to finish.

To run validation yourself, choose what to check.

| What to check | What to do |
| --- | --- |
| One record | Open it and click **Validate**. |
| Selected rows | Tick the rows, choose **Validate selected records** from **Action** and click **Go**. |
| The whole Programme | Clear the row selection and click **Validate Programme**. List filters do not limit this check. |

**Validate Programme** checks all active households, their members and
linked [external collectors](../rdp/push.md#collectors). For a people-only
Programme, it checks all active people.

For selected rows or the whole Programme, wait for the validation jobs
to finish in **Async Jobs**.

A successful job can still find errors. Check **Is valid** in the list.
To find records with errors, set **Valid** to **Invalid** and click **Apply**.

Open a record and read the message beside the highlighted field.
In this example, `HEADS` is not an allowed value for **Relationship**.

![The Relationship field highlighted with the error for HEADS](../img/step_by_step_guide/data_preparation/individual_validation.png)

If a household shows `Some members did not validate`, open its member
list and check for errors. Also check any linked external collectors.

If validation stops because of unexpected fields, see [Alien Fields](../data_validation/alien_fields.md).
If your records are ready, go to [step 5](#5-verify-the-results).

## 3. Correct import processing if needed

Use this step to fix a problem across a batch. To edit records directly,
go to [step 4](#4-correct-and-update-records).

**How can I keep my manual edits?**

Suppose you corrected **Given Name** from `Sara` to `Sarah` on the record
page and saved the change. Both options use the same transformer, which
converts the surname to uppercase.

```mermaid
flowchart TD
    A["Imported as Sara Smith"] -->|Edit and save on the record page| B["Sarah Smith"]
    B -->|Reprocess Batch| C["Source data — Sara Smith"]
    B -->|Run Formula on Existing Records| D["Current data — Sarah Smith"]
    C -->|Transformer runs during reprocessing| E["Sara SMITH — edit lost"]
    D -->|Transformer runs without reprocessing| F["Sarah SMITH — edit kept"]
```

**[Reprocess Batch](../data_import/batches.md#reprocessing)** rebuilds records
from the saved source data. In this example, the name reverts to `Sara`
before the transformer runs.

**Reprocessing can overwrite edits and remove pictures added after import.**

1. Open the batch and choose **Batch actions** > **Reprocess Batch**.
2. Select any required mappings and transformers again.
3. Click **Confirm**. The workspace rebuilds the records and schedules validation.

**[Run Formula on Existing Records](../data_import/mapping_transformers.md#run-a-transformer-on-existing-records)**
applies the formula to the current values. Choose this option to keep `Sarah`.

1. Open **Transformers**, choose a transformer and click **Run Formula on Existing Records**.
2. Select the **Batch** and choose the record types under **Apply formula to**.
   For a people-only Programme, leave **Individuals only** selected.
3. Click **Run Formula**. When the job finishes, [validate the updated records](#2-validate-records).

## 4. Correct and update records

### Edit a single record

Correct the highlighted fields and save. For the [error in step 2](#2-validate-records),
choose a valid **Relationship** from the list.

On a record, **History** shows the old and new values of changed fields.
**View Raw Data** shows the values saved at import.

### Update multiple records

Select the rows, choose **Mass update record fields** from **Action**
and click **Go**.

![Mass update form with an operation and a value beside each field](../img/step_by_step_guide/data_preparation/mass_update.png)

1. To give the selected records the same value, choose **set** beside
   the field and enter the value. Leave other fields at `-`.
2. If the field is missing from some records, tick **create missing fields**
   to add it to those records too.
3. Check your changes and click **Apply**.

See also [Bulk actions](../data_cleaning_updates.md#bulk-actions).

### Update records in Excel

1. Select the rows, choose **Export records as .xlsx for bulk updates**
   from **Action** and click **Go**. Choose the columns and click **Export**.
2. Edit the workbook you receive by email. Keep the column headings, `id`
   and `version` unchanged. **A blank cell can clear a saved value.**
3. Open **Programme** > **Update Records**. Set **Target** to **Household**
   for households or **Individual** for members. For a people-only Programme,
   **Individual** is already selected.
4. Upload the [updated workbook](../data_cleaning_updates.md#bulk-data-export-offline-editing-and-reimport)
   and click **Import**.

### Add or replace pictures

[Upload a picture](../images.md#replace-or-clear-an-image) on the record
and save. For several people, open the batch and choose
**Batch actions** > [Import pictures](../data_import/picture_import.md).

## 5. Verify the results

1. Wait for updates to finish in **Async Jobs**. Open any failed job
   to read the error.
2. After an Excel update, reopen the records and check the edited values.
   Even a successful job can skip rows if the records changed after export.
   If a change is missing, export the record again, review the latest values
   and reapply your edits before importing it again.
3. [Validate records again](#2-validate-records) after bulk edits, Excel updates
   or running a transformer. If you edited a member or an external collector,
   validate each affected household.
4. Use the **Valid** filter to check for **Invalid** and **Not Verified**
   records separately. Correct any errors and run validation where needed.

When all the records you want to send are valid, [create an RDP](rdp.md).
