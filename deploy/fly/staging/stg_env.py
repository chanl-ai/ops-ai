"""Reads the staging Fly app names from $OPS_STAGING_CONFIG/staging.env (default ~/.config/ops-ai/staging.env), the
same file deploy/fly/stg_env.sh reads, so the repo carries none of them. Template: deploy/fly/staging.env.example."""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_PREFIX = "<your-app>"
# The names that must start with the prefix, as stg_env.sh checks them.
CHECKED = ("STG_APP", "STG_DB_APP")


def load() -> dict[str, str]:
    path = Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai") / "staging.env"
    if not path.is_file():
        sys.exit(f"staging: {path} not found. Copy deploy/fly/staging.env.example there and fill in the app names.")
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and key.startswith("STG_"):
            values[key.strip()] = value.strip()
    # A value already in the environment wins, whether or not the file names it; a blank one is no value.
    named = {key: os.environ.get(key, "").strip() for key in {*values, "STG_APP_PREFIX", *CHECKED}}
    values |= {key: value for key, value in named.items() if value}
    values["STG_APP_PREFIX"] = values.get("STG_APP_PREFIX") or DEFAULT_PREFIX
    # Staging tooling only ever touches apps with the configured prefix, wherever the name came from.
    for name in CHECKED:
        if name in values and not values[name].startswith(values["STG_APP_PREFIX"]):
            sys.exit(f"staging: {name} must start with {values['STG_APP_PREFIX']}")
    return values


def bank_origin() -> str:
    return f"https://{load()['STG_APP_PREFIX']}-bank.fly.dev"
