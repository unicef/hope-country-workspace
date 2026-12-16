# User Roles and Permissions

A **group** defines what a user can do. A **user role** assigns that group
to a user in a country office. You can also specify a program and an expiry date.

## Creating Groups with Permissions

1. In [Staff Administration](../interfaces.md#staff-administration), open
   **Authentication and Authorization** > **Groups**.
2. Click **Add group** and enter a **Name**, such as *Data validators*.
3. Under **Permissions**, choose the pages and [actions](#available-permissions)
   the group needs.
4. Click **Save**.

You can reuse an existing group. Changing its permissions affects everyone
who uses it.

## Assigning User Roles

1. In **Staff Administration**, open **Country Workspace** > **User roles**.
2. Click **Add user role** and select **User**, **Country office** and **Group**.
3. Under **Program**, select a program from that office or leave the field
   blank. See [which programs appear](#check-which-programs-appear).
4. If the role is temporary, set **Expires**. Starting on that date, the
   program selector ignores this role.
5. Click **Save**.

You can assign the same group to a user only once per office, even for
different programs. To change the program or expiry date, edit the existing role.

### Check which programs appear

The **Programme** list depends on the user’s unexpired roles in the selected
office. Superusers see all enabled programs.

| Roles in the office | Enabled programs shown |
| --- | --- |
| One role with **Program** blank | All programs in the office |
| One role with **Program** set | That program only |
| Several roles | Only programs named in those roles. If all **Program** fields are blank, the list is empty. |
| No unexpired roles | None |

Check the available actions separately. Some actions, including **Create RDP**,
check permissions for the whole office. Setting **Program** or **Expires**
alone does not restrict every action.

## Available Permissions

Users need access to the page as well as permission to perform the action.
For example, to upload an edited workbook, choose **Can Import beneficiaries**
for **Update Records**.

### Programme Permissions

| Action | Permission checked |
| --- | --- |
| **Import Data**, **Update Records** or **Import pictures** | `country_workspace.import_program_data` |
| **Export Import Template** to download an empty workbook | `country_workspace.export_import_template` |
| **Reprocess Batch** or **Run Formula on Existing Records** | `country_workspace.reprocess_batch` |
| **Configure Columns**, **Configure Alien Fields to Ignore**, **Set Defaults** or **Update Dedup Settings** | `workspaces.change_countryprogram` |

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
After the initial checks, the push starts if there are no operations or all
succeed within their limits. This can happen even if the user lacks
**Can push RDP to HOPE**.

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

For read-only access to **Async Jobs**, use `workspaces.view_countryasyncjob`.
Users can open a job to read its **Error**.
**Check** and **Queue** require `country_workspace.debug_job`.
Only superusers can see **Result**.

### Admin Links

For staff users, `country_workspace.view_admin_link` shows arrows that open
related records in **Staff Administration**. Users still need permission
to view those records.
