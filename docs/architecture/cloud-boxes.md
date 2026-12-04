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
| `make box-usecases NAME= [BRANCH=develop] [UC=] [LAYER=] [OWNER=]` | Moves a separate worktree (`~/uc`; the box's own checkout is untouched) to the branch's tip, installs, runs `make usecase-test`, and copies `.logs/usecases` back to `.logs/usecases/box-<name>-<time>/`. It does not rebuild the box's console; each use case starts its own stack. |

## One driver per box

Two agents driving one box at once move its checkout and stack under each other. `box-up`, `box-reset`, `box-base`, `box-branch`, `box-usecases`, `box-sleep` and `box-stop` therefore take the box's lock for `OWNER=` before they change anything, renew it every 5 minutes while they run, and give it back when they end (`box-sleep` and `box-stop` give it back before waiting for the box to go cold). Without `OWNER=` the owner is `<user>@<checkout folder>`, printed on the first line. The lock is `~/box/lock` inside the box, holding the owner, the time by the box's clock and whether it is one run's or a hold (`scripts/box-lock.sh`, piped in the way `box-setup.sh` is; every change happens under a mutex, so two takers of a stale lock cannot both win). A run lock that is still fresh is refused to everyone, the same owner included, since agents sharing a checkout share the default owner; a run killed before it gave the lock back leaves it for 45 minutes, or until `make box-unlock` by its owner. A `make box-lock` hold covers its owner's runs. `box-base` clears the lock before it saves the checkpoint, and `box-branch` writes its own lock after the restore, so a base never brings a lock back.

The box is scarce, so a run for a branch other than develop starts only after `scripts/box_gate.py` finds a local green for the branch tip's exact sha (`make local-verify` records it) and `scripts/box-lock.sh` (`VERB=runs`) counts the run: a pull request gets 2 counted runs (`box-usecases`; `box-branch` is gated but not counted), and a third needs a comment `box-runs: 3` on the branch's card. The counts are files in `~/box/runs/` inside the box, one line per run.

| Command | What it does |
|---|---|
| `make box-lock NAME= [OWNER=]` | Holds the box across several runs. Another owner is refused with who holds it and for how long; a lock older than 45 minutes is stale and is taken over with a line saying so. Taking it again refreshes the time. While you hold it, the driving commands keep it yours instead of giving it back |
| `make box-unlock NAME= [OWNER=]` | Gives it back; only the owner that holds it can |
| `make box-lock-status NAME=` | Who holds it and for how long, or free |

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
