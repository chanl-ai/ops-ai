# SDKs: working rules

Status: current.

This folder holds the two client libraries for the platform's public API and the generator that keeps them in step
with the services: `python/` (the `ops-ai` package, import `ops_ai`, with the `opsai` command line) and `typescript/`
(`@chanl-ai/ops-ai`). They sit between the services and the console and CLI in the onion
([Onion order](../CLAUDE.md#onion-order)): a route lands in a service first, then here, then in a screen or command.
Guides for users of the SDKs: [docs/sdk/python.md](../docs/sdk/python.md), [docs/sdk/typescript.md](../docs/sdk/typescript.md).

## Two layers

| Layer | Python | TypeScript | Written by |
|---|---|---|---|
| Generated: one method per public operation, request and response types | `python/src/ops_ai/_generated/<service>/` | `typescript/src/generated/<service>.ts`, `<service>-operations.ts` | `generate.py` from each `services/<x>/openapi.json`; never edited by hand |
| Hand-written: the client, nouns (`runs`, `tasks`, `agents`, `workflows` and the rest), waits, streams, errors | `python/src/ops_ai/_client.py`, `_agents.py`, `_workflows.py`, `_words.py`, `errors.py` | `typescript/src/client.ts`, `agents.ts`, `workflows.ts`, `words.ts`, `errors.ts` | people |
| Command line `opsai` ([its rules](#the-command-line)) | `python/src/ops_ai/cli.py`, `_cli/` | none | people; each verb calls the client's methods, never the API directly |

Only operations a service marks `x-ops-public: sdk` or `both` are generated, and the auth headers every route declares
are dropped because the client sends them on each call (`generate.py`, docstring; the marker is described in
[docs/architecture/api.md](../docs/architecture/api.md)). Any public operation without a hand-written method is still
reachable as `ops.raw.<service>.<operation>(...)`, which is how the console's screens on the SDK call it
(`apps/console/src/lib/api/ops-sdk.ts`).

## Commands

Run from the repo root.

| Task | Command |
|---|---|
| After a route or DTO change: every service's `openapi.json`, then both SDKs | `make openapi` |
| Regenerate only the SDKs from the committed documents | `make sdk` |
| Generated layer matches the documents (no stack, seconds) | `uv run python sdk/generate.py --check` |
| Python tests | `uv run --isolated --quiet --with pytest --with-editable sdk/python pytest -q sdk/python/tests` |
| TypeScript build and tests (rewrites the TypeScript `dist` folder, which the console type-checks against) | `pnpm --filter @chanl-ai/ops-ai test` |
| All three, as `make verify` runs them | `make sdk-verify` (`SDK_REF=HEAD` reads the documents as committed) |
| `ops-ai` and the plugin library built, installed and used outside the repository | `make sdk-install-check` (`PYTHONS='3.11 3.12 3.13'` demands each; without it, those on this machine) |
| The packages installed in an empty folder, then the examples on the live stack | `make sdk-check` (`SDK_LIVE=0` skips the stack part) |
| One call as a seeded person on the stack | `make sdk-call CALL='ops.raw.platform.me_get()' AS=builder` ([Calling the API as a person](../CLAUDE.md#calling-the-api-as-a-person)) |
| The command line from this checkout | `uv run opsai --help` |

`sdk/python` is a member of the root uv workspace, so `uv run opsai --help` from the root runs the command line on
this checkout. Its tests run in an isolated environment (`--isolated --with-editable sdk/python`) so they see only
what the package itself declares, as an outside developer's install would.

## Known traps

- `make openapi` or `make sdk` in a fresh worktree fails with pnpm exit 254 and deletes the generated files => run `pnpm install --frozen-lockfile` at the root, then rerun; the generated layer comes back as committed.
- The console's pre-commit `pnpm verify` reports `Property 'body' does not exist on type '{}'` after a merge => the workspace links are stale; run `pnpm install --frozen-lockfile` and commit again.
- A doc sample builds `OpsAI()`, `OpsAI(profile=...)` or `new OpsAI({ profile })` and the docs check fails => the client takes only the credential it is given; pass `api_key=` (`apiKey`) or use `OpsAI.from_login(name)` (`OpsAI.fromLogin(name)`).
- A CLI use case step reads `.invites` after `opsai people invite` and fails => without `--send` the command prints `wouldSend` and creates nothing; add `--send`, and read `token` (the console builds the link).

## Rules

| Rule | Detail |
|---|---|
| The documents are the source | A method is missing or wrong because the service's route or its `x-ops-public` marker is; fix the service and run `make openapi`, never the generated files |
| Both languages move together | The hand-written nouns match one for one (`python/src/ops_ai/_words.py` and `typescript/src/words.ts` define the same classes); a noun or verb added to one is added to the other in the same change. The CLI is Python only |
| No stack in unit tests | `python/tests` and `typescript/test` run without services; the live examples (`python/examples/seed_team.py`, `typescript/examples/run-and-decide.mjs`) run only under `make sdk-check` |
| Publishing | `.github/workflows/sdk-publish.yml` runs on a `vX.Y.Z` tag or by hand, never on a branch push; it builds and dry-runs both packages and publishes only when the repository variable it names is set |

Use cases drive these packages through their `sdk` and `cli` layers: `make usecase-test UC=<id> LAYER=sdk` (or
`LAYER=cli`); `make usecase-list` shows each use case's layers ([registry](../docs/usecases/README.md)).

Changes here are `feat(sdk)` or `fix(sdk)` commits; they need no What's new entry unless they also change `apps/` or
`services/` ([Commits](../CLAUDE.md#commits)).

## The command line

`opsai` is a thin peer of the console (`UI7`). What each area and verb does for a person is in
[its reference](../docs/reference/cli.md).

| Rule | What the code does |
|---|---|
| One function per area | A `main(argv)` in `python/src/ops_ai/_cli/` and one row in `AREAS` (`python/src/ops_ai/cli.py`) with its line of help. Small areas share a module; `plugin` is forwarded to the plugin kit |
| Built from the shared parts | `parser`, `client`, `emit`, `table`, `payload` and `refuse` from `_cli/common.py`. A verb calls the client's methods or `ops.raw`; a list walks every page, through the client's `list` or `every_page`; `chat threads`, `chat agents`, `tools calls` and `files watch events` print one page |
| Shared options come with `parser` | An area declares none of them itself. `python/tests/test_cli_shared_options.py` fails for an area missing from its table; `login`, `logout`, `plugin` and `test-data` are left out there |
| `emit` or `table` prints | They give text for a person and the whole answer for `--json`. A refusal goes to standard error through `refuse` |
| Exit statuses are one table | `EXIT_CODES` in `python/src/ops_ai/errors.py`, 2 to 6 by kind; 2 is also a usage or set-up problem. 1 is the command's own: a value it rejects, a spec that fails `agents validate`, a chat turn that ends in an error |
| What waits for a flag | A live run (`--live`); a real tool call (`tools run --real`, a mock without it); sending an invite (`--send`); `models test`, `risk projects delete`, `test-data clean` and replacing an edited copy with `resources update` (`--confirm`). `secrets delete` and `kb delete` act at once |
| Secrets stay out of the output | A secret's value comes from `--value` or standard input and is never printed. The password that confirms an approval is asked for when the API wants it, or read with `--password-stdin`; it is never an argument or a variable |
| `--as` is for a local stack | It signs in a seeded person and refuses any other host |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [console, SDKs and CLI](../docs/architecture/standards/console-and-sdk.md) (`UI1` to `UI7`), [API contracts and models](../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`). The index of every rule is
[engineering standards](../docs/architecture/engineering-standards.md); a review cites the rule id.
