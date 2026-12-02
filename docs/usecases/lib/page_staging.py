"""The target a use case page runs against on staging (packages/usecase-runner/src/page.ts, in place of page_stack.py).
Starts nothing: signs each profile on the page in as that role's staging account through the harness's own sign-in
(usecase_harness.client's source), writes a saved sign-in file with the staging address and the role's session, prints
READY and the run's scratch prefix, and when the runner closes stdin deletes everything under the prefix in the roles
team. A workflow that has run cannot be deleted (409), so it is archived and the listing is checked instead."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import usecase_harness as h
from deployed_guard import host_refusal, use_case_refusal

ROLES = set(h.role_accounts().ROLES)


def _rows(res: Any) -> list[dict[str, Any]]:
    body = res.json().get("data") if res.status_code == 200 else None
    if isinstance(body, dict):
        body = body.get("data") or body.get("items") or []
    return [r for r in (body or []) if isinstance(r, dict)]


def _owned(prefix: str, items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return [r for r in items if str(r.get(key) or "").startswith(prefix)]


def _listing(prefix: str, agents: Any, files: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    flows = _owned(prefix, _rows(agents.get("/v1/workflows/definitions", params={"pageSize": 200})), "workflowId")
    stored = _owned(prefix, _rows(files.get("/v1/files", params={"pageSize": 200})), "name")
    return flows, stored


def _bases(prefix: str, kb: Any) -> list[dict[str, Any]]:
    return _owned(prefix, _rows(kb.get("/v1/knowledge-bases", params={"pageSize": 200})), "name")


def _items(kb: Any, source_id: str) -> list[dict[str, Any]]:
    return _rows(kb.get(f"/v1/sources/{source_id}/items", params={"pageSize": 200}))


def _sources_of(bases: list[dict[str, Any]], prefix: str, kb: Any) -> list[dict[str, Any]]:
    """The sources the run made: one that carries the prefix itself, one a swept base uses, and one the service named
    itself (a documents source) that outlived its base, found by the prefixed names of the files it holds."""
    ids = {b["id"] for b in bases}
    found: list[dict[str, Any]] = []
    for src in _rows(kb.get("/v1/sources", params={"pageSize": 200})):
        named = str(src.get("name") or "").startswith(prefix) or ids & set(src.get("usedByKbIds") or [])
        if named or any(str(i.get("path") or i.get("title") or "").startswith(prefix) for i in _items(kb, src["id"])):
            found.append(src)
    return found


def _items_files(sources: list[dict[str, Any]], kb: Any) -> list[str]:
    """The files a source's items were read from. A page or a push writes its own file, named by the item and not by
    the page, so the files are found through the items."""
    found: list[str] = []
    for src in sources:
        for item in _items(kb, src["id"]):
            found += [str(f) for f in (item.get("fileId"), item.get("externalId")) if str(f or "").startswith("fil_")]
    return found


def sweep(prefix: str) -> None:
    """Counts, deletes and counts again what the run made in the roles team. Only on the staging
    host and only for a run's own prefix: an empty or other prefix would match, and delete, every row in the team."""
    if not h.RUN_PREFIX.fullmatch(prefix):
        raise SystemExit(f"FAIL the sweep refuses the prefix {prefix!r}; a run's prefix looks like uc1234abcd")
    if reason := host_refusal(h.BASE_URL, h.os.environ.get(h.STAGING_HOST_VAR)) or (
        None if h.OPS_ENV == "staging" else "OPS_ENV is not staging"
    ):
        raise SystemExit(f"FAIL refused by the deployed-host guard: {reason}")
    with h.client("agents", "builder") as agents, h.client("files", "builder") as files, h.client("kb", "builder") as kb:
        flows, stored = _listing(prefix, agents, files)
        bases = _bases(prefix, kb)
        made_agents = _owned(prefix, _rows(agents.get("/v1/agents", params={"pageSize": 200})), "name")
        sources = _sources_of(bases, prefix, kb)
        made_files = _items_files(sources, kb)
        # The tabs run in other processes, so their model spend is read from what they made: each run of a workflow with an
        # AI step is one model call or more.
        for f in flows:
            stored_flow = agents.get(f"/v1/workflows/definitions/{f['workflowId']}").json().get("data") or {}
            if "ops.ai." in json.dumps((stored_flow.get("definition") or {}).get("nodes") or []):
                h._USED_MODEL_CALLS["count"] += len(_rows(agents.get(f"/v1/workflows/{f['workflowId']}/runs")))  # pyright: ignore[reportPrivateUsage]
        print(
            f"SWEEP before: {len(flows)} workflow(s), {len(stored)} file(s), {len(bases)} base(s), {len(sources)} source(s), {len(made_agents)} agent(s) with prefix {prefix}",
            flush=True,
        )
        kept = 0
        # A file a source still reads is refused (409), so the sources and bases go first, then the files they held.
        for agent in made_agents:
            agents.delete(f"/v1/agents/{agent['id']}")
        for src in sources:
            kb.delete(f"/v1/sources/{src['id']}")
        for base in bases:
            kb.delete(f"/v1/knowledge-bases/{base['id']}")
        for file_id in made_files:
            files.delete(f"/v1/files/{file_id}")
        for f in stored:
            files.delete(f"/v1/files/{f['id']}")
        for f in flows:
            if agents.delete(f"/v1/workflows/definitions/{f['workflowId']}").status_code not in (200, 204, 404):
                # It has run, so the product keeps it; archiving takes it out of every list.
                kept += agents.post(f"/v1/workflows/definitions/{f['workflowId']}/archive").status_code == 200
        left_flows, left_files = _listing(prefix, agents, files)
        left_bases = (
            _bases(prefix, kb)
            + _sources_of([], prefix, kb)
            + _owned(prefix, _rows(agents.get("/v1/agents", params={"pageSize": 200})), "name")
        )
        left_made = [f for f in made_files if files.get(f"/v1/files/{f}").status_code == 200]
        print(
            f"SWEEP after: {len(left_flows)} workflow(s), {len(left_files) + len(left_made)} file(s), {len(left_bases)} base(s), source(s) or agent(s) listed with prefix {prefix}"
            f" ({kept} archived because a workflow that has run cannot be deleted)",
            flush=True,
        )
        h.check(
            "everything the page made is deleted or archived",
            not (left_flows or left_files or left_made or left_bases),
            (left_flows or left_files or left_made or left_bases)[:3],
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--profiles", required=True)
    ap.add_argument("--uc", required=True)
    ap.add_argument("--layer", required=True)
    ns = ap.parse_args()
    # The same refusals as an api script's: the staging host, then the use case marked safe for this layer.
    reason = host_refusal(h.BASE_URL, h.os.environ.get(h.STAGING_HOST_VAR)) or use_case_refusal(
        ns.uc, ns.layer, (h.USECASES / "README.md").read_text()
    )
    if reason or h.OPS_ENV != "staging":
        raise SystemExit(f"FAIL refused by the deployed-host guard: {reason or 'OPS_ENV is not staging'}")
    h._GUARDED = True  # pyright: ignore[reportPrivateUsage]  # this process is the guard's subject, not a test script
    names = [n for n in ns.profiles.split(",") if n]
    bad = [n for n in names if n not in ROLES]
    if bad:
        raise SystemExit(f"FAIL no staging account for the profile {', '.join(bad)} (roles: {', '.join(sorted(ROLES))})")
    run = h.Scratch()
    services = {s: h.service_url(s) for s in sorted(h.ROUTED)}
    profiles: dict[str, Any] = {}
    for name in names:
        headers = h._role_headers(name, None)  # pyright: ignore[reportPrivateUsage]
        profiles[name] = {
            "baseUrl": services["platform"],
            "team": headers["X-Team-Id"],
            "services": services,
            "accessToken": headers["Authorization"].split(" ", 1)[1],
        }
    Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": names[0]}))
    Path(ns.config).chmod(0o600)
    print(f"READY {run.prefix}", flush=True)
    sys.stdin.read()
    sweep(run.prefix)
    h.os.remove(ns.config)


if __name__ == "__main__":
    main()
