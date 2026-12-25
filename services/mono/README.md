# One process

Status: current. For a small install or a development machine, not for scaling.

`python -m ops_mono <folder>` runs the eight Python services and the workflow worker as one process. The libraries
load once and one event loop serves every port, so the whole app needs less than half the memory of nine processes
(measured on one machine: 632 MB idle against 1469 MB). The console, OPA and PostgreSQL stay processes of their own.

Each service keeps its own port, settings, keys and database login. `<folder>/<name>.env` holds the values that
service's own process would be started with; `make up MONO=1` writes them and starts the process, and `make restart`,
`make health`, `make logs` and `make down` follow the mode the stack was started in.

A service that cannot start ends the process, and the exit message names it. Slow synchronous work in one service
holds up the others; the process logs `loop_held` with where the loop was.

Guide: [CLAUDE.md](CLAUDE.md). The stack's modes: `docs/architecture/make.md`.
