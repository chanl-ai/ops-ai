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
- `OPS_USECASE_CHROME_URL=http://127.0.0.1:9222` makes the harness's `chromium.launch()` connect to a Chrome that is
  already running at that DevTools address instead of starting one; closing the browser leaves that Chrome running
  and its open tabs as they were. Use a Chrome nobody is working in, one run at a time: an attached run closes alert
  and confirm boxes in every tab. Scripts launch only through the harness's `chromium`, never Playwright's own, and a
  failing script prints `ownPage(browser)`, never the browser's first tab. The stories in `packages/usecase-bdd`
  start their own browser and do not read the variable.

Called by `scripts/usecase.mjs` and every `docs/usecases/*/scripts/*.mjs` script.

## Run and test

| Task | Command |
|---|---|
| Type-check and the runner's own tests (about 25 s) | `make usecase-runner-test`, or `pnpm --filter @ops-ai/usecase-runner verify` |
| Tests only, from this folder | `pnpm test` |
| Types only, from this folder | `pnpm typecheck` |
| Run a use case through the runner | `make usecase-test UC=uc-021 LAYER=api` |
| Registry, one entry, coverage | `make usecase-list`, `make usecase-show UC=<id>`, `make usecase-coverage SERVICE=<service>` |

A change here is skipped by `scripts/verify-changed.sh` (`packages/usecase-runner/*` is matched and ignored), so run
`make usecase-runner-test` yourself before committing.

## Reference docs

- [docs/packages/usecase-runner/overview.md](../../docs/packages/usecase-runner/overview.md): modules, verdict and exit codes.
- [docs/usecases/README.md](../../docs/usecases/README.md): the registry and the rules every use case follows

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [tests](../../docs/architecture/standards/testing.md) (`TS1` to `TS8`), [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY9`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
