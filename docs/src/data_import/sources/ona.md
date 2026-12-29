# ONA / INFORM

## Purpose

ONA / INFORM imports submissions from an ONA / INFORM form into the selected **[Program](../../program.md)**.

For household-based Programs, each submission creates a Household and its related Individuals. For people-only Programs, each submission creates one People record without a Household.

The connector reuses the existing **[import flow](../index.md#what-happens-during-import)**, including:

- `build_import_processor`
- `run_batch_postprocessing`
- optional validation jobs

It does not push data directly to HOPE.

## Configuration

The global `ONA_IMPORT` feature flag is disabled by default. In Django Admin, use a `boolean` condition (`True` to enable, `False` to disable) to show or hide the **ONA / INFORM** tab on the Import Data page without restarting Country Workspace.

While the flag is disabled, a queued ONA import job, including a timeboxed continuation, fails before it fetches anything. If a continuation is affected, its Batch remains in progress. Enable the flag and re-queue the job to resume from the saved cursor. Reprocessing an existing ONA batch does not call ONA and works with the flag disabled.

The connector uses the following ONA / INFORM settings:

- `ONA_API_TOKEN` — ONA API access token.
- `ONA_API_URL` — ONA API server address.
- `ONA_IMPORT_TIMEBOX_MINUTES` — maximum number of minutes an import job processes submissions before scheduling a continuation for the same batch. The default is `30`; set to `0` to disable timeboxing.
- `ONA_HH_FIELDS_TO_IGNORE` — comma-separated default ONA household fields to ignore during data import. The default is empty.
- `ONA_IND_FIELDS_TO_IGNORE` — comma-separated default ONA individual fields to ignore during data import. The default is empty.

The default ONA API URL is:

```text
https://data.inform.unicef.org
```

For a form ID such as `9153`, the data endpoint is:

```text
https://data.inform.unicef.org/api/v1/data/9153
```

## Available ONA / INFORM forms

The import form lists every form the `ONA_API_TOKEN` account can access, fetched from the ONA API:

```text
https://data.inform.unicef.org/api/v1/forms
```

The list is the same for every office: access is controlled by which forms are shared with that account in ONA / INFORM.

Forms marked as non-downloadable are excluded. Users cannot enter an arbitrary ONA form ID: the selected form must be one of the fetched choices. The list is cached for five minutes, so a newly shared form can take up to five minutes to appear.

## Start an ONA / INFORM import

1. Select the required Office and Program, open **Import Data**, and select the **ONA / INFORM** tab.
2. Select the ONA / INFORM form in **Form id**.
3. For a household-based Program, set **Individuals key** to the repeat-group field containing Individual records (default: `individual_questions`). This setting is not used for people-only Programs.
4. Enter an optional Batch name, select any required [Mapping Importers and Transformers](../mapping_transformers.md), and keep **Validate after import** enabled if validation is required.
5. Select **Import** to schedule the import. Monitor the job in **Async Jobs** and open the resulting [Batch](../batches.md) to review the imported records.

## Field mapping

ONA-specific transformation prepares the source data for the existing Country Workspace mapping importer rather than defining a separate per-import field mapping.

Nested ONA / ODK JSON is flattened into slash-separated source field names. During field preparation, system fields whose final name starts with `_`, such as `_id`, `_uuid`, and `_submission_time`, and fields in the `meta` group are excluded. Group paths are stripped to use the question names (for example, `household/name` becomes `name`).

For master/detail forms, the configured repeat group is separated from the household source record and each repeat entry is processed as an individual source record.

## Resumable imports

ONA imports are incremental per Program and form. Subsequent imports process submissions newer than the saved cursor; changes to previously imported submissions are not synchronized.

ONA imports can be timeboxed using `ONA_IMPORT_TIMEBOX_MINUTES`.

When the timebox is reached:

- successfully committed submissions keep their persisted ONA cursor;
- the current batch remains in progress;
- a continuation job is queued for the same batch;
- post-processing, optional validation, batch completion, and the final import signal run only after the import is fully complete.

The [duplicate identity check](../index.md#duplicate-identities) covers the entire Batch, including submissions from earlier jobs.

## Batch reprocessing

ONA household reprocessing preserves primary and alternate collector references and rebuilds household references using the same reference synchronization behavior used for Kobo imports. See **[Batch reprocessing](../batches.md#reprocessing)** for details.

## Main files

- `src/country_workspace/contrib/ona/client.py`
- `src/country_workspace/contrib/ona/forms.py`
- `src/country_workspace/contrib/ona/transformers.py`
- `src/country_workspace/contrib/ona/import_processing.py`
- `src/country_workspace/contrib/ona/exceptions.py`
- `src/country_workspace/contrib/ona/apps.py`

## Batch source

ONA is registered as:

```python
Batch.BatchSource.ONA
```
