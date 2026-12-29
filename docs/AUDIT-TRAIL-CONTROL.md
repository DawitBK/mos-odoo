# Audit trail: what protects it, and what to add

## Today
Every event stores the hash of the one before it, a database trigger refuses updates and deletes, and a daily job checks the chain.
This stops users of the application, including its administrators. It does not stop a person who controls the database: they can
remove the trigger, rewrite or cut off events and recompute the hashes, and the daily check still passes. In the compose file here the
Odoo role is also the PostgreSQL superuser.

## Proposal, in order

| Step | What it gives | Cost |
|---|---|---|
| 1. Keep the backup manifests on a second machine that the database administrator cannot write to, and run `tools/backup.mjs verify` there-against-live every night | Any change or cut to events older than the last backup is detected | Built (`--copy-to`, `verify`). Owner: one machine or write-once share, one scheduled task, and someone who reads the failure |
| 2. Run Odoo as a database role that is not a superuser | A stolen application password no longer controls the whole server | About half a day, plus testing installs and upgrades |
| 3. Give `mos_audit_event` to a separate owner role; the application role may only insert and read | The application role cannot remove the trigger or rewrite events | About a day. Every upgrade that changes this table then needs that role. Needs step 2 |

Recommended: step 1 before go-live, steps 2 and 3 when the production server is set up. None of the three protects against one person
who controls both machines: separate those two duties. Events written since the last backup are only protected by step 3, so shorten
the gap by backing up more often if that matters.
