# Lifecycle and statuses

An **[RDP](index.md)** moves through a small set of statuses from creation to completion or cancellation.

The RDP status describes the overall Country Workspace workflow. Individual **[RDP operations](operations/index.md)** have their own statuses and recovery flow.

## RDP state flow

```mermaid
stateDiagram-v2
    [*] --> PENDING: Create RDP

    PENDING --> REVIEW_PENDING: Manual review required
    PENDING --> PUSH_PENDING: Ready to push

    REVIEW_PENDING --> PUSH_PENDING: Push all to HOPE
    REVIEW_PENDING --> CANCELLED: Cancel
    REVIEW_PENDING --> CANCELLED: Create clean RDP

    PUSH_PENDING --> SUCCESS: Push succeeds
    PUSH_PENDING --> FAILURE: Push error or Fail stuck push

    FAILURE --> PUSH_PENDING: Retry push
    FAILURE --> CANCELLED: Cancel

    PENDING --> CANCELLED: Cancel
    SUCCESS --> CANCELLED: Staff Reset
```

**[Create clean RDP](review.md#create-clean-rdp)** cancels the original RDP
and creates a new one in `PENDING`. For biometric RDPs, see
[what happens after cancellation](#cancel-an-rdp).

## Statuses

| Status | Meaning |
| --- | --- |
| `PENDING` | The RDP is being processed before push. Operations may still be pending, running, or waiting for recovery. |
| `REVIEW_PENDING` | Processing completed successfully, but one or more operation thresholds require manual review. |
| `PUSH_PENDING` | A push to HOPE Core is in progress. This can include RDI reset, waiting for HOPE, and data transfer. |
| `SUCCESS` | The RDP push completed successfully. |
| `FAILURE` | The push attempt failed. The RDP can be retried when the required conditions are satisfied. |
| `CANCELLED` | This RDP will send no more data to HOPE. Biometric cleanup may still be running in the background. |

Only one non-terminal RDP can exist for a Program at a time. `PENDING`, `REVIEW_PENDING`, `PUSH_PENDING`, and `FAILURE` are non-terminal statuses.

## Processing and review

A newly created RDP starts in `PENDING` while Country Workspace runs its configured **[RDP operations](operations/index.md)**.

If an operation fails, the RDP stays `PENDING`. Use **Retry operations** when the operation is eligible for recovery.

After all configured operations complete successfully, Country Workspace evaluates their review thresholds. If no threshold is exceeded, the RDP moves to `PUSH_PENDING` and the HOPE Core push starts automatically. Otherwise, it moves to `REVIEW_PENDING`.

From `REVIEW_PENDING`, the user can **Push all to HOPE**, **Create clean RDP**, or **Cancel RDP**. See **[Review and Clean RDP](review.md)** for the complete review flow.

## Push status changes

When the RDP is ready to be pushed, its status changes to `PUSH_PENDING`.

The RDP remains `PUSH_PENDING` while Country Workspace prepares HOPE Core, waits for HOPE when necessary, and sends beneficiary data.

A successful push changes the RDP to `SUCCESS`. If the RDP shows `FAILURE`,
check the latest attempt in **Processing history** before you retry.

See **[Push to HOPE Core](push.md)** for the complete push workflow.

## Recover a stuck push

An RDP can stay at **Push in progress** (`PUSH_PENDING`) while Country Workspace
[waits for HOPE](push.md#prepare-hope-core) to reset a previous import.
The preparation job can show **Success** during this wait.

In the workspace, open the RDP and check **Processing history** for the
current attempt. Use **Fail stuck push** only if all three conditions apply.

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

3. On the **Fail this stuck push?** screen, click **Go Back** if HOPE may
   still respond. Otherwise, click **Confirm** to mark the attempt as **Failure**.

    [![Fail this stuck push warning with Confirm and Go Back](../img/rdp/fail_stuck_push_confirmation.png)](../img/rdp/fail_stuck_push_confirmation.png)

4. Return to the workspace and check for **Failure** next to the RDP name.
   **Fail stuck push** changes the status of the push attempt. The preparation
   job can still show **Success** in **Processing history**.
5. The push does not restart automatically. Once the cause is resolved,
   click [Retry push to HOPE](push.md#retry-a-failed-push) on the same RDP.
   This requires **Can push RDP to HOPE**.

**Fail stuck push** is a temporary recovery action. See [Troubleshooting](troubleshooting.md)
if the status does not change.

## Cancel an RDP

With the **Can cancel RDP** permission, you can use **Cancel RDP** when the
RDP is `PENDING`, `REVIEW_PENDING` or `FAILURE`.

- If any operation is `RUNNING`, wait for it to finish. Operations that
  have not started do not block cancellation.
- For biometric RDPs, Country Workspace must verify that the
  [Deduplication Set](operations/deduplication.md#deduplication-set-lifecycle)
  is in a state that allows cancellation.
- If the RDP is linked to an RDI in HOPE, confirm only after verifying that
  the RDI was deleted manually in HOPE. Otherwise, **Cancel RDP** can take
  effect immediately.

If the Deduplication Set needs to be rejected, Country Workspace schedules
**Reject cancelled RDP deduplication set**. This job can still be running
when the original RDP shows **Cancelled**.

If the original RDP included biometric deduplication, a
[clean RDP](review.md#replacement-rdp) stays **Pending** until this job
succeeds. Check **Processing history** on the original RDP. If the job
shows **Failure**, click its name to read the error.

## Staff Reset

In **[Staff Administration](../interfaces.md#staff-administration)**, the latest `SUCCESS` RDP for a Program can be reset.

Reset marks the related beneficiary records as not removed and changes the RDP from `SUCCESS` to `CANCELLED`.

Staff Reset changes Country Workspace state only. It does not reverse processing already completed in HOPE Core.

## Processing flow

For the end-to-end interaction between RDP operations, external processing services, review, and HOPE Core, see **[RDP processing flow](processing.md)**.
