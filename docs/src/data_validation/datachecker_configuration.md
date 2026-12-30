# DataChecker configuration

A DataChecker defines the fields for a record, which ones are required and what values they accept.

## DataChecker context

A household-based Programme uses a **Household checker** and an **Individual checker**.
A people-only Programme uses the **Individual checker** for People.

DataChecker fields must fully match the beneficiary data structure expected by HOPE Core. HOPE Core is the source of truth for field names, required fields, field types, and validation expectations.

## Programme-specific DataCheckers

Use [**Configure Programme**](../step_by_step_guide/configure_programme.md)
to adapt fields for one Programme. On **Review & Save**, check the action
for each record type, even if you skipped its step.

- **New DataChecker** means the wizard will create and assign a copy to this Programme. The wizard copies
  built-in checkers, [configured defaults](../config/constance.md#datachecker-defaults)
  and checkers shared with another Programme or record type. This also happens
  when you start from a different checker. The original stays available.
- **Updated DataChecker** means the wizard will change a checker used only by this Programme and record type.
  The wizard can update it in place if it is neither built-in nor a configured default.

A copy can still use the original Fieldsets. When you edit a field in a shared
Fieldset, the wizard copies that Fieldset before applying the edit.
Changes made directly to a shared Fieldset in Staff Administration can affect
every checker that uses it.

If you need existing [Mapping Importers](../data_import/mapping_transformers.md#mapping-importers)
for a new checker, select them on **Review & Save** before saving.

## Where to find it

To manage reusable definitions and Fieldsets, open **Home › Flex Fields** in Staff Administration.

This section contains:

- **DataCheckers** — final validation configurations assigned to Programs;
- **Field Definitions** — reusable field types;
- **Fieldsets** — reusable groups of fields;
- **Flex Fields** — technical beneficiary fields used in validation and imports.

## When DataChecker is used

DataChecker can be used when:

- beneficiary data is imported or validated after import;
- a beneficiary is edited in the admin form;
- a single beneficiary is validated manually;
- the whole Program is validated.


## How DataChecker configuration is built

The diagram below shows how reusable [Fieldsets](#fieldset) and [prefixes](#prefixes) affect the final fields inside a DataChecker.

```mermaid
flowchart TB
    subgraph DC["DataChecker: pr1 Ind core"]
        CORE["Fieldset: Individual core<br/>order: 1<br/>prefix: empty"]
        NID["Fieldset: HOPE Document<br/>order: 2<br/>prefix: national_id_"]
        PASS["Fieldset: HOPE Document<br/>order: 3<br/>prefix: passport_"]
    end

    subgraph IND["Reusable Fieldset: Individual core"]
        SEX["Flex Field: sex"]
        BIRTH["Flex Field: birth_date"]
    end

    subgraph DOC["Reusable Fieldset: HOPE Document"]
        NUMBER["Flex Field: document_number"]
        COUNTRY["Flex Field: country"]
    end

    SEX --> SEX_DEF["Field Definition: Sex choice"]
    BIRTH --> DATE_DEF["Field Definition: Date field"]
    NUMBER --> TEXT_DEF["Field Definition: Text field"]
    COUNTRY --> COUNTRY_DEF["Field Definition: Country choice"]

    CORE -. "sex stays sex" .-> SEX
    CORE -. "birth_date stays birth_date" .-> BIRTH

    NID -. "document_number becomes national_id_document_number" .-> NUMBER
    PASS -. "document_number becomes passport_document_number" .-> NUMBER
```

A [DataChecker](#datachecker) is built from one or more [Fieldsets](#fieldset).

A [Fieldset](#fieldset) is a reusable group of related [Flex Fields](#flex-field). It can be added to a DataChecker once without a prefix, or reused several times with different prefixes.

A [prefix](#prefixes) is applied only inside a specific DataChecker. It changes final field names without changing the original Fieldset. For example, `document_number` can become `national_id_document_number` or `passport_document_number`.

Without a prefix, field names stay unchanged: `sex` stays `sex`, `birth_date` stays `birth_date`.

A [Flex Field](#flex-field) is the actual beneficiary field. It uses a [Field Definition](#field-definition) for its field type and default attributes.

The prefixed names exist only in the final [DataChecker](#datachecker) structure; the reusable [Fieldset](#fieldset) itself stays unchanged.

## Recommended workflow

```mermaid
flowchart TD
    Core["HOPE Core expected structure"]

    subgraph Config["Build DataChecker configuration"]
        FD["Field Definitions<br/>reusable field types"]
        FF["Flex Fields<br/>technical field names"]
        FS["Fieldsets<br/>field groups + validation"]
        DC["DataChecker<br/>final validation setup"]

        FD --> FF
        FF --> FS
        FS --> DC
    end

    subgraph Check["Verify configuration"]
        T1["Test Fieldsets"]
        T2["Test DataChecker"]
        VF["Validate sample file"]
        XLS["Create XLSX importer"]

        T1 --> T2
        T2 --> VF
        T2 --> XLS
    end

    subgraph Use["Use in CW"]
        Program["Assign to Program"]
        Import["Import beneficiary data"]
        Validate["Run beneficiary validation"]

        Program --> Import
        Program --> Validate
        Import --> Validate
    end

    Core -. defines expected fields .-> FD
    Core -. defines names and structure .-> FF
    Core -. defines required grouping .-> FS
    DC --> Check
    Check --> Program
```

## Main concepts

### Field Definition

A Field Definition describes a reusable field type used by [Flex Fields](#flex-field).

![Field Definitions list](../img/validation/datachecker/field-definitions-list.png)

#### Creating a Field Definition

![Add Field Definition](../img/validation/datachecker/field-definitions-add.png)

To create a new Field Definition:

1. Open **Field Definitions**, click **Add Field Definition**.
2. Fill in **Name**, select **Field type**, add **Description** if needed.
3. Save the record.

#### Changing a Field Definition

![Change Field Definition](../img/validation/datachecker/field-definitions-change.png)

On the Field Definition change page, use:

- **Configure** to edit attributes for the selected field type;
- **Test** to open a simple form and check how the field behaves with real input.

Field attributes depend on the selected field type. Some attributes are common, such as `required` or `help_text`; others are type-specific, for example `max_length`, `min_length`, `allow_empty_file`, etc.

### Fieldset

A Fieldset is a group of [Flex Fields](#flex-field) that can be reused in a [DataChecker](#datachecker).

![Fieldsets list](../img/validation/datachecker/fieldsets-list.png)

#### Creating a Fieldset

![Add Fieldset](../img/validation/datachecker/fieldsets-add.png)

To create a Fieldset manually:

1. Open **Fieldsets**, click **Add Fieldset**.
2. Fill in **Name** and **Description** if needed.
3. Set **Extends** only if this Fieldset should reuse fields from another Fieldset.
4. Set **Content type** only if this Fieldset is based on a Django model.
5. Set [**Group**](#group) to specify a default group for this Fieldset.
6. Add [**Validation**](#validation) only if cross-field validation is needed.
7. Save the record.

You can also use **Create from Content Type** to generate a Fieldset from an existing Django model form.

#### Changing a Fieldset

![Change Fieldset](../img/validation/datachecker/fieldsets-change.png)

On the Fieldset change page, use:

- [**Fields**](#fields) to add, edit, or delete [Flex Fields](#flex-field) in this Fieldset;
- **Inspect** to review the generated field structure and final field attributes;
- **Test** to open a generated form with all fields from this Fieldset and validate sample input before using the Fieldset in a [DataChecker](#datachecker);
- **Detect changes** to compare the Fieldset with its Content Type, when Content Type is configured.

#### Fields

Use **Fields** to manage [Flex Fields](#flex-field) inside the Fieldset.

![Fieldset Fields](../img/validation/datachecker/fieldsets-fields.png)

Each row defines the field name, field type, optional Master field, edit link, and delete flag.

#### Group

**Group** sets the default group name for this Fieldset, for example
`documents` for `HOPE Document`. To [group fields when sending data to HOPE](#groups),
also set a **Prefix** when you add the Fieldset to a DataChecker.

#### Validation

Fieldset validation is used for cross-field checks. Validation rules are written in JavaScript and have access to the `data` variable.

Return `true` when the data is valid, or return an errors object when validation fails.

Example: makes `country` and `document_number` required when any document data is provided.

```javascript
const hasDocumentData = data.country || data.document_number || data.image || data.issuance_date || data.expiry_date;
const errors = {};
const labels = {country: "Country", document_number: "Document number"};

if (hasDocumentData) {
  for (const field of ["country", "document_number"]) {
    if (!data[field]) {
      errors[field] = `${labels[field]} is required when document data is provided.`;
    }
  }
}

return Object.keys(errors).length ? errors : true;
```

Use field names from the Fieldset, not display labels.

### Flex Field

A Flex Field is the actual field used in beneficiary data. It links a technical field name with a [Field Definition](#field-definition) and a [Fieldset](#fieldset).

![Flex Fields list](../img/validation/datachecker/flex-fields-list.png)

The field name is used in imports, validation, and beneficiary data.

#### Creating a Flex Field

![Add Flex Field](../img/validation/datachecker/flex-fields-add.png)

To create a new Flex Field:

1. Open **Flex Fields**, click **Add Flex Field**.
2. Fill in **Name** using the field name expected by HOPE Core.
3. Select **Definition** and **Fieldset**.
4. Set **Master** only for dependent fields, when available values depend on another field in the same Fieldset.
5. Use **Overrides** only if the selected [Field Definition](#field-definition) needs to be adjusted for this specific field:
   - **Regex** to replace the default regex validation;
   - **Attrs** to override or extend field attributes;
   - **Validation** to replace the default JavaScript validation.
6. Save the record.

#### Changing a Flex Field

![Change Flex Field](../img/validation/datachecker/flex-fields-change.png)

On the Flex Field change page, use **Test** to open a simple form and check how the field behaves with real input.

Do not change **Name** after data has already been imported unless the same change is also expected by HOPE Core.

#### Configuring choices for a new field

If the wizard reports missing choices, save the Programme first. For a field that gets its choices from HOPE, [sync the field lookups](../config/data_sync.md#step-3-sync-flex-fields-lookups).

For a custom field such as `school_type`, set the choices on the **Flex Field**. This keeps the shared Field Definition unchanged.

1. In **Staff Administration**, open **Home › Flex Fields › Flex Fields** and search for the field name shown on **Review & Save**.
2. Open the row for the custom Fieldset used by your Programme's DataChecker.
3. Under **Overrides › Attrs**, add `choices` to the existing JSON object. Keep the other attributes, including `label` and `required`.
4. Click **Save and continue editing**, then **Test** to check the available options.

For example, this field accepts the codes `public` and `private` during import and displays **Public** and **Private** in forms.

```json
{
  "label": "School type",
  "required": true,
  "choices": [["public", "Public"], ["private", "Private"]]
}
```

### DataChecker

A DataChecker is the final validation configuration used by a Program. It combines one or more [Fieldsets](#fieldset).

![DataCheckers list](../img/validation/datachecker/datacheckers-list.png)

#### Creating a DataChecker

![Add DataChecker](../img/validation/datachecker/datacheckers-add.png)

To create a new DataChecker:

1. Open **DataCheckers**, click **Add DataChecker**.
2. Fill in **Name** and **Description** if needed.
3. Add the required Fieldsets in **Data Checker Fieldsets**.
4. Set a [**Prefix**](#prefixes) to distinguish repeated fields or [group fields for HOPE](#groups).
5. Set **Order** to arrange [Fieldsets](#fieldset) in this [DataChecker](#datachecker) configuration.
6. Use [**Override group default value**](#groups) only when the Fieldset group should be replaced.
7. Save the record.

Field names inside one DataChecker must be unique. Only one Identity Field is allowed per DataChecker.

#### Prefixes

**Prefix** changes field names from the selected [Fieldset](#fieldset) inside this DataChecker.

If the Fieldset has a field `number`:

| Prefix | Resulting field name |
|---|---|
| empty | `number` |
| `national_id_` | `national_id_number` |
| `national_id_%s` | `national_id_number` |
| `%s_national_id` | `number_national_id` |

Use a simple prefix like `national_id_` when the field name should only be prefixed. Use `%s` only when the original field name must be inserted into a custom position.

#### Groups

When sending data to HOPE, Country Workspace groups fields only if the
Fieldset has both a **Prefix** and a **Group**. Without a prefix, the
fields stay at the top level under their original names.

For example, set **Group** to `documents` on the `HOPE Document` Fieldset
and **Prefix** to `national_id_` in the DataChecker. If the imported field
`national_id_document_number` contains `ABC123`, the corresponding part
of the record sent to HOPE looks like this.

```json
{
  "documents": [
    {
      "type": "national_id",
      "document_number": "ABC123"
    }
  ]
}
```

In this example, the prefix `national_id_` gives the document type `national_id`.
To change the group for this DataChecker only, use **Override group default value**.

| Override group default value | Group in the DataChecker | Result with prefix `national_id_` |
| --- | --- | --- |
| Unchecked | Ignored | Use the Fieldset group `documents`. |
| Checked | `identity_documents` | Use `identity_documents` as the group name. |
| Checked | Empty | Keep `national_id_document_number` at the top level. |

With the override checked and **Group** empty, the same field looks like this.

```json
{
  "national_id_document_number": "ABC123"
}
```

#### Changing a DataChecker

![Change DataChecker](../img/validation/datachecker/datacheckers-change.png)

On the DataChecker change page, use:

- **Inspect** to review the generated field structure and final field attributes;
- **Validate** to upload a sample import file and check how its rows are validated;
- **Create XLS importer** to download an XLSX import template generated from the DataChecker fields;
- **Test** to open a generated form with all fields from this DataChecker and validate sample input.

## Required HOPE Core fields

If a field is required by HOPE Core, the corresponding DataChecker field must be marked as required.

For a [Flex Field](#flex-field), make sure the final field attributes contain:

```json
{
  "required": true
}
```

This can be configured on the [Field Definition](#field-definition) when the field is always required, or in the **Flex Field Overrides › Attrs** when the field should be required only in this specific configuration.

Use **Inspect** on the [DataChecker](#datachecker) to check the final field attributes before assigning the DataChecker to a [Program](../program.md#validation-configuration).

## Best practices

- Reuse existing [Field Definitions](#field-definition) and keep [Fieldsets](#fieldset) focused.
- Keep technical field names stable after data has already been imported.
- Use [prefixes](#prefixes) and [groups](#groups) only when the beneficiary data structure requires them.
- Use Fieldset [validation](#validation) only for cross-field checks.
- Test the configuration with sample data before assigning it to a Program or using it in production.
