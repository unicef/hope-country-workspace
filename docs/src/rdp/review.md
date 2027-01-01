# Review and Clean RDP

**Awaiting review** means all checks succeeded and at least one exceeded
its limit. The push is paused until you choose an action.

## Check why the RDP paused

1. Under **RDP log**, click **Show log** and find **Review required**.
2. Look for checks with `"threshold_exceeded": true`. Compare `threshold_value`
   with `findings_count` or `findings_rate`, depending on the
   [threshold type](operations/index.md#configuration).
3. Under **Operations**, click **View findings** for each of these checks.
   [Inspect the records](../step_by_step_guide/rdp.md#inspect-the-findings)
   and return to the RDP.

One duplicate can involve two people. For biometric deduplication,
**Number of findings** counts that finding once, even if **Affected individuals**
shows two. A limit of 1 allows one finding. The second triggers review.

Biographic deduplication counts [people with duplicates](operations/biographic-deduplication.md#configuration)
instead. If both people in a pair are in the RDP, they count as two, so a limit of 1 triggers review.

For **Findings rate**, Country Workspace compares the exact rate with the
limit before rounding the rate for display.

## Review decisions

| What you want to do | Action |
| --- | --- |
| Send everyone despite the findings | Click **Push all to HOPE** and confirm. [Follow the push](push.md) on this RDP. |
| Exclude records flagged by selected checks | [Create a clean RDP](#create-clean-rdp). |
| Stop or choose specific records yourself | [Cancel the RDP](#cancel-from-review). This can take effect immediately. |

The first two actions require **Can push RDP to HOPE** and are blocked
during Programme cleanup. Direct cancellation requires **Can cancel RDP**.

If **Cancel RDP** or **Create clean RDP** shows a warning about a linked
Registration Data Import (RDI), proceed only after verifying that the RDI
was manually deleted in HOPE.

## Create clean RDP

Click **Create clean RDP**. The [form](../step_by_step_guide/rdp.md#create-a-clean-rdp)
lists only checks that exceeded their limits. All are selected by default.

**Each box applies to the entire check.** Filters on the Findings page
have no effect on exclusions.

- Keep a box selected to exclude everyone in the RDP involved in that check's findings.
- Clear a box to accept that check's findings for people who remain after all exclusions.

In a household-based Programme, **one affected member excludes the whole
household**. A duplicate involving two selected households excludes both.
To keep just one, click **Go back** and [cancel the RDP](#cancel-from-review)
before making a new selection.

In a people-only Programme, both people in a duplicate pair are excluded
if both are in the RDP. Related records outside the RDP stay unchanged.

Keep at least one box selected. At least one household or person must remain.
**The new RDP can start sending data automatically.** Click **Create clean RDP**
again to proceed.

### If creation is blocked

| Problem | What to do |
| --- | --- |
| No beneficiaries remain | Check who each operation would exclude or click **Go back** to choose another action. |
| Results or selection changed | Reopen the RDP and review the latest findings. |
| A record is invalid | [Resolve the validation error](create.md#if-the-rdp-does-not-appear) before trying again. |
| DedupEngine reports a different state | Check the original [Deduplication Set](operations/deduplication.md#deduplication-set-lifecycle) and biographic [dataset](operations/biographic-deduplication.md#dataset-lifecycle). Each one the RDP has must be in the `DEDUPLICATED` state. |

## Replacement RDP

Once the remaining records pass the creation checks, Country Workspace
marks the original RDP **Cancelled** and opens a new one with `clean` at
the end of its name. Click **Records** on the new RDP to see who remains.

If the original RDP included biometric or biographic deduplication, the new RDP
waits for **Reject cancelled RDP deduplication set**. Look in **Processing history**
on the **original RDP**, even if only OCR triggered review. If the job failed,
open it to read the error. **Retry operations** cannot restart this job.

### Why review can happen again

The new RDP reruns the original checks. If [OCR](operations/ocr.md#review)
has since been disabled, you can still use its findings for exclusions,
but the new RDP skips OCR.

| Choice on the form | Limit for the new check |
| --- | --- |
| Checked | **Number of findings** is **0**. |
| Unchecked | **Number of findings** equals the number of findings that still apply after exclusions. For biographic deduplication, it is the number of remaining people with duplicates. |
| Check was not listed | The original threshold type and value stay in place. |

For example, biometric deduplication and OCR exceeded their limits. You kept biometric
deduplication selected and cleared the OCR box. Of three OCR findings,
one involved an excluded household. The new OCR limit is **2 findings**,
even if you originally chose **Findings rate**. A third triggers review again.

[Monitor the new RDP](../step_by_step_guide/rdp.md#3-monitor-processing).
If all checks succeed within their limits or none remain, the push starts
automatically. To see the original findings, open the cancelled RDP and
click **View findings**.

## Cancel from review

**Cancel RDP** stops the current RDP without creating another one.
[Check any DedupEngine cleanup](lifecycle.md#cancel-an-rdp), then
[correct and validate the records](../step_by_step_guide/data_preparation.md#4-correct-and-update-records)
if needed before [starting again](create.md).
