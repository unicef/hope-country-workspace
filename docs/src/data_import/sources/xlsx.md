# RDI (Excel file)

RDI imports beneficiary data from an Excel workbook into the selected **[Program](../../program.md)**.

The required workbook structure depends on the Program's **[beneficiary structure](../../program.md#beneficiary-structure)**, while the expected columns, value types, and validation rules depend on its **[DataCheckers](../../data_validation/datachecker_configuration.md)**.

## Prepare the workbook

### Export an import template

On the Programme page, select **Export Import Template** to download an empty Excel workbook generated from the Programme's DataCheckers. This action requires the appropriate permission and all DataCheckers required by the Programme type.

The generated workbook includes the following items.

- Required worksheets, identifier columns and beneficiary fields
- Highlighted headers for required fields and comments with input guidance
- A **Choices** sheet with allowed values and their labels when choice fields are present
- Column formatting and Excel input validation for supported field types

Fill in the workbook starting from row 2. If you keep the generated worksheet names, column names, and structure, you can import it using the default [workbook settings](#workbook-settings). Excel input validation does not replace Country Workspace validation.

### Workbook structure

For a household-based Program, the workbook must contain sheets named exactly `Households` and `Individuals`. For a people-only Program, it must contain a sheet named exactly `People`.

### Columns and values

Workbook columns represent beneficiary fields configured in the Program's [DataCheckers](../../data_validation/datachecker_configuration.md).

Column names, value types, required fields, and validation rules depend on the corresponding Program DataCheckers. Use a **[Mapping Importer](../mapping_transformers.md#mapping-importers)** when source column names differ from the expected field names, and a **[Transformer](../mapping_transformers.md#transformers)** when imported values must be converted or normalized.

### Header and first data row

Row 1 must contain the column names. Beneficiary data normally starts on row 2.

Fully empty rows are ignored during import, including rows that have no values but still contain cell formatting or styles.

Set **First line** to the actual first data row when the workbook contains empty, explanatory, or other non-data rows after the header. For example, if rows 2-4 are empty and the first beneficiary record is on row 5, set **First line** to `5`.

### Record identifiers and Household membership

The identifier settings specify which workbook columns identify imported records.

| Program structure | Setting | Purpose |
| --- | --- | --- |
| Household-based | **Household ID column** | Identifies Households and links Individuals to them. The column must be present in both the `Households` and `Individuals` sheets. |
| Household-based | **Individual ID column** | Identifies records in the `Individuals` sheet. |
| People-only | **People ID column** | Identifies records in the `People` sheet. |

On the `Individuals` sheet, enter the matching Household ID from the `Households` sheet for each member. Use `0` for an external collector who belongs to no Household. Country Workspace can reuse an existing external collector in the same Program.

Country Workspace skips rows with a blank Household ID on either sheet. On the `Individuals` sheet, it also skips rows with a non-zero Household ID that does not match an imported Household.

Household IDs must be unique in the `Households` sheet. Individual and People IDs must be unique in their respective sheets.

### Household role references

On the `Households` sheet, enter the `individual_id` for each role (**Head of Household**, **Primary Collector** or **Alternate Collector**). Use IDs from the `Individuals` sheet in this workbook. If Country Workspace cannot match an ID to a person, it clears that role.

**FullHouseholdValidator** requires a head and a primary collector. The head must belong to the Household. If there is an alternate collector, the two collectors must be different people.

Collectors can belong to another Household in the same Batch or have no Household membership.

### Supported workbook content

#### Embedded images

Images can be embedded directly in the workbook and imported as field values.

Place each image in the row of the corresponding beneficiary and anchor its top-left corner inside the target column. The column must match an image field in the Program's DataChecker, either directly or through a **[Mapping Importer](../mapping_transformers.md#mapping-importers)**. During import, Country Workspace extracts the image and uses it as the value of the corresponding field.

Insert pictures with Excel's **Place over Cells** option. **Place in Cell** can leave `#VALUE!` in the cell. Each cell in an image column must contain an embedded picture or be empty. Other values, such as `#VALUE!` or a file name, cause the import to fail.

Damaged or unsupported pictures, such as WMF files, also cause the import to fail. The error identifies the sheet and, when available, the cell. Replace the picture with a PNG or JPEG file.

Alternatively, pictures can be added after the workbook has been imported by using the **Import pictures** action on the resulting Batch. See **[Import pictures](../picture_import.md)**.

#### Repeating fieldsets

Some beneficiary data is represented by repeating groups of related fields. For example, the **HOPE Document** and **HOPE Account** Fieldsets allow several documents or accounts to be imported for the same Individual.

See how to [configure a national ID](../../step_by_step_guide/configure_programme.md#documents-and-accounts) and [fill in the Excel columns](../../step_by_step_guide/data_import.md#national-ids-in-excel).

Workbook columns must produce the field names expected by the Program's Individual DataChecker after any Mapping Importer is applied, including the configured Fieldset prefixes. See **[Fieldsets](../../data_validation/datachecker_configuration.md#fieldset)** and **[Prefixes](../../data_validation/datachecker_configuration.md#prefixes)** for details.

Workbook columns can also use the HOPE Core account naming convention, such as `account__mobile__number` or `account__bank__financial_institution_pk`. Country Workspace automatically converts these `account__{type}__{field}` columns into the fields expected by the **HOPE Account** Fieldset (e.g. `mobile_number`), without requiring a Mapping Importer or Program default field. See **[Repeating fieldsets](kobo.md#repeating-fieldsets)** for details.

## Start an RDI import

1. Select the required **Office** and **[Program](../../program.md)**.
2. Open the Program page and select **Import Data**.
3. Use the **RDI** tab, which is selected by default.

The available settings depend on the beneficiary structure of the selected Program. Household-based Programs import Households and Individuals, while people-only Programs import People records without any Household data.

## Configure the import

### Batch and validation

**Batch name** becomes the name of the resulting **[Batch](../batches.md)**. If left empty, Country Workspace generates a default name.

**Validate after import** is enabled by default. When selected, Country Workspace schedules background validation jobs after the imported records have been created and processed using the selected Program's **[validation configuration](../../program.md#validation-configuration)**.

### Mapping and transformation

Select an optional **[Mapping Importer](../mapping_transformers.md#mapping-importers)** when source column names differ from the fields expected by the Program's DataCheckers. Mapping is applied while the source rows are processed.

Select an optional **[Transformer](../mapping_transformers.md#transformers)** when imported values must be converted or normalized. Transformers are applied after the beneficiary records have been created.

For household-based Programs, separate Mapping Importers and Transformers can be selected for Households and Individuals. For people-only Programs, the Individual Mapping Importer and Transformer are applied to People records.

Available Mapping Importers are limited to the selected Office and the corresponding Program DataChecker. Available Transformers are limited to the selected Office.

### Workbook settings

[Identifier fields](#record-identifiers-and-household-membership) and **Household label** refer to the original workbook column names, before any Mapping Importer is applied.

| Program structure | Setting | Default |
| --- | --- | --- |
| Household-based | **Household ID column** | `household_id` |
| Household-based | **Individual ID column** | `individual_id` |
| Household-based | **Household label** | `household_id` |
| People-only | **People ID column** | `pp_index_id` |
| People-only | **People prefix** | `pp_` |

For household-based Programs, **Household label** must specify an existing source column whose value will be used as the displayed Household name.

For people-only Programs, **People prefix** is removed, when present, from the beginning of each source column name before the record is processed.

Set **First line** to the first row containing beneficiary data, as described in [Header and first data row](#header-and-first-data-row).

### Start processing

Select the prepared Excel workbook in **File**, then select **Import**.

Country Workspace schedules a background import job. During processing, the job creates a **[Batch](../batches.md)** and adds the imported records to it.

## How RDI data is processed

RDI follows the general **[import lifecycle](../index.md#what-happens-during-import)**.

During source preparation, Country Workspace reads the required workbook sheets, normalizes column names, applies the selected Mapping Importers, processes supported document columns, applies Program defaults, and removes ignored fields.

Country Workspace stores the source data for each record it creates so you can reprocess the Batch later.

After supported relationships and Transformers have been processed, RDI performs its source-specific **[duplicate identity check](#duplicate-identities)** before validation is scheduled.

### Beneficiary relationships

For household-based Programs, Country Workspace creates Households first, then links members using the **[Household ID column](#record-identifiers-and-household-membership)**. External collectors remain outside the Household.

Country Workspace also links the [**Head of Household**, **Primary Collector**, and optional **Alternate Collector**](#household-role-references) to the corresponding imported Individuals.

People-only imports create People records without Household relationships.

### Duplicate identities

After any selected Transformers have been applied, Country Workspace checks the identity field configured in each relevant **[DataChecker](../../data_validation/datachecker_configuration.md#datachecker)**.

When the same non-empty identity value occurs more than once within the Batch, each affected record receives an identity error. This does not stop the import from completing.

This check covers duplicates within the imported Batch. Duplicate detection against records from other Batches is performed later by HOPE during merge processing.

This Batch-level check is separate from regular record validation.

Batch reprocessing clears existing errors, including duplicate identity errors, but does not run the duplicate identity check again.

### Validation after import

When **[Validate after import](#batch-and-validation)** is enabled, validation is scheduled after relationships, Transformers, and the duplicate identity check have been processed.

## Review the import results

When the **[Batch](../batches.md)** shows **Complete**, open its record lists and check that the expected records are present. A Batch can be **Complete** even if Country Workspace skipped rows.

If a Household or member is missing, check the [Household IDs](#record-identifiers-and-household-membership) in the workbook. **Reprocess Batch** cannot recover skipped rows.

Duplicate identity errors are available after import processing. Validation results appear as the background validation jobs finish.

## Reprocess the Batch

An existing Batch can be reprocessed from the source data stored with its active records. Reprocessing can apply current **[Program defaults](../../program.md#default-values)** and newly selected **[Mapping Importers](../mapping_transformers.md#mapping-importers)** or **[Transformers](../mapping_transformers.md#transformers)** without uploading the workbook again.

See **[Reprocessing](../batches.md#reprocessing)** for details.

### Failed imports

Workbook reading and record creation run in one transaction. If either step fails, the Batch and its created records are rolled back.

If processing fails later during post-processing or validation scheduling, the created Batch can remain in **Loading** status.

## Troubleshooting

If an RDI import fails, open the related background job and read the error. Check the workbook for these common problems.

- A required sheet is missing or has the wrong name.
- An identifier or Household label setting refers to a column that does not exist.
- The same Household, Individual or People identifier occurs more than once in its sheet.
- A row cannot be processed using the selected Program configuration.

Correct the workbook or import settings and start a new import. For background job, validation, and Batch-related issues, see **[Troubleshooting](../troubleshooting.md)**.
