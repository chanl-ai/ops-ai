# usecase-runner: working rules

Status: current.

`@ops-ai/usecase-runner`, the one TypeScript package here. It runs the use cases in `docs/usecases/`: parses the
registry table, resolves a use case and layer to its script, runs it on ports and a database the run owns, and decides
PASS or FAIL from the script's output and exit code. It also holds the harness the Node (ui) scripts import:
Playwright's `chromium`, `check`, and `withUiStack`, which starts the services on the scripted model and a console
build pointed at them. Package rules: [../CLAUDE.md](../CLAUDE.md); repo-wide rules:
[../../CLAUDE.md](../../CLAUDE.md#folder-guides). Module table and exit codes:
[docs/packages/usecase-runner/overview.md](../../docs/packages/usecase-runner/overview.md).

## Contract with callers

- A script passes only when it exits 0, prints no `FAIL <name>: <detail>` line and prints at least one `PASS <name>`
  line, so a script whose assertions never ran cannot pass. `HOUSE <name>` (the harness's own checks, its screenshot
  and clip checks too) is not a `PASS`; `SKIP <step>: <reason>`, from a page or a script, fails the run unless the use
  case's doc has a `Skippable layers` row naming the layer (`report.ts`, `skippableLayers`).
- The registry parser reads the table in `docs/usecases/README.md` by its header (Id, Service, Title, Layers, Status);
  an unknown layer, a duplicate or a malformed id stops the run with exit 2.
- Each run picks free ports and creates its own database (`isolation.ts`), dropped at the end; `OPS_USECASE_*` set by
  the caller pins one. Model keys are removed from a script's environment unless `APPROVED_REAL_CALLS=<n>` is set.
- A layer is available when its provider exists (`src/layers.ts:12`): `sdk` needs `sdk/python` or `sdk/typescript`,
  `cli` needs `scripts/sample_team.py`.
- A ui script fails when a page it opens reads data the console still answers from its mock beside real services:
  the console writes `[ops-ai sample data] <area> on <path>` (`apps/console/src/lib/api/sample-reads.ts`) and the
  harness's `chromium` turns it into a `FAIL`. A script that means to show sample data calls
  `expectSampleData('<path>')` first. Reads the app shell makes on every page (`on *`) are not a page's failure.
- Screenshots and logs go under `evidenceDir(...)`: `OPS_EVIDENCE_DIR`, else `.logs/usecases/`, which git ignores.
- UI scripts run headless Chromium against a production console build cached per source hash
  (`src/console-build.ts`); `OPS_USECASE_CONSOLE=dev` runs `next dev` instead.
- A ui run's files-service scans nothing; `OPS_USECASE_FILES_SCANNING=eicar` runs its test scanner on each upload, and a
  script reads which it is with `docs/usecases/lib/scan_mode.mjs`.
- `OPS_USECASE_CHROME_URL=http://127.0.0.1:9222` makes the harness's `chromium.launch()` connect to a Chrome that is
  already running at that DevTools address instead of starting one; closing the browser leaves that Chrome running
  and its open tabs as they were. Use a Chrome nobody is working in, one run at a time: an attached run closes alert
  and confirm boxes in every tab. Scripts launch only through the harness's `chromium`, never Playwright's own, and a
  failing script prints `ownPage(browser)`, never the browser's first tab. The stories in `packages/usecase-bdd`
  start their own browser and do not read the variable.
- `make usecase-watch UC=<id> LAYER=ui` runs one ui use case for a person watching from another machine: its own
  fresh stack listens on the standing stack's ports at this `OPS_PORT_OFFSET` (read from `make/env.mk`), in the
  Chrome at `OPS_USECASE_CHROME_URL` (default `http://127.0.0.1:<3022 + offset>`). It refuses before starting
  anything while those ports are held, a watched run is going or the Chrome does not answer. It names the process on
  each held port and prints `make down KEEP_DB=1` only for a stack `make up` started; it never stops anything itself
  (`src/watch.ts`). `KEEP=1` holds the stack, its database and the page after a pass or a failure, and prints the app
  link, the Chrome link and an `opsai` command line for that stack whose password is read from a file. It ends on
  Ctrl-C, a lost session or after 30 minutes: the script cleans up and exits without starting a next stack, the
  database drop starts at the stop, and the slot wrapper waits `USECASE_KEEP_GRACE_S` (40 s) for it. A run stopped
  through make reads `script exited 143` (a signal sent to the runner itself: 130 for Ctrl-C, 129 for a lost
  session); a run the limit ended says so and reads `script exited 124`, never a pass. A use case's identity
  provider has no standing port and takes a free one.

Called by `scripts/usecase.mjs` and every `docs/usecases/*/scripts/*.mjs` script.

## Run and test

| Task | Command |
|---|---|
| Type-check and the runner's own tests (about 25 s) | `make usecase-runner-test`, or `pnpm --filter @ops-ai/usecase-runner verify` |
| Tests only, from this folder | `pnpm test` |
| Types only, from this folder | `pnpm typecheck` |
| Run a use case through the runner | `make usecase-test UC=uc-021 LAYER=api` |
| Watch a ui use case on the standing ports | `make usecase-watch UC=uc-959 LAYER=ui [KEEP=1]` |
| Registry, one entry, coverage | `make usecase-list`, `make usecase-show UC=<id>`, `make usecase-coverage SERVICE=<service>` |

A change here is skipped by `scripts/verify-changed.sh` (`packages/usecase-runner/*` is matched and ignored), so run
`make usecase-runner-test` yourself before committing.

## Reference docs

- [docs/packages/usecase-runner/overview.md](../../docs/packages/usecase-runner/overview.md): modules, verdict and exit codes.
- [docs/usecases/README.md](../../docs/usecases/README.md): the registry and the rules every use case follows

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [tests](../../docs/architecture/standards/testing.md) (`TS1` to `TS8`), [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
