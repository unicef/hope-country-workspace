# Send data to HOPE Core

Use a [Registration Data Push (RDP)](step_by_step_guide/rdp.md) to send
beneficiary records to HOPE Core. If you already started an RDP, open
**Registration Data Pushes** and [check its status](step_by_step_guide/rdp.md#3-monitor-processing).

## Prerequisites

Check the selected **Office** and **Programme**, then
[validate the records](step_by_step_guide/data_preparation.md#2-validate-records).
For households, include their members and any linked external collectors
in your checks.

## Processing

1. [Select the households or people](step_by_step_guide/rdp.md#1-select-beneficiaries)
   you want to send. Choose **Create RDP** under **Action** and click **Go**.
2. [Check the settings](step_by_step_guide/rdp.md#2-create-the-rdp) before
   clicking **Create RDP**. **The push can start automatically** if no review
   is required.
3. Open the RDP in **Registration Data Pushes**. If it shows **Awaiting review**,
   [review the findings and choose an action](step_by_step_guide/rdp.md#4-review-findings-if-required).
4. [Verify the result](step_by_step_guide/rdp.md#5-verify-the-push-to-hope-core).
   **Success** next to the RDP name confirms that the push is complete.
   Click **Records** to see what was sent.

## External collectors

If several households share an [external collector](rdp/push.md#collectors),
include them in the same RDP to send the collector once. If you send the
households in separate RDPs, each RDP includes the collector.

After a successful push, the external collector remains available to other
households.
