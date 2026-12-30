# OCR

OCR checks identity-document images as part of **[RDP](../index.md)** processing.

When enabled, it runs as an **[RDP operation](index.md)** for every Program. Country Workspace sends document requests to Hope Documents through RabbitMQ and applies the returned results to the RDP operation.

## Configuration

The global `OCR` feature flag is disabled by default. In Django Admin, use a `boolean` condition (`True` to enable, `False` to disable) to change OCR availability without restarting Country Workspace.

Before enabling OCR, set `STREAMING_BROKER_URL` to a RabbitMQ URL (`rabbit://` or `amqp://`) and make sure Hope Documents and the Country Workspace consumer for `ocr_results` are running. An unset or blank URL defaults to `console://`; OCR requests require a RabbitMQ backend and fail with any other backend.

The feature flag does not start or stop the streaming services. When OCR is disabled, its RabbitMQ connection and consumer are not required once ongoing OCR attempts have completed.

When OCR is enabled, the RDP creation page shows the OCR findings threshold.

The threshold can be configured as **Number of findings** or **Findings rate**. The rate is calculated per 100 Individuals with an OCR document selected for the operation.

See **[Create an RDP](../create.md)** for the creation flow and **[Review and Clean RDP](../review.md)** for how thresholds affect the RDP.

## Documents

OCR processes at most one identity document per Individual.

Country Workspace selects the first supported document that has both a document number and an image. That document type remains associated with the Individual for the operation, including subsequent retries.

Individuals without an eligible document are not included in OCR processing. For household-based Programs, external collectors referenced by a Household are not included in OCR processing. If the RDP has no eligible OCR documents, the OCR operation completes successfully without findings.

## Processing

Configured OCR operations start automatically as part of normal RDP processing. If an attempt is due to start while OCR is disabled, the operation fails instead of running. Already running attempts can complete.

```mermaid
sequenceDiagram
    participant CW as Country Workspace
    participant RMQ as RabbitMQ
    participant HD as Hope Documents

    CW->>CW: Select eligible documents
    CW->>RMQ: Send OCR requests
    RMQ->>HD: Process documents
    HD->>RMQ: Return OCR results
    RMQ->>CW: Apply results and findings
```

Requests may be split into transport batches, but OCR completion is based on the persisted per-Individual work rather than on RabbitMQ batch delivery. The operation completes only after a result has been received for every Individual sent to Hope Documents.

The result received for each Individual is saved with the operation, including successful matches. See **[OCR processing flow](../../flows/ocr.md#stored-state)** for the stored data.

The RDP remains `PENDING` until OCR and any other configured **[RDP operations](index.md)** complete successfully.

## Findings

OCR produces two adverse finding types:

| Finding | Meaning |
| --- | --- |
| `NO_MATCH` | OCR completed, but the expected document number was not found in the image. |
| `OCR_ERROR` | Hope Documents returned an OCR processing error for the document. |

Both are valid OCR outcomes. They create findings but do not by themselves represent a technical failure of the OCR operation.

A successful match creates no adverse finding.

OCR findings are available through the shared **[RDP Findings UI](index.md#findings-and-review)** and participate in the OCR review threshold. Disabling OCR does not remove existing findings or operation history.

## Recovery

Completed OCR work is preserved across retries. Recovery processes only work that still needs to be completed.

While OCR is `RUNNING`, the **Operations** section shows **Processed**, **Batches returned** and **Last result**.

**Batches returned** counts the batches of the latest attempt that have come back from Hope Documents. Open **Show batches** under it to see every batch of that attempt:

| Column | Meaning |
| --- | --- |
| **Status** | `Not published yet`, `Awaiting results`, `Returned`, `Expired` or `Not sent`. |
| **Returned** | Individuals with a result, out of the Individuals in the batch. |
| **Failed** | Individuals that failed, for example because the batch expired or was not sent. |
| **Published at** / **Last result at** / **Expired at** | When the batch was sent, when its latest result arrived, and when it expired. |

The batch list shows the latest attempt only. It stays visible after OCR completes. After a retry it shows the new attempt; batches of earlier attempts are kept in the database. **Processed** includes completed work preserved from earlier attempts, while **Last result** reflects only the current attempt. For a failed OCR operation, **Processed** remains available.

When OCR is enabled, use **Retry operations** when the OCR operation fails or when a running OCR attempt is no longer expected to complete normally. Results belonging to an earlier attempt are ignored safely. A failed OCR operation still blocks the push when OCR is disabled; re-enable OCR to retry or cancel the RDP when allowed.

If results for a batch do not arrive within `OCR_RESULT_TIMEOUT_MINUTES` (Constance, default `60`), the Individuals still waiting in that batch fail with `OCR result not received.` and the OCR operation fails. Batches still being prepared or published are not expired while the worker keeps making progress, so it can be retried. This requires the `expire_stale_ocr_results` periodic task to be scheduled in Django Admin. See **[Result timeout](../../flows/ocr.md#result-timeout)**.

If a document selected for OCR is no longer available when it needs to be processed again, the affected work fails instead of silently selecting a different document.

See **[Troubleshooting](../troubleshooting.md)** for recovery guidance.

## Review

After all configured operations complete successfully, Country Workspace evaluates the OCR threshold independently from other operation thresholds.

If the OCR threshold is exceeded, the RDP moves to `REVIEW_PENDING`. OCR findings can then participate in **Create clean RDP** decisions together with findings from other exceeded operations. If OCR is disabled, these findings can still be used to clean the selection, but the replacement RDP does not include a new OCR operation.

See **[Review and Clean RDP](../review.md)** for the available review decisions.
