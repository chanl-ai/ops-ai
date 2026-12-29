# Known traps: sdk

- `make openapi` or `make sdk` in a fresh worktree fails with pnpm exit 254 and deletes the generated files => run `pnpm install --frozen-lockfile` at the root, then rerun; the generated layer comes back as committed.
- The console's pre-commit `pnpm verify` reports `Property 'body' does not exist on type '{}'` after a merge => the workspace links are stale; run `pnpm install --frozen-lockfile` and commit again.
- A doc sample builds `OpsAI()`, `OpsAI(profile=...)` or `new OpsAI({ profile })` and the docs check fails => the client takes only the credential it is given; pass `api_key=` (`apiKey`) or use `OpsAI.from_login(name)` (`OpsAI.fromLogin(name)`).
- A CLI use case step reads `.invites` after `opsai people invite` and fails => without `--send` the command prints `wouldSend` and creates nothing; add `--send`, and read `token` (the console builds the link).
