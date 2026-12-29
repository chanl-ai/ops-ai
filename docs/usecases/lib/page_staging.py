"""The target a use case page runs against on staging (packages/usecase-runner/src/page.ts, in place of page_stack.py).
Starts nothing: signs each profile on the page in as that role's staging account through the harness's own sign-in
(usecase_harness.client's source), writes a saved sign-in file with the staging address and the role's session, prints
READY and the run's scratch prefix, and when the runner closes stdin deletes everything under the prefix in the roles
team. A workflow that has run cannot be deleted (409), so it is archived and the listing is checked instead."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import usecase_harness as h
from deployed_guard import host_refusal, use_case_refusal

ROLES = set(h.role_accounts().ROLES)


def _rows(res: Any) -> list[dict[str, Any]]:
    """The rows of a listing. Any answer but 200 stops the run: read as an empty list, a refused listing (a stale token)
    would pass for "nothing there" and leave what the run made on the host."""
    if res.status_code != 200:
        raise SystemExit(f"FAIL a listing answered {res.status_code}: {res.text[:200]}")
    body = res.json().get("data")
    if isinstance(body, dict):
        body = body.get("data") or body.get("items") or []
    return [r for r in (body or []) if isinstance(r, dict)]


def _owned(prefix: str, items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return [r for r in items if str(r.get(key) or "").startswith(prefix)]


# What a run makes in the team, in the order it is deleted: the service that lists it, the list's path, the field that
# carries the run's prefix and the field that names the row on its own path. A workflow goes before the agents it runs,
# which cannot be deleted while it is there.
MADE: dict[str, tuple[str, str, str, str]] = {
    "file": ("files", "/v1/files", "name", "id"),
    "workflow": ("agents", "/v1/workflows/definitions", "workflowId", "workflowId"),
    "agent": ("agents", "/v1/agents", "name", "id"),
    "skill": ("agents", "/v1/skills", "name", "id"),
}


def _listing(prefix: str, agents: Any, files: Any) -> dict[str, list[dict[str, Any]]]:
    """The run's rows of each kind. The list is searched for the prefix, so a team with more rows than one page holds
    still answers with the run's own."""
    services = {"agents": agents, "files": files}
    return {
        kind: _owned(prefix, _rows(services[service].get(path, params={"search": prefix, "pageSize": 200})), field)
        for kind, (service, path, field, _) in MADE.items()
    }


def _counts(rows: dict[str, list[dict[str, Any]]]) -> str:
    return ", ".join(f"{len(found)} {kind}(s)" for kind, found in rows.items())


def fresh_client(role: str) -> AbstractContextManager[Any]:
    """The role's platform-service client on a new sign-in. The harness keeps a role's staging sign-in for the whole run,
    so a client opened after a policy change would reuse the token that change made stale (401 permissions_changed)."""
    h.sign_in_again(role)
    return h.client("platform", role)


def profile_of(name: str, headers: dict[str, str], services: dict[str, str]) -> dict[str, Any]:
    """The saved sign-in the page's SDK and CLI read. It carries the refresh token, so a page that changes a policy (which
    moves the permission version and stales its access token) renews the session on the next 401 instead of failing."""
    session = h._STAGING_SESSIONS[(1, name)]  # pyright: ignore[reportPrivateUsage]
    return {
        "baseUrl": services["platform"],
        "team": headers["X-Team-Id"],
        "services": services,
        "accessToken": headers["Authorization"].split(" ", 1)[1],
        "refreshToken": session["refreshToken"],
    }


def _team_value(listed: Any, team: str, other: Any) -> Any:
    """The acting team's own entry in a per-team policy's map, as listed: a switch (aiSteps) or an object (appChanges).
    No entry means nothing set: off for a switch, an empty object for an object policy."""
    held = listed if isinstance(listed, dict) else {}
    if team in held:
        return held[team]
    return {} if isinstance(other, dict) and isinstance(other.get(team), dict) else False


def _policy_values(platform: Any) -> dict[str, Any]:
    """Every policy's value as the acting team's platform-service lists it; any answer but 200 stops the run, because an
    empty read would pass for "nothing changed"."""
    listed = platform.get("/v1/policies")
    if listed.status_code != 200:
        raise SystemExit(f"FAIL the policies could not be read ({listed.status_code}): {listed.text[:200]}")
    return {r["key"]: r.get("value") for r in _rows(listed)}


@contextmanager
def policies_kept(signed_in: Callable[[], AbstractContextManager[Any]]) -> Iterator[None]:
    """Puts back every policy the page changed in the roles team (uc-988 turns on AI steps), even when a step fails,
    so a page marked safe leaves the team's settings as the run found them. A per-team policy (aiSteps) is listed as
    the map of every team's value but PUT takes one bool for the acting team, so only that team's own value is put
    back and another team's is never touched. A change moves the team's permission version, which makes the first
    sign-in's token stale (401 permissions_changed), so the restore signs in again. A read or restore the route
    refuses stops the run."""
    with signed_in() as platform:
        team = platform.headers["X-Team-Id"]
        before = _policy_values(platform)
    try:
        yield
    finally:
        with signed_in() as platform:
            after = _policy_values(platform)
            for key, was in before.items():
                now = after.get(key)
                if isinstance(was, dict) or isinstance(now, dict):
                    was, now = _team_value(was, team, now), _team_value(now, team, was)
                if now == was:
                    continue
                done = platform.put(f"/v1/policies/{key}", json={"value": was})
                if done.status_code != 200:
                    raise SystemExit(f"FAIL the policy {key} could not be put back ({done.status_code}): {done.text[:200]}")
                print(f"SWEEP put the policy {key} back to {was!r}", flush=True)


def sweep(prefix: str) -> None:
    """Counts, deletes and counts again what the run made in roles team 1 (MADE). Only on the staging
    host and only for a run's own prefix: an empty or other prefix would match, and delete, every row in the team."""
    if not h.RUN_PREFIX.fullmatch(prefix):
        raise SystemExit(f"FAIL the sweep refuses the prefix {prefix!r}; a run's prefix looks like uc1234abcd")
    if reason := host_refusal(h.BASE_URL, h.os.environ.get(h.STAGING_HOST_VAR)) or (
        None if h.OPS_ENV == "staging" else "OPS_ENV is not staging"
    ):
        raise SystemExit(f"FAIL refused by the deployed-host guard: {reason}")
    # Roles team 1 only: the harness refuses any other team on staging, so a run writes nowhere else to sweep.
    # A policy put back moves the permission version, so the page's token is stale by now.
    h.sign_in_again("builder", 1)
    _sweep_team(prefix, 1)


def _sweep_team(prefix: str, n: int) -> None:
    with h.client("agents", "builder", team=n) as agents, h.client("files", "builder", team=n) as files:
        made = _listing(prefix, agents, files)
        # The tabs run in other processes, so their model spend is read from what they made: each run of a workflow with an
        # AI step is one model call or more.
        for f in made["workflow"]:
            stored_flow = agents.get(f"/v1/workflows/definitions/{f['workflowId']}").json().get("data") or {}
            if "ops.ai." in json.dumps((stored_flow.get("definition") or {}).get("nodes") or []):
                # Best effort: a draft that never went live has no runs route (404), and that must not stop the delete.
                runs = agents.get(f"/v1/workflows/{f['workflowId']}/runs")
                if runs.status_code == 200:
                    h._USED_MODEL_CALLS["count"] += len(_rows(runs))  # pyright: ignore[reportPrivateUsage]
        print(f"SWEEP before: {_counts(made)} with prefix {prefix}", flush=True)
        kept = 0
        services = {"agents": agents, "files": files}
        for kind, (service, path, _, key) in MADE.items():
            for row in made[kind]:
                gone = services[service].delete(f"{path}/{row[key]}").status_code in (200, 202, 204, 404)
                if kind == "workflow" and not gone:
                    # It has run, so the product keeps it; archiving takes it out of every list.
                    kept += agents.post(f"{path}/{row[key]}/archive").status_code == 200
        left = _listing(prefix, agents, files)
        print(
            f"SWEEP after: {_counts(left)} listed with prefix {prefix}"
            f" ({kept} archived because a workflow that has run cannot be deleted)",
            flush=True,
        )
        h.check(
            "everything the page made is deleted or archived",
            not any(left.values()),
            {kind: rows[:3] for kind, rows in left.items() if rows},
        )


def keep_and_sweep(prefix: str, signed_in: Callable[[], AbstractContextManager[Any]]) -> None:
    """Holds the run open until the runner closes stdin, then puts the policies back and sweeps what the run made. The
    sweep runs even when the put-back is refused, so a refused policy never leaves the run's workflows and files."""
    try:
        with policies_kept(signed_in):
            print(f"READY {prefix}", flush=True)
            sys.stdin.read()
    finally:
        sweep(prefix)


def exit_on_sigterm() -> None:
    """A cancelled job or a runner killed by a timeout sends SIGTERM, whose default ends the process without running a
    finally block, so the policies would stay changed and the sweep would not run."""
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(143))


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
    # A profile outside roles team 1 (the security role) is refused with the harness's own sentence, not as an unknown role.
    for n in names:
        h._staging_team_one(1, n)  # pyright: ignore[reportPrivateUsage]
    bad = [n for n in names if n not in ROLES]
    if bad:
        raise SystemExit(f"FAIL no staging account for the profile {', '.join(bad)} (roles: {', '.join(sorted(ROLES))})")
    run = h.Scratch()
    services = {s: h.service_url(s) for s in sorted(h.ROUTED)}
    profiles: dict[str, Any] = {}
    for name in names:
        headers = h._role_headers(name)  # pyright: ignore[reportPrivateUsage]
        profiles[name] = profile_of(name, headers, services)
    Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": names[0]}))
    Path(ns.config).chmod(0o600)
    exit_on_sigterm()
    try:
        keep_and_sweep(run.prefix, lambda: fresh_client("builder"))
    finally:
        h.os.remove(ns.config)


if __name__ == "__main__":
    main()
