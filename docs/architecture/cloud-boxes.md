# Cloud boxes

A box is a Fly Sprite that holds its own checkout of the repository and runs the whole stack, so feature work and its preview never touch the shared staging app. A box has no Docker: PostgreSQL, OPA, Mailpit and GreenMail run as programs the box keeps running (`sprite-env services`), and the console and its services run as `make up` starts them on a laptop.

Status: pilot. The pool is two boxes, `ops-ai-box-1` and `ops-ai-try`; no box is created for a branch.

## Commands

| Command | What it does |
|---|---|
| `make box-up NAME=ops-ai-box-1 [BRANCH=] [OWNER=]` | Creates the box if it is missing, else wakes it, then runs `scripts/box-setup.sh` inside it, which runs `make plugins-sync` so the box holds the plugins `deploy/plugins.json` pins. |
| `make box-url NAME=` | Prints the one-time link, `<address>/__box?key=<key>`. Opening it sets the `ops_box` cookie (HttpOnly, Secure, SameSite=Lax) and lands on the login page. Every request without the cookie gets 403. The demo sign-in stays, since the gate keeps strangers out. |
| `make box-status NAME=` | Awake (`running`, `warm`) or asleep (`cold`), the branch, and `make health`. A cold box is not woken to be asked. |
| `make box-check NAME=` | Headless, from the laptop, through the public address: no cookie gets 403, the link sets the cookie and lands on login, a demo sign-in stays on chat for 10 seconds, and `GET /api/platform/v1/teams` with the app's token answers 200. |
| `make box-sleep NAME= [OWNER=]` | Closes sessions, leaves the stack running, and waits until the status is `cold`. Fly suspends an idle box with its processes intact, so the next wake is instant. |
| `make box-stop NAME= [OWNER=]` | As `box-sleep`, after stopping the stack and the box's services. |
| `make box-reset NAME= [BRANCH=] [OWNER=]` | Fresh main (or the branch) and the database back to the seeded state. |

## Any branch from a base checkpoint

`sprite checkpoint` is copy-on-write and belongs to one sprite; the CLI has no clone or fork across sprites. So each pooled box keeps its own base checkpoint, and a branch is brought up by restoring it.

| Command | What it does |
|---|---|
| `make box-base NAME= [OWNER=]` | Resets the box onto develop (fresh database cluster, so no role keeps old grants), stops it, and saves a checkpoint commented `box-base <hash>`. The hash covers `pnpm-lock.yaml`, `uv.lock`, the pinned versions and the apt package list in `box-setup.sh`; while it matches, the command does nothing (`FORCE=1` rebuilds). The base holds the toolchain, side programs, PostgreSQL, ffmpeg, tesseract with English data (OCR), warm pnpm and uv caches, Chromium, the plugins repository and a built develop console. |
| `make box-branch NAME= BRANCH= [OWNER=]` | Restores the base, then runs the same `scripts/box-setup.sh` for the branch: incremental install, console build, migrate, seed, start. Prints the address. |
| `make qa-batch [BOX=ops-ai-box-1] [PRS="12 14"] [DRY=1]` | One evidence run for every ready pull request. It waits while the box is busy (a lock in `qa-batch-box.sh`, running use cases, or the box checkout on another session's branch; `QA_BATCH_WAIT` seconds, default 7200), makes the local branches `qa-batch/<tag>/{develop,pr-N,evidence}` in the box's clone (never pushed), merges each head onto develop's tip (a conflicting pull request runs alone on its own head), runs every api-layer use case plus the ui ones the batched pull requests touch with `box-usecases`, and tells a quarantined or nightly red from a new one. A new red is run again on each candidate head (the pull requests touching its files first) and on develop. Each PASS gets `qa #N PASS @<head9> (qa batch on develop <base9>, ran <n> of <m> use cases)` (m picked, n run by the runner; a batch where n is 0 posts no PASS and marks each pull request UNCLEAR); `DRY=1` prints the comments. The branches are deleted at the end and `.logs/qa-batch/<tag>.md` names the base, heads, use cases and verdicts. A layer with no script (looked for as the runner does, in the folder of the row's own service, on develop or on a head the run holds) is listed as `skipped: no <layer> script` and not run; a row the runner itself skips counts as a skip only when develop has no script for the layer either, and one develop has and a head lost is that head's failure; a command that fails stops the batch with the last 40 lines of its output and a log of all of it in `.logs/qa-batch/<tag>/`. |
| `make box-usecases NAME= [BRANCH=develop] [UC=] [LAYER=] [OWNER=] [ATTACH=<run id>]` | Moves a separate worktree (`~/uc`; the box's own checkout is untouched) to the branch's tip, installs, runs `make usecase-test`, and copies `.logs/usecases` back to `.logs/usecases/box-<name>-<time>/`. It does not rebuild the box's console; each use case starts its own stack. `BOX_LOCAL_BRANCH=1` takes the branch from the box's own clone instead of origin; a `UC=` holding spaces or colons (`"uc-12:api uc-30:ui"`) runs `scripts/ci_usecases.py run --no-gate` and leaves `.logs/usecases/qa-batch.json`. The run starts detached on the box (`~/box/runs/<id>`: log, status, start time) and the laptop follows it with a short `sprite exec` every `BOX_RUN_POLL` seconds (5: a box with no command attached freezes after about 15 s, and a run moves only while one is attached), each cut at `BOX_RUN_EXEC` (30); a dropped poll is retried `BOX_RUN_TRIES` times (5) with a wait that doubles from `BOX_RUN_BACKOFF` (2). After `BOX_RUN_LIMIT` seconds (43200, twelve hours: 121 rows took 4 hours, so the 171 api rows alone take 5.7) the run is ended as failed and its last log lines printed, and a second run on a box with one running is refused with that run's id. Before it starts, a new run ends every process still working in `~/uc`, up to `BOX_STOP_UC_WAIT` seconds (6) after the TERM before a KILL (a use case cut at its limit ends only its `make`, so its runner and services would slow the new run); `ATTACH=` ends nothing. The id is printed first; `ATTACH=<id>` follows a run already started (no lock is taken) and fetches its folder again. A run's process is told from a reused pid by its command line, which names the run's folder. Each run copies `~/uc/.logs/usecases` into its own folder when it ends (`BOX_RUN_KEEP`), and the laptop's `.logs/usecases/box-<name>-<id>/.logs/usecases` is that copy, so an earlier id never returns the newest run's results; run folders therefore keep their screenshots and logs, and grow on the box until someone clears `~/box/runs`. |
| `make box-walk NAME= ROUTES="/work/tasks /tools" [AS=admin,member] [WIDTHS=1440,390] [OWNER=]` | Walks the routes with this checkout's `scripts/agents/ui_walk.mjs`, copied into the box's ignored `.logs`, against the box's own console on localhost, where dev sign-in works. The console calls the box's public address, which from inside the box is behind its gate, so the walk sends those calls to the box's local front door. Screenshots and the report come back to `.logs/agents/box-walk-<name>-<time>/`. It walks the box's running build, not a branch. |

## One driver per box

Two agents driving one box at once move its checkout and stack under each other. `box-up`, `box-reset`, `box-base`, `box-branch`, `box-usecases`, `box-walk`, `box-sleep` and `box-stop` therefore take the box's lock for `OWNER=` before they change anything, renew it every 5 minutes while they run, and give it back when they end (`box-sleep` and `box-stop` give it back before waiting for the box to go cold). Without `OWNER=` the owner is `<user>@<checkout folder>`, printed on the first line. The lock is `~/box/lock` inside the box, holding the owner, the time by the box's clock and whether it is one run's or a hold (`scripts/box-lock.sh`, piped in the way `box-setup.sh` is; every change happens under a mutex, so two takers of a stale lock cannot both win). A run lock that is still fresh is refused to everyone, the same owner included, since agents sharing a checkout share the default owner; a run killed before it gave the lock back leaves it for 45 minutes, or until `make box-unlock` by its owner. A `make box-lock` hold covers its owner's runs. `box-base` clears the lock before it saves the checkpoint, and `box-branch` writes its own lock after the restore, so a base never brings a lock back.

The box is scarce, so a run for a branch other than develop starts only after `scripts/box_gate.py` finds a local green for the branch tip's exact sha (`make local-verify` records it) and `scripts/box-lock.sh` (`VERB=runs`) counts the run: a pull request gets 2 counted runs (`box-usecases`; `box-branch` is gated but not counted), and a third needs a comment `box-runs: 3` on the branch's card. The counts are files in `~/box/runs/` inside the box, one line per run.

| Command | What it does |
|---|---|
| `make box-lock NAME= [OWNER=]` | Holds the box across several runs. Another owner is refused with who holds it and for how long; a lock older than 45 minutes is stale and is taken over with a line saying so. Taking it again refreshes the time. While you hold it, the driving commands keep it yours instead of giving it back |
| `make box-unlock NAME= [OWNER=]` | Gives it back; only the owner that holds it can |
| `make box-lock-status NAME=` | Who holds it and for how long, or free |
| `make box-secrets-token NAME=` | Gives the box its own read-only token for the secrets config (`SECRETS_PROJECT`/`SECRETS_CONFIG`, default `ops-ai/dev`), named after the box, in `~/box/secrets-token` (mode 600, sent on stdin, never printed), and writes `~/box/secrets-run`. Your environment names the manager, as `OPS_SECRETS_CMD` does for `make env-pull`: `OPS_BOX_TOKEN_CMD` mints the token, `OPS_BOX_TOKEN_REVOKE_CMD` revokes every token of that name, `OPS_BOX_SECRETS_RUN` is the runner's body, `OPS_BOX_SECRETS_INSTALL` optionally installs the manager's command line on the box (the templates are in `scripts/box-secrets-token.sh`). Nothing is minted for a box that does not answer; the box's older tokens are revoked before the mint, because a base-checkpoint restore drops the file but not the token; a new token the box could not store is revoked. `box-usecases` with `APPROVED_REAL_CALLS=<n>` then runs `make usecase-test` through `~/box/secrets-run`; any other run, and a box without it, runs as before, without the config in its env. Revoking the token cuts off only that box |

Measured on `ops-ai-box-1` (8 cores), 2026-11-28:

| Run | Time |
|---|---|
| `box-base` (develop, from an old box) | 236 s |
| `box-reset` develop on the warm box (the old path, includes a new cluster) | 258 s |
| `box-branch BRANCH=develop` (restore 21 s, same commit as the base, console already built) | 151 s |
| `box-branch BRANCH=<open feature branch>` (restore 40 s, console built again for the new commit) | 373 s |

The base saves the install and the downloads; the console's production build for a commit that is not the base's is now the largest step (about 250 s) and the base does not shorten it. A restored box also reads its disk slowly the first time. A second box needs its own `make box-base`; there is no shared store for the toolchain yet.

`box-usecases` and `box-walk` first start any side service sprite-env left "failed" after a sleep or restart (`scripts/box-services-resume.sh`, which walks the scripts `define_service` wrote to `~/box/svc`), so a woken box does not fail `make up` on a refused connection.

Known: on develop's tip, `make up` in a box ends with `make health` failing on the relay loops (`DBAPIError`, role not found) although every service answers and the use cases pass. `box-setup.sh` waits 30 s, re-reads health, and carries on when every service row is ok.

## How it is wired

- The address is public because Fly's organization-only setting replaces the app's `Authorization` header on every call, which sent the console into a login loop. A gate Caddy (`~/box/Caddyfile`, written by `scripts/box-setup.sh`, port 8081, set with `--http-port`) admits only requests with the `ops_box` cookie. The key is made once at `box-up`, kept in `~/box/key` (mode 600) and printed only by `make box-url`. The gate forwards to Caddy (`deploy/fly/Caddyfile`, port 8082), which routes `/api/<service>/` to each service and everything else to the console. GreenMail holds the box's default port 8080.
- The console is started with `OPS_PUBLIC_ORIGIN`, so its calls go to `<address>/api/<service>` (`scripts/stack.sh`, `apps/console/next.config.ts`).
- `OPS_DATABASE_URL`, when given to `box-setup.sh`, replaces the box's own PostgreSQL; nothing else changes.
- The box runs on the fake model and holds no provider keys; with `make box-secrets-token` a use-case run reads them through the box's own token, only when `APPROVED_REAL_CALLS` is given.

## Not done

- The builder does not run inside the box yet. It needs a Claude sign-in token and a GitHub token limited to this repository, which the owner provides.
- Memory use of the running stack is about 11 GB of the box's 16 GB; no screen-test run has been timed in a box.
