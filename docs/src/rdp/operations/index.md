# RDP operations

Open **Registration Data Pushes** and click the RDP name. The status beside
the name applies to the whole RDP. Each check under **Operations** has its
own status.

## Supported operations

| Operation | When it appears | What it checks |
| --- | --- | --- |
| [Biometric deduplication](deduplication.md) | Enabled for the Programme | Photos for possible duplicates and image problems. |
| [Biographic deduplication](biographic-deduplication.md) | Every Programme | Names, birth dates and phone numbers for possible duplicate people. |
| [OCR](ocr.md) | Enabled for Country Workspace (off by default) | Whether an identity document image contains the expected document number. |

## Configuration

When you [create an RDP](../create.md#configure-rdp-processing), set a limit
for each check. The default is **Number of findings** set to **0**, so even
one finding triggers review.

**Findings rate** measures findings per 100 people. Biometric and biographic
deduplication count all selected people or household members, even those
without photos. OCR counts only people with a [document selected for OCR](ocr.md#documents).
No check counts people included solely as [external collectors](../push.md#collectors).

For both threshold types, biographic deduplication compares the number of
[people with duplicates](biographic-deduplication.md#configuration), not findings.

## Processing

Checks run independently. A job in **Processing history** can show **Success**
while the operation is still waiting for results. Check the
[operation status](../../step_by_step_guide/rdp.md#while-the-rdp-is-pending)
before deciding whether to retry.

## Operation statuses

| Status under Operations | What to do |
| --- | --- |
| **Pending** | Wait for the check to start. For a [clean RDP](../review.md#replacement-rdp), the original RDP may still have a job to finish. |
| **Running** | Wait for results. Counts marked *saved so far* can change. For OCR, check [Processed and Last result](ocr.md#recovery). |
| **Success** | Open **View findings** to see any issues the check found. |
| **Failure** | Expand **Show last error** and **Show log** if available. The RDP stays **Pending**. |

### Retry an operation

After resolving the error, click **Retry operations** and confirm.
**Attempts** increases when the retry starts. The operation keeps its settings.

- Eligible failed checks run first. Successful checks keep their results.
- If no check has failed, you can restart a **Running** OCR check when
  no more results are expected. [OCR](ocr.md#recovery) must be enabled.
  Completed work is preserved.
- You cannot restart [biometric](deduplication.md#failed-biometric-operation) or
  [biographic](biographic-deduplication.md#failed-biographic-operation) deduplication
  while it is **Running**.

You need **Can create RDP from selected beneficiaries** to retry operations.
For **Failure** next to the RDP name, follow the [push retry steps](../push.md#retry-a-failed-push).

## Findings and review

A check can finish with **Success** and still report findings such as a
[duplicate photo](deduplication.md#findings), a
[duplicate person](biographic-deduplication.md#findings) or a
[document number mismatch](ocr.md#findings).

Under **Operations**, click **View findings**. If you see only a count,
you need permission to view individual records to open the details.
After you [filter the list](../../step_by_step_guide/rdp.md#inspect-the-findings),
**Matching findings** shows the total across all pages.

### Findings on Household and Individual pages

In a beneficiary list, set **Findings** to **With findings** and click
**Apply**. Click a linked count to open the record’s **Findings** section.

When **RDP context** appears, the table shows results for that RDP only.
Click the RDP number to return to it.

[![Household findings for RDP #1 with one affected member and one finding](../../img/rdp/household_findings.png)](../../img/rdp/household_findings.png)

In this example, **Biometric deduplication** found one issue involving one member.

- **Members** counts each affected household member once per operation.
- **Findings** counts issues involving the record. Click a nonzero count
  to open the findings filtered by household or individual ID.

Without **RDP context**, you see findings from the latest successful check
of each type for each person. Cancelled RDPs are excluded. If the latest
check found no issues, earlier findings no longer appear here.

Click the RDP number to open the source RDP. On a household record, click
the member count to see the affected people. To see older findings, open
the original RDP and click **View findings** under **Operations**.

## Operation details

Click **Show config** to see the threshold. **Started** and **Finished**
refer to the latest attempt. For details about the check, expand **Show log**
under the operation if available.

After evaluation, expand **Show log** under **RDP log** to see
[why the RDP paused for review or started the push](../review.md).
