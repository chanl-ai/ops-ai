# Reads two outside JSON documents, whose shapes are checked by what it keeps rather than by types.
# pyright: basic
"""Refresh the model catalog snapshot (catalog/models.json) from models.dev, with LiteLLM's price and context table
filling what models.dev leaves out. models-service reads only the committed snapshot and never the network, so a
release runs on the catalog it was cut with; run this, review the diff, commit it.

    uv run python scripts/sync_catalog.py            # fetch both sources
    uv run python scripts/sync_catalog.py --from DIR # read DIR/models-dev.json and DIR/litellm.json instead

Kept: each provider catalog/knobs.json lists, its chat models that call tools, not deprecated (STILL_SERVED aside),
with the facts models-service builds their knobs from (whether it takes a temperature, its reasoning options, its
output limit). No range or default is written here: those are catalog/knobs.json's, read by models-service."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

MODELS_DEV = "https://models.dev/api.json"
LITELLM = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
CATALOG = Path(__file__).resolve().parents[1] / "catalog"
# Where LiteLLM keys each provider's models, after the bare id.
LITELLM_PREFIX = {"google": "gemini/", "azure": "azure/", "anthropic": "", "openai": "", "amazon-bedrock": ""}
FETCH_TIMEOUT_S = 60
# Models models.dev marks deprecated that the providers still serve and a first-run key still lists, so choosing one as
# the chat model on first run is priced from the catalog (models.dev's list price) instead of refused.
STILL_SERVED = {
    # The gpt-5 family and o3 take no temperature: catalogued, a call that sets one is refused naming the model.
    "openai": frozenset(
        {"gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini", "gpt-5", "gpt-5-mini", "gpt-5-nano", "o3"}
    ),
    "anthropic": frozenset({"claude-sonnet-4-5"}),
}


def _litellm_row(table: dict[str, Any], provider: str, model_id: str) -> dict[str, Any]:
    for key in (model_id, f"{LITELLM_PREFIX.get(provider, '')}{model_id}"):
        if isinstance(found := table.get(key), dict):
            return found  # pyright: ignore[reportUnknownVariableType]
    return {}


def _option(option: dict[str, Any]) -> dict[str, Any]:
    """A models.dev reasoning option as the snapshot keeps it: its type, and its bounds or choices when it has them."""
    kept = {k: option[k] for k in ("type", "min", "max") if option.get(k) is not None}
    if option.get("values"):
        kept["values"] = [str(v) for v in option["values"]]
    return kept


def _embeddings(litellm: dict[str, Any], provider: str) -> dict[str, Any]:
    """The provider's embedding models LiteLLM prices, by bare id: kb-service's embedding alias is priced from these at
    start-up. A regional Azure row (`azure/eu/...`) is left out; the plain one prices the model."""
    prefix = LITELLM_PREFIX.get(provider, "")
    kept: dict[str, Any] = {}
    for key, row in sorted(litellm.items()):
        if not isinstance(row, dict) or row.get("mode") != "embedding" or row.get("litellm_provider") != provider:
            continue
        model_id = key.removeprefix(prefix) if prefix else key
        price = row.get("input_cost_per_token")
        if "/" in model_id or price is None:
            continue
        kept[model_id] = {
            "name": model_id,
            "inputPerMillion": round(price * 1_000_000, 6),
            **({"width": row["output_vector_size"]} if row.get("output_vector_size") else {}),
        }
    return kept


def snapshot(models_dev: dict[str, Any], litellm: dict[str, Any], knobs: dict[str, Any]) -> dict[str, Any]:
    providers: dict[str, Any] = {}
    for pid in knobs["providers"]:
        kept: dict[str, Any] = {}
        for model_id, m in sorted((models_dev.get(pid) or {}).get("models", {}).items()):
            row = _litellm_row(litellm, pid, model_id)
            tools = m.get("tool_call", row.get("supports_function_calling", False))
            text_out = "text" in (m.get("modalities") or {}).get("output", ["text"])
            retired = m.get("status") == "deprecated" and model_id not in STILL_SERVED.get(pid, frozenset())
            if not tools or not text_out or retired:
                continue
            limit = m.get("limit") or {}
            output = limit.get("output") or row.get("max_output_tokens")
            cost = m.get("cost") or {}
            input_price = cost.get("input")
            output_price = cost.get("output")
            if input_price is None and row.get("input_cost_per_token") is not None:
                input_price = round(row["input_cost_per_token"] * 1_000_000, 6)
            if output_price is None and row.get("output_cost_per_token") is not None:
                output_price = round(row["output_cost_per_token"] * 1_000_000, 6)
            kept[model_id] = {
                "name": m.get("name") or model_id,
                "context": limit.get("context") or row.get("max_input_tokens"),
                "output": output,
                "reasoning": bool(m.get("reasoning", row.get("supports_reasoning", False))),
                "toolCall": True,
                "images": "image" in (m.get("modalities") or {}).get("input", []),
                "inputPerMillion": input_price,
                "outputPerMillion": output_price,
                # The facts models-service builds this model's knobs from, with catalog/knobs.json.
                "temperature": bool(m.get("temperature")),
                "reasoningOptions": [_option(o) for o in m.get("reasoning_options") or [] if o.get("type")],
            }
        providers[pid] = kept
    return {
        "about": "Generated by scripts/sync_catalog.py from models.dev and LiteLLM; do not edit by hand.",
        "sources": {"modelsDev": MODELS_DEV, "litellm": LITELLM},
        "syncedAt": datetime.now(UTC).date().isoformat(),
        "providers": providers,
        "embeddings": {pid: _embeddings(litellm, pid) for pid in knobs["providers"]},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh catalog/models.json from models.dev and LiteLLM.")
    parser.add_argument("--from", dest="source", type=Path, help="read models-dev.json and litellm.json from here")
    args = parser.parse_args()
    if args.source:
        models_dev = json.loads((args.source / "models-dev.json").read_text())
        litellm = json.loads((args.source / "litellm.json").read_text())
    else:
        with httpx.Client(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as http:
            models_dev = http.get(MODELS_DEV).raise_for_status().json()
            litellm = http.get(LITELLM).raise_for_status().json()
    knobs = json.loads((CATALOG / "knobs.json").read_text())
    written = snapshot(models_dev, litellm, knobs)
    (CATALOG / "models.json").write_text(json.dumps(written, indent=1, sort_keys=True) + "\n")
    counts = {p: len(m) for p, m in written["providers"].items()}
    print(f"catalog/models.json: {counts}")


if __name__ == "__main__":
    main()
