"""The models a fresh stack and the staging install default to are ones OpenAI still answers, priced as the models
catalogue prices them. OpenAI refuses gpt-5-nano and gpt-5-mini with 404 "deprecated" (checked 2026-12-12 on the dev
key, while gpt-5.4-nano and gpt-5.4-mini answered). The catalogue keeps their entries, because models.dev still lists
them and a key may still show them, so only this check keeps a default, a make target, a script or the guide off
them."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "services/models-service/catalog/models.json"
RETIRED = re.compile(rb"gpt-5-(?:nano|mini)")
# What a person or a start-up reads a default model from: the staging config, the make fragments, the scripts and the
# builder's instruction in the guide (and the page built from it).
SCANNED = ("deploy", "make", "scripts", "docs/guide/agents.md", "docs/deploy/client-install-guide.html")


def retired_names() -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *SCANNED],
        capture_output=True,
        check=True,
    ).stdout
    found: list[str] = []
    for name in filter(None, listed.decode().split("\0")):
        path = ROOT / name
        if path == Path(__file__).resolve() or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        found += [f"{name}:{n}" for n, line in enumerate(path.read_bytes().splitlines(), 1) if RETIRED.search(line)]
    return found


def catalogued(model: str) -> tuple[Decimal, Decimal]:
    """The catalogue's list price (input, output per million tokens): OpenAI's entry, else Azure's, which lists the
    same models at OpenAI's prices (the openai list has no gpt-5.4-nano)."""
    providers: dict[str, dict[str, Any]] = json.loads(CATALOG.read_text())["providers"]
    for provider in ("openai", "azure"):
        if row := providers[provider].get(model):
            return Decimal(str(row["inputPerMillion"])), Decimal(str(row["outputPerMillion"]))
    raise AssertionError(f"{model} is in neither the openai nor the azure list of {CATALOG.relative_to(ROOT)}")


def test_no_default_make_target_script_or_guide_names_a_model_openai_refuses() -> None:
    found = retired_names()
    assert not found, "these name gpt-5-nano or gpt-5-mini, which OpenAI refuses:\n" + "\n".join(found)


def test_the_models_a_default_names_are_priced_as_the_catalogue_prices_them() -> None:
    env = tomllib.loads((ROOT / "deploy/fly/fly.toml").read_text())["env"]
    prices = json.loads(env["OPS_PRICES"])
    # `judge` is the alias an eval's judge check calls (ops_agent_kernel/judge.py); agents-service prices the run's
    # tokens from this table, and an alias missing here shows the run as unpriced.
    for alias in ("default", "assistant", "judge"):
        entry = prices.get(alias, {})
        assert entry.get("input") and entry.get("output"), f"fly.toml OPS_PRICES has no input and output for {alias}"
        got = (Decimal(entry["input"]), Decimal(entry["output"]))
        assert got == catalogued(env["OPS_PROVIDER_MODEL_ID"]), (
            f"fly.toml OPS_PRICES {alias} for {env['OPS_PROVIDER_MODEL_ID']}"
        )

    spec = importlib.util.spec_from_file_location("demo_model_prices", ROOT / "scripts/demo_model.py")
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    defaults = " ".join(line for line in (ROOT / "make/dev.mk").read_text().splitlines() if line.startswith("DEMO_"))
    ids = sorted(set(re.findall(r"gpt-[\w.\-]*\w", defaults)))
    # DEMO_MODEL itself defaults to the fake model, so the ids left are those of the two named for a paid stack.
    assert len(ids) >= 2, f"dev.mk names {ids}: the DEMO_ defaults were not found"
    # An id demo_model.py cannot price is refused by models-service (price_required) on the stack's first start.
    for model in ids:
        assert model in demo.PRICES, f"demo_model.py PRICES has no entry for the default {model}"
        assert tuple(Decimal(p) for p in demo.PRICES[model]) == catalogued(model), f"demo_model.py PRICES for {model}"
