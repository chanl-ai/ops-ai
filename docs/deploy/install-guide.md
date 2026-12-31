# Install and operate Ops AI

Status: current. How to install, run and maintain Ops AI on your own machines. The full client guide adds the architecture, data, security and deployment options.

<!-- Generated from docs/guide/install.md and docs/guide/operate.md by scripts/docs/build_guide.mjs; edit those, then run the build. The full guide is docs/deploy/client-install-guide.html. -->

## Install

<!-- The steps below are included from docs/deploy/install.md, the install script's guide, when the page and
INSTALL.md are built; edit them there. -->

If you are installing Ops AI for a team, have six things ready before you run the first command: a machine, a DNS name, a database, a model, a first admin and your sign-in details. This page lists what to have in hand and then points you to the install that fits your setup.

On one machine, the install script does every step and checks the result. On a cluster, or if you prefer to run each step yourself, the same images start from Compose or Kubernetes files. Version 1.2.0 is the current release, and its images are published at `ghcr.io/chanl-ai/ops-ai`.

> [!NOTE]
> To try Ops AI on a laptop rather than install it for a team, use the [Quickstart](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/quickstart.md). It runs from a
> clone with a test model and a sample team.

### What to have ready

| Item | What you need | Details |
|---|---|---|
| A host | One Linux machine with Docker Engine 24 or newer, Docker Compose 2.22 or newer, `curl` and `tar`, 4 GB of memory for the containers and 15 GB of free disk | [Sizing](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/deployment-options.md#sizing) |
| A DNS name and TLS | A name such as `ops.example.com` on your load balancer or reverse proxy, forwarding to the port the script asks for. Its address goes in `OPS_FORMS_TRUSTED_PROXIES` | [The network](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/deployment-options.md#the-network) |
| PostgreSQL | For a trial, the script's built-in database. For real use, your own PostgreSQL 15 or newer with the `vector` extension: either a login that may change the schema, or DBA mode, where your DBA applies the scripts the install writes | [Data and database](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/data-and-database.md) |
| A model endpoint | Any OpenAI-compatible endpoint and its key. The built-in test model is enough for a first look | [Models](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/models.md) |
| The first admin | A name and email address for the person who signs in first and invites everyone else | |
| Sign-in and outbound hosts | Your identity provider's OIDC or SAML details, and the hosts Ops AI will call, for the Security admin to set after the install | [Security and governance](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/security-and-governance.md) |

### Run the install script

Clone the release you want and run the script from the clone. The script installs the version of the tag you cloned.
On a clone without a release tag it falls back to the version in the repository's version file, which can be older
than the code you cloned.

```bash
git clone --branch v1.2.0 https://github.com/chanl-ai/ops-ai.git
cd ops-ai
./install.sh
```

The script asks the questions below. Each has a default, a flag and a key for an answers file.

| Question | Default | Flag | Answers key |
|---|---|---|---|
| Port on this machine | 8890 | `--port` | `PORT` |
| Public URL | `http://localhost:<port>` | `--public-url` | `PUBLIC_URL` |
| Compose project name | `ops-ai` | `--project` | `PROJECT` |
| Organisation name | My organisation | `--org` | `ORG_NAME` |
| First admin's email and name | `admin@example.com`, First Admin | `--admin-email`, `--admin-name` | `ADMIN_EMAIL`, `ADMIN_NAME` |
| First admin's password, 12 characters or more | Generated and kept in `ops-ai.env` | `--admin-password-file <file>` (the answers key holds the password itself) | `ADMIN_PASSWORD` |
| Database | `builtin`: a PostgreSQL 17 container, for a trial | `--database builtin` or `--database postgresql://user:pass@host:5432/db` | `DATABASE` |
| Who applies the schema (your own PostgreSQL only) | `auto`: the install applies it with the login you gave | `--db-mode auto` or `--db-mode dba` | `DB_MODE` |
| Model | `test`: the built-in test model, which calls no provider | `--model <OpenAI-compatible base URL>/v1` with `--model-name` and `--model-key-file` | `MODEL`, `MODEL_NAME`, `MODEL_API_KEY` |
| Image version | The tag you cloned | `--version` | `VERSION` |

A few more flags change how the script behaves.

| Flag | What it does |
|---|---|
| `--model-input-price`, `--model-output-price` | The price per million tokens, which the cost log uses. Set both or neither; left unset, the model catalog's price is used, and a model the catalog does not list needs both |
| `--model-budget` | The spending cap on each model key. Default 100 |
| `--dba-timeout <seconds>` | How long an unattended run waits for your DBA. Default 3600 |
| `--env-file <file>` | Where the settings file lives. Default `./ops-ai.env` |
| `--build` | Builds the images from the clone instead of pulling them. The clone must be a git checkout |
| `--offline <images.tar.gz>` | Loads the images from a [release package](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/release-package.md) instead of pulling them |

To run without questions, put the answers in a file, one `KEY=value` per line, and add `--yes`. A flag overrides the
same key in the file. Without a terminal the script behaves as if you had passed `--yes`.

```bash
./install.sh --answers install-answers.env --yes
```

For your own database, give a connection string such as `postgresql://ops_admin:<password>@db.example.com:5432/ops?sslmode=require`.
The script turns `sslmode=` into the form the services use.

### What the script does

The script starts these containers on the machine. Your TLS terminator sends people to the one published port.

<!-- site: layers frame="One machine running Ops AI" caption="What the install runs: one proxy in front, the services behind it, and PostgreSQL and the model outside the containers" -->
- **Front door**: The one published port
  - **Proxy**: Serves the console and the APIs on one origin
- **Ops AI containers**: Started by the script, on a private network
  - **Console and policy engine**: The screens, and the checks on who may do what
  - **Seven services**: Platform, agents, tools, models, knowledge, files and documents
  - **Worker and code runner**: Run workflows, and run code tools
  - **Schema job**: Applies the schema when the install owns it, then stops
- **Outside the containers**: Yours, or the trial's
  - **PostgreSQL**: A built-in container for a trial, otherwise your server
  - **Model endpoint**: An OpenAI-compatible endpoint, or the built-in test model

<!-- site: steps -->
1. **Gets the images** for linux/amd64 or linux/arm64 from `ghcr.io/chanl-ai/ops-ai`. With `--offline`, it loads them
   from a release package's image file instead.
2. **Writes the settings file** `ops-ai.env`, readable only by its owner, and generates every key into it. The script
   prints no secret.
3. **Waits for your DBA** in `dba` mode. It writes the database scripts and each login's password to `./dba/`, prints
   three `psql` commands to run (its `1-server.sql` makes the roles and the database, then the bundle and the grants follow), and checks the schema before it goes on ([Database](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/database.md)).
4. **Starts everything** and waits for each health check. A model key you give is stored in Ops AI's credential
   store, and `ops-ai.env` does not hold it. An answers file holds `MODEL_API_KEY` in clear text, so delete that file after
   the install.
5. **Checks the install**: health through the published port, the sign-in page, a sign-in as the first admin, and one
   read from each service.

### What success looks like

The script ends by printing the address, the first admin's email and where the password is. With a public URL, the first
address is that URL and the second is the local one:

```text
Ops AI 1.2.0 is running.

  Open:      https://ops.example.com   (on this machine: http://localhost:8890)
  Sign in:   admin@example.com
  Password:  the one you gave, or the generated one: see OPS_BOOTSTRAP_ADMIN_PASSWORD in ops-ai.env
```

Open the address and sign in. Change the password, then delete the `OPS_BOOTSTRAP_ADMIN_PASSWORD` line from
`ops-ai.env`. Keep `ops-ai.env` with your backups, because its secrets key unlocks every stored credential.

You can run `./install.sh` again on a working install at any time. It checks the install and changes nothing, and it
leaves existing keys alone, because the secrets key in `ops-ai.env` unlocks every stored credential. If a check fails,
the script exits with an error and prints the failing line, and `./install.sh logs` shows what the containers reported.
The agents check cannot pass until a model is connected. The script connects one for you, so a failure there usually
points to the model endpoint or its key.

### The other commands

Run them from the folder the install ran in.

| Command | What it does |
|---|---|
| `./install.sh status` | Version, image source, database and model, each container's state, then the check |
| `./install.sh logs [service]` | The last 200 lines, followed on a terminal |
| `./install.sh backup [--out DIR]` | One archive of the database, the stored files and `ops-ai.env` ([Back up and restore](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/backup-and-restore.md)) |
| `./install.sh restore <file>` | Puts a backup back and checks ([Back up and restore](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/backup-and-restore.md)) |
| `./install.sh upgrade [--version V]` | Backs up, moves to version V, checks, and rolls back on a failed check ([Upgrade](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/upgrade.md)) |
| `./install.sh uninstall` | Asks, then removes the containers, and asks again before deleting the data. Keeps `ops-ai.env`. With `--yes`, add `--delete-data` to delete the data too |

In `dba` mode, the `backup`, `restore` and `upgrade` commands need a database admin login that is allowed to dump the
database, because the services' own logins cannot do so. Put a connection string such as
`postgresql://admin:password@host:5432/db` in a file and pass it with `--admin-url-file <file>`.

### Apply a changed setting

Running `./install.sh` again does not apply an edit to `ops-ai.env`, because it finds the install healthy and stops
after the check. To apply an edit, run Compose on the same files the script uses. The command below fits an install
with the built-in database and the test model. Leave out `-f deploy/compose/try.yaml` and both profiles when you use
your own database and a real model, and add `-f deploy/compose/dba.yaml` for `dba` mode.

```bash
docker compose -p ops-ai -f deploy/compose/app.yaml -f deploy/compose/try.yaml \
  --profile postgres --profile fake-model --env-file ops-ai.env up -d
```

Use the project name you chose, which `./install.sh status` prints.

### Turn on a feature flag

A feature that is not yet released to every install ships behind a flag and is off. To turn one on, list it in
`ops-ai.env` and [apply the setting](#apply-a-changed-setting).

```bash
OPS_FLAGS=mcp_gateway,tool_search
```

| Flag | Turns on |
|---|---|
| `mcp_gateway` | The MCP address that outside assistants (Claude, Cursor, Copilot) use to reach a team's tools, and the console's MCP channel |
| `tool_search` | Agents with many tools search for the one they need |
| `plugin_updates` | Each team keeps the plugin version it took and reviews an upgrade before its tools change |
| `area_tabs` | The console shows one area at a time, picked from the top bar |
| `agents_v2` | A workflow's agent step runs its agent's own loop, so a plan the agent's builder reviews pauses the step in Human Tasks. Off, every agent step runs as it did in 1.1.0 |
| `risk_area` | The console shows the Risk area (portfolio, project hub, assessment draft) and platform-service answers its `/v1/risk` routes; off, both answer not found. Its data is a fictional sample until a stored source replaces it (`OPS_RISK_SOURCE`) |
| `sample_settings` | The console pages that still show sample data: the settings pages Usage and cost, Notifications, Webhooks, Gate policies and My security, the Wiki and its collections, and the Model inventory under Evals. Off, they are hidden and their addresses answer not found |
| `tool_rules` | An agent that repeats a tool call once in a reply gets the first result again and goes on with its other tools. At the third same call it answers with what it has, or at the fourth when it is a lookup that keeps failing. A lookup that failed because the app did not answer, could not be reached or had an error of its own is sent again when the agent repeats it, at most three times in all. A change is never sent twice by this rule. Off, the first repeat ends the agent's tool use for that reply |

If `OPS_FLAGS` contains a name that Ops AI does not recognise, every service stops at start and lists the flags it
knows. A misspelt flag therefore shows up at once, instead of leaving you to think a feature is on when it is not.
Before you change versions, read [Feature flags and a change of version](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/upgrade.md#feature-flags-and-a-change-of-version).

### Set the embedding model

Knowledge search by meaning needs one embedding model for the whole install. Two settings in `ops-ai.env` name it.

| Setting | Default | What it does |
|---|---|---|
| `OPS_EMBEDDING_ALIAS` | `bank-embed` | The model alias of kind embedding that knowledge is embedded with |
| `OPS_EMBEDDING_WIDTH` | `1536` | The vector width. Above 1,998 every service refuses to start, because no vector index holds more. On SQL Server the limit is 1,536, the width of its column |
| `OPS_PROVIDER_EMBEDDING_MODEL_ID` | `text-embedding-3-small` on OpenAI, none elsewhere | The model the embedding alias calls when start-up creates it |

Three things must be true before search by meaning works.

- An alias of kind embedding exists under that name. When none does, the models service creates it at start-up on the
  install's shared connection, with the model above, priced from its model catalogue (or from `OPS_PRICES` when that
  names the alias). On Azure OpenAI or any other endpoint, set `OPS_PROVIDER_EMBEDDING_MODEL_ID` to your embedding
  deployment's name, or nothing is created. An alias that already exists is never changed, so an admin's new version
  under **Settings › Model aliases** stays.
- The knowledge service has its own model key, `OPS_MODELS_KEY_KB`. The script issues keys for agents and documents
  only. Issue this one with `connect_model.py --key-id purpose:kb`, as in [Connect a model](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/compose.md#connect-a-model).
- Your PostgreSQL offers the `vector` extension (pgvector 0.5 or newer). The built-in database has it.

Until they are true, search runs on keywords alone and says why in each result and on the base's **Settings** tab
(for example, `alias_not_found` when no embedding alias exists). Changing either setting later embeds the
stored knowledge again, without reading any source again.

### Install from a company registry

When the machine reaches only your own registry, mirror the images there and point the script at it.

| Setting | What it moves | Default |
|---|---|---|
| `OPS_IMAGE_REGISTRY`, in the shell that runs the script | Where the Ops AI images are pulled from | `ghcr.io/chanl-ai/ops-ai` |
| `OPS_BASE_IMAGE_PREFIX`, in the shell for the first run, then in `ops-ai.env` | A registry prefix ending in `/` for third-party images such as the trial PostgreSQL | Docker Hub |

A machine with no registry at all uses `--offline` with a release package's image file.

### Limits

- Even with `--offline`, the script still needs a few images from Docker Hub. It pulls `pgvector/pgvector:pg17` when you
  choose the built-in database, unless this machine has it already. To take it from your own registry, set
  `OPS_BASE_IMAGE_PREFIX` in the shell for the first run and in `ops-ai.env` after it. Backup and restore pull `alpine`,
  and against your own database they also pull `postgres:17-alpine`. Those two follow neither setting, so on a machine
  that cannot reach Docker Hub you cannot back up through the script.
- The script upgrades one install at a time and does not manage a standby. A second machine with the same install is a
  standby you restore a backup onto ([Back up and restore](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/backup-and-restore.md)).

### Other ways to install

| Way | Use it when |
|---|---|
| [Docker Compose by hand](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/compose.md) | You run each step yourself on one machine. The DBA's scripts are in [Database](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/database.md) |
| [Kubernetes](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/kubernetes.md) | Your platform team runs a cluster |
| [Release package](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/release-package.md) | The machines have no internet access |

### The command line on its own

To script Ops AI from a machine that does not run it, install only the `opsai` command. This works behind a company package mirror and with no network. See [Install the command line](https://github.com/chanl-ai/ops-ai/blob/main/docs/guide/install-cli.md).

## Day-to-day running

If you run an Ops AI install, this page covers the routine work: checking that it is healthy, moving it to a new
release without losing work, recovering it after a mistake and changing a key without locking everyone out. Health
checks, upgrades and backups each have their own page. Each one gives the install script's commands first, then the
Compose and Kubernetes commands for installs made by hand.

### Check the install

Run the status command on the machine where you installed:

```bash
./install.sh status
```

It prints the version, the image source, the database and the model, and the state of each container. It then runs the
install check, which tests health through the published port, the sign-in page, a sign-in as the first admin and one
read from every service.

If you installed by hand, check the same things yourself. In the table, `$C` is your Compose command, for example
`docker compose -p ops-ai -f deploy/compose/app.yaml --env-file ops-ai.env`.

| Check | Compose | Kubernetes | Healthy |
|---|---|---|---|
| Every container | `$C ps` | `kubectl -n ops-ai get pods` | Each service is healthy or ready, and the schema job exited 0 |
| The entry point | `curl -fsS https://<your host>/api/platform/v1/health` | The same | `{"status":"ok"}` |
| Sign-in | Open your address and sign in | The same | The console opens |

When a container is unhealthy, this table says where to look first:

| Container | What unhealthy means |
|---|---|
| agents | The database is unreachable, or no model is connected. It answers 503 until one is |
| tools | The policy engine does not serve the gateway's own policy, and the service answers 503 `policy_drift` |
| worker | The database is unreachable |
| Any other service | The process is down |
| proxy | It cannot reach the platform service |

### Read the logs

| Task | Script | Compose | Kubernetes |
|---|---|---|---|
| One service | `./install.sh logs agents` | `$C logs -f agents` | `kubectl -n ops-ai logs deploy/agents -f` |
| Every service | `./install.sh logs` | `$C logs --since 1h` | `kubectl -n ops-ai logs deploy/<service> --since 1h` |
| The schema job | `./install.sh logs migrate` | `$C logs migrate` | `kubectl -n ops-ai logs job/migrate` |

Each line is one JSON object. It holds the time, level, event and service, plus the request, tenant and team ids, and
secret values are masked before the line is written.

### What to watch

Metrics are not built yet, so you read these signals from the console and the database. Check them on a schedule, or
when someone reports that work is slow.

| Signal | Why it matters | Healthy |
|---|---|---|
| The work queue | Runs that wait to be claimed mean the workers are busy or down | Claimed within a second or two |
| Crashed and recovered runs | Each crash runs a step and its model calls again | Rare, and each followed by a recovery |
| Tool calls left running | The gateway stopped in the middle of a write, so the effect on your system is unknown | None. Each one needs a person to check the system it called |
| Overdue human tasks | People are not keeping up with the queue | Within the deadlines your workflows set |
| Model spend against budgets | A key that has reached its cap stops new work | Below each key's cap |
| Database size and write load | Saved run state grows with open work | Steady, with vacuum running on a schedule |
| Sign-in refusals (429 `signin_locked`) | Several people refused at once from one network means the address limit counts a shared address, or your load balancer is missing from `OPS_FORMS_TRUSTED_PROXIES` ([Sign-in behind a load balancer](https://github.com/chanl-ai/ops-ai/blob/main/docs/security/identity-and-sign-in.md#sign-in-behind-a-load-balancer)) | A few, each for one email |
| Refused renewals (audit `auth.refresh_refused`, 429 `refresh_locked`) | A renewal sent a secret that matches nothing its live session holds: a guess under a session id, or a browser tab left holding an old token. They fail alone and never end the session; at most five are audited per session in 15 minutes, then the session answers 429 | Rare; a run of them under one session names a person aiming at it |
| Clock | Leases and timers use the database's clock | Hosts within a few seconds of it |

### Add capacity

| Part | How it scales |
|---|---|
| Workflow runs | Add worker processes. Each one runs 4 runs at once from the shared queue, and a run that waits for a person holds no worker |
| The APIs | Every service except files and knowledge is stateless, so you can run more replicas behind the proxy or a Service |
| Files and knowledge | One replica each, because their bytes are on a volume that only one replica writes |
| Crash recovery | A run's lease expires 15 seconds after its worker stops, and another worker continues from the last saved step |

### Upgrade with the script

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

### Upgrade by hand

<!-- site: steps -->
1. **Back up** the database and the stored files ([Back up and restore](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/backup-and-restore.md)).
2. **Upgrade the database.** Apply, as your DBA, the new release's `upgrade-roles.sql`, then `upgrade.sql` as the schema
   owner, then the new release's `grants.sql` ([Database](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/database.md#upgrade)).
3. **Start the new images.**

| Install | Command |
|---|---|
| Compose | Set `OPS_IMAGE_TAG` to the new version, then run `docker compose -p ops-ai -f deploy/compose/app.yaml --env-file ops-ai.env up -d`. In DBA mode, add `-f deploy/compose/dba.yaml`. Without a DBA, the schema job applies the upgrade before the services start |
| Kubernetes | Set the new tag in the overlay, then run `kubectl -n ops-ai delete job migrate` and `kubectl apply -k <overlay>`, because a finished Job cannot be changed |

#### New keys in a release

A release can need a key that your settings file does not have yet. The services refuse to start until it is set, and
the error names it. Generate a fresh set with `generate_keys.py` ([Compose](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/compose.md)), copy only the missing line
into the settings file, and keep every key you already have. Changing an existing key undoes what it signed.

| Key | Needed from | Used by |
|---|---|---|
| `OPS_SESSION_TOKEN_KEY` | The release that signs widget chats, step-ups and resume links on the agents service | The agents service and its worker |

On Fly staging, `apps.py secrets` and `apps.py one-secrets` add any missing key to the kept keys file themselves and
leave the existing keys as they are.

#### Feature flags and a change of version

A service does not start on a flag name it does not know. `OPS_FLAGS` may therefore name only
[flags](https://github.com/chanl-ai/ops-ai/blob/main/docs/deploy/install.md#turn-on-a-feature-flag) that every running service has. This holds for every flag.

- **A new flag:** turn it on only after every service runs the new version.
- **Going back a version:** first take each flag that the earlier version does not have out of `OPS_FLAGS`, and apply
  the setting.
- **A release that removes a flag:** take the flag out of `OPS_FLAGS` before you upgrade to that release.

#### Upgrading to the agents v2 release

- **Model-call and budget history is deleted.** The upgrade drops `model_call_records`, `thread_budgets` and their
  side tables `model_call_records_unattributed` and `thread_budgets_unattributed` (agents migration
  `20261126_2300_drop_model_ledger`). Their rows are not copied. The model gateway (models-service) records model calls
  and budgets from this release on. Export those tables before you upgrade if you need the history; a downgrade makes
  them again, empty.
- **Agents v2 is the new default.** The agent page, the chat builder, agent specs and the test chat are on for every
  install, with no switch. The `agents_v2` flag in `OPS_FLAGS` covers one thing only: a workflow's agent step runs its
  agent's own loop, so a plan review pauses the step. Without the flag, workflow agent steps run as before.

### What to expect during an upgrade

- Every service checks the database's schema version when it starts and refuses a version it does not match, naming the
  upgrade that is missing. This stops you from running two releases side by side by mistake.
- Each step of `upgrade.sql` checks the version it starts from. If the database is somewhere else, it stops before it
  changes anything, so running the same SQL script twice is refused.
- Some steps move rows that the running release still writes, so stop the services before the database step and start
  only the new release after it. The step that rewrites stored skill step tools is the exception. It works through skill
  and agent versions one batch at a time, so you can leave the services running while it runs. If the earlier release
  saves a version after that step's last pass, Ops AI refuses to publish or attach that
  version until the person who built it marks the step's tool.

### Roll back

Migrations do not roll back on their own. You can restore the backup taken before the upgrade, or your DBA can run the
release's `downgrade.sql` where every step has one. Then start the previous images. If the script's own check fails after an
upgrade, the script does all of this for you. Restoring the backup drops anything that people did after the upgrade began.

### Back up and restore with the script

```bash
./install.sh backup
./install.sh restore backups/<file>.tar.gz
```

A backup is one archive in `./backups/`, readable only by its owner. It holds a dump of the database, the files and
knowledge volumes, and `ops-ai.env`. Use `--out DIR` to write it to another folder. A restore replays the archive in this order.

<!-- site: sequence caption="What ./install.sh restore does with a backup archive" -->
1. **Install script → Services**: Stops them
   - The script refuses a backup that was made with another secrets key.
2. **Install script → PostgreSQL**: Recreates the database from the dump
3. **Install script → Volumes**: Puts the files and knowledge volumes back
4. **Install script → Services**: Starts everything and runs the install check

In `dba` mode both commands need `--admin-url-file <file>`, because the services' own logins cannot dump the database
under its tenant policies.

> [!IMPORTANT]
> A backup holds `ops-ai.env` and its keys in clear text inside the archive, so keep it as safe as the database.
> `OPS_SECRETS_KEY` unlocks every stored credential, and without it a restored install cannot call your systems.

### Back up and restore by hand

Back up the database as the server admin, with your usual PostgreSQL tools or, on Azure, with automated backups and
point-in-time restore. A dump taken as the schema owner stops with a row-level security error, because the tenant
policies apply to the owner too.

```bash
docker run --rm -e PGPASSWORD=<admin password> -v "$PWD/backup:/backup" postgres:17 \
  pg_dump -Fc -f /backup/ops.dump "host=<host> port=5432 user=<admin> dbname=ops sslmode=require"
docker run --rm -v ops-ai_files-data:/data -v "$PWD/backup:/out" alpine tar czf /out/files-data.tgz -C /data .
docker run --rm -v ops-ai_kb-data:/data -v "$PWD/backup:/out" alpine tar czf /out/kb-data.tgz -C /data .
```

Keep a copy of the settings file, or at least `OPS_SECRETS_KEY`, with each backup.

To restore into a new database, stop the services and then run the commands below. The two `rm -rf` commands empty each
volume before restoring into it, so run them only against volumes that you mean to replace.

```bash
psql -v ON_ERROR_STOP=1 "host=<host> port=5432 user=<admin> dbname=postgres sslmode=require" \
  -c "CREATE DATABASE ops_restored OWNER ops_migrator"
docker run --rm -e PGPASSWORD=<admin password> -v "$PWD/backup:/backup" postgres:17 \
  pg_restore --exit-on-error -d "host=<host> port=5432 user=<admin> dbname=ops_restored sslmode=require" /backup/ops.dump
docker run --rm -v ops-ai_files-data:/data -v "$PWD/backup:/in" alpine sh -c "rm -rf /data/* && tar xzf /in/files-data.tgz -C /data"
docker run --rm -v ops-ai_kb-data:/data -v "$PWD/backup:/in" alpine sh -c "rm -rf /data/* && tar xzf /in/kb-data.tgz -C /data"
```

To finish, point each service's database setting in `ops-ai.env` at `ops_restored`, keep the same keys in the settings
file and start everything again. Then run `./install.sh status`, which runs the install check.

### What to back up where

| Install | Database | Files and knowledge bytes |
|---|---|---|
| Script or Compose | `pg_dump` as the server admin | The `files-data` and `kb-data` volumes |
| Kubernetes | `pg_dump` as the server admin | Volume snapshots of the files and kb claims |
| Files in S3 or Azure Blob | As above | The store's own versioning or replication |

### Rotate keys

Ops AI uses several keys, and each is changed in its own way. Two of them have consequences you should plan for before
you start: changing the sign-in token key signs people out, and changing the secrets key makes every stored credential
unreadable.

| Key | Steps |
|---|---|
| Approval key (`OPS_REVIEW_KEY`) | Set the new value for the tools service and restart it. Approvals that are waiting must be given again |
| Session-token key (`OPS_SESSION_TOKEN_KEY`) | Set the new value for the agents service and restart it and its worker. Open widget chats, step-ups and resume links are made again |
| A service's signing key | Give the service a new key and key id. Add its public key to every other service's trusted list beside the old one, restart the other services, then restart the service itself. Finally remove the old key id and restart the others again |
| Sign-in token key (`OPS_PLATFORM_SIGNING_KEY`) | Set a new key and key id and restart every service. People may need to sign in again |
| Secrets key (`OPS_SECRETS_KEY`) | Avoid changing it for now. Changing it makes every stored credential unreadable, so each one must be entered again, and a rotation that re-encrypts them is planned |
| A provider's model key | A Security admin replaces it in the credential store. No restart is needed |
| Database passwords | Change each login's password, update that service's setting and restart the service |

### Remove an install

Take a backup first if you may want the data. `./install.sh uninstall` asks for confirmation and removes the
containers. It then asks a second time before it deletes the data, and it keeps `ops-ai.env` in either case. If you
installed by hand, `docker compose ... down` keeps the volumes and `down -v` deletes them. On Kubernetes,
`kubectl delete -k <overlay>` removes the volume claims too.

### Limits

- An upgrade across two releases that change the schema has not run yet, because 1.0.0 is the first release.
- Metrics are planned. Health checks and logs are built.
- Ops AI schedules no backups. Run the backup from your scheduler, or use your database's own backups.
