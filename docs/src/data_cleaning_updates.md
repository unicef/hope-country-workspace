# Data cleaning and updates.

There are several options to clean data for Households, Individuals, or People in the collector interface.

## Bulk Actions

The system allows users to perform mass operations on multiple records at once. These actions help streamline data management by applying updates to multiple Household, Individual, or People records in a single process.

### In-System Bulk Data Modifications

To perform bulk updates, go to:
```
Households | Individuals | People
```
Select the records, choose the desired **Action**, and click **Go**:

- **Mass update record fields**

    Allows the user to define values and apply them using functions like:

    ```
    set, set null, upper, lower, toggle
    ```

    Available functions depend on the field type. Enable **create missing fields** to also apply operations to fields that are absent from a record.

- **Update fields using RegEx**

    Replaces the first matching occurrence in a text value using a regular expression and a substitution pattern. Use the preview to review changes before applying them.

- **Concatenate field action**

    Combines values into a destination field using a pattern such as `{given_name} {family_name}`. The action supports preview and can be limited to empty destination fields.

- **Parse name into components**

    Splits a full name into selected given, middle, and family name fields using a trained model for the chosen country. At least one destination field must be selected.

Image and document fields are not offered by these actions. See **[Images and documents](images.md)**.

The actions run in background jobs. They change the processed fields without automatically validating the records or clearing previous validation results. Run validation again after they finish. For household-based Programs, revalidate affected Households after updating their members.

The **Calculate record checksum** action recalculates record checksums; it does not validate or edit beneficiary field values.

---

### Bulk Data Export, Offline Editing, and Reimport

Users can modify data in bulk by exporting records to a `.xlsx` file, making necessary changes outside the system, and then importing the updated file back.

The `.xlsx` file contains two protected columns: `id` and `version`. **These columns should not be modified during regular editing**, as they are essential for correctly identifying and updating records.

Image and document fields are left out of the exported file, and a column matching one of them is ignored on import. Use **[Import pictures](data_import/picture_import.md)** to update pictures in bulk.

Additionally, the system includes a **concurrency control mechanism** to prevent accidental overwrites of updated data.

#### Process Overview

1. **Export Data**

    To begin, navigate to:
    ```
    Households | Individuals | People
    ```
    Select the records and apply the action **"Export records as .xlsx for bulk updates"**.
    Then, choose the columns to update and press **[Export]**. Enable **Include errors and validity status** if validation information is needed.
    The export process will be scheduled as an asynchronous task and the generated workbook will be sent to your email address.

2. **Edit the Exported File**

    Once the `.xlsx` file is generated, update the necessary values while ensuring that the `id` and `version` columns remain unchanged. The optional validation status and error columns are informational and ignored on import.

3. **Import the Updated File Back into the System**

    After making the necessary modifications, navigate to:
    ```
    Programme
    ```
    Press **[Update Records]**, select the file, choose the target (`Household | Individual`), and optionally provide a description. For people-only Programs, use the Individual target.
    Finally, press **[Import]**. This action will schedule an asynchronous task to process the updates.

    Review the job in **Async Jobs**. Updated records have their validation results cleared and must be validated again.

#### **Preventing Conflicts with `CONCURRENCY_GUARD`**

To ensure data consistency, the system provides the **`CONCURRENCY_GUARD`** parameter.
When enabled, it prevents updates if a record has changed after the export. This ensures that newer modifications made by other users or processes are not accidentally overwritten during import.
Records with a version mismatch are skipped. Re-export those records before making further changes.

---

## **Single-Entity Operations**

Unlike bulk actions, these operations apply to a single Household, Individual, or People record. To access these actions, go to:
```
Households | Individuals | People
```
Open a record, then use the available buttons:

### Edit a record

Open a record, update its fields, and save. The DataChecker validates the record on save. Use **History** to review previous field changes.

### Validate
Ensures that the record meets the required data standards.
If any issues are detected, the affected fields turn red, and an explanatory error message appears.

### View Raw Data

Allows the user to see the raw, unprocessed data of the selected record.
This can be useful for debugging or reviewing the exact stored values before applying further modifications.
Pictures in the stored source data are shown as thumbnails together with the identifier of the stored file. This view does not show subsequent edits to the processed fields.
