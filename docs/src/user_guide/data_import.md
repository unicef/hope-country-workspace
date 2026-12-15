# Data import

## 1. Prepare the data

For Excel imports, click **Export Import Template** on the **Programme**
page. Fill in the [workbook](../data_import/sources/xlsx.md#export-an-import-template)
starting at row 2. Keep the worksheet names and column headers unchanged.

If needed, review the Programme's [default values](../program.md#default-values)
and [fields to ignore](../data_validation/alien_fields.md#fields-to-ignore).

## 2. Select a data source

Click **Import Data** on the **Programme** page or in a beneficiary list,
then select the appropriate source tab.

- **[RDI](../data_import/sources/xlsx.md)** — upload an Excel workbook.
- **[Aurora](../data_import/sources/aurora.md)** — select a Registration.
- **[Kobo](../data_import/sources/kobo.md)** — select a project
  (household-based Programmes only).
- **[ONA / INFORM](../data_import/sources/ona.md)** — select a form.
  This tab is available only when ONA import is enabled.

## 3. Configure and start the import

The settings depend on the source. This example shows the **RDI** form.

![RDI import form](../img/user_guide/data_import/import_data.png)

- Enter a **Batch name**, or leave it blank to generate one automatically.
- Keep **Validate after import** selected to check the imported records.
- Select [Mapping Importers and Transformers](../data_import/mapping_transformers.md)
  if you need to adapt field names or values.
- Complete the source-specific settings and click **Import**.

## 4. Review the import results

The import runs in the background. Open **Batches** and select the new
Batch. If it hasn't appeared yet, check the import job in **Async Jobs**.

![Completed Batch](../img/user_guide/data_import/batch.png)

Check the Batch status. Under **Related jobs**, click an Async Job to
view its details or errors.

Once the Batch is **Complete**, use the beneficiary buttons at the top
of the page to open its records. Validation may still be running.

See [Batches](../data_import/batches.md) and
[Troubleshooting imports](../data_import/troubleshooting.md) for details.
