"""The workspace members a change to some packages can break: the packages themselves, then every package and service
that depends on one of them, directly or through another package, read from each member's own pyproject.toml.

scripts/verify-changed.sh runs these instead of the full suite when a commit changes a package: a package change
used to force a full run whatever it touched. A changed directory that is not a workspace member is printed as
`unknown <dir>`, and the caller then runs everything. --direct stops at the members that list a changed package
themselves: the push check (.githooks/pre-push) runs those, and the full run on each new HEAD covers the rest.

  uv run python scripts/dependants.py [--direct | --only] packages/ops_store packages/ops_policy
  # package packages/ops_store
  # package packages/ops_engine
  # service services/agents-service

--hash prints the opposite: a member's input set (itself, the members it depends on, uv.lock and pyproject.toml), the
paths scripts/ci_cache.py hashes to decide whether a job's last green result still holds.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def members(root: Path = ROOT) -> dict[str, tuple[str, list[str]]]:
    """Each workspace member by its distribution name: its directory and the workspace members it depends on."""
    listed = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["uv"]["workspace"]["members"]
    out: dict[str, tuple[str, list[str]]] = {}
    for d in listed:
        project = tomllib.loads((root / d / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        deps = [_name(x) for x in project.get("dependencies", [])]
        out[project["name"]] = (d, deps)
    names = set(out)
    return {n: (d, [x for x in deps if x in names]) for n, (d, deps) in out.items()}


def _name(requirement: str) -> str:
    for stop in "<>=!~[;( ":
        requirement = requirement.split(stop, 1)[0]
    return requirement.strip().lower()


def dependants(
    changed: list[str], root: Path = ROOT, direct: bool = False, only: bool = False
) -> tuple[list[str], list[str]]:
    """The member directories `changed` reaches (itself included), and the changed directories that are no member.
    With `direct`, only the changed members and the members that depend on one of them themselves; with `only`, just
    the changed members."""
    graph = members(root)
    by_dir = {d: n for n, (d, _) in graph.items()}
    users: dict[str, set[str]] = {n: set() for n in graph}
    for n, (_, deps) in graph.items():
        for dep in deps:
            users[dep].add(n)
    unknown = [c for c in changed if c.rstrip("/") not in by_dir]
    seen: set[str] = set()
    todo = [by_dir[c.rstrip("/")] for c in changed if c.rstrip("/") in by_dir]
    if only:
        seen, todo = set(todo), []
    elif direct:
        seen = set(todo).union(*(users[n] for n in todo))
        todo = []
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo.extend(users[n] - seen)
    return sorted(graph[n][0] for n in seen), unknown


ROOT_INPUTS = ["pyproject.toml", "uv.lock"]


def input_set(member: str, root: Path = ROOT) -> list[str]:
    """What a job of the workspace member in directory `member` reads: the member itself, every workspace member it
    depends on (directly or through another), and the root files every job reads. It is the reverse of `dependants`:
    a change in any entry changes the member's result, a change anywhere else does not. Raises KeyError for a directory
    that is no member."""
    graph = members(root)
    by_dir = {d: n for n, (d, _) in graph.items()}
    seen: set[str] = set()
    todo = [by_dir[member.rstrip("/")]]
    while todo:
        n = todo.pop()
        if n not in seen:
            seen.add(n)
            todo.extend(graph[n][1])
    return sorted([graph[n][0] for n in seen] + ROOT_INPUTS)


def main(argv: list[str]) -> int:
    if "--hash" in argv:
        for member in (a for a in argv if a != "--hash"):
            try:
                print("\n".join(input_set(member)))
            except KeyError:
                print(f"unknown {member}")
        return 0
    reached, unknown = dependants(
        [a for a in argv if a not in ("--direct", "--only")], direct="--direct" in argv, only="--only" in argv
    )
    for d in reached:
        print(f"{'service' if d.startswith('services/') else 'package'} {d}")
    for d in unknown:
        print(f"unknown {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
