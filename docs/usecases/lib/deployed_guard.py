"""What a use case run against a deployed host (OPS_USECASE_BASE_URL) may do. The runner (packages/usecase-runner/src/
deployed.ts) applies the same rules before it starts a script; this is the copy a script's own harness applies, so a
script started by hand is held to them too. Each function returns the reason for a refusal, or None."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

# A host whose name says production is refused even when it is the allowed one.
PRODUCTION = re.compile(r"(^|[-.])(prod|production|prd|live)([-.]|$)", re.IGNORECASE)
SCRIPT_NAME = re.compile(r"^test-(uc-(?:\d{3}|[a-z]+-\d+))-([a-z]+)\.")


STAGING_HOST_VAR = "OPS_USECASE_STAGING_HOST"
HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def host_refusal(base_url: str, allowed: str | None) -> str | None:
    """Only the one host named in OPS_USECASE_STAGING_HOST (exact, set by the staging workflow from its app variable)
    may be called; unset or not a host name, nothing may. No pattern: another app of the same shape is not staging."""
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return f"{base_url} is not an https origin"
    if parts.username or parts.password or parts.port or parts.path.strip("/") or parts.query or parts.fragment:
        return f"{base_url} is more than an origin (user, port, path or query)"
    if PRODUCTION.search(host):
        return f"{host} looks like production"
    want = (allowed or "").strip().lower()
    if not HOST_NAME.fullmatch(want):
        return f"{STAGING_HOST_VAR} is not set to a host name, so no host is allowed"
    if host != want:
        return f"{host} is not the staging host ({STAGING_HOST_VAR})"
    return None


def mark_layers(cell: str, row_layers: str) -> set[str] | None:
    """The layers a Deployed cell allows on a deployed host: `safe` is every layer the row lists, `safe: api, ui` only
    those named (and listed); anything else, `safe: xyz` naming no listed layer included, is not safe (None). The
    runner's copy is deployedOf in packages/usecase-runner/src/registry.ts and gives the same answers."""
    listed = {layer.strip() for layer in row_layers.split(",") if layer.strip()}
    head, _, named = cell.strip().lower().partition(":")
    if head.strip() != "safe":
        return None
    only = {layer.strip() for layer in named.split(",") if layer.strip()}
    allowed = listed & only if only else listed
    return allowed or None


def safe_layers(registry: str) -> dict[str, set[str]]:
    """The registry rows whose Deployed column says `safe` (or `safe: <layers>`), each with the layers it allows; a use
    case with no mark is not safe."""
    rows = [line for line in registry.splitlines() if line.strip().startswith("|")]
    # The README holds other tables before the registry; the registry's is the one whose header has Id and Deployed.
    start = next(
        (
            i
            for i, row in enumerate(rows)
            if {"id", "deployed"} <= {c.strip().lower() for c in row.strip().strip("|").split("|")}
        ),
        None,
    )
    if start is None:
        return {}
    head = [c.strip().lower() for c in rows[start].strip().strip("|").split("|")]
    col, layers_col = head.index("deployed"), head.index("layers")
    safe: dict[str, set[str]] = {}
    for row in rows[start + 2 :]:
        cells = [c.strip().strip("`") for c in row.strip().strip("|").split("|")]
        if len(cells) > col and (marked := mark_layers(cells[col], cells[layers_col])) is not None:
            safe[cells[0]] = marked
    return safe


def deployed_use_cases(registry: str) -> set[str]:
    """The ids of the registry rows whose Deployed column says `safe`; a use case with no mark is not safe."""
    return set(safe_layers(registry))


def use_case_refusal(uc: str, layer: str, registry: str) -> str | None:
    """The same rule for every layer (api, sdk, cli, ui): the use case is marked safe and lists the layer."""
    layers = safe_layers(registry).get(uc)
    if layers is None or layer not in layers:
        return f"{uc} is not marked safe for a deployed host (the Deployed column of docs/usecases/README.md)"
    return None


JOB_SCRIPT = re.compile(r"^(api|ui)\.(?:py|mjs)$")
JOB_ID = re.compile(r"^\| Id \| `(uc-[a-z0-9-]+)` \|", re.MULTILINE)


def _named(script: str) -> tuple[str, str] | None:
    """The use case id and layer a script stands for: `test-uc-NNN-<layer>.*` in a service folder, or a job folder's
    `api.py` / `ui.mjs`, whose id is the one its `page.md` names."""
    path = Path(script)
    if match := SCRIPT_NAME.match(path.name):
        return match.group(1), match.group(2)
    job = JOB_SCRIPT.match(path.name)
    page = path.parent / "page.md"
    if job and page.is_file() and (found := JOB_ID.search(page.read_text())):
        return found.group(1), job.group(1)
    return None


def script_refusal(script: str | None, registry: str) -> str | None:
    named = _named(script) if script else None
    if not named:
        return f"{script or 'this process'} is not a use case script (test-uc-NNN-api.py, or api.py and ui.mjs beside a page.md)"
    return use_case_refusal(*named, registry)
