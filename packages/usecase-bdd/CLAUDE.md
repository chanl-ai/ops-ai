# usecase-bdd: working rules

Status: current. What it is and how to run it: [README.md](README.md) and
[docs/packages/usecase-bdd/overview.md](../../docs/packages/usecase-bdd/overview.md). Package rules: [../CLAUDE.md](../CLAUDE.md);
repo-wide rules: [../../CLAUDE.md](../../CLAUDE.md#folder-guides).

## Contract with callers

- `run.mjs` resolves the target before anything runs (`targets.mjs`); `abilities/target.ts` checks the same URL
  again for the kind it is given, so a direct `playwright test` cannot sign in to an unknown host.
- A story works only when its last Playwright result is `passed` (`results.mjs` `storiesFrom`); a run whose
  Playwright process exits with anything but 0 or 1 stops with exit 2.
- Passwords reach the Python bridge only in its environment (`bridge.mjs`); never add one to a command line, a log
  line or `result.json`.
- Every record a story makes is named with `world.t.prefix` and listed on the world (`runIds`, `workflowIds`,
  `fileIds`, `typeId`) or in `world.cleanups`; the clean-up removes and reads back each one.
- A Then line is agreed behaviour. Never edit a feature file to make a run pass; a pull request that removes or
  rewrites a Then line, a Then table row or an Examples row, or adds `@skip` or `@only`, needs an
  `Expected behaviour changed: <reason>` line (`scripts/check_then_changes.py`, run by the leak-scan workflow).
- Users files (`targets/<host>.json`) hold real addresses and are ignored by git; only `targets/_example.json` is kept.

## Run and test

| Task | Command |
|---|---|
| The runner's own tests (verdict, targets, bridge) | `pnpm --dir packages/usecase-bdd run test:runner` |
| Types | `pnpm --dir packages/usecase-bdd exec tsc --noEmit` |
| The Then check and its tests | `make uc-then-check`; `uv run pytest scripts/tests/test_check_then_changes.py` |
| The sanity set on the shared stack | `make uc UC=@sanity TARGET=local LAYER=all` |

## Engineering standards

The rules this code is held to: [tests](../../docs/architecture/standards/testing.md) (`TS1` to `TS8`),
[layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
