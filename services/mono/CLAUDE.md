# mono: working rules

Status: current.

`ops_mono` starts every Python service but the runner, and the workflow worker, in one process (`python -m ops_mono <folder>
[--worker-when <file>]`, which `make up MONO=1` runs). It owns no route, no table and no rule of its own: it reads each
service's `SERVICE` from that service's entry module and hands the list to the shared start
(`ops_service_kit.serve.main_all`). Shared service rules: [services/CLAUDE.md](../CLAUDE.md). Cross-folder rules:
[root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_mono/__main__.py` | The services by name, each one's environment file, the worker's go-ahead file, the loop watcher |
| `tests/test_mono.py` | One test per failure mode of the above |
| `tests/test_services.py` | What each service's entry declares to the shared start (keys, schema, seed, check), the runner's included |

## Rules

| Rule | Why |
|---|---|
| A service is named here and nowhere described: what it needs is in its own `SERVICE` | One start for every service, in either mode |
| Each service runs in its own scope (`ops_service_kit.serve.scope`): settings from `<folder>/<name>.env` over the process's environment, its own log name, background jobs and heartbeats | One shared environment would hand every service the same key and database login |
| Anything kept once per process in a package is kept once per scope (`ops_service_kit.settings.scope`, `per_scope`) | A cached setting or a registry would otherwise be the first service's for all |
| runner-service is never a member (`APART`); `members` refuses it by name and the stack starts it as its own process | It executes code a team wrote and holds no key and no database login; here its sandbox would share memory with every other service's |
| Every member starts at once; none waits for another's port to open | kb-service's seed waits for files-service |
| A service's environment file sets only what `Settings` reads: the `OPS_` values, a secrets folder (`OPS_SECRETS_DIR`) and a variable another setting names. A value a library reads from the process environment itself (a proxy, a certificate bundle, `TZ`, a model vendor's key) has no effect there: set it for the whole process | The file is read into the service's scope, never into `os.environ`, which every service shares |
| The files in `.run/mono/` hold keys and logins: mode 600 in a folder of mode 700, written at each start and removed when the process is stopped | They would otherwise outlive `make down` |
| A path a service reads from its own folder is written whole in its environment file (`scripts/stack.sh mono-env`) | One process has one working folder |
| Work that takes seconds runs before the loop (a `Service.check`) or in a thread | One loop serves every port; `loop_held` in the log names what held it |

## Run and test

| Task | Command |
|---|---|
| The stack in this mode | `make up MONO=1`, then `make health`, `make logs SVC=kb FOLLOW=0`, `make restart SVC=kb`, `make down` |
| Tests | `make test PKG=services/mono`; `make verify` and CI run them as `pool-mono`, and the commit gate type-checks the folder |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md),
[configuration](../../docs/architecture/standards/configuration.md),
[events and workers](../../docs/architecture/standards/events-and-workers.md) and
[errors, logging and observability](../../docs/architecture/standards/observability.md). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
