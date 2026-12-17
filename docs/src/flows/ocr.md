# OCR processing flow

OCR is executed across **Country Workspace (CW)**, **RabbitMQ**, and **Hope Documents (HD)** when enabled by the global `OCR` feature flag (disabled by default). See **[OCR configuration](../rdp/operations/ocr.md#configuration)**.

> **RabbitMQ batches are transport only. Persistent `RdpOperationUnit` records are the source of truth for OCR completion.**

Each eligible Individual has at most one OCR unit.

---

## End-to-end flow

```mermaid
sequenceDiagram
    autonumber

    participant CW as Country Workspace
    participant DB as CW Database
    participant MQ as RabbitMQ
    participant Blob as HOPE blob storage
    participant HD as Hope Documents

    CW->>DB: Claim operation and increment attempt
    Note over CW,DB: If OCR is disabled, fail before preparing units
    CW->>DB: Create or reset OCR units

    alt No eligible OCR documents
        CW->>DB: Operation -> SUCCESS
    else OCR units exist
        DB-->>CW: PENDING units ordered by PK

        Note over CW,DB: Retry preserves SUCCESS units<br/>and resets unresolved units to PENDING

        CW->>Blob: Upload document images
        CW->>CW: Split available documents into batches
        CW->>DB: Store planned batches in operation.progress<br/>and batch_id on each unit
        loop Each batch
            Note right of CW: Same correlation_id for the attempt<br/>New batch_id for each batch
            CW->>MQ: hd.ocr.request
            MQ->>HD: Deliver request
            HD->>Blob: Read document images
            HD->>HD: Validate and process every document
            HD->>MQ: hcw.ocr.result
        end

        loop Results may arrive in any order
            MQ->>CW: hcw.ocr.result
            CW->>CW: Validate result

            alt Stale attempt / wrong correlation_id / expired batch
                CW->>CW: Ignore result
            else Current RUNNING attempt
                CW->>DB: Check batch_id and its Individuals
                CW->>DB: Store result on each unit and apply findings
                CW->>DB: Derive outcome from all units

                alt Any PENDING
                    DB-->>CW: Keep RUNNING
                else Any FAILURE
                    DB-->>CW: Operation -> FAILURE
                else All SUCCESS
                    DB-->>CW: Operation -> SUCCESS
                    CW->>CW: Schedule push evaluation if all operations succeeded
                end
            end
        end
    end
```

Key rules:

- already running attempts can complete after OCR is disabled;
- batches are independent and results may arrive out of order;
- CW applies results by `individual_id`, not batch order;
- `batch_index` and `batch_total` are not used for completion;
- every result is stored on its unit in `RdpOperationUnit.result`, including successful matches;
- a batch whose results do not arrive in time expires and its pending units fail (see **[Result timeout](#result-timeout)**);
- no eligible OCR documents is a successful no-op;
- an HD document result with `status="error"` creates an OCR finding, but its unit still becomes `SUCCESS`.

---

## Batching and unit state

```mermaid
flowchart TB

    A["Load PENDING units"]
    C["Prepare each unit"]
    D{"Document available?"}
    E["Unit -> FAILURE"]
    F["Add document"]
    G{"Any documents?"}
    H["Finalize from units"]
    B["Split documents into batches<br/>max OCR_BATCH_SIZE<br/>store them in operation.progress"]
    I["Publish hd.ocr.request"]
    P{"Definitely not sent?"}
    Q["Unit -> FAILURE"]
    J["Wait for hcw.ocr.result"]
    K["Apply result by individual_id"]
    L{"Any PENDING?"}
    M{"Any FAILURE?"}
    N["Operation -> FAILURE"]
    O["Operation -> SUCCESS"]

    A --> C --> D
    D -->|No| E --> G
    D -->|Yes| F --> G
    G -->|No| H
    G -->|Yes| B --> I --> P
    P -->|Yes| Q --> L
    P -->|No / unknown| J --> K --> L
    L -->|Yes| J
    L -->|No| M
    M -->|Yes| N
    M -->|No| O
```

Unit semantics:

```text
PENDING  - result may still arrive
SUCCESS  - processing completed; duplicate results are ignored
FAILURE  - local unit work could not proceed, or its result did not arrive in time
```

On retry, `SUCCESS` units are preserved and unresolved units are reset to `PENDING`, with their `result` cleared.

---

## Stored state

| Where | Field | Content |
| --- | --- | --- |
| `RdpOperation` | `progress` | Batches of the current attempt. Reset when an attempt is claimed. |
| `RdpOperationUnit` | `config.batch_id` | Batch the unit was sent in, in the current attempt. |
| `RdpOperationUnit` | `result` | Result received from HD for the unit. |

`progress` for OCR:

```json
{
  "attempt": 2,
  "correlation_id": "…",
  "batch_total": 12,
  "batches": {
    "9b1d…": {"index": 1, "size": 10, "published_at": "…", "publish_outcome": "success", "expired_at": null}
  }
}
```

The **Operations** section of the RDP lists these batches under **Show batches**, with a status derived from `progress` and from the batch's units:

| Status | Rule |
| --- | --- |
| `Expired` | `expired_at` is set. |
| `Not sent` | `publish_outcome` is `not_sent`. |
| `Returned` | No unit of the batch is `PENDING`. |
| `Partially returned` | Some units are `SUCCESS`, some are still `PENDING`. |
| `Not published yet` | No unit returned and the publish outcome is not recorded yet. |
| `Awaiting results` | Published, no unit returned yet. |

`progress` is written when batches are planned and once more after publishing. Results do not write to it, so a large RDP does not rewrite one JSON value for every batch. Whether a batch has returned is derived from its units: a batch is awaiting while any of its units is still `PENDING`.

`result` for a unit:

```json
{"batch_id": "9b1d…", "received_at": "…", "status": "ok", "found": true, "match": ["AB123456", 0.0], "error": null}
```

When a result arrives, CW checks that its `batch_id` is a batch of the current attempt and that every `individual_id` in it was sent in that batch. Otherwise the result is rejected. Results for an expired batch are ignored. Attempts started before batch tracking existed have no `progress` and skip these checks.

---

## Batch identifiers

| Field | Meaning |
| --- | --- |
| `correlation_id` | One ID per OCR attempt, derived from `operation.id` and `attempt`. |
| `batch_id` | New UUID per transport batch. |
| `batch_index` | Informational batch number. |
| `batch_total` | Number of batches planned for the attempt, after unavailable documents are removed. |
| `individual_id` | Stable request/result identity. |

All documents are prepared before the first publish, so `batch_total` matches the number of batches CW publishes.

---

## Publish failures

CW publishes through `django-streaming`. OCR requests require a RabbitMQ backend. On a publish failure, the helper retries the same event once after resetting the streaming engine, unless the configured backend is not RabbitMQ.

The publish outcome distinguishes:

- `SUCCESS` - publishing completed without an observed failure. This is not publisher-confirmed delivery.
- `NOT_SENT` - the configured backend is not RabbitMQ, or neither attempt reached publishing. The affected pending units are marked `FAILURE`.
- `UNKNOWN` - at least one attempt may already have reached RabbitMQ. The affected units remain `PENDING` so a valid late result can still be applied.

Because publisher confirms are not used, an `UNKNOWN` outcome cannot determine whether the message was delivered or lost.

If a publish failure leaves `PENDING` units, the operation remains `RUNNING` and may still receive results. If no `PENDING` units remain, the operation fails.

Retrying the same event can also produce duplicate delivery; duplicate results are safe because already-`SUCCESS` units are ignored.

---

## Result timeout

The `expire_stale_ocr_results` Celery task fails OCR work whose results did not arrive in time. Schedule it as a periodic task in Django Admin (**Periodic tasks**), for example every 5 minutes. The timeout is the `OCR_RESULT_TIMEOUT_MINUTES` Constance setting (default `60`, `0` disables it).

For each `RUNNING` OCR operation whose attempt started before the deadline:

- `PENDING` units of a batch published before the deadline fail with `OCR result not received.` and the batch's `batch_id`, and the batch is marked expired;
- `PENDING` units that were never assigned to a batch of the attempt fail with `OCR request was not published.`;
- the operation is finalized from its units, so it fails once nothing is pending.

The failed operation can then be retried; only the failed units are sent again.

---

## Manual retry

Manual retry requires OCR to be enabled. A running attempt is restarted only when the operator considers it stuck.

```text
RUNNING attempt N
    -> mark attempt N FAILURE
    -> claim operation again
    -> attempt N+1
    -> preserve SUCCESS units
    -> reset unresolved units to PENDING
    -> publish with a new correlation_id
```

Late results from attempt N are ignored because their `correlation_id` is stale.

If several operations are retryable, eligible `FAILURE` operations are retried first; a still-`RUNNING` OCR operation is restarted only when no eligible operation is in `FAILURE`.

---

## Document images

Images are not embedded in `hd.ocr.request`. As for biometric deduplication, CW uploads each document image to the shared HOPE blob container (`FILE_STORAGE_HOPE`, see [Blob Storage](../config/storage.md)) with `services.hope_blob.sync_record_blobs` and sends only the blob name:

```json
{"individual_id": 12345, "filename": "2024/afghanistan/CP-2024/CW_ind_12345_national_id_image.png", "pattern": "AB123456"}
```

The upload is scoped to the document image field, so the other image blobs of the Individual are left untouched, and an unchanged image is not uploaded again. A unit whose image references a missing file is marked `FAILURE`. A storage failure fails the whole attempt, which can then be retried.

Hope Documents must point its own `FILE_STORAGE_HOPE` at the same container, with read access. A blob it cannot read or decode becomes a document result with `status="error"`.

## Hope Documents mapping

Hope Documents builds each result directly from the request batch and preserves the original `individual_id`:

```python
for item in payload.get("documents") or []:
    outcome = process_document(
        item["filename"],
        item["pattern"],
        individual_id=item["individual_id"],
    )
    documents.append({"individual_id": item["individual_id"], **outcome})
```

It also preserves:

```text
correlation_id
rdp_id
batch_id
batch_index
batch_total
```

So the core model is:

```text
transport:  batches and RabbitMQ messages
state:      RdpOperationUnit records
identity:   individual_id
attempt:    correlation_id
```
