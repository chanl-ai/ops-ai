#!/usr/bin/env python3
"""Fails when a committed services/*/openapi.json no longer takes or answers what the newest release did (AP5).

    python3 scripts/api_break.py            compare with the newest vX.Y.Z tag of this line (part of `make checks`)

A removed route, property, allowed value or status code, a property a request now has to send and an answer that may
now be null or another type are breaks. An added optional property, route or allowed value is not; new values an answer
may hold are printed, for the release notes. Operations marked `x-ops-public: internal` are not compared.

A break passes only with its line in config/api-breaks.txt: `<break> | <release compared with> | <reason>`. A line of
the compared release that is no longer true fails too. A line excuses its break against the release it names and that
release's hotfixes, not a later release; a line of an older release whose break is gone is only named, to be deleted.
So a hotfix tag changes nothing here, while a new release's tag fails the lines it did not take in until their release
is changed. The comparison is oasdiff's (scripts/install-oasdiff.sh); it uses no network.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "config" / "api-breaks.txt"
# The release the checked-out branch builds: a hotfix branch of an older line carries that line's number.
VERSION_FILE = "deploy/release/version"
INSTALL = ROOT / "scripts" / "install-oasdiff.sh"
RELEASE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# Where oasdiff's own level differs from the rule above. `err` is a break, `info` passes; a warning counts as a break.
LEVELS = {
    "info": (
        "response-optional-property-added",
        "response-required-property-added",
        "response-property-enum-value-added",
        "response-mediatype-enum-value-added",
    ),
    "err": (
        "api-path-removed-with-deprecation",
        "api-removed-with-deprecation",
        "request-parameter-removed-with-deprecation",
        "request-property-removed-with-deprecation",
        "response-required-property-removed-with-deprecation",
        "response-optional-property-removed",
        "response-optional-write-only-property-removed",
        "response-required-write-only-property-removed",
        "response-non-success-status-removed",
        "response-property-enum-value-removed",
        "response-mediatype-enum-value-removed",
        # One of the shapes an answer could have is gone, with its properties.
        "response-body-any-of-removed",
        "response-body-one-of-removed",
        "response-property-any-of-removed",
        "response-property-one-of-removed",
    ),
}
BREAK = 2  # oasdiff: 1 information, 2 warning, 3 error
NULL = {"type": "null"}
Doc = dict[str, Any]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"api-breaks: git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def release_tag(repo: Path) -> str:
    """The newest final release of this branch's line or an earlier one: a `vX.Y.Z` tag, by its numbers, no newer in
    major and minor than deploy/release/version (without that file, any). Dated tags and release candidates are none."""
    # A dated tag such as v2026-11-11.3 does not have this shape, so it cannot be mistaken for a version.
    found = [(_number(tag), tag) for tag in _git(repo, "tag").split() if _number(tag)]
    if not found:
        raise SystemExit(
            "api-breaks: no release tag (vX.Y.Z) here, so there is nothing to compare with. Run `git fetch --tags` "
            "(`git fetch --tags --unshallow` in a shallow clone). A fork may not have them: "
            "`git fetch https://github.com/chanl-ai/ops-ai.git 'refs/tags/v*:refs/tags/v*'`."
        )
    version = repo / VERSION_FILE
    line: tuple[int, ...] = _number(f"v{version.read_text().strip()}")[:2] if version.is_file() else ()
    ours = [(number, tag) for number, tag in found if not line or number[:2] <= line]
    if not ours:
        raise SystemExit(f"api-breaks: no release tag up to {'.'.join(map(str, line))}, the line {VERSION_FILE} names")
    if max(found) != max(ours):
        print(f"api-breaks: {max(found)[1]} is newer than this branch's line and is not compared")
    return max(ours)[1]


def _plain(node: Any, named: Doc, inside: tuple[str, ...] = ()) -> Any:
    """`anyOf: [X, {type: null}]` as X with `type: [its type, null]`, X written out where it is a `$ref` to one of
    `named`: the same values, which oasdiff would otherwise read as every value and property of X removed."""
    if isinstance(node, list):
        return [_plain(item, named, inside) for item in cast(list[Any], node)]
    if not isinstance(node, dict):
        return node
    out: Doc = dict(cast(Doc, node))
    some = cast(list[Any], out.get("anyOf") or [])
    if len(some) == 2 and NULL in some:
        other = cast(Doc, some[0] if some[1] == NULL else some[1])
        name = str(other.get("$ref", "")).rsplit("/", 1)[-1]
        if name in named and name not in inside:
            other, inside = cast(Doc, named[name]), (*inside, name)
        if isinstance(other.get("type"), str):
            rest = {key: value for key, value in out.items() if key != "anyOf"}
            out = {**other, **rest, "type": [other["type"], "null"]}
    return {key: _plain(value, named, inside) for key, value in out.items()}


def _public(doc: Doc) -> Doc:
    """The document without the operations no customer calls."""
    paths: dict[str, Doc] = {}
    for path, operations in cast(dict[str, Doc], doc.get("paths", {})).items():
        kept: Doc = {
            method: op
            for method, op in operations.items()
            if not (isinstance(op, dict) and cast(Doc, op).get("x-ops-public") == "internal")
        }
        if kept:
            paths[path] = kept
    named = cast(Doc, doc.get("components", {}).get("schemas", {}))
    return cast(Doc, _plain({**doc, "paths": paths}, named))


def _program() -> str:
    pinned = re.search(r"^VERSION=(\S+)$", INSTALL.read_text(), re.M)
    asked = subprocess.run(["bash", str(INSTALL), "--where"], capture_output=True, text=True, check=False)
    if asked.returncode != 0:
        raise SystemExit(f"api-breaks: {asked.stderr.strip()}")
    where = asked.stdout.strip()
    if pinned and Path(where).is_file():
        try:
            said = subprocess.run([where, "--version"], capture_output=True, text=True, check=False).stdout
        except OSError:  # half written, or built for another machine
            said = ""
        if said.split()[-1:] == [pinned.group(1)]:
            return where
    raise SystemExit("api-breaks: the pinned oasdiff is not installed; run `bash scripts/install-oasdiff.sh`")


def compare(service: str, old: Doc, new: Doc) -> tuple[list[str], list[str]]:
    """(the breaks between two documents of `service`, the values an answer newly holds), each one line."""
    with tempfile.TemporaryDirectory() as folder:
        before, after, levels = (Path(folder) / name for name in ("before.json", "after.json", "levels.txt"))
        before.write_text(json.dumps(_public(old)))
        after.write_text(json.dumps(_public(new)))
        levels.write_text("".join(f"{rule} {level}\n" for level, rules in LEVELS.items() for rule in rules))
        argv = [_program(), "changelog", str(before), str(after), "--severity-levels", str(levels), "--format", "json"]
        done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"api-breaks: oasdiff failed on {service}: {done.stderr.strip()[:500]}")
    changes = json.loads(done.stdout)
    breaks: list[str] = []
    values: list[str] = []
    seen: Counter[str] = Counter()
    for change in changes:
        text = " ".join(change["text"].split()).replace("|", "/")
        where = f"{service} {change.get('operation', '')} {change.get('path', '')}"
        if change["level"] >= BREAK:
            line = f"{where} {change['id']}: {text}"
            seen[line] += 1
            breaks.append(line if seen[line] == 1 else f"{line} ({seen[line]})")
        elif change["id"].startswith("response-") and change["id"].endswith("enum-value-added"):
            values.append(f"{where}: {text}")
    return sorted(breaks), sorted(values)


def _lines(listed: str) -> list[tuple[int, list[str]]]:
    return [
        (number, [part.strip() for part in line.split("|")])
        for number, line in enumerate(listed.splitlines(), 1)
        if line.strip() and not line.startswith("#")
    ]


def _number(release: str) -> tuple[int, ...]:
    """(1, 10, 0) for `v1.10.0`; () for anything else, which is older than no release."""
    found = RELEASE.fullmatch(release)
    return tuple(map(int, found.groups())) if found else ()


def _excuses(against: str, release: str) -> bool:
    """A line written for `against` still excuses its break against `release`: the same release, or a hotfix of it."""
    line, newest = _number(against), _number(release)
    return () < line <= newest and line[:2] == newest[:2]


def spent(listed: str, release: str) -> list[str]:
    """The listed breaks of a release before `release` that no longer differ from it: their lines can go."""
    return [
        parts[0]
        for _, parts in _lines(listed)
        if len(parts) == 3 and all(parts) and () < _number(parts[1]) < _number(release)
    ]


def problems(found: list[str], listed: str, release: str) -> list[str]:
    """What is wrong between the breaks `found` against `release` and the list's text."""
    out: list[str] = []
    lines: dict[str, str] = {}
    for number, parts in _lines(listed):
        if len(parts) != 3 or not all(parts):
            out.append(f"line {number} of the list needs a break, a release and a reason: {' | '.join(parts)}")
            continue
        what, against, _reason = parts
        if what in lines:
            out.append(f"line {number} of the list repeats a break: {what}")
        lines[what] = against
    out += [
        f"new break, not in the list: {what}. Bring the old shape back, or add the line "
        f"`{what} | {release} | <reason>` to config/api-breaks.txt"
        for what in found
        if what not in lines
    ]
    older = set(spent(listed, release))
    newer = {what for what, against in lines.items() if _number(against) > _number(release)}
    gone = [what for what in lines if what not in found and what not in older and what not in newer]
    out += [f"no longer a break, delete the line: {what}" for what in gone]
    for what, against in lines.items():
        if what not in newer and (what not in found or _excuses(against, release)):
            continue
        if what in newer:
            # A copy with only old tags compares with an old release: the line is right and the tags are missing.
            why = f"which is newer than the compared {release}: {what}. Fetch the release tags: `git fetch --tags`"
        else:
            why = (
                f"which excuses nothing against {release}: {what}. If the break is still meant, change the release "
                f"on its line to {release}"
            )
        out.append(f"listed against {against}, {why}")
    return out


def _documents(repo: Path, tag: str) -> list[tuple[str, Doc | None, Doc | None]]:
    """(service, its document at `tag`, its document now) for each service that had or has one."""
    then = set(_git(repo, "ls-tree", "-r", "--name-only", tag, "services").split())
    then = {p for p in then if re.fullmatch(r"services/[^/]+/openapi\.json", p)}
    now = {p.relative_to(repo).as_posix() for p in repo.glob("services/*/openapi.json")}
    return [
        (
            path.split("/")[1],
            json.loads(_git(repo, "show", f"{tag}:{path}")) if path in then else None,
            json.loads((repo / path).read_text()) if path in now else None,
        )
        for path in sorted(then | now)
    ]


def _named(values: list[str]) -> list[str]:
    """One line for each service, property and value, however many routes answer it."""
    found: Counter[str] = Counter()
    for line in values:
        said = re.search(r"`([^`]+)` enum value to the `([^`]+)`", line)
        found[f"{line.split()[0]} `{said[2].rsplit('/', 1)[-1]}` may be `{said[1]}`" if said else line] += 1
    return [f"{what} ({count} place(s))" for what, count in sorted(found.items())]


def main(repo: Path = ROOT) -> int:
    tag = release_tag(repo)
    documents = _documents(repo, tag)
    if not documents:
        raise SystemExit(f"api-breaks: no services/*/openapi.json here or at {tag}")
    breaks: list[str] = []
    values: list[str] = []
    compared: list[str] = []
    for service, old, new in documents:
        if old is None:
            print(f"api-breaks: {service} is new since {tag}: nothing to break")
            continue
        found, added = compare(service, old, new or {**old, "paths": {}})
        breaks += found
        values += added
        compared.append(service)
    listed = (repo / LIST.relative_to(ROOT)).read_text() if (repo / LIST.relative_to(ROOT)).is_file() else ""
    for named in _named(values):
        print(f"api-breaks: new answer value, for the release notes: {named}")
    for what in spent(listed, tag):
        if what not in breaks:
            print(f"api-breaks: listed against a release before {tag}, delete the line: {what}")
    wrong = problems(breaks, listed, tag)
    for line in wrong:
        print(f"api-breaks: {line}")
    print(
        f"api-breaks: compared {', '.join(compared)} with {tag}; {len(breaks)} break(s), "
        f"{len(wrong)} problem(s) with {LIST.relative_to(ROOT)}"
    )
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
