# One process

Status: current. For a small install or a development machine, not for scaling.

`python -m ops_mono <folder>` runs seven Python services and the workflow worker as one process. The libraries load
once and one event loop serves every port, so the whole app needs less than half the memory of nine processes
(measured on one machine, the runner's own process included: 687 MB idle and 719 MB at peak against 1469 MB and
1533 MB). The console, OPA and PostgreSQL stay processes of their own.

The code-tools runner is never one of the seven. It executes code a team wrote and holds no key and no database
login; inside this process its sandbox would share memory with every other service's keys and logins. It stays a
process of its own in this mode too (108 MB of the 687), and `ops_mono` refuses it by name.

Each service keeps its own port, settings, keys, key files (`OPS_SECRETS_DIR`) and database login.
`<folder>/<name>.env` holds the values that service's own process would be started with; `make up MONO=1` writes them
and starts the process, `make down` removes them, and `make restart`, `make health`, `make logs` and `make down`
follow the mode the stack was started in. Two limits: a value in a service's file that `Settings` does not read (no
`OPS_` prefix) does not reach a library that reads the process environment, and "its own database login" is proven
by a test of the settings each service reads, not by two logins on a real database.

A service that cannot start ends the process, and the exit message names it. Slow synchronous work in one service
holds up the others; the process logs `loop_held` with where the loop was.

Guide: [CLAUDE.md](CLAUDE.md). The stack's modes: `docs/architecture/make.md`.
