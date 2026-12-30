# Data import

Country Workspace groups the records from each import into a [Batch](../data_import/batches.md).

## 1. Choose your data source

Check the Office and Programme in the top bar. Find your source below.

| Source | What you need |
| --- | --- |
| [RDI](../data_import/sources/xlsx.md) | An Excel workbook. For a blank [template](../data_import/sources/xlsx.md#export-an-import-template), open **Programme** and click **Export Import Template**. Keep the headers and sheet names. |
| [Aurora](../data_import/sources/aurora.md) | An active Registration linked to your Programme. |
| [Kobo](../data_import/sources/kobo.md) | A deployed Kobo project. This source supports household-based Programmes only. |
| [ONA / INFORM](../data_import/sources/ona.md) | A form available to Country Workspace. The tab appears only when ONA import is enabled. |

### National IDs in Excel

For the [School Meals example](configure_programme.md#documents-and-accounts), open **Programme** after saving and click **Export Import Template** to get the new columns.
On the **Individuals** sheet, enter the ID details on the student's own row. Use the country code from **Choices**. Here, `NE` stands for Niger.

| Excel column | Example value |
| --- | --- |
| `national_id_document_number` | `ID-987654` |
| `national_id_country` | `NE` |

Leave all `national_id_` cells blank for a student without an ID. If you have a scan, [embed the image](../data_import/sources/xlsx.md#embedded-images) in `national_id_image` or [import pictures](../data_import/picture_import.md) later.

For a people-only Programme, the **People** sheet uses `pp_national_id_document_number` and `pp_national_id_country`. Keep `pp_` in the workbook. In the wizard, use `national_id` as the **Document type**.

## 2. Configure and start the import

1. Open **Programme** or a beneficiary list and click **Import Data**.
2. Choose your source tab. Select the file, Registration, project or form.
3. Enter a **Batch name** you will recognise, or leave it blank to generate one.
4. Keep **Validate after import** selected to check the records automatically.
5. If needed, choose a [mapping or transformer](../data_import/mapping_transformers.md)
   to rename fields or change values.

**Kobo and ONA / INFORM only.** For household imports, check that
**Individual records field** (Kobo) or **Individuals key** (ONA / INFORM)
matches the name of the field that lists household members in your form.
Both default to `individual_questions`.

This example shows the **RDI** tab. **First line** is 2 because
row 1 contains the column headers.

![RDI import form with Validate after import selected and First line set to 2](../img/step_by_step_guide/data_import/import_data.png)

Check the settings on your tab and click **Import**. You return to the
page you started from. The import runs in the background.

## 3. Review the import results

Open **Batches** and click the batch name. If the batch is missing,
check the import job in **Async Jobs**.

**Related jobs** lists the background jobs for this batch. Click a job
to read any error messages.

![Completed batch with links to its import, picture and validation jobs](../img/step_by_step_guide/data_import/batch.png)

**Complete** means the import has finished. Validation may still be running.
Use the buttons at the top to [open the lists](data_preparation.md)
and check that the expected records are present. Here, the buttons are
**Household** and **Individuals**.

If the batch stays **Loading** or records are missing, see
[Troubleshooting imports](../data_import/troubleshooting.md).
