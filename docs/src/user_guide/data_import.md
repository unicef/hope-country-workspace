# Data import

## 1. Prepare the data

Make sure the selected Programme is configured for the data you want to import.

For Excel imports, use **Export Import Template** on the Programme page
to download a workbook based on the Programme's DataCheckers.

See [Export an import template](../data_import/sources/xlsx.md#export-an-import-template).

If needed, review the Programme's [default values](../program.md#default-values)
and [fields to ignore](../data_validation/alien_fields.md#fields-to-ignore).

## 2. Select a data source

Click **Import Data** on the Programme page or in a beneficiary list,
then select the appropriate source tab.

![Import Data page](../img/user_guide/data_import/import_data.png)

- **[RDI](../data_import/sources/xlsx.md)** — upload an Excel workbook.
- **[Aurora](../data_import/sources/aurora.md)** — select a Registration.
- **[Kobo](../data_import/sources/kobo.md)** — select a project
  (household-based Programs only).
- **[ONA / INFORM](../data_import/sources/ona.md)** — select a form.
  This tab is available only when ONA import is enabled.

## 3. Configure and start the import

- Enter a **Batch name**, or leave it empty to generate one automatically.
- Keep **Validate after import** enabled to validate imported records.
- Select Mapping Importers and Transformers, if needed.
- Complete the source-specific settings and click **Import**.

See [Mapping Importers and Transformers](../data_import/mapping_transformers.md)
to adapt source fields and values to the Programme's requirements.

## 4. Review the import results

Open **Batches** and select the Batch created by the import. If you
cannot find the Batch, check the import job in **Async Jobs**.

![Completed Batch](../img/user_guide/data_import/batch.png)

Check the Batch status. **Related jobs** lists the Async Jobs associated
with this Batch. Click a job to view its details or errors.

When the Batch is **Complete**, use the beneficiary buttons at the top
of the page to open the records imported in that Batch.

A completed Batch does not mean all records are valid: validation jobs
may still be running, and individual records may contain validation errors.

See [Batches](../data_import/batches.md) and
[Troubleshooting imports](../data_import/troubleshooting.md) for details.
