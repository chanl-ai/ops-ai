# Known traps: deploy/database

- A migration that adds a tenant-scoped table => create its row policy after the table and drop it before the table on downgrade; the policy names the table, so neither order works the other way round, and `make db-ddl-golden` (reviewed) records it
- A model or migration change => run `make db-ddl-golden`, review the diff, and run `uv run pytest -q deploy/database/tests`; the golden files fail on a revision SQL Server cannot render
- A migration with batched fills or backfills => `upgrade.sql` runs them as the migrator, outside one wrapping transaction; prove it with `make db-scripts-proof FROM=<last tag>`
- A new system user or a table it reads => add both to `SYSTEM_USERS`, which renders the grants
- A store change tested only with `make ci-local` => it skips `store-mssql`; use `deploy/database/mssql_remote.sh up`, then `test <member> -q <tests>`, and never `down` or `sweep` on the shared server
