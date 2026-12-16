# Registration Data Push (RDP)

Use a Registration Data Push (RDP) to send selected records to HOPE Core.

If you already started an RDP, open **Registration Data Pushes** and
[check its status](#3-monitor-processing). A Programme can have only
one unfinished RDP, even after a failed push.

## 1. Select beneficiaries

In the left menu, look between **Programme** and **Batches**.
[List names](../program.md#beneficiary-structure) vary by Programme.

If you see **two lists**, open the first one to select whole households.
If you see **one list**, open it to select people.

1. To see just one import, select it in **Batch** and click **Apply**.
   Skip this if you opened the list from that batch.
2. Look for a green tick under **Is valid** for each record you want to send.
   [Fix any errors](data_preparation.md#2-validate-records) first.
3. Tick the box at the far left of each row you want to send.
   Check the total next to **Go**.
4. Choose **Create RDP** from **Action** and click **Go** to open the form.

In the [example list](data_preparation.md#1-find-and-select-beneficiary-records),
**2 of 5 selected** means two households.
Their members and linked [external collectors](../rdp/push.md#collectors)
are included automatically. All must pass validation.

If **Create RDP** is missing, check which list you opened. The Programme
must have a Beneficiary Group, and you need the permission
**Can create RDP from selected beneficiaries**.

## 2. Create the RDP

Enter a name for this RDP in **Batch name** or leave it blank to use
the current date and time.

A **finding** is a possible problem, such as a duplicate photo.
If **Operations** appears, choose a **Threshold type** and enter a
**Threshold** for each [check](../rdp/operations/index.md#configuration).

- **Number of findings** sets a limit on the total for that check. Enter a whole number.
- **Findings rate** sets a limit per 100 people. For example, 2 findings
  among 50 people give a rate of 4 per 100. Biometric deduplication counts
  all selected people or household members. OCR counts only those with a
  document selected for OCR. Both checks exclude external collectors.
  Hover over **ⓘ** beside **Findings rate** to see who counts for that check.

The push pauses for review when a result exceeds the limit. Here,
**Number of findings** is selected and **Threshold** is **0**, so one
finding triggers review.

![Create RDP with Number of findings selected and Threshold set to 0](../img/step_by_step_guide/rdp/create_rdp.png)

**Creating an RDP can send data automatically.** After the
[initial checks](../rdp/create.md#before-creating-an-rdp), the push starts
if no operations are listed or all succeed within their limits.

Click **Create RDP**. Country Workspace opens **Registration Data Pushes**
while it creates the RDP.

## 3. Monitor processing

Click the RDP name. Use **Records** to see who is included.

If the RDP is missing, open the **Create RDP** job in **Async Jobs**.
Resolve any error before trying again. You may need to [validate records](data_preparation.md#2-validate-records)
or finish another RDP.

Check the **status next to the RDP name**.

| RDP status | Next step |
| --- | --- |
| **Pending** | [Check the operations and jobs](#while-the-rdp-is-pending). |
| **Awaiting review** | [Review findings and choose an action](#4-review-findings-if-required). |
| **Push in progress** | [Check the transfer](#5-verify-the-push-to-hope-core). |
| **Success** | [Check the records sent to HOPE](#confirm-success). |
| **Failure** | [Find out why the push failed](#if-the-push-fails). |
| **Cancelled** | This RDP will send no more data. If you created a clean RDP, open the new one. |

### While the RDP is pending

Look under **Operations** to see which checks are still running. Click a job
in **Processing history** to see what happened during that step.

In this example, the RDP is **Pending** and **Biometric deduplication**
is **Running**, even though the top bar says **No pending jobs**.

![RDP status Pending and Biometric deduplication status Running](../img/step_by_step_guide/rdp/rdp_pending.png)

Each operation has its own **Status**. The status next to the RDP name
applies to the whole RDP.

| Operation status | What to do |
| --- | --- |
| **Pending** | Wait for the operation to start or resume. |
| **Running** | Wait for the result. Counts marked *saved so far* may change. For OCR, use **Processed** and **Last result** to [check progress](../rdp/operations/ocr.md#recovery). |
| **Success** | Click **View findings** to see any issues the operation found. |
| **Failure** | [Check the error and retry the operation](#if-an-operation-fails). The RDP stays **Pending**. |

If all operations succeeded or none are listed, find **Evaluate RDP for push**
in **Processing history**. If it failed, open the job and follow the
[evaluation recovery steps](../rdp/troubleshooting.md#push-evaluation-failed).

### If an operation fails

Here, **Biometric deduplication** failed. The RDP is still **Pending**
and the push has not started. **View findings (0)** shows only what
was saved before the check failed.

![Pending RDP with a failed biometric operation and the Retry operations button](../img/step_by_step_guide/rdp/rdp_operation_failure.png)

1. Under the failed operation, expand **Show last error** and **Show log** if available.
2. Once the cause is resolved, click **Retry operations** and confirm.
   You need the same permission as for **Create RDP**. If the button is
   unavailable, see [operation recovery](../rdp/troubleshooting.md#operation-requires-recovery).
3. When the retry starts, check **Attempts** and **Status** under **Operations**.

For **Failure** next to the RDP name, see [If the push fails](#if-the-push-fails).

## 4. Review findings if required

When the RDP shows **Awaiting review**, click **Show log** under **RDP log**.
Find **Review required** to see which checks exceeded their limits.

Here, **Biometric deduplication** succeeded and reported **5 findings**
affecting **6 people**. One finding can involve two people.

![RDP awaiting review with 5 biometric findings affecting 6 people](../img/step_by_step_guide/rdp/rdp_awaiting_review.png)

### Inspect the findings

Under **Operations**, click **View findings**. Read **Finding** and
**Details** for each row. This example shows two of several possible
[biometric finding types](../rdp/operations/deduplication.md#findings).

![A possible duplicate and a photo flagged for multiple faces](../img/step_by_step_guide/rdp/rdp_findings.png)

- **Duplicate** — compare **Image** and **Related image**. Here, the same
  photo appears for people in households #11 and #12. Click both names
  to check the records.
- **Multiple faces detected** — check the photo for the person shown.

Filter by **Finding type**, **Individual ID** or **Household ID** (if shown)
and click **Apply**. IDs also match related people and their households.
Click **Clear** to see all findings again.

Click the RDP name above **Findings** to return. Review any other checks,
including [OCR](../rdp/operations/ocr.md#findings) if shown.

You can also click the number under **Findings** on a household or
individual record to see [results for that record](../rdp/operations/index.md#findings-on-household-and-individual-pages).
When **RDP context** appears, the results cover only that RDP.

### Choose a review action

**Push all to HOPE** and **Create clean RDP** require **Can push RDP to HOPE**.
To cancel the RDP directly, you need **Can cancel RDP**.

**Cancel RDP** can take effect immediately. If cancelling or creating
a clean RDP shows a warning about a linked Registration Data Import (RDI),
confirm only after checking that it was deleted in HOPE.

| What you want to do | Action |
| --- | --- |
| Send everyone, including people with findings | Click **Push all to HOPE**, confirm and [check the transfer](#5-verify-the-push-to-hope-core). |
| Exclude records flagged by a check | [Create a clean RDP](#create-a-clean-rdp). |
| Stop or choose the records yourself | Click **Cancel RDP**. [Correct records](data_preparation.md#4-correct-and-update-records) if needed before [starting again](#1-select-beneficiaries). |

### Create a clean RDP

Click **Create clean RDP**. All **Exceeded operations** are selected.
Here, one box covers all 5 findings, even if you filtered the **Findings** page.

![Create clean RDP with Biometric deduplication selected for all 5 findings](../img/step_by_step_guide/rdp/create_clean_rdp.png)

1. Keep an operation selected to exclude everyone affected by its findings.
   Clear its box to accept its findings for the people who remain.
2. Keep at least one operation selected. At least one beneficiary must remain.

**Excluding one member excludes the whole household.** In the duplicate
example, both households #11 and #12 would be excluded if both are in the RDP.
To keep just one, click **Go back**, cancel the RDP and select the records again.

Click **Create clean RDP** again to confirm. **This cancels the original RDP.**
The [new RDP](../rdp/review.md#replacement-rdp) opens with `clean` at the
end of its name. [Check its status](#3-monitor-processing). Checks can run
again and the push can start automatically.

If the new RDP stays **Pending** after biometric review, open **Processing history**
on the original RDP. Find **Reject cancelled RDP deduplication set**.
The new RDP waits for [this job](../rdp/operations/deduplication.md#deduplication-set-lifecycle)
to succeed. If it failed, open it to read the error.

## 5. Verify the push to HOPE Core

When the RDP shows **Push in progress**, check the latest attempt in
**Processing history**.

1. Open **Prepare HOPE for RDP push**. Even after this job succeeds,
   Country Workspace may be waiting for a response from HOPE.
2. Look for the data transfer job, for example **Push RDP 1 data to HOPE**.
   If it appears, open it to check the transfer.

### If the RDP stays at Push in progress

- **Only the preparation job appears for this attempt.** First confirm that
  the job has stopped and no further response from HOPE is expected.
  If you have the **Can reset RDP** permission, open the same RDP in
  **Staff Administration** and use [Fail stuck push](../rdp/lifecycle.md#recover-a-stuck-push).
  When the RDP shows **Failure**, follow the [retry steps](#if-the-push-fails).
- **A transfer job exists for this attempt.** Check the job and the import
  in HOPE before trying again. You cannot use **Fail stuck push** once
  the transfer is scheduled.

If you don't have access, ask a colleague with the required permissions to help.

### Confirm success

Look for **Success** next to the RDP name. The **HOPE RDI ID** can appear
before the transfer finishes.

![Successful push with the Records button available](../img/step_by_step_guide/rdp/rdp_success.png)

1. Click **Records** to review what was sent. These records are read-only.
   The selected households and their members, or the selected people,
   no longer appear in the active lists.
2. Use **HOPE RDI ID** to find the import in HOPE Core.
   **Push date** shows when the RDP was created.

If [Deduplication Set approval fails](../rdp/troubleshooting.md#dedupengine-approval-failed-after-a-successful-push)
after **Success**, the data has already been sent. Do not resend it.

### If the push fails

**Failure** next to the RDP name means the push failed, even if every
operation shows **Success**.

![Failed push with Cancel RDP and Retry push to HOPE available](../img/step_by_step_guide/rdp/rdp_failure.png)

Check the latest attempt in **Processing history**. Open any failed step
to read the error. After **Fail stuck push**, the preparation job can still
show **Success** even though the RDP shows **Failure**.

| Example message | What to do |
| --- | --- |
| `HH #11 invalid` or `Ind #52 invalid` | Search for ID 11 in the household list or ID 52 in the list of individuals or people. Correct the error and [validate again](data_preparation.md#2-validate-records). After editing a member, validate the household too. |
| `already in another RDP(s) (open/success)` | Check which RDP includes the record. If it was already sent, leave it out of the new selection. |
| `HOPE RDI merge is in progress.` | Wait for the merge to finish. If HOPE confirms the merge on retry, the RDP succeeds without sending the data again. |
| `remote returned errors` | Check the response for a record and field to correct. |
| `request failed` or `unexpected response` | Check the failed step and verify what reached HOPE before retrying. |

In a transfer error, `ids=[...]` lists up to five IDs from the batch.
Some records may already have reached HOPE.

- **Keep the same records and completed checks.** Resolve the error and
  click **Retry push to HOPE** on this RDP. This requires **Can push RDP to HOPE**.
  If the button is unavailable, check the [retry requirements](../rdp/push.md#retry-a-failed-push).
- **Change the selection or rerun photo or document checks.**
  [Cancel the RDP](../rdp/lifecycle.md#cancel-an-rdp) before [starting again](#1-select-beneficiaries).
  If prompted, verify that the linked RDI was deleted in HOPE before confirming.

After you schedule a retry, the same RDP shows **Push in progress**.

![Push in progress after a retry](../img/step_by_step_guide/rdp/rdp_push_retry.png)

[Check the result](#confirm-success) on this RDP.
