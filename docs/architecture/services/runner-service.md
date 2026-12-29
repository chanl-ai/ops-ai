# runner-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/runner-service/CLAUDE.md](../../../services/runner-service/CLAUDE.md); `CLAUDE.md` below is that file and `TRAPS.md` the one beside it.

## Owner

| What | Source |
|---|---|
| Runs a code tool's Python `main(input)` in a sandbox: CPython 3.12 on WASI under wasmtime, memory, time and call limits, no network, empty environment, no host waits | `CLAUDE.md:5-9`; `docs/architecture/service-map.md:26` |
| Stores nothing: no database, no migrations | `CLAUDE.md:11` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Caller | tools-service only, `POST /v1/runs` with a service token at `OPS_RUNNER_URL` | `CLAUDE.md:11-12` |
| Out | `ops.call(tool, args)` goes back to tools-service, decided as the original caller's call; `ops.secret(NAME)` is a handle, the value never enters | `CLAUDE.md:8-9`; `docs/architecture/service-map.md:26` |
| Outcome | Outcome and timings go on tools-service's call row | `CLAUDE.md:53` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| Each wall (no socket, no host files, memory, time, call limit) has a test that fails if it falls | `CLAUDE.md:51`; `tests/test_sandbox.py` |
| The sandbox holds no secret value and no grant; every reach outward is an `ops.call` decided by tools-service | `CLAUDE.md:52` |
| A run's directory and pipes are deleted when it ends | `CLAUDE.md:53` |
| The runtime is pinned by URL and SHA-256 settings, changed together (`fetch.py:45` refuses a mismatch) | `CLAUDE.md:54` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A call back to tools-service from a guest | Bound it by the run's deadline, not a fresh limit | `TRAPS.md:3` |
| A bounded stdin open or write | Count it against the same deadline | `TRAPS.md:4` |
| `make api` against this service | It cannot reach it; use a code tool or the tests | `TRAPS.md:5` |
| A `FuncType` shared across `Linker.define_func` calls | Build one per run | `TRAPS.md:6` |
| A guest writing to a preopened directory or stderr file | Keep `/app` read-only and the log in memory | `TRAPS.md:7` |
| A test run without the pinned build | `make wasm` first | `TRAPS.md:8` |
