# Data Synchronization

Data synchronization ensures that information from external sources is properly imported and kept up to date within the Country Workspace.

## Sync Types

There are two types of sync in Country Workspace:

1. **Full Sync (Sync)** - Syncs everything from the source, no matter what has already been synced. This is run as a Celery task as it might be time consuming.

2. **Incremental Sync (Sync Delta)** - Checks the last sync date and only syncs records that were updated since then. It is recommended to use Sync Delta after the first sync if there is no specific reason not to.

---

## Sync from HOPE

There are several entities that need to be synced from HOPE, including: Offices, Beneficiary groups, Programmes, Countries, Admin area types, Admin areas, and lookups for some of the flex fields.

### Step 1: Sync Offices, Beneficiary Groups, and Programmes

Navigate to:
```
Admin › COUNTRY WORKSPACE › Offices
```

Click the **[Sync]** button. This will schedule a Celery task to sync all the relevant data from HOPE.
Countries are synced first, because offices refer to them.

### Step 2: Sync Countries, Admin Area Types, and Admin Areas

Navigate to:
```
Admin › COUNTRY WORKSPACE › Countries
```

Click the **[Sync]** button. This will schedule a Celery task to sync all the relevant records from HOPE.

### Step 3: Sync Flex Fields Lookups

Navigate to:
```
Admin › COUNTRY WORKSPACE › Sync logs
```

Click the **[Sync flex fields]** button to sync all the field lookups. The **Last update date** field can be checked to see when it was last updated.

### Syncing Individual Entities

You can sync entities individually as well. For example, to sync only programmes:

Navigate to:
```
Admin › COUNTRY WORKSPACE › Programmes
```

Then perform a full or incremental sync.

---

## Sync from Aurora

To start importing data from Aurora, you first need to sync registrations from Aurora.

Navigate to:
```
Admin › CONTRIBUTED SERVICE | AURORA › Registrations
```

Click the **[Sync]** button to sync Aurora registrations.

---

## How the sync works (for developers)

The sync from HOPE and Aurora is built on the [hope-sync](https://github.com/unicef/hope-sync) library.
Each synced entity is described once as a `SyncMapping`: the remote endpoint, the local model, how fields are
copied, and how foreign keys and many-to-many relations are found. The library's engine does the fetching,
delta sync, locking, upserts and error collection.

| Module | Mappings |
|---|---|
| `contrib/hope/sync/context_programs.py` | Offices, beneficiary groups, programmes |
| `contrib/hope/sync/context_geo.py` | Countries, admin area types, admin areas |
| `contrib/aurora/context_aurora.py` | Aurora projects, registrations |

`utils/sync_engine.py` connects the library to HCW:

- the start time of the last successful sync of each model is kept in its `SyncLog` row (the one with no name and
  no object), and the incremental sync asks the source only for records changed since that date. The start time is
  used, not the end time, so records changed while a sync was running are fetched again next time;
- a failed sync raises `HopeSyncError` and is not recorded, so the next incremental sync fetches the same records again.

A record whose beneficiary group, country, area type, project or office country is not found locally fails, and the
whole sync is reported as failed after the other records are processed; sync the entity it depends on first, then
sync again. The same applies to a record missing a required field. An area or area type whose parent is not found
fails the sync too: the areas are saved, but no parent is changed and the tree is not rebuilt, so it is never left
half-updated. An empty parent makes the area a root.

The `sync` command and the hourly task run all HOPE syncs through `run_hope_sync` in `contrib/hope/sync/runner.py`.
It takes the order from the `depends_on` of each mapping, so countries come before offices and offices before
programmes, and it also syncs whatever the requested entities depend on. When one sync fails, the ones that depend on
it are not run ("blocked" in the task result) and the others still are.

Some records are left out on purpose instead:

- programmes whose office is not in HCW, because inactive offices are not synced (not counted);
- Aurora registrations whose project URL cannot be read (logged and counted as "skipped").
