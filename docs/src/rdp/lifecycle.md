# Lifecycle and statuses

Open **Registration Data Pushes** and click the [RDP](index.md) name.
The status beside the name applies to the whole RDP. Each check under
[Operations](operations/index.md) and each job in **Processing history**
has its own status.

## RDP state flow

```mermaid
stateDiagram-v2
    [*] --> PENDING: Create RDP

    PENDING --> REVIEW_PENDING: Manual review required
    PENDING --> PUSH_PENDING: Ready to push

    REVIEW_PENDING --> PUSH_PENDING: Push all to HOPE
    REVIEW_PENDING --> CANCELLED: Cancel RDP
    REVIEW_PENDING --> CANCELLED: Create clean RDP

    PUSH_PENDING --> SUCCESS: Push succeeds
    PUSH_PENDING --> FAILURE: Push error or Fail stuck push

    FAILURE --> PUSH_PENDING: Retry push to HOPE
    FAILURE --> CANCELLED: Cancel RDP

    PENDING --> CANCELLED: Cancel RDP
    SUCCESS --> CANCELLED: Reset
```

[Create clean RDP](review.md#create-clean-rdp) cancels the original RDP
and creates a new one with status **Pending**.

## Statuses

| Status beside the RDP name | Code in the diagram | What it means |
| --- | --- | --- |
| **Pending** | `PENDING` | Checks or jobs may still be running or need attention. [Check progress](#processing-and-review). |
| **Awaiting review** | `REVIEW_PENDING` | At least one check exceeded its threshold. [Review the findings](review.md). |
| **Push in progress** | `PUSH_PENDING` | Country Workspace is preparing the push, waiting for HOPE or transferring data. [Check the latest attempt](#recover-a-stuck-push). |
| **Success** | `SUCCESS` | The push completed. [Check the import in HOPE](../step_by_step_guide/rdp.md#confirm-success). |
| **Failure** | `FAILURE` | The push attempt failed. [Check the cause](troubleshooting.md#push-failed) before retrying. |
| **Cancelled** | `CANCELLED` | This RDP will send no more data. A [DedupEngine cleanup job](#cancel-an-rdp) may still be running. |

A Programme can have only one unfinished RDP. **Failure** still counts.
Before creating another RDP, [retry the push](push.md#retry-a-failed-push)
and wait for **Success**, or [cancel the RDP](#cancel-an-rdp).

## Processing and review

A new RDP starts as **Pending**. If an operation fails, the RDP stays
**Pending**. Check the error under **Operations** and follow the
[operation recovery steps](troubleshooting.md#operation-requires-recovery).

When all checks succeed, Country Workspace
evaluates the RDP. If no threshold is exceeded, the push starts
automatically. Otherwise, the RDP shows **Awaiting review**.
During Programme cleanup, Country Workspace skips this evaluation.

[Review the findings](review.md) before choosing **Push all to HOPE**,
**Create clean RDP** or **Cancel RDP**.

## Push status changes

The RDP shows **Push in progress** until the attempt succeeds or fails.
If the RDP shows **Failure**, check the latest attempt in
**Processing history** before you retry.

See [Push to HOPE Core](push.md) for the complete push workflow.

## Recover a stuck push

An RDP can stay at **Push in progress** while Country Workspace
[waits for HOPE](push.md#prepare-hope-core) to reset a previous import.
The preparation job can show **Success** during this wait.

In Staff Administration, **Fail stuck push** can appear while a push
is still running. Before using it, open the RDP in the workspace, check
**Processing history** and confirm all three conditions for the current attempt.

- **Prepare HOPE for RDP push** is listed and has finished running.
- No further response from HOPE is expected.
- No transfer job (for example, **Push RDP 1 data to HOPE**) has been scheduled.

If a transfer job already exists for this attempt, check the job and the
import in HOPE. **Fail stuck push** cannot stop a scheduled transfer.

1. In [Staff Administration](../interfaces.md#staff-administration), open
   **Registration Data Pushes** and select the same RDP.
2. Check that **Status** is **Push in progress** and click **Fail stuck push**.
   This action requires the **Can reset RDP** permission.

    [![Staff Administration showing Push in progress and the Fail stuck push button](../img/rdp/fail_stuck_push.png)](../img/rdp/fail_stuck_push.png)

3. On the **Fail this stuck push?** screen, click **Go Back** if preparation
   is still running or HOPE may still respond. Click **Confirm** only
   if all three conditions still apply.

    [![Fail this stuck push warning with Confirm and Go Back](../img/rdp/fail_stuck_push_confirmation.png)](../img/rdp/fail_stuck_push_confirmation.png)

4. Return to the workspace and check for **Failure** next to the RDP name.
   The preparation job can still show **Success** in **Processing history**.
5. The push does not restart automatically. Once the cause is resolved,
   click [Retry push to HOPE](push.md#retry-a-failed-push) on the same RDP.
   This requires **Can push RDP to HOPE**.

**Fail stuck push** is a temporary recovery action. If the status does
not change, check the [recovery message](troubleshooting.md#rdp-remains-in-push_pending).

## Cancel an RDP

In the workspace, **Cancel RDP** requires **Can cancel RDP**. You can
cancel an RDP that shows **Pending**, **Awaiting review** or **Failure**.

1. Check **Operations**. If any operation is **Running**, wait for it to
   finish. An operation that is still **Pending** does not block cancellation.
2. Click **Cancel RDP**. Cancellation can take effect immediately.
   If a warning shows a linked HOPE RDI, confirm only after verifying
   that the import was deleted manually in HOPE.
3. Check for **Cancelled** beside the RDP name.

Before cancellation, Country Workspace checks the biographic
[dataset](operations/biographic-deduplication.md#dataset-lifecycle) and, for
biometric RDPs, the [Deduplication Set](operations/deduplication.md#deduplication-set-lifecycle).
The current state of either can prevent cancellation.
During Programme cleanup, Country Workspace skips these checks and
does not schedule a separate rejection job.

If rejection is required, one **Reject cancelled RDP deduplication set** job
handles both. It can
still be running when the RDP shows **Cancelled**. Check **Processing history**
on the original RDP. If the job fails, click its name to read the error.

If you used **Create clean RDP**, the
[new RDP](review.md#replacement-rdp) stays **Pending** until that job succeeds.

## Staff Reset

Use **Reset** to restore records in Country Workspace after a successful
push. You need **Can reset RDP**. Only the latest successful RDP for the
Programme can be reset. **Reset** is unavailable during Programme cleanup.

**You cannot undo a reset.** The import in HOPE remains unchanged.

1. In [Staff Administration](../interfaces.md#staff-administration), open
   **Registration Data Pushes**.
2. Check the Programme and **Push date**. Open the most recent RDP with
   status **Success**.
3. Click **Reset** and confirm. Check that the RDP now shows **Cancelled**.

The selected households and their members return to the active lists.
For a people-only Programme, the selected people return to the active list.

## Processing flow

See [RDP processing flow](processing.md) for the full sequence of checks,
review and transfer to HOPE Core.
