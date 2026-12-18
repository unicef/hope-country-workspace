# Data cleaning and updates

[Find the records](step_by_step_guide/data_preparation.md#1-find-and-select-beneficiary-records)
in your Programme. List names depend on the [Beneficiary Group](program.md#beneficiary-structure).

| What you want to do | Where to start |
| --- | --- |
| Correct one record | [Open the record](#edit-a-record). |
| Apply the same change to several records | [Choose a bulk action](#bulk-actions). |
| Enter different values for each record | [Edit an Excel workbook](#bulk-data-export-offline-editing-and-reimport). |
| Add or replace pictures | [Edit one picture](images.md#replace-or-clear-an-image) or [import a ZIP file](data_import/picture_import.md). |

If many records share an import problem, [check the import settings](step_by_step_guide/data_preparation.md#3-correct-import-processing-if-needed)
first. Reprocessing a batch can overwrite your edits.

## Edit a record

Correct the fields and click **Save**. If you use **Save & ignore errors**,
reopen the record to check which values were saved.

- **Validate** checks the saved record. Read messages above the form and
  beside highlighted fields.
- **History** shows old and new field values. Background changes may appear
  under **system**.
- **View Raw Data** shows the source values stored at import, including
  [picture thumbnails](images.md#view-an-image) where available.

## Bulk actions

Tick the box at the far left of each row you want to change. Check the
count beside **Go**, choose an **Action** and click **Go**.

After a bulk edit, [check the results and run validation again](#verify-the-changes).

### Mass update record fields

Choose an operation beside each field you want to change. The options
depend on the field type.

| Operation | Effect |
| --- | --- |
| `-` | Leave the field unchanged. |
| **set** | Use the value you enter. |
| **set null** | Clear the value. |
| **upper** or **lower** | Change text to uppercase or lowercase. |
| **toggle** | Switch true to false and false to true. |

If a field is missing from some records, tick **create missing fields**
to apply the operation to those records too. Check the [mass update form](step_by_step_guide/data_preparation.md#update-multiple-records)
and click **Apply**.

### Update fields using RegEx

Choose **Field**, enter the pattern in **Regex** and the replacement in
**Subst**. For example, `^OLD-` and `NEW-` change `OLD-123` to `NEW-123`.
Only the first match in each text value changes.

Click **Preview** to check the first 10 records, then **Apply** to process the full selection.

### Concatenate field action

Choose **Destination field** and enter a **Pattern** such as
`{given_name} {family_name}`. A missing or misspelled field contributes no text.
Tick **Replace only empty** to keep existing values.

Click **Preview** and check the names before clicking **Apply**. As with RegEx,
the preview shows at most 10 records from the full selection.

### Parse name into components

Select the field containing the full name under **Source field**. Choose a
country with a trained model under **Country for parsing model**.

Choose at least one destination for the given, middle or family name.
Use a different field for each part and keep the source field separate.
Click **Apply**. Check the results, as this action can overwrite existing names.

### Calculate record checksum

This action recalculates checksums. Field values and validation results stay unchanged.

### Bulk Data Export, Offline Editing, and Reimport

Use **Programme** > **Update Records** for an edited workbook.
**Import Data** creates a new batch.

#### Export the records

1. Select the rows, choose **Export records as .xlsx for bulk updates**
   from **Action** and click **Go**.
2. Select only the fields you need to edit. Tick **Include errors and validity status**
   to include the last validation results for reference.
3. Click **Export**. Open the attachment in the **Bulk update export** email.

#### Edit the workbook

- Edit the first sheet. Check **Choices** for allowed values where listed.
- Keep the column headings, `id` and `version` unchanged.
- **A blank cell can clear a saved value.** Leave existing values in place
  for fields you want to keep.
- Use `YYYY-MM-DD` for dates. If you include `head_of_household_id` or
  `primary_collector_id`, fill in each value with a whole number.
  You can leave `alternate_collector_id` blank.

The upload ignores `is_valid`, `errors` and [image and document fields](images.md#bulk-actions-and-exports).
If Excel locks the rows you need to edit, export a smaller selection.

#### Upload the workbook

1. Return to the same **Programme** and click **Update Records**.
2. Optionally enter a **Description** to help you find the job.
3. Set **Target** to **Household** for households or **Individual** for members.
   For a people-only Programme, **Individual** is already selected.
4. Choose the edited workbook under **File** and click **Import**.
5. Open the job in **Async Jobs** and check the result.

#### If updates are missing

- **The job failed.** An invalid date or non-numeric record ID can prevent
  the entire workbook from being applied. Read the error, correct the file
  and upload it again.
- **The job succeeded but some rows were skipped.** Check the Programme
  and **Target**. The record must exist there. With [CONCURRENCY_GUARD](config/constance.md#data-consistency)
  enabled, the saved version must also match the exported `version`.
  Export the affected records again and reapply your edits to the latest values.

## Verify the changes

1. Wait for the job to finish in **Async Jobs**. Check the saved values in the affected records.
2. [Validate the records again](step_by_step_guide/data_preparation.md#2-validate-records).
   A bulk edit in the workspace can leave an old green tick in place.
   An Excel update clears the previous validation result for each updated record.
3. After editing a member or a shared external collector, validate each affected household.
4. Use the **Valid** filter to check **Invalid** and **Not Verified** separately.
   Resolve any errors before [creating an RDP](rdp/create.md#before-creating-an-rdp).
