# Known traps: packages/ops_store

- A lease test that waits on real time against a short ttl => build the lease on the suite's `LeaseClock` (`make(clock)`) and lapse it with `clock.advance`; a loaded CI runner can take longer than the ttl between two acquires, so a live lease reads as lapsed
- A migration creates a role with its own `DO $$ BEGIN CREATE ROLE ...; EXCEPTION WHEN duplicate_object ... END $$` and two databases migrate at once, so the second dies on `pg_authid_rolname_index` (a unique violation, not `duplicate_object`) => create every role with `role_ddl` in `schema.py`, which catches both; a role or a database is server-wide, so its create must tolerate a concurrent create
- A migration that adds a tenant-scoped table => create its row policy after the table and drop it before the table on downgrade; the policy names the table, so neither order works the other way round, and `make db-ddl-golden` (reviewed) records it
- A local variable spelled like a `TEAM_OWNED` table name (`cases`) => rename it (`case_count`); `tests/test_team_reads.py` scans source by name, so do not touch the test
- A read of a team-owned table in a helper => name the caller's team in the statement the isolation scans see, and pass no empty team list
- A boolean compared with `.is_(True)` or `.is_(False)` => use `sa.true()` and `sa.false()`; SQL Server refuses `IS 1`
- A list keyed on `(tenant_id, id)` => pick the ids under the caller's tenant, or another tenant's row of that id comes back
- A migration number another branch also took => renumber it, regenerate the golden DDL and run `scripts/check_migration_heads.py` after every develop merge
- A migration with a data-only downgrade => state it as such; `check_downgrades` refuses an empty one
- A new table with a `team_id` that is not an access filter (a ledger kept for usage) => list it with its reason in both `tests/test_team_reads.py` NOT_YET_MARKED and `scripts/tests/test_team_boundary.py` ALLOWED_TABLES; marking it TEAM_OWNED also switches its row policy to team
- A system user that reads a table => grant the table in `SYSTEM_USERS` of `deploy/database/mssql.py`, and name the user in its SQL Server team functions
- A system transaction on SQL Server => revert inside it; reverting after the commit counts two transactions
- A store change (tables, repositories, migrations, queries) in a pull request => no pull request runs `store-mssql` without the `ci:full` label or `[ci full]` in its title, so SQL Server first fails on the develop push; `make ci-local` runs it when a file of this package, a service's `store/`, a `migrations/` folder or `deploy/database/` changed, with the test files `scripts/mssql-store-tests.json` names; for a query or a test outside those (`packages/ops_engine` is one) run `deploy/database/mssql_remote.sh test <member> -q <tests>` before the push
- A claim filter that leaves rows out (the `lapses` limit in `jobs.py`) => end every row it leaves out in `_fail_lapsed`, queued as well as lapsed-claimed; a row requeued at the limit (snooze, give_back) is otherwise never claimed or failed
