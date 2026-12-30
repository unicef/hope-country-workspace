# Registration Data Push (RDP)

Use a Registration Data Push (RDP) to send selected records to HOPE Core.

If you already started an RDP, open **Registration Data Pushes** and
[check its status](#3-monitor-processing). A Programme can have only
one unfinished RDP, even after a failed push.

## 1. Select beneficiaries

- **Household-based Programme** — select whole households. Their members
  and linked [external collectors](../rdp/push.md#collectors) are included
  automatically. All must pass validation.
- **People-only Programme** — select people directly.

1. If you filtered for **Invalid** or **Not Verified**, set **Valid** back to **All**.
   To limit the list to one import, choose a **Batch**. Click **Apply**.
2. Check for a green tick under **Is valid**. [Fix any errors](data_preparation.md#2-validate-records) first.
3. Tick the box to the left of each [record you want to send](data_preparation.md#1-find-and-select-beneficiary-records).
   Check the total next to **Go**.
4. Choose **Create RDP** from **Action** and click **Go**.

## 2. Create the RDP

Enter a name for this RDP in **Batch name** or leave it blank to use
the current date and time.

A **finding** is a possible problem, such as a duplicate photo.
Under **Operations**, choose a **Threshold type** and enter a
**Threshold** for each [check](../rdp/operations/index.md#configuration).

- **Number of findings** sets a limit on the total for that check. Enter a whole number.
  For biographic deduplication, the total is the number of
  [people with duplicates](../rdp/operations/biographic-deduplication.md#configuration).
- **Findings rate** sets a limit per 100 people. For example, 2 findings
  among 50 people give a rate of 4 per 100. Biometric and
  biographic deduplication count all selected people or household members.
  OCR counts only those with a document selected for OCR. All checks exclude external collectors.
  Hover over **ⓘ** beside **Findings rate** to see who counts for that check.

The push pauses for review when a check exceeds its limit. Here,
**Number of findings** is selected and **Threshold** is **0**, so the
first finding triggers review. With a limit of **5**, it takes **6 findings**.

![Create RDP with Number of findings selected and Threshold set to 0](../img/step_by_step_guide/rdp/create_rdp.png)

**Creating an RDP can send data automatically.** After the
[initial checks](../rdp/create.md#before-creating-an-rdp), the push starts
if all operations succeed within their limits.

Click **Create RDP**. Country Workspace opens **Registration Data Pushes**
while it creates the RDP.

If the RDP has not appeared yet, check **Create RDP** in **Async Jobs**.
Wait for the job to finish. If it fails, [resolve the error](../rdp/create.md#if-the-rdp-does-not-appear).

## 3. Monitor processing

Click the RDP name and check the **status next to it**. Use **Records**
to review your selection.

| RDP status | Next step |
| --- | --- |
| **Pending** | [Check the operations and jobs](#while-the-rdp-is-pending). |
| **Awaiting review** | [Review the findings and choose which records to send](#4-review-findings-if-required). |
| **Push in progress** | [Check the transfer](#5-verify-the-push-to-hope-core). |
| **Success** | [Check the records sent to HOPE](#confirm-success). |
| **Failure** | [Find out why the push failed](#if-the-push-fails). |
| **Cancelled** | This RDP will send no more data. |

See [Lifecycle and statuses](../rdp/lifecycle.md#rdp-state-flow) for status
changes, [cancellation](../rdp/lifecycle.md#cancel-an-rdp) and
[Reset](../rdp/lifecycle.md#staff-reset).

### While the RDP is pending

Under **Operations**, check the status of each operation. **Processing history**
lists the background jobs. Click a job to see what happened during that step.

In this example, the RDP is **Pending** and **Biometric deduplication**
is **Running**, even though the top bar says **No pending jobs**.

![RDP status Pending and Biometric deduplication status Running](../img/step_by_step_guide/rdp/rdp_pending.png)

| Status under Operations | What it means |
| --- | --- |
| **Pending** | The check has not started yet. For a [clean RDP](#create-a-clean-rdp), a job on the original RDP may still be running. |
| **Running** | The check is in progress. Counts marked *saved so far* may change. For OCR, [check progress](../rdp/operations/ocr.md#recovery) under **Processed** if shown. |
| **Success** | The check finished. It may still have found problems. Click [View findings](../rdp/operations/index.md#findings-and-review) if available. |
| **Failure** | The check failed. The RDP stays **Pending**. [Check the error and retry the operation](#if-an-operation-fails). |

If all operations succeeded or none are listed, find **Evaluate RDP for push**
in **Processing history**. If it failed, open the job and follow the
[evaluation recovery steps](../rdp/troubleshooting.md#push-evaluation-failed).

### If an operation fails

Here, **Biometric deduplication** failed. The RDP is still **Pending**
and the push has not started. **View findings (0)** shows only what
was saved before the check failed.

![Pending RDP with a failed biometric operation and the Retry operations button](../img/step_by_step_guide/rdp/rdp_operation_failure.png)

1. Under the failed operation, expand **Show last error** and **Show log** if available.
2. Resolve the error, then click **Retry operations** and confirm.
   If the button is unavailable, see [operation recovery](../rdp/troubleshooting.md#operation-requires-recovery).
3. Check **Attempts** and **Status** under **Operations**.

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

The **Findings** page shows the [current photo](../rdp/operations/deduplication.md#findings).
If someone replaced it after the check, the finding still refers to the old photo.

Filter by **Finding type**, **Individual ID** or **Household ID** (if shown)
and click **Apply**. IDs also match related people and their households.
Click **Clear** to see all findings again.

Click the RDP name above **Findings** to return. Review any other checks,
including [OCR](../rdp/operations/ocr.md#findings) if shown.

You can also click the number under **Findings** on a household or
individual record to see [results for that record](../rdp/operations/index.md#findings-on-household-and-individual-pages).
When **RDP context** appears, the results cover only that RDP.

### Choose a review action

**Push all to HOPE** does not rerun any checks.
To check a replacement photo or document for the same group of people,
[cancel this RDP](../rdp/lifecycle.md#cancel-an-rdp) and [create a new one](#1-select-beneficiaries).

| What you want to do | Action |
| --- | --- |
| Send everyone despite the findings | Click **Push all to HOPE**, confirm and [check the transfer](#5-verify-the-push-to-hope-core) on this RDP. |
| Exclude everyone affected by selected checks | [Create a clean RDP](#create-a-clean-rdp) for the remaining records. This cancels the original RDP. |
| Stop or change the selection yourself | Click **Cancel RDP**. This can take effect immediately. You can then [correct records](data_preparation.md#4-correct-and-update-records) and [start again](#1-select-beneficiaries). |

If **Cancel RDP** or **Create clean RDP** shows a warning about a linked
Registration Data Import (RDI), confirm only after checking that the RDI
was deleted in HOPE.

### Create a clean RDP

Click **Create clean RDP**. Under **Exceeded operations**, each box applies
to a whole check. Here, **Biometric deduplication** covers all 5 findings,
even if you filtered the **Findings** page.

![Create clean RDP with Biometric deduplication selected for all 5 findings](../img/step_by_step_guide/rdp/create_clean_rdp.png)

All boxes are selected by default.

- Leave a box selected to exclude everyone affected by that check.
- Clear it to accept that check's findings for the people who remain.

Keep at least one box selected. At least one household or person must remain.

**Household-based Programme.** One affected member excludes the whole household.
Suppose households #11, #12 and #14 are in the RDP and you keep
**Biometric deduplication** selected. Just [two of the five findings](#inspect-the-findings)
exclude all three households. The other findings may exclude more.

```mermaid
flowchart LR
    D["Duplicate"] -->|Individual 52| H11["Household 11"]
    D -->|Individual 61| H12["Household 12"]
    M["Multiple faces detected"] -->|Individual 67| H14["Household 14"]
    H11 --> X["Excluded from the clean RDP"]
    H12 --> X
    H14 --> X
```

To keep household #11 and leave out #12, click **Go back**, choose
**Cancel RDP** and [select the households again](#1-select-beneficiaries).

**People-only Programme.** If both people in a duplicate pair are in the
RDP, the selected check excludes both.

**The new RDP can start sending data automatically.** Click **Create clean RDP**
again to confirm. The original RDP becomes **Cancelled**. Country Workspace
opens a [new RDP](../rdp/review.md#replacement-rdp) with the remaining records.
Its name ends in `clean` and its initial status is **Pending**.

Click **Records** on the new RDP to check who remains. [Monitor its status](#3-monitor-processing).
The new RDP can [require another review](../rdp/review.md#why-review-can-happen-again).

If the original RDP included **Biometric deduplication** or
**Biographic deduplication**, the new checks wait for **Reject cancelled RDP deduplication set** to succeed, even if
only OCR triggered review. If the new RDP stays **Pending**, open
**Processing history** on the original RDP and [check that job](../rdp/operations/deduplication.md#deduplication-set-lifecycle).

## 5. Verify the push to HOPE Core

**Push in progress** covers preparation, any wait for HOPE and the
transfer itself. Check the RDP status for [Success](#confirm-success)
or [Failure](#if-the-push-fails).

### If the RDP stays at Push in progress

In **Processing history**, find the latest **Prepare HOPE for RDP push**.
Check only the jobs for that attempt.

| What you see | What to do |
| --- | --- |
| A transfer job appears, for example **Push RDP 1 data to HOPE**. | Open the job and check the import in HOPE. **Fail stuck push** cannot stop a scheduled transfer. |
| Only the preparation job appears and it is still running. | Wait for it to finish. |
| Preparation shows **Success** and no transfer job follows. | On a retry, Country Workspace may still be [waiting for HOPE](../rdp/push.md#prepare-hope-core) to reset the previous import. Wait if a reply is still expected. |

Use [Fail stuck push](../rdp/lifecycle.md#recover-a-stuck-push) in
**Staff Administration** only if you can confirm all three conditions.

- The preparation job has finished.
- No transfer job was scheduled for this attempt.
- No further response from HOPE is expected.

If you are unsure, leave the RDP unchanged. After **Fail stuck push**
changes the status to **Failure**, follow the [retry steps](#if-the-push-fails).

### Confirm success

Look for **Success** next to the RDP name. The **HOPE RDI ID** can appear
before the transfer finishes.

![Successful push with the Records button available](../img/step_by_step_guide/rdp/rdp_success.png)

1. Click **Records** to review the selected households or people. These
   records are read-only. The selected households and their members, or
   the selected people, no longer appear in the active lists.
2. Use **HOPE RDI ID** to find the import in HOPE Core.
   **Push date** shows when the RDP was created.

An [external collector](../rdp/push.md#collectors) included only through
a household reference is also sent to HOPE and stays on the active list.

If [Deduplication Set approval fails](../rdp/troubleshooting.md#dedupengine-approval-failed-after-a-successful-push)
after **Success**, the data has already been sent. Do not resend it.

### If the push fails

**Failure** next to the RDP name means the push failed, even if every
operation shows **Success**.

![Failed push with Cancel RDP and Retry push to HOPE available](../img/step_by_step_guide/rdp/rdp_failure.png)

In **Processing history**, find the latest **Prepare HOPE for RDP push**.

- If preparation or the transfer job that follows it failed, open the failed
  job to read the error.
- If preparation shows **Success** and **no transfer job appears** for this
  attempt, [check why the transfer did not start](../rdp/troubleshooting.md#push-failed)
  before retrying.

| Example message | What to do |
| --- | --- |
| `HH #11 invalid` or `Ind #52 invalid` | Find household 11 or person 52 by ID. If **Not Verified**, [run validation](data_preparation.md#2-validate-records). If **Invalid**, correct the errors and validate again. After editing a member, validate the household too. |
| `already in another RDP(s) (open/success)` | Check which RDP includes the record. If it was already sent, leave it out of the new selection. |
| `HOPE RDI merge is in progress.` | Wait for the merge to finish before retrying. |
| `remote returned errors` | Check the response for a record and field to correct. |
| `request failed` or `unexpected response` | Check the failed step and verify what reached HOPE before retrying. |

In a transfer error, `ids=[...]` lists up to five IDs from the batch.
Use the error details, if available, to identify the affected records.
Some records may already have reached HOPE.

**Before retrying**, check the previous import in HOPE if it exists.
Use the **HOPE RDI ID** to find it. If HOPE confirms that the import
was already merged, the retry shows **Success** without sending any edits.

- **Keep the same selection.** Resolve the error and validate any edited
  records. Click **Retry push to HOPE** on this RDP. A new transfer uses
  the current record values and keeps the earlier check results.
  If the button is unavailable, check the [retry requirements](../rdp/push.md#retry-a-failed-push).
- **Change the selection or rerun photo or document checks.**
  [Cancel the RDP](../rdp/lifecycle.md#cancel-an-rdp) before [starting again](#1-select-beneficiaries).
  If prompted, verify that the linked RDI was deleted in HOPE before confirming.

After you schedule a retry, the same RDP shows **Push in progress**.

![Push in progress after a retry](../img/step_by_step_guide/rdp/rdp_push_retry.png)

[Check the RDP status again](#3-monitor-processing).

**Example of a successful retry**

You entered `2100` instead of `2000` in `birth_date`. HOPE returned an error
for that field. You correct the date in Country Workspace and retry the same RDP.

```mermaid
sequenceDiagram
    participant User as You
    participant CW as Country Workspace
    participant HOPE as HOPE Core
    CW->>HOPE: birth_date = 2100-05-12
    HOPE-->>CW: Error in birth_date
    CW-->>User: RDP status — Failure
    User->>CW: Set birth_date to 2000-05-12
    User->>CW: Validate the record again
    User->>CW: Retry push to HOPE
    CW->>HOPE: birth_date = 2000-05-12
    HOPE-->>CW: Data accepted
    CW-->>User: RDP status — Success
```
