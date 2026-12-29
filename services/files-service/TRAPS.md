# Known traps: services/files-service

- A migration that makes SQL Server team functions => name the service's system user (`ops_files_system`) in them and in the grants
- A new table the watch check reads in the background => grant it to the system user in `deploy/database/mssql.py` (`SYSTEM_USERS`), or every asked check is refused
- A watch statement written in a helper => name the team where the isolation scans look (`team_visible` in the statement), or the scans go red
- A size or version skip => key it on size and version tag together; an edit at the same size is otherwise neither fetched nor reported
- A test that reads or writes `file_watches` => use a tenant connection; a bare connection sees nothing under row security
- A refusal raised from a flag computed in `who()` => `check_access_exceptions.py` fails it unless it is in the register; call `can()` where the file is known (`_owned` on `Who.person`)
- A route that lists or searches the team's files => declare `READS` (or `service_scope("view")`); a by-id read takes `team_reads=False` and leaves knowledge files to `_owned` (`can()` in `_owned` on `Who.person`)
- Upload dedupe joins a knowledge file and an attachment => the base's file answers a non-reader's upload, or an attachment closes to its sender once a base reuses it; `complete` keeps them apart (`make_available(claim=False)`)
- A new `GET` route => add its row to `budgets.toml`, and open no second transaction in its session check; `tests/test_statement_budget.py` fails any route without a row
- A store change (tables, repositories, migrations, queries) in a pull request => no pull request runs `store-mssql` without the `ci:full` label or `[ci full]` in its title, so SQL Server first fails on the develop push; `make ci-local` runs it when a file under a service's `store/` or a `migrations/` folder changed, with the test files `scripts/mssql-store-tests.json` names; for a query or a test outside those run `deploy/database/mssql_remote.sh test services/files-service -q <tests>` before the push
