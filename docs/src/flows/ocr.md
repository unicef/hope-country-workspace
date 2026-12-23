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
        CW->>DB: Create one RdpOperationRequest per batch<br/>and link each unit to its request
        loop Each batch
            Note right of CW: Same correlation_id for the attempt<br/>New batch_id for each batch
            CW->>MQ: hd.ocr.request
            CW->>DB: Record publish outcome on the request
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
                CW->>DB: Lock the request for batch_id, check its Individuals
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
    B["Split documents into batches<br/>max OCR_BATCH_SIZE<br/>one RdpOperationRequest each"]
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
| `RdpOperationRequest` | one row per batch | Batch of an attempt: `attempt`, `index`, `size`, `publish_outcome`, `published_at`, `received_at`, `expired_at`. Its `id` is the `batch_id` sent to HD. |
| `RdpOperationUnit` | `request` | Request the unit was last sent in. Cleared when the unit is reset for a retry. |
| `RdpOperationUnit` | `result` | Result received from HD for the unit. |

Request rows are kept per attempt, so earlier attempts' batches stay in the database after a retry.

- Before the first publish, CW creates the requests of the attempt and links each unit to its request.
- Each request is updated right after it is published (`published_at`, `publish_outcome`).
- Each result message locks only its request. `received_at` is set when the first result for it arrives. HD sends one result message per batch; a repeated message (for example, after HD retries a publish) changes nothing, because its units already have a result.

The **Operations** section of the RDP lists the requests of the latest attempt under **Show batches**, with a status derived from the request and its units:

| Status | Rule |
| --- | --- |
| `Expired` | `expired_at` is set. |
| `Not sent` | `publish_outcome` is `not_sent`. |
| `Returned` | No unit of the batch is `PENDING`. |
| `Not published yet` | The publish outcome is not recorded yet. |
| `Awaiting results` | Published, and some units are still `PENDING`. |

`result` for a unit:

```json
{"batch_id": "9b1d…", "received_at": "…", "status": "ok", "found": true, "match": ["AB123456", 0.0], "error": null}
```

When a result arrives, CW checks that its `batch_id` is a request of the current attempt and that every `individual_id` in it was sent in that request. Otherwise the result is rejected. Results for an expired request are ignored. Attempts started before requests were tracked have no requests and skip these checks.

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

- `PENDING` units of a request published before the deadline fail with `OCR result not received.` and the request's `batch_id`, and the request is marked expired;
- if the publisher has stalled, `PENDING` units of a request that was never published fail with `OCR request was not published.` and the request's `batch_id`, and the request is marked expired. Units not linked to any request of the attempt fail with `OCR request was not published.`;
- the operation is finalized from its units, so it fails once nothing is pending.

The publisher counts as stalled when neither the attempt start nor its last heartbeat (`RdpOperation.heartbeat_at`) is after the deadline. The worker records a heartbeat before preparing each chunk of documents and before publishing each batch, so a long preparation (uploading images to HOPE storage) does not expire batches that are still to be sent. Before each chunk and each publish the worker also checks that its attempt is still current, so a manual restart stops the old worker, and it skips a batch that has already expired.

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
