# User Roles and Permissions

Proper user role and permission configuration ensures that users have appropriate access levels based on their responsibilities.

## Understanding the Permission System

Permissions in Country Workspace are organized through **Groups** and the **User Role** table, not through the Django user model directly.

A user’s roles determine which programs they can select in an office. Each group grants permissions for specific actions.

### How Permissions Work

1. **Create a Group** with specific permissions
2. **Assign the Group to a User** via the User Role table for a specific office and optionally a specific program
3. Check the user’s access
    - Which country offices a user can access
    - Which programs within those offices they can work with
    - What actions they can perform (e.g., push data to HOPE, validate records, etc.)

## Creating Groups with Permissions

### Step 1: Create a Group

Navigate to:
```
Admin › Authentication and Authorization › Groups
```

Click **[Add Group]** and give it a descriptive name (e.g., "Data Collectors", "Validators", "Managers").

### Step 2: Assign Permissions to the Group

Select the [permissions](#available-permissions) the group needs and click **Save**.

## Assigning User Roles

Navigate to:
```
Admin › COUNTRY WORKSPACE › User roles
```

Click **Add user role**, fill in the fields below and click **Save**.

### Required Fields

- **User** - Select the user to grant permissions to
- **Country Office** - Select the office this role applies to
- **Group** - Select the group with the permissions you want to grant

You can assign the same group to a user only once per office.

### Optional Fields

- **Program** - Choose a program in the selected office. If this is the user’s only unexpired role in that office, leave the field blank to show all enabled programs.
- **Expires** - The role stops affecting the program list on this date. Leave blank for no expiry.

With several unexpired roles in one office, users see only the enabled programs named in those roles. If all **Program** fields are blank, the list is empty. Superusers see all enabled programs.

Some actions check permissions across the whole office. For example, the permission check for **Create RDP** ignores **Program** and **Expires**.

### Example Scenarios

Each user in these examples has one role in the office.

**Show all enabled programs in an office**

- User: john.doe
- Country Office: Afghanistan
- Group: Data Validators
- Program: (empty)

John can select any enabled program in the Afghanistan office.

**Show one program for a limited time**

- User: jane.smith
- Country Office: Ukraine
- Group: Data Collectors
- Program: Cash Transfer Program
- Expires: 2027-12-31

Jane sees only the Cash Transfer Program in the Ukraine office. It disappears from her list on 31 December 2027.

## Available Permissions

Users need access to the page as well as permission to perform the action.

### Programme Permissions

- **`country_workspace.import_program_data`** - Can Import beneficiaries

    Required for **Import Data**, **Update Records** and **Import pictures**.

- **`country_workspace.export_import_template`** - Can Export import template

    Allows users to download, from the programme page, an empty `.xlsx` template built from the programme's data checkers. The file has a `Households` and an `Individuals` sheet (or a single `People` data sheet for people-only programmes) and can be shared with the country office, then imported back through **Import Data** without changing the import form defaults.

- **`country_workspace.view_admin_link`** - Can see admin links

    Allows staff users to see the admin link icon (the arrow next to a field label or in the page breadcrumbs) that opens the related object in the Django admin. Users without this permission don't see the link, even if they are staff.

- **`country_workspace.reprocess_batch`** - Can reprocess batch

    Allows users to run **Reprocess Batch** or **Run Formula on Existing Records**.

- **`workspaces.change_countryprogram`** - Can change country program

    Required for [**Configure Programme**](../step_by_step_guide/configure_programme.md),
    **Configure Columns**, **Configure Alien Fields to Ignore**, **Set Defaults** and **Update Dedup Settings**.
    The wizard checks for an unexpired role that covers the selected Programme
    or the whole Office, both when opening the wizard and when saving.

### Mapping Importers in the wizard

To see [Mapping Importers](../data_import/mapping_transformers.md#mapping-importers)
on **Review & Save**, users need `country_workspace.view_mappingimporter`.
To copy them to a new DataChecker, they also need `country_workspace.add_mappingimporter`.
The wizard checks these permissions for the selected Office.
Users can save the Programme without copying mappings.

### Beneficiary (Household/Individual) Permissions

| Action on selected records | Permission checked |
| --- | --- |
| **Validate selected records** | `country_workspace.validate_beneficiary` |
| **Mass update record fields** or **Concatenate field action** | `country_workspace.mass_update_beneficiary` |
| **Update fields using RegEx** | `country_workspace.regex_update_beneficiary` |
| **Export records as .xlsx for bulk updates** | `country_workspace.export_beneficiary` |
| **Calculate record checksum** | `country_workspace.calculate_checksum` |
| **Parse name into components** | `country_workspace.name_parser_beneficiary` |

For [Excel updates](../step_by_step_guide/data_preparation.md#update-records-in-excel),
users need both **Export records as .xlsx for bulk updates** and **Update Records**.

### Registration Data Pushes

**[Creating an RDP](../step_by_step_guide/rdp.md#2-create-the-rdp) can send data to HOPE automatically.**
If no operations are required or all succeed within their limits, the push starts even if the user lacks **Can push RDP to HOPE**.

| Action | Permission in Groups | Permission code |
| --- | --- | --- |
| **Create RDP** or **Retry operations** | Can create RDP from selected beneficiaries | `country_workspace.create_rdp` |
| **Push all to HOPE**, **Create clean RDP** or **Retry push to HOPE** | Can push RDP to HOPE | `country_workspace.push_rdp_to_hope` |
| [Cancel RDP](../rdp/lifecycle.md#cancel-an-rdp) | Can cancel RDP | `country_workspace.cancel_rdp` |
| [Reset](../rdp/lifecycle.md#staff-reset) or [Fail stuck push](../rdp/lifecycle.md#recover-a-stuck-push) in **Staff Administration** | Can reset RDP | `country_workspace.reset_rdp` |

The [RDP status](../rdp/lifecycle.md#statuses) also determines which actions are available.

For read-only access in the workspace, use these permissions.

- **Registration Data Pushes** — `workspaces.view_countryrdp`.
- **Findings** — also add `workspaces.view_countryindividual`.
- Household links and the **Household ID** filter — also add `workspaces.view_countryhousehold` for household-based programs.

### Job Permissions

- **`workspaces.view_countryasyncjob`** - Can view Background Job

    Allows users to open **Async Jobs** and read a job’s **Error**. Only superusers can see **Result**.

- **`country_workspace.debug_job`** - Can debug background jobs

    Required for **Check** and **Queue** on the job page.
