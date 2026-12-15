# Validation

CW uses DataChecker to validate beneficiary records.

DataChecker defines which fields are expected for beneficiaries, how they are grouped, and which validation rules should be applied.

The DataChecker also normalizes field values during validation.

Beneficiary validation can be run for:

- a single beneficiary using **Validate**;
- selected records using **Validate selected records** in the beneficiary list;
- all active beneficiaries in a Program using **Validate Programme**, regardless of list filters;
- records edited through the beneficiary admin form (DataChecker validation on save).

Validation can also be scheduled automatically after import, Batch reprocessing, or picture import.

For household-based Programs, Household validation checks the Household, its members, linked external collectors, and the configured Beneficiary Validator. For people-only Programs, validation checks People records individually.

The **Valid** filter in the beneficiary list offers **Valid**, **Invalid**, and **Not Verified**. These reflect the stored validation results, not necessarily the current data: run validation again after updates that do not trigger it automatically.

See [Alien Fields](alien_fields.md) for unexpected-field validation.

DataChecker configuration is managed in the Django admin under **Home › Flex Fields**.

See the detailed [DataChecker configuration](datachecker_configuration.md) guide.
