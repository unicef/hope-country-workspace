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

Records are matched to HOPE by their HOPE id. If ids changed in HOPE (for example after HOPE data was reloaded on a
dev environment), the sync fails with duplicate key errors or creates duplicate records. Relink the existing records
first, then sync again:

```
./manage.py relink_hope_ids --dry-run          # show what would change, save nothing
./manage.py relink_hope_ids                    # all models
./manage.py relink_hope_ids offices programs   # only some models
```

Each record is matched by a natural key and gets HOPE's current id:

| Model | Matched by |
|---|---|
| Offices | code |
| Beneficiary groups | name |
| Programmes | office code + programme code |
| Countries | ISO code 2 |
| Area types | country + area level + name |
| Areas | P code |

Records without that key are skipped. These cases are reported as conflicts and left unchanged:

- more than one local record matches (for programmes, also when one of them already has the new HOPE id);
- the local record's current HOPE id still exists in HOPE, so the key now belongs to another record;
- the HOPE id of a record already belongs to another local record;
- a programme's office is not linked to the HOPE business area that now has the office code (the office was reported
  as a conflict, or offices were not relinked yet);
- a programme's type (social worker or not) differs from HOPE and the programme already has data, jobs or a
  cleanup in progress.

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
