# Troubleshooting

If the RDP is missing, check **Async Jobs**. Otherwise, open the RDP and check **Processing history** and any listed **Operations**.

For the normal workflow, see **[RDP processing flow](processing.md)** and **[Lifecycle and statuses](lifecycle.md)**.

## Common problems

| Problem | What to check |
| --- | --- |
| RDP creation failed | In **Async Jobs**, open the failed **Create RDP** job and check the error. See **[Create an RDP](create.md)**. |
| RDP remains `PENDING` | Check **Operations**. For a failed operation, use **Retry operations** when available. If all have succeeded, check the push evaluation job in **Processing history**. |
| Clean replacement RDP remains `PENDING` | With biometric or biographic deduplication, replacement operations start only after the source DedupEngine sets are rejected. Check the source RDP's **Processing history**. See **[Replacement RDP](review.md#replacement-rdp)**. |
| RDP is `REVIEW_PENDING` | This is not a processing failure. See **[Review and Clean RDP](review.md)**. |
| RDP is `FAILURE` | The push attempt failed. Check **Processing history**, resolve the cause, then use **Retry push to HOPE**. |
| RDP remains `PUSH_PENDING` | Check whether Country Workspace is still waiting for HOPE or transferring data before treating the push as stuck. |
| **Cancel RDP** is unavailable or fails | It is available only for `PENDING`, `REVIEW_PENDING`, or `FAILURE` RDPs and is blocked while an operation is `RUNNING`. For biometric and biographic RDPs, cancellation also requires a DedupEngine set state that can be safely verified and handled. See **[Cancel an RDP](lifecycle.md#cancel-an-rdp)**. |

## Operation requires recovery

When an operation fails, the operation shows `FAILURE` and the RDP remains `PENDING`.

Under **Operations**, check the status and log. Expand **Show last error** if available. Use **Retry operations** for eligible failed operations or for another operation state that explicitly supports manual recovery.

For OCR, use **Processed**, **Batches returned** and **Last result** to see whether a `RUNNING` attempt is still receiving results. When the `expire_stale_ocr_results` periodic task is scheduled, batches that do not return within `OCR_RESULT_TIMEOUT_MINUTES` expire and the operation fails on its own. Restart a `RUNNING` attempt only when further results are no longer expected. Completed OCR work is preserved and stale results from the previous attempt are ignored. A `RUNNING` biometric or biographic operation should not be restarted because DedupEngine may still be processing it.

Before retrying OCR, check that the global `OCR` flag is enabled and that RabbitMQ and the Hope Documents and Country Workspace consumers are working. See **[OCR configuration](operations/ocr.md#configuration)**. Disabling OCR does not unblock an unfinished RDP. Re-enable OCR to retry or cancel the RDP when allowed.

See **[RDP operations](operations/index.md#operation-statuses)**, **[OCR recovery](operations/ocr.md#recovery)**, **[Failed biometric operation](operations/deduplication.md#failed-biometric-operation)**, and **[Failed biographic operation](operations/biographic-deduplication.md#failed-biographic-operation)**.

## Push evaluation failed

When all operations reach `SUCCESS`, Country Workspace runs **Evaluate RDP for push** to determine whether review is required or the push can start.

If that job fails, the RDP remains `PENDING`. Open the failed job in **Processing history**. Once the cause is resolved, use **Queue** to rerun the evaluation if you have permission.

During Program cleanup, Country Workspace skips evaluation and **Queue** is unavailable for this job.

See **[Findings and review](processing.md#findings-and-review)** for where evaluation fits into the normal flow.

## RDP remains in `PUSH_PENDING`

`PUSH_PENDING` can be normal while Country Workspace prepares HOPE Core, waits for an RDI reset callback, or transfers beneficiary data.

Check **Processing history** before treating the push as stuck.

Authorized staff can use **Fail stuck push** only if the current attempt has a preparation job and no data push job has been scheduled. First confirm that the preparation job is no longer running and no HOPE callback is expected. Successful recovery changes the RDP to `FAILURE`.

See **[Recover a stuck push](lifecycle.md#recover-a-stuck-push)** for the recovery conditions and **[Retry a failed push](push.md#retry-a-failed-push)** for the next step.

## Push failed

A failed push attempt changes the RDP to `FAILURE`.

Check **Processing history** for the push preparation and data-push steps. Failures can occur during HOPE preparation, callback handoff, preflight validation, or data transfer. If HOPE reports that a previous RDI merge is still in progress, retry only after that merge completes.

Use **Retry push to HOPE** to start a new push attempt. See **[Push to HOPE Core](push.md)** for the complete push workflow.

## DedupEngine approval failed after a successful push

For biometric and biographic RDPs, Country Workspace attempts to approve the DedupEngine set after the HOPE push succeeds.

If approval fails, the RDP remains in `SUCCESS` because the beneficiary data has already been sent. Do not retry the HOPE push for this reason alone.

See **[Deduplication Set lifecycle](operations/deduplication.md#deduplication-set-lifecycle)** and **[Dataset lifecycle](operations/biographic-deduplication.md#dataset-lifecycle)**.
