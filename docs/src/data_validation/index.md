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

## Admin area fields

The admin area fields (`admin1` to `admin4`, labelled **Geo Location Lvl 1** to **Lvl 4**) only accept a P-code of an admin area of the matching level that exists in CW for the Office's countries. Admin areas are synced from HOPE (see [Data sync](../config/data_sync.md)). A code that is not in that list, or that belongs to another level, makes the record invalid. An empty value is accepted unless the field is configured as required.

Validation always uses the record's own Office and Program, whichever Office is selected in the Workspace and whether it is started from the Workspace or from Staff Administration. The list of admin areas is read when a validation run starts, so areas synced from HOPE are used immediately, without waiting for a cache to expire.

Records validated before this check was enforced may still be marked **Valid** with an unknown admin area code. Run **Validate Programme** again before pushing them to HOPE.

See [Alien Fields](alien_fields.md) for unexpected-field validation.

DataChecker configuration is managed in the Django admin under **Home › Flex Fields**.

See the detailed [DataChecker configuration](datachecker_configuration.md) guide.
