# Create an RDP

A Registration Data Push (RDP) groups the records you want to send to HOPE Core.
For a walkthrough with screenshots, see the [Step-by-Step Guide](../step_by_step_guide/rdp.md).

## Before creating an RDP

Check the **Office** and **Programme** in the top bar. In **Registration Data Pushes**,
check for an unfinished RDP. A Programme can have only one at a time.
An RDP with status **Failure** still counts.

**[Validate records again after bulk edits](../data_cleaning_updates.md#verify-the-changes).**
The creation job uses saved validation results. It does not run the DataChecker
again, so an old green tick can be misleading.

- For a household-based Programme, validate the households.
  This also checks their members and linked [external collectors](push.md#collectors).
- For a people-only Programme, validate the people you want to send.

The creation job checks for [duplicate identities](../data_import/index.md#duplicate-identities)
across all records included in the proposed RDP, even when they come from different Batches.
If it finds a duplicate, creation fails.

## Configure RDP processing

1. [Select the households or people](../step_by_step_guide/rdp.md#1-select-beneficiaries).
   Choose **Create RDP** from **Action** and click **Go**.
2. Enter a **Batch name** for the RDP or leave it blank to use the current
   date and time, for example `RDP 2026-12-15 09:56:45`.
3. If **Operations** appears, choose a **Threshold type** and enter a
   **Threshold** for each check.

[Biometric deduplication](operations/deduplication.md#configuration) appears
when enabled for the Programme. [OCR](operations/ocr.md#configuration)
appears when enabled for Country Workspace.

- **Number of findings** sets a limit for the whole check. For example,
  if the limit is 2, the third finding triggers review.
- **Findings rate** sets a limit per 100 people covered by the check.
  Hover over **ⓘ** beside **Findings rate** to see who counts for that check.

## Create the RDP

**The push can start automatically.** Check your selection and thresholds
before clicking **Create RDP**. Country Workspace opens **Registration Data Pushes**
while the creation job checks your selection.

```mermaid
flowchart LR
    A[Select beneficiaries]
        --> B[Configure RDP and operations]
        --> C[Schedule creation]
        --> D{Creation checks pass?}
    D -->|No| E[Creation fails]
    D -->|Yes| F[Create RDP<br/>PENDING]
    F --> G[Start RDP processing]
```

### If the RDP does not appear

Open **Async Jobs** and find **Create RDP**. Wait for the job to finish.
If it fails, open it to read the error. Correct the problem before trying again.

| What the error mentions | What to do |
| --- | --- |
| An invalid household (`HH`) or individual (`Ind`) | Find the record by ID, correct any errors and validate it. This error also covers records marked **Not Verified**. |
| A field contains text instead of a file | [Check the image field](../images.md#replace-or-clear-an-image), correct it and validate the record. |
| A record is already in another open or successful RDP | Check **Records** on the other RDP before changing your selection. |
| Another RDP is unfinished | [Check its status](../step_by_step_guide/rdp.md#3-monitor-processing) and resolve it first. |
| Programme cleanup is in progress | Wait for cleanup to finish and check which records remain. |
| OCR was disabled after you submitted the form | Reopen **Create RDP** and check which operations are available before submitting again. |

## After creation

Open the RDP and [monitor processing](../step_by_step_guide/rdp.md#3-monitor-processing).
The RDP stays **Pending** while its operations run. If an operation fails,
[check the failed operation](../step_by_step_guide/rdp.md#if-an-operation-fails).

When all operations succeed, Country Workspace compares each result with
its threshold. If any result exceeds its limit, the RDP shows **Awaiting review**.
[Review the findings](review.md) to decide what to send.

If all checks succeed within their limits or no operations are configured,
the [push to HOPE Core](push.md) starts automatically.
