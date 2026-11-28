"""Development seed: a key per seeded agent and each service's own key. The scripted connection, the bank aliases and
`default` live in the install's shared scope, written at start-up (shared_default). Idempotent: rows that exist are
left alone, so a restart never resets a spent budget."""

from __future__ import annotations

from decimal import Decimal

from ops_store.database import Database

from .app import secret_hash
from .shared_default import install_connection
from .store import ModelKeys

# scripts/demo_model.py reads whether the install's model settings name a connection.
__all__ = ["install_connection", "seed"]

AGENTS = ("ag_fraud", "ag_dispute", "ag_branch")
# agents-service's own key: every turn it sends through models-service spends from it (OPS_MODELS_KEY).
RUNTIME_KEY = "agents:dev"
RUNTIME_SECRET = "mk_dev_agents"
# files-service's own key for extractions, on its own budget line so extraction spend shows apart.
EXTRACT_KEY = "files:extract"
EXTRACT_SECRET = "mk_dev_extract"
EXTRACT_TENANT_BUDGET = Decimal(10)
# tools-service's own key for checking writes against a team's sending policy, on its own budget line.
TOOLS_CHECK_KEY = "tools:check"
TOOLS_CHECK_SECRET = "mk_dev_tools_check"
# kb-service's own key for embeddings, likely questions and FAQ drafts, spent per tenant like extractions.
KB_KEY = "kb:index"
KB_SECRET = "mk_dev_kb"
KB_TENANT_BUDGET = Decimal(10)


def dev_secret(agent: str) -> str:
    """The seeded keys' secrets in development, so a local agents-service can be configured without reading a log."""
    return f"mk_dev_{agent}"


async def seed(db: Database, *, kb_daily_cap: float = 50.0) -> None:
    """The install's dev model keys and their per-tenant budgets. The models every dev account calls are the shared
    scope's (shared_default.write_shared_default); no account is given rows of its own."""
    await _keys(db, kb_daily_cap)


async def _keys(db: Database, kb_daily_cap: float) -> None:
    keys = ModelKeys(db)
    identities = [(f"agent:{a}", "agent", dev_secret(a)) for a in AGENTS] + [
        (RUNTIME_KEY, "purpose", RUNTIME_SECRET),
        (EXTRACT_KEY, "purpose", EXTRACT_SECRET),
        (TOOLS_CHECK_KEY, "purpose", TOOLS_CHECK_SECRET),
        (KB_KEY, "purpose", KB_SECRET),
    ]
    for key_id, kind, secret in identities:
        await keys.ensure(
            {
                "id": key_id,
                "kind": kind,
                "budget": Decimal(50),
                "spent": Decimal(0),
                "status": "active",
                "rate_limit_per_minute": 600,
                "secret_hash": secret_hash(secret),
            }
        )
    # files-service extracts for every tenant on one key; each tenant spends from its own share. Set on a key
    # seeded before the column existed, too.
    await keys.set_tenant_budget(EXTRACT_KEY, EXTRACT_TENANT_BUDGET)
    await keys.set_tenant_budget(KB_KEY, KB_TENANT_BUDGET)
    # The environment's daily ceiling on kb-service's model work.
    await keys.set_daily_cap(KB_KEY, Decimal(str(kb_daily_cap)))
