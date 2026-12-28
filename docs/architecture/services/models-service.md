# models-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/models-service/CLAUDE.md](../../../services/models-service/CLAUDE.md); `CLAUDE.md` below is that file and `TRAPS.md` the one beside it.

## Owner

| What | Source |
|---|---|
| The only way a model call leaves the platform: provider connections and keys, aliases and their immutable versions, model keys with budgets and rate limits, admission, and a metadata-only call log | `CLAUDE.md:5-9`; `docs/architecture/service-map.md:22` |
| Real or fake model is decided by the connection's base URL, which is data | `CLAUDE.md:11` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Callers | OpenAI-shaped `POST /v1/models/chat/completions` with a model key; no worker holds a provider credential | `CLAUDE.md:8-9` |
| Callers in | agents-service, kb-service, documents-service (key per identity); tools-service for the check before sending | `docs/architecture/service-map.md:59-60` |
| Refusals | In the platform error envelope, read by OpenAI clients as `error.code`; a provider failure is classified once in `providers.py:80` `PROVIDER_FAILURES` and never quotes the provider's body | `CLAUDE.md:67` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| One log row per authenticated completion, refusals included, with no prompt or completion text | `CLAUDE.md:64` |
| A billed call is charged once: row and every ledger in one transaction; a failed settle writes an `error`/`settle_failed` row under the same call id; when both fail the whole charge is logged for `ops_models.recovery` | `CLAUDE.md:65` |
| Order of checks: key status, expiry and budget, rate limit, alias, cleared sensitivity, image clearance, then the provider call | `CLAUDE.md:66` |
| An alias change is a new immutable version | `CLAUDE.md:68` |
| A provider type is a registry entry first; no route branches on a type | `CLAUDE.md:69` |
| Tests and use cases use the scripted provider or the fake OpenAI | `CLAUDE.md:71` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A billed call whose settle fails twice | Log the whole charge with a replay command | `TRAPS.md:3` |
| An alias write | Needs `settings.manage`; a viewer gets 403 `admin_only` | `TRAPS.md:5` |
| A new read of connections or aliases | Run in `self.tx()` with `providers.mine()` or `aliases.ours()`; an install-wide read lets one account reach another's | `TRAPS.md:7` |
| A migration that adds an index a later revision also adds | Guard create and drop with exists checks | `TRAPS.md:4` |
| A second account on one install | Connections and chat aliases are read install-wide today; make them per account first | `TRAPS.md:14` |
| A new `GET` route | Add its `budgets.toml` row | `TRAPS.md:6` |
