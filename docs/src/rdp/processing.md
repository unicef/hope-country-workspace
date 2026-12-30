# RDP processing flow

Open **Registration Data Pushes** and select an RDP. Check the status next
to its name to [find your next step](../step_by_step_guide/rdp.md#3-monitor-processing).

| Where to look | What it tells you |
| --- | --- |
| **Operations** | Which checks are running, which failed and what they found. |
| **Processing history** | Which background jobs ran. Click a step to open the job. |
| **RDP log** > **Show log** | Which limits were exceeded and what decision followed. |
| **History** | Changes recorded for this RDP, with the date, user and action. This list can be empty. |

## Processing sequence

This example shows an RDP with all three checks. Biographic deduplication always
runs. Your RDP may not include the other two.

```mermaid
sequenceDiagram
    participant User as Workspace user
    participant CW as Country Workspace
    participant HD as Hope Documents
    participant DE as DedupEngine
    participant HOPE as HOPE Core

    User->>CW: Create RDP
    CW->>CW: Check selection and create a pending RDP
    par OCR
        CW->>HD: Send document requests via RabbitMQ
        HD-->>CW: Return results via RabbitMQ
    and Biometric deduplication
        CW->>DE: Create set, upload photos and start processing
        DE-->>CW: Notify status change
        CW->>DE: Request results
        DE-->>CW: Return findings
    and Biographic deduplication
        CW->>DE: Create dataset, upload people and start processing
        DE-->>CW: Notify status change
        CW->>DE: Request results
        DE-->>CW: Return findings
    end
    CW->>CW: Evaluate limits after all checks succeed
    alt No limit exceeded
        CW->>HOPE: Create import and send records
    else Awaiting review
        CW-->>User: Show findings for review
        alt Push all to HOPE
            User->>CW: Confirm full selection
            CW->>HOPE: Create import and send records
        else Create clean RDP
            User->>CW: Choose checks for exclusions
            CW->>CW: Cancel original and create clean RDP
            CW->>DE: Reject original deduplication set and dataset
            DE-->>CW: Confirm rejection
            CW->>CW: Start checks on the new RDP
        else Cancel RDP
            User->>CW: Cancel without sending records
            CW->>DE: Reject original deduplication set and dataset if required
        end
    end
```

## Operation processing

If the RDP does not appear, open **Create RDP** in **Async Jobs** and
[check the creation result](create.md#if-the-rdp-does-not-appear).

The RDP stays **Pending** while its [operations](operations/index.md) run.
For example, a job can finish sending photos to DedupEngine while the
biometric check is still **Running**. If an operation shows **Failure**,
[resolve the error and retry the check](operations/index.md#retry-an-operation).

## Findings and review

Once all checks succeed, Country Workspace
runs **Evaluate RDP for push**. If this job fails, the RDP stays **Pending**.
[Open the failed evaluation](troubleshooting.md#push-evaluation-failed).

- **Awaiting review** means at least one check exceeded its limit.
  [Decide which records to send](review.md). If you create a clean RDP,
  [follow the new RDP](review.md#replacement-rdp).
- **Push in progress** means the push has started. This happens automatically
  if no check exceeded its limit.

## Push to HOPE Core

In **Processing history**, look for **Prepare HOPE for RDP push** and then
the transfer job, for example **Push RDP 1 data to HOPE**.
For a new transfer, Country Workspace checks the records, creates a
Registration Data Import (RDI) in HOPE Core, sends the data and completes the import.

On a [retry](push.md#retry-a-failed-push), Country Workspace may need to
[reset a previous RDI](push.md#prepare-hope-core). The preparation job can
show **Success** while the RDP [waits for HOPE](lifecycle.md#recover-a-stuck-push).
If HOPE confirms the RDI was already merged, the RDP succeeds without
sending the records again.

A **HOPE RDI ID** can appear before the transfer finishes. Look for
[Success or Failure](../step_by_step_guide/rdp.md#5-verify-the-push-to-hope-core)
next to the RDP name.
