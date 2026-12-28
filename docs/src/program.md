# Program

A **Program** represents a campaign or intervention targeting a specific group of beneficiaries for a specific operational need, such as *Cash for Nutrition* or *Emergency Food Assistance*.

Within the [Analyst / Collector Workspace](interfaces.md#analyst-collector-workspace), the selected Program becomes the working context for beneficiary management. Imports, beneficiary records, Batches, validation, and related workflows all operate within the currently selected Program.

## Configure a Programme

Open **Programme** and choose [**Configure Programme**](step_by_step_guide/configure_programme.md)
to review changes to several settings together. For a single task, use
**Configure Columns**, **Set Defaults** or **Configure Alien Fields to Ignore** when available.
Each of these actions saves its own settings independently of the wizard.

### When can I save?

You can review changes while saving is blocked. The wizard checks the entire
draft, including any [DataChecker copies](data_validation/datachecker_configuration.md#programme-specific-datacheckers)
shown on **Review & Save**. Programme cleanup blocks all saves.

| Changes in the draft | Wait for | Resets validation? |
| --- | --- | --- |
| List columns only | — | No |
| Defaults, ignored fields or **Alien Validation Enabled** | Jobs | No |
| Copy the assigned DataChecker without changing its fields | Jobs | No |
| Assign a first or different checker, change the beneficiary validator, or edit fields, labels, required flags, documents or accounts | Jobs and RDPs | Yes |

If several rows apply, follow the most restrictive one. **Jobs** means queued
or running jobs for this Programme. A [Registration Data Push (RDP)](rdp/lifecycle.md#statuses)
is unfinished until it reaches **Success** or **Cancelled**. An RDP in **Failure** still counts.

A reset affects all previously checked active records in the Programme,
including other record types. Run [**Validate Programme**](step_by_step_guide/data_preparation.md#2-validate-records)
to check them again. Changing import settings does not rewrite existing records.
[Reprocessing a Batch](data_import/batches.md#reprocessing) rebuilds records
from the stored source data and can overwrite manual edits.

## What a Program defines

A Program defines how beneficiary data is imported, validated, and displayed.

### Beneficiary structure

The Program type in HOPE (`is_social_worker_program`) determines the beneficiary structure.
The **Beneficiary Group** sets the beneficiary labels used in the workspace.

Two structures are supported:

- **Household-based**: each Household contains one or more Individuals.
- **People-only**: Individuals are managed without Households.

The selected structure determines how beneficiary data is imported, validated, managed, and displayed throughout the workspace.

### Validation configuration

Validation is based on:

- **[DataCheckers](data_validation/datachecker_configuration.md)** that define the expected beneficiary fields;
- a beneficiary validator that performs additional validation of the beneficiary structure;
- the **[Alien validation enabled](data_validation/alien_fields.md)** setting, which controls whether unexpected processed fields are checked during validation;
- the **[Alien columns to ignore](#alien-columns-to-ignore)** lists.

After import, validation is scheduled when **[Validate after import](data_import/index.md#validation-after-import)** is enabled.

See **[Alien Fields](data_validation/alien_fields.md)** for more information.

### Default values

Programs can define default values for Households and Individuals.

These values are applied during **[Data Import](data_import/index.md)** when the corresponding beneficiary field is missing or has a null value. They help ensure that required beneficiary fields are populated consistently.

### Display configuration

A Program defines which beneficiary fields are displayed in the [Analyst / Collector Workspace](interfaces.md#analyst-collector-workspace).

Display settings affect only the user interface and do not influence imported or stored data.

### Alien columns to ignore

Programs can define processed fields that should be excluded from Alien Field validation.

During import and reprocessing, matching fields are also removed before Transformers are applied.

See **[Alien Fields](data_validation/alien_fields.md)** for configuration and processing details.

### Deduplication settings

For Programs with **Biometric deduplication enabled**, the Program page displays the current deduplication settings retrieved from DedupEngine in real time.

The settings are not stored in the Country Workspace database. When permitted by the current policy, they can be updated from Country Workspace, with changes applied directly to DedupEngine.

If DedupEngine is unavailable, the settings may be displayed as `N/A`.

## Start an import

Select **Import Data** on the Program page or in a beneficiary list to start an import.

The import always uses the currently selected Program and creates a **[Batch](data_import/batches.md)** containing the imported records for that Program.

For an overview of the import workflow, see **[Data Import](data_import/index.md)**. Source-specific instructions are available in **[Data sources](data_import/sources/index.md)**.

## After import

After an import completes:

- imported beneficiary records become available within the selected Program;
- validation results become available after any scheduled validation finishes;
- the created **[Batch](data_import/batches.md)** can be reviewed and, if necessary, reprocessed.

See **[Batches](data_import/batches.md)** to review import results, monitor validation, and reprocess existing Batches.
