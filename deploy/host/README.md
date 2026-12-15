# Process host

`ops_host.py` runs in the foreground as a machine's main process and starts the processes a TOML file lists, in order.
`OPS_ENABLED_SERVICES` (`all` or names) picks which, so one image runs every service or one per machine. Each process
has its own env with `${VAR}` taken from the host's environment; an unset name stops the host before anything starts.
A process that exits restarts after a backoff; one that exits more than `max_restarts` times in the window stops the
host with exit 1. SIGTERM stops every process group. Standard library only.

A process that opens untrusted files takes three more keys: `user` (the account it runs as, with that account's group
and no supplementary groups; an account the image lacks counts as a failed start), `inherit` (the only names it takes
from the host's environment, `[]` for none; without it the process takes every name `[host] withhold` does not list)
and `check_timeout` (seconds `--check` waits for its `check` URL, 5 unless set). The converter is the one user:
`docs/deploy/converter.md`.

Tests: `uv run pytest deploy/host/tests`. Config in use: `deploy/fly/processes.toml`; runbook `docs/deploy/fly-staging.md`.

## Working here

| Task | Command |
|---|---|
| Tests | `uv run pytest -q deploy/host/tests`; `make verify` and CI do not run them, so run them after any change here |
| Check a machine's processes | `python3 deploy/host/ops_host.py --check <config.toml>` (`make stg-health` runs it on staging) |

`ops_host.py` takes the config path as its argument and has no `--help`. Folder rules: `../CLAUDE.md`.
