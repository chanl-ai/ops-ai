# Upgrade to a new release

Status: current.

If a new release is out and you need to move your install to it without losing work in progress, this page shows how.
The database changes first and the services follow. A run that is waiting for a person resumes on the new release, with
the workflow or agent version it started on. The script takes a backup first and rolls back by itself if its check
fails. Its upgrade, rollback and same-version rerun have been run end to end on one machine. A separate proof upgrades a database
built from a schema older than 1.0.0 with the generated database scripts and compares the result with the current schema.

## Upgrade path

- Upgrade from 1.0.0 or later to any later release.
- What each release needs from you is in [Upgrading](../sdk/upgrading.md).

## Upgrade with the script

Fetch the release and run the upgrade from the checkout:

```bash
git fetch --tags && git checkout v<new version>
./install.sh upgrade
```

The script works in this order.

<!-- site: sequence caption="What ./install.sh upgrade does, and what it does when its check fails" -->
1. **Install script → PostgreSQL**: Takes a backup
2. **Install script → Services**: Pulls the new images
3. **Install script → PostgreSQL**: Applies the schema
4. **Install script → Services**: Restarts them on the new version
5. **Install script → Services**: Checks the result
   - If the check fails, the script restores the backup on the old version and exits with an error.

If the install is already on that version, the script checks it and changes nothing. Use `--version V` to upgrade to a
version other than the checkout's. Afterwards, run `./install.sh status` and confirm that it shows the new version.

In `dba` mode the script writes the upgrade scripts to `./dba/upgrade-<from>-to-<to>/` and waits for your DBA to apply
them. It also needs `--admin-url-file <file>` to take the backup.

## Upgrade by hand

<!-- site: steps -->
1. **Back up** the database and the stored files ([Back up and restore](backup-and-restore.md)).
2. **Upgrade the database.** Apply, as your DBA, the new release's `upgrade-roles.sql`, then `upgrade.sql` as the schema
   owner, then the new release's `grants.sql` ([Database](database.md#upgrade)).
3. **Start the new images.**

| Install | Command |
|---|---|
| Compose | Set `OPS_IMAGE_TAG` to the new version, then run `docker compose -p ops-ai -f deploy/compose/app.yaml --env-file ops-ai.env up -d`. In DBA mode, add `-f deploy/compose/dba.yaml`. Without a DBA, the schema job applies the upgrade before the services start |
| Kubernetes | Set the new tag in the overlay, then run `kubectl -n ops-ai delete job migrate` and `kubectl apply -k <overlay>`, because a finished Job cannot be changed |

### New keys in a release

A release can need a key that your settings file does not have yet. The services refuse to start until it is set, and
the error names it. Generate a fresh set with `generate_keys.py` ([Compose](compose.md)), copy only the missing line
into the settings file, and keep every key you already have. Changing an existing key undoes what it signed.

| Key | Needed from | Used by |
|---|---|---|
| `OPS_SESSION_TOKEN_KEY` | The release that signs widget chats, step-ups and resume links on the agents service | The agents service and its worker |

On Fly staging, `apps.py secrets` and `apps.py one-secrets` add any missing key to the kept keys file themselves and
leave the existing keys as they are.

### Feature flags and a change of version

A service does not start on a flag name it does not know. `OPS_FLAGS` may therefore name only
[flags](install.md#turn-on-a-feature-flag) that every running service has. This holds for every flag.

- **A new flag:** turn it on only after every service runs the new version.
- **Going back a version:** first take each flag that the earlier version does not have out of `OPS_FLAGS`, and apply
  the setting.
- **A release that removes a flag:** take the flag out of `OPS_FLAGS` before you upgrade to that release.

### Upgrading to the agents v2 release

- **Model-call and budget history is deleted.** The upgrade drops `model_call_records`, `thread_budgets` and their
  side tables `model_call_records_unattributed` and `thread_budgets_unattributed` (agents migration
  `20261126_2300_drop_model_ledger`). Their rows are not copied. The model gateway (models-service) records model calls
  and budgets from this release on. Export those tables before you upgrade if you need the history; a downgrade makes
  them again, empty.
- **Agents v2 is the new default.** The agent page, the chat builder, agent specs and the test chat are on for every
  install, with no switch. The `agents_v2` flag in `OPS_FLAGS` covers one thing only: a workflow's agent step runs its
  agent's own loop, so a plan review pauses the step. Without the flag, workflow agent steps run as before.

## What to expect during an upgrade

- Every service checks the database's schema version when it starts and refuses a version it does not match, naming the
  upgrade that is missing. This stops you from running two releases side by side by mistake.
- Each step of `upgrade.sql` checks the version it starts from. If the database is somewhere else, it stops before it
  changes anything, so running the same SQL script twice is refused.
- Some steps move rows that the running release still writes, so stop the services before the database step and start
  only the new release after it. The step that rewrites stored skill step tools is the exception. It works through skill
  and agent versions one batch at a time, so you can leave the services running while it runs. If the earlier release
  saves a version after that step's last pass, Ops AI refuses to publish or attach that
  version until the person who built it marks the step's tool.

## Roll back

Migrations do not roll back on their own. You can restore the backup taken before the upgrade, or your DBA can run the
release's `downgrade.sql` where every step has one. Then start the previous images. If the script's own check fails after an
upgrade, the script does all of this for you. Restoring the backup drops anything that people did after the upgrade began.

## Limits

- On a table with more than about a million rows, an index that the upgrade adds holds writes while it builds. The
  upgrade names such indexes, so you can build them first with `CREATE INDEX CONCURRENTLY` and the upgrade then uses them.
- The upgrade that adds `kb_unit_words`, the table of searched words, builds two indexes on `kb_units` that you cannot
  build first. With more than about a million rows there, run it while no documents are being added.
- The upgrade that adds search by meaning on SQL Server makes a vector for every chunk already in your knowledge bases.
  It starts by itself within about 30 seconds of the services starting, and each chunk is sent to your embedding model,
  so the first run costs model calls. Until a base is done, its search by meaning finds only the chunks that have a
  vector, and search by keyword works as before. `unitsNotEmbedded` on kb-service's `/health` counts the chunks left.
