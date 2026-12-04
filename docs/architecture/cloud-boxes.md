# Cloud boxes

A box is a Fly Sprite that holds its own checkout of the repository and runs the whole stack, so feature work and its preview never touch the shared staging app. A box has no Docker: PostgreSQL, OPA, Mailpit and GreenMail run as programs the box keeps running (`sprite-env services`), and the console and its services run as `make up` starts them on a laptop.

Status: pilot. The pool is two boxes, `ops-ai-box-1` and `ops-ai-try`; no box is created for a branch.

## Commands

| Command | What it does |
|---|---|
| `make box-up NAME=ops-ai-box-1 [BRANCH=]` | Creates the box if it is missing, else wakes it, then runs `scripts/box-setup.sh` inside it, which runs `make plugins-sync` so the box holds the plugins `deploy/plugins.json` pins. |
| `make box-url NAME=` | Prints the one-time link, `<address>/__box?key=<key>`. Opening it sets the `ops_box` cookie (HttpOnly, Secure, SameSite=Lax) and lands on the login page. Every request without the cookie gets 403. The demo sign-in stays, since the gate keeps strangers out. |
| `make box-status NAME=` | Awake (`running`, `warm`) or asleep (`cold`), the branch, and `make health`. A cold box is not woken to be asked. |
| `make box-check NAME=` | Headless, from the laptop, through the public address: no cookie gets 403, the link sets the cookie and lands on login, a demo sign-in stays on chat for 10 seconds, and `GET /api/platform/v1/teams` with the app's token answers 200. |
| `make box-sleep NAME=` | Closes sessions, leaves the stack running, and waits until the status is `cold`. Fly suspends an idle box with its processes intact, so the next wake is instant. |
| `make box-stop NAME=` | As `box-sleep`, after stopping the stack and the box's services. |
| `make box-reset NAME= [BRANCH=]` | Fresh main (or the branch) and the database back to the seeded state. |

## Any branch from a base checkpoint

`sprite checkpoint` is copy-on-write and belongs to one sprite; the CLI has no clone or fork across sprites. So each pooled box keeps its own base checkpoint, and a branch is brought up by restoring it.

| Command | What it does |
|---|---|
| `make box-base NAME=` | Resets the box onto develop (fresh database cluster, so no role keeps old grants), stops it, and saves a checkpoint commented `box-base <hash>`. The hash covers `pnpm-lock.yaml`, `uv.lock`, the pinned versions and the apt package list in `box-setup.sh`; while it matches, the command does nothing (`FORCE=1` rebuilds). The base holds the toolchain, side programs, PostgreSQL, ffmpeg, tesseract with English data (OCR), warm pnpm and uv caches, Chromium, the plugins repository and a built develop console. |
| `make box-branch NAME= BRANCH=` | Restores the base, then runs the same `scripts/box-setup.sh` for the branch: incremental install, console build, migrate, seed, start. Prints the address. |
| `make qa-batch [BOX=ops-ai-box-1] [PRS="12 14"] [DRY=1]` | One evidence run for every ready pull request. It waits while the box is busy (a lock in `qa-batch-box.sh`, running use cases, or the box checkout on another session's branch; `QA_BATCH_WAIT` seconds, default 7200), makes the local branches `qa-batch/<tag>/{develop,pr-N,evidence}` in the box's clone (never pushed), merges each head onto develop's tip (a conflicting pull request runs alone on its own head), runs every api-layer use case plus the ui ones the batched pull requests touch with `box-usecases`, and tells a quarantined or nightly red from a new one. A new red is run again on each candidate head (the pull requests touching its files first) and on develop. Each PASS gets `qa #N PASS @<head9> (qa batch on develop <base9>, <n> use cases)`; `DRY=1` prints the comments. The branches are deleted at the end and `.logs/qa-batch/<tag>.md` names the base, heads, use cases and verdicts. |
| `make box-usecases NAME= [BRANCH=develop] [UC=] [LAYER=]` | Moves a separate worktree (`~/uc`; the box's own checkout is untouched) to the branch's tip, installs, runs `make usecase-test`, and copies `.logs/usecases` back to `.logs/usecases/box-<name>-<time>/`. It does not rebuild the box's console; each use case starts its own stack. `BOX_LOCAL_BRANCH=1` takes the branch from the box's own clone instead of origin; a `UC=` holding spaces or colons (`"uc-12:api uc-30:ui"`) runs `scripts/ci_usecases.py run --no-gate` and leaves `.logs/usecases/qa-batch.json`. |

Measured on `ops-ai-box-1` (8 cores), 2026-11-28:

| Run | Time |
|---|---|
| `box-base` (develop, from an old box) | 236 s |
| `box-reset` develop on the warm box (the old path, includes a new cluster) | 258 s |
| `box-branch BRANCH=develop` (restore 21 s, same commit as the base, console already built) | 151 s |
| `box-branch BRANCH=<open feature branch>` (restore 40 s, console built again for the new commit) | 373 s |

The base saves the install and the downloads; the console's production build for a commit that is not the base's is now the largest step (about 250 s) and the base does not shorten it. A restored box also reads its disk slowly the first time. A second box needs its own `make box-base`; there is no shared store for the toolchain yet.

Known: on develop's tip, `make up` in a box ends with `make health` failing on the relay loops (`DBAPIError`, role not found) although every service answers and the use cases pass. `box-setup.sh` waits 30 s, re-reads health, and carries on when every service row is ok.

## How it is wired

- The address is public because Fly's organization-only setting replaces the app's `Authorization` header on every call, which sent the console into a login loop. A gate Caddy (`~/box/Caddyfile`, written by `scripts/box-setup.sh`, port 8081, set with `--http-port`) admits only requests with the `ops_box` cookie. The key is made once at `box-up`, kept in `~/box/key` (mode 600) and printed only by `make box-url`. The gate forwards to Caddy (`deploy/fly/Caddyfile`, port 8082), which routes `/api/<service>/` to each service and everything else to the console. GreenMail holds the box's default port 8080.
- The console is started with `OPS_PUBLIC_ORIGIN`, so its calls go to `<address>/api/<service>` (`scripts/stack.sh`, `apps/console/next.config.ts`).
- `OPS_DATABASE_URL`, when given to `box-setup.sh`, replaces the box's own PostgreSQL; nothing else changes.
- The box runs on the fake model and holds no provider keys.

## Not done

- The builder does not run inside the box yet. It needs a Claude sign-in token and a GitHub token limited to this repository, which the owner provides.
- Memory use of the running stack is about 11 GB of the box's 16 GB; no screen-test run has been timed in a box.
