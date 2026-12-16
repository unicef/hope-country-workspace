# Biographic deduplication

Biographic deduplication compares beneficiary personal data (names, birth date, phone numbers and similar) to find people who are likely the same person. It runs before an **[RDP](../index.md)** can be pushed to HOPE Core.

It runs as an **[RDP operation](index.md)** for every Program, alongside **[biometric deduplication](deduplication.md)** where that is enabled; both use the same DedupEngine connection and the same RDP lifecycle.

## Requirements

- Country Workspace reuses the DedupEngine connection of biometric deduplication (`DEDUP_API_URL` and `DEDUP_API_TOKEN`). The token must carry the **API Biographic** grant in DedupEngine.
- The Program needs a `code`, because DedupEngine addresses biographic data by business area and Program code.

## Configuration

When creating an RDP, Country Workspace shows the biographic deduplication settings for every Program.

The biographic findings threshold can be configured as **Number of findings** or **Findings rate**. Unlike the other operations, it counts **Individuals with duplicates**: every Individual of the RDP that is on either side of a finding is counted once. DedupEngine searches each person on its own, so a pair is not always reported from both sides, and the person who was only matched is counted too. These are the Individuals shown as affected and excluded by **Create clean RDP**. The rate is calculated per 100 Individuals represented by the RDP. The default is `0`.

The matching sensitivity (duplicate score and maximum hits) is configured in DedupEngine, not in Country Workspace.

See **[Create an RDP](../create.md)** for the RDP creation flow and **[Review and Clean RDP](../review.md)** for threshold-based review.

## Data sent to DedupEngine

For every Individual in the RDP, Country Workspace sends:

| Field | Source |
| --- | --- |
| `full_name` | The `full_name` field, falling back to the Individual name |
| `given_name`, `middle_name`, `family_name` | Individual fields of the same name |
| `birth_date` | The `birth_date` field, when it is a valid date |
| `phone_no`, `phone_no_alternative`, `sex`, `relationship` | Individual fields of the same name |

Empty values are sent as empty. A `birth_date` that is not a valid date is dropped, and the person is still matched by the remaining fields.

An Individual without a name cannot be matched and is skipped. If no Individual in the RDP has a name, the operation fails before any data is sent.

External collectors are not included in biographic deduplication.

## Processing

Biographic deduplication starts automatically after the RDP is created.

Country Workspace creates (or resumes) a DedupEngine dataset for the operation, uploads the Individuals in batches and starts processing. Like the biometric deduplication set, the dataset is identified by an ID of the RDP, shared by both sets and sent to HOPE Core as the RDI's `country_workspace_id`: Country Workspace assigns it when creating the dataset and shows it as **Dataset ID**. Because the ID is known before DedupEngine is contacted, a retry or a recovery finds the dataset that an earlier attempt created instead of creating another one. Re-sending an Individual replaces its previous record, so an interrupted upload is safe to resume.

The operation remains `RUNNING` while DedupEngine processes the dataset. DedupEngine calls back Country Workspace when the state changes; when the dataset is deduplicated, Country Workspace retrieves and stores the findings and the operation becomes `SUCCESS`.

```mermaid
flowchart TD
    A[RDP created] --> B[Create dataset and upload individuals]
    B --> C[Process]
    C --> D{Technical failure?}
    D -->|Yes| E[Operation FAILURE]
    D -->|No| F[Store findings<br/>Operation SUCCESS]
    F --> G[Continue after all RDP operations succeed]
```

A technical failure and a finding are different outcomes. Duplicates are valid results, so the operation can complete with `SUCCESS`.

See **[RDP operations](index.md)** for the common operation lifecycle and **[RDP processing flow](../processing.md)** for how operations join the overall workflow.

## Findings

Every biographic finding is a `DUPLICATE`. Each finding records:

| Detail | Meaning |
| --- | --- |
| Score | How closely the two people match. |
| Proximity to score | How far the match is from the configured duplicate score. |
| Matched in | `batch`: the match is another Individual of the same RDP. `population`: the match is an already approved Individual of the Program. |
| Matched person | The name and birth date DedupEngine matched. |

Country Workspace links the matching Individual when it exists locally in the same Program. A match that is not known locally is kept as a finding without a link and shows the DedupEngine reference of the matched person. This includes people registered directly in HOPE, which DedupEngine identifies by a UUID instead of an Individual ID.

Biographic findings use the shared **[RDP Findings UI](index.md#findings-and-review)** and are summarized on the relevant Individual and Household pages.

## Review

After all configured RDP operations complete successfully, the biographic threshold is evaluated independently from the thresholds of other operations. The RDP requires manual review when any threshold is exceeded.

**Create clean RDP** can remove the beneficiaries affected by biographic findings, on either side of a match, together with findings selected from other exceeded operations. For household-based Programs, the whole Household is excluded when any actual member is affected.

See **[Review and Clean RDP](../review.md)** for the review and replacement-RDP flow.

## Dataset lifecycle

DedupEngine allows only one dataset to be processed per Program at a time, and approved datasets form the population that later RDPs are compared with.

- When an RDP is cancelled, Country Workspace rejects its dataset when required, so it is never matched against again. If the dataset is still being processed, cancellation is blocked.
- If **Create clean RDP** is used, the source dataset is rejected before processing of the replacement RDP continues.
- After a successful HOPE Core push, Country Workspace attempts to approve the dataset. An approval failure is recorded in the operation log but does not change the RDP from `SUCCESS`. DedupEngine processes one dataset per Program at a time, so before starting a new run Country Workspace approves any dataset of an earlier pushed RDP whose approval did not go through.

See **[Push to HOPE Core](../push.md#after-a-successful-push)** for the final push step.

## Failed biographic operation

If processing cannot start or complete, the operation changes to `FAILURE` while the RDP remains `PENDING`.

The failure reason is shown in the RDP **Operations** section. Use **Retry operations** after the cause has been resolved; the existing dataset is reused.

A biographic operation that is still `RUNNING` is not manually restarted because DedupEngine may still be processing it.

See **[Operation statuses](index.md#operation-statuses)** and **[Troubleshooting](../troubleshooting.md)** for recovery guidance.

## Operation details

The RDP **Operations** section shows the biographic operation status, Dataset ID, timing, attempts, configuration, errors, execution log, saved finding count, and affected Individual count.

See **[Operation details](index.md#operation-details)** for the common presentation.

## Clean Program data

**Clean program data** also removes the biographic population of the Program from DedupEngine, next to the biometric Deduplication Set Group: its datasets, records, findings and search index. Individuals approved before the cleanup are no longer compared with newly imported ones.

The cleanup stops, and the Program stays in the cleanup state, if DedupEngine cannot delete the population, for example while a biographic dataset of the Program is being processed. Retry the cleanup once DedupEngine has finished.

A Program that DedupEngine does not know, or that has no business area or code, has nothing to remove.
