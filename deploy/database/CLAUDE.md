# Database scripts: working rules

Status: current.

`deploy/database/` generates the schema as scripts a DBA reviews and applies: the baseline per service, the SQL Server
dialect (`mssql.py`), guarded upgrade and downgrade SQL between two refs, the reviewed golden DDL and the drift check.
It owns no table: models and migrations live with each service and `packages/ops_store`. Overview:
[README.md](README.md); runbook: [docs/deploy/database.md](../../docs/deploy/database.md); folder rules for the
rest of `deploy/`: [deploy/CLAUDE.md](../CLAUDE.md).

Known traps, read before the first edit: [TRAPS.md](TRAPS.md).

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [delivery, deploy and upgrade](../../docs/architecture/standards/delivery.md) (`DL1` to `DL9`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
