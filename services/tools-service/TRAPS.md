# Known traps: services/tools-service

- A plugin tool refused before anything is sent => name the refusal's side `ours` (`upstream` is the other system's), or give it a code in `REFUSED_BEFORE_SENDING` (`ops_engine/journal.py`); with neither, a `PLUGIN_FAILED`, `UPSTREAM_UNREACHABLE` or unknown code is read as may-have-run, and a Redrive never resends it
- A new caller of the gateway => register its service in the gateway policy, or every call ends "caller identity is not registered"
- A team key's tool call => audit it as the team, not as a person
- A new discovery reply field => update the import presets test, which checks a discovery against `DiscoveryResult` and `DiscoveredOperation`; no reply pin covers a discovery
- A People read => name its team and a typed result, and give it a budgets row
- A new `GET` route => add its row to `budgets.toml`, and open no second transaction in its session check; `tests/test_statement_budget.py` fails any route without a row
- A fake agents-service in a test => answer ids in the shape Reviews issues (`TMP-<n>` for a tool module), or a prefix read of seed ids passes against the fake and reopens live reviews
- Code that drops a module's baseline => drop it only when `_runs_as_published` holds (every field of every operation, minor ones too), or a staged header or timeout reaches calls with no publish
- A major part of an operation that `REVIEWED` does not list (a code tool's new secret or binding) => compare it with the published copy in `_differs_from_published`, or a minor edit saved after Security returns the version publishes it with no review
- A store change (tables, repositories, migrations, queries) in a pull request => no pull request runs `store-mssql` without the `ci:full` label or `[ci full]` in its title, so SQL Server first fails on the develop push; `make ci-local` runs it when a file under a service's `store/` or a `migrations/` folder changed, with the test files `scripts/mssql-store-tests.json` names; for a query or a test outside those run `deploy/database/mssql_remote.sh test services/tools-service -q <tests>` before the push
- A reset box's sample team ends in 422 "is not a tool this team may use" => read `~/box/sample-team.log` from the top: the first `FAIL bank module ... ConnectError` is the cause, the fake bank's 30-day certificate in `.run/fake-bank` expired and tools-service refuses it as the CA. `fake_bank` replaces only a missing or expired certificate, because tools-service reads the CA file once at boot; renewing with under 7 days left happens only through box setup, which restarts the stack with it (`renew_bank_certificate` in `scripts/box-setup.sh`; `test_fake_bank.py`, `test_box_restart.py`)
- A use case reading `GET /v1/tools/{name}` with a service token => mint it with `scopes=["tools:view"]`, or the read answers 403 and `data()` returns None
- A migration's revision id over 32 characters => the version table column refuses it at upgrade; keep ids short
