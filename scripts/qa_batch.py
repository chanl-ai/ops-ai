#!/usr/bin/env python3
"""One evidence run on a box for every ready pull request (`make qa-batch`).

    qa_batch.py [--box ops-ai-box-1] [--prs "12 14"] [--dry] [--no-wait]
    qa_batch.py --self-test

1. The ready pull requests: open, not a draft, into develop, `ci-ok` green on the current head (`--prs` names them
   instead). Each head sha is recorded.
2. On the box, a throwaway branch off develop's tip takes every head merged on it, one by one (scripts/qa-batch-box.sh).
   A pull request that conflicts leaves the batch and runs alone on its own head.
3. The use cases: every api-layer one, plus each ui-layer one a batched pull request touches (the file-to-use-case
   map of scripts/agents/affected_usecases.py). One run on the evidence branch, with the box's `box-usecases`.
4. A red that is quarantined (config/quarantine.json) or in the open nightly issue is known, not a failure. Any other
   red is run again on the pull requests' own heads (the ones that touch its files first), then on develop, to say
   whose it is.
5. A table per pull request. Each PASS gets the comment
   `qa #N PASS @<head9> (qa batch on develop <base9>, ran <n> of <m> use cases)`: m is what was picked for it, n what
   the runner ran. With --dry the comments are printed, not posted. When n is 0 nothing was checked: the pull request
   is UNCLEAR and gets no PASS.
6. The evidence branch exists only in the box's clone: nothing here pushes. It is deleted at the end, and the run log
   (.logs/qa-batch/<tag>.md) names the base, the pull requests and heads, the use cases and the verdicts.
7. A layer is run only when its script exists (the runner's layout, docs/usecases/<service>/scripts/test-<id>-<layer>,
   in the folder of the row's own service) on develop or on a head the run holds: the batch's evidence is develop with
   the merged heads, a run alone is develop with its own. The others are listed as `skipped: no <layer> script`, never
   as failures.
   A row the runner itself skips (`no <layer> script for`) is a skip only when develop has no script for the layer
   either: one develop has and a head lost is that head's failure. A command that fails stops the run with the last 40
   lines of its output and the path of a log in .logs/qa-batch/<tag>/ that holds all of it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "agents"))

import affected_usecases  # noqa: E402
import ci_usecases  # noqa: E402
import pr_status  # noqa: E402
import quarantine  # noqa: E402

REGISTRY = "docs/usecases/README.md"
FREE_BRANCHES = ("develop", "main", "HEAD")


@dataclass(frozen=True)
class PR:
    number: int
    head: str
    branch: str = ""


@dataclass
class Prepared:
    base: str
    merged: list[int] = field(default_factory=list)
    conflicts: list[int] = field(default_factory=list)
    moved: list[int] = field(default_factory=list)
    heads: dict[int, str] = field(default_factory=dict)


@dataclass
class Result:
    id: str  # `uc-12:api`
    code: int
    quarantined: bool = False
    first_fail: str = ""
    skipped: str = ""  # `no ui script`: the runner found nothing to run for that layer, which is not a failure

    @property
    def red(self) -> bool:
        return self.code != 0 and not self.skipped


@dataclass
class Verdict:
    pr: PR
    state: str = "PASS"  # PASS, FAIL, UNCLEAR, MOVED
    how: str = "batch"  # batch, alone
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # `uc-12:ui skipped: no ui script`, from this verdict's own run
    ran: int = 0  # use cases the runner ran for it
    picked: int = 0  # use cases picked for it, those with no script to run and those the runner skipped included


class Env(Protocol):
    def ready(self, only: list[int] | None) -> list[PR]: ...
    def wait_for_box(self) -> None: ...
    def prepare(self, tag: str, prs: list[PR]) -> Prepared: ...
    def api_items(self) -> list[str]: ...
    def touches(self, pr: PR) -> list[str]:
        """Bare ids (`uc-12`) of the use cases the pull request's diff affects, with the layers each has."""
        ...

    def layers(self, uc: str) -> list[str]: ...
    def has_script(self, uc: str, layer: str, heads: list[int]) -> bool:
        """Whether the layer has a script to run on develop or on one of these heads, the pull requests the run holds
        (see script_paths): a use case only another head adds is not in the tree the run reads."""
        ...

    def on_develop(self, uc: str, layer: str) -> bool:
        """Whether develop itself has the layer's script and the use case's row. A head without a script develop has has
        lost it; a use case develop has neither of is new in a head, and develop cannot be asked for it."""
        ...

    def run(self, tag: str, where: str, items: list[str]) -> list[Result]: ...
    def known_reds(self) -> set[str]: ...
    def post(self, pr: PR, body: str) -> None: ...
    def cleanup(self, tag: str) -> None: ...


def bare(item: str) -> str:
    return item.partition(":")[0]


def is_known(r: Result, held: set[str]) -> bool:
    return r.quarantined or quarantine.covers(held, r.id)


def layer_of(item: str) -> str:
    return item.partition(":")[2]


def run_rows(env: Env, tag: str, where: str, items: list[str]) -> list[Result]:
    """env.run, with a runner skip kept only for a layer develop has no script for either. A script develop has and this
    tree lacks was lost here: the row is red, and goes through the same attribution as any other red."""
    rows = env.run(tag, where, items)
    return [replace(r, skipped="") if r.skipped and env.on_develop(bare(r.id), layer_of(r.id)) else r for r in rows]


def red_on_develop(env: Env, tag: str, item: str) -> bool:
    """Whether the item is red on develop. One develop has no script or row for (a use case a head adds) cannot be:
    asking develop for it only answers `unknown use case`, which would excuse the head's own red."""
    return env.on_develop(bare(item), layer_of(item)) and any(r.red for r in run_rows(env, tag, "develop", [item]))


def ran_count(rows: list[Result]) -> int:
    return sum(1 for r in rows if not r.skipped)


def attribute(env: Env, tag: str, red: Result, candidates: list[PR]) -> tuple[str, PR | None]:
    """Whose a red is: `pr` (it fails on that head and not on develop), `develop`, or `unclear` (no one alone)."""
    first: PR | None = None
    for pr in candidates:
        if not env.has_script(bare(red.id), layer_of(red.id), [pr.number]):
            continue  # this head has neither the row nor the script, so a run there only answers `unknown use case`
        got = run_rows(env, tag, f"pr-{pr.number}", [red.id])
        if any(r.red for r in got):
            first = pr
            break
    if red_on_develop(env, tag, red.id):
        return "develop", None
    return ("pr", first) if first else ("unclear", None)


def idle_note(rows: list[Result]) -> str:
    return f"no use case ran: the runner skipped all {len(rows)} (no script to run)"


def judge_alone(env: Env, tag: str, pr: PR, held: set[str], items: list[str], *, picked: int) -> Verdict:
    v = Verdict(pr, how="alone", picked=picked)
    rows = run_rows(env, tag, f"pr-{pr.number}", items)
    v.skipped = [f"{r.id} skipped: {r.skipped}" for r in rows if r.skipped]
    v.ran = ran_count(rows)
    if not v.ran:
        v.state = "UNCLEAR"
        v.notes.append(idle_note(rows))
    for r in (r for r in rows if r.red):
        if is_known(r, held):
            v.notes.append(f"known red {r.id}")
        elif red_on_develop(env, tag, r.id):
            v.notes.append(f"{r.id} is red on develop too")
        else:
            v.state = "FAIL"
            v.failures.append(f"{r.id}: {r.first_fail}")
    return v


def refuse_empty(items: list[str], what: str) -> None:
    """An empty list would run nothing and post `PASS ... 0 use cases`; stop with the reason instead."""
    if not items:
        why = "no api-layer use case with a script is registered"
        sys.exit(f"qa_batch: no use cases to run for {what} ({why}); nothing was posted")


SKIPPED = re.compile(r"\bno (\w+) script for ")


def skip_reason(first_fail: str) -> str:
    """`no ui script` when the runner's own line says it found no script for the layer.

    Nothing ran, so nothing failed."""
    m = SKIPPED.search(first_fail)
    return f"no {m.group(1)} script" if m else ""


def script_paths(uc: str, service: str, layer: str) -> list[str]:
    """Where the runner looks for a layer's script (packages/usecase-runner/src/resolve.ts, scriptCandidates), which it
    reads from the disk. The batch decides from git trees (develop and each head, none checked out here), so the rule
    is written again: the folder of the row's own service and no other. test_qa_batch_box.py reads resolve.ts and fails
    when the two part."""
    base = f"docs/usecases/{service}/scripts/test-{uc}-{layer}"
    return [f"{base}.py", f"{base}.mjs"]


SERVICE_ROW = re.compile(r"^\|\s*(uc-[a-z0-9]+(?:-[a-z0-9]+)*)\s*\|\s*([^|]+?)\s*\|")


def registry_services(text: str) -> dict[str, str]:
    """The service column of each registry row (affected_usecases.registry_layers reads the layers column)."""
    return {m.group(1): m.group(2) for line in text.splitlines() if (m := SERVICE_ROW.match(line))}


@dataclass(frozen=True)
class Tree:
    """What the runner finds on one commit: each registry row's service folder, and the files under docs/usecases."""

    service: dict[str, str]
    files: frozenset[str]

    def has(self, uc: str, layer: str) -> bool:
        service = self.service.get(uc)
        return service is not None and any(path in self.files for path in script_paths(uc, service, layer))


def split_runnable(env: Env, items: list[str], heads: list[int]) -> tuple[list[str], list[str]]:
    """The items whose layer has a script on develop or on these heads, and a `uc-12:ui skipped: no ui script` note for
    each that has none."""
    run: list[str] = []
    skipped: list[str] = []
    for item in items:
        uc, _, layer = item.partition(":")
        if env.has_script(uc, layer, heads):
            run.append(item)
        else:
            skipped.append(f"{item} skipped: no {layer} script")
    return run, skipped


def run_batch(env: Env, only: list[int] | None, dry: bool, tag: str) -> dict[str, Any]:
    """The whole run; returns what the log and the table print."""
    prs = env.ready(only)
    if not prs:
        return {"tag": tag, "base": "", "verdicts": [], "items": [], "posted": [], "known": [], "skipped": []}
    env.wait_for_box()
    held = quarantine.active(quarantine.load(ROOT / ci_usecases.QUARANTINE_FILE), dt.date.today()) | env.known_reds()
    prep = env.prepare(tag, prs)
    posted: list[str] = []
    known: list[str] = []
    skipped: set[str] = set()
    verdicts: dict[int, Verdict] = {}
    try:
        by_number = {p.number: p for p in prs}
        batched = [by_number[n] for n in prep.merged]
        ui = sorted({f"{uc}:ui" for p in batched for uc in env.touches(p) if "ui" in env.layers(uc)})
        items = sorted(set(env.api_items()) | set(ui), key=lambda i: (ci_usecases._order(bare(i)), i))
        items, no_script = split_runnable(env, items, prep.merged)
        skipped.update(no_script)
        refuse_empty(items, "the batch")
        picked = len(items) + len(no_script)
        for n in prep.moved:
            verdicts[n] = Verdict(by_number[n], "MOVED", notes=["head moved after the list was read; not run"])
        for p in batched:
            verdicts[p.number] = Verdict(p)
        if batched:
            ran = run_rows(env, tag, "evidence", items)
            skipped.update(f"{r.id} skipped: {r.skipped}" for r in ran if r.skipped)
            for p in batched:
                verdicts[p.number].ran, verdicts[p.number].picked = ran_count(ran), picked
                if not ran_count(ran):
                    verdicts[p.number].state = "UNCLEAR"
                    verdicts[p.number].notes.append(idle_note(ran))
            for red in (r for r in ran if r.red):
                if is_known(red, held):
                    known.append(red.id)
                    continue
                touching = [p for p in batched if bare(red.id) in env.touches(p)]
                order = touching + [p for p in batched if p not in touching]
                whose, pr = attribute(env, tag, red, order)
                if whose == "pr" and pr:
                    v = verdicts[pr.number]
                    v.state = "FAIL"
                    v.failures.append(f"{red.id}: {red.first_fail}")
                elif whose == "develop":
                    known.append(f"{red.id} (red on develop)")
                else:
                    for p in batched:
                        v = verdicts[p.number]
                        if v.state == "PASS":
                            v.state = "UNCLEAR"
                        v.notes.append(f"{red.id} is red on the batch but on no single head or on develop")
        for n in prep.conflicts:
            p = by_number[n]
            alone_ui = sorted(f"{uc}:ui" for uc in env.touches(p) if "ui" in env.layers(uc))
            alone_items = sorted(set(env.api_items()) | set(alone_ui), key=lambda i: (ci_usecases._order(bare(i)), i))
            alone_picked = len(alone_items)
            alone_items, alone_none = split_runnable(env, alone_items, [n])
            skipped.update(alone_none)
            refuse_empty(alone_items, f"#{n} alone")
            verdicts[n] = judge_alone(env, tag, p, held, alone_items, picked=alone_picked)
            skipped.update(verdicts[n].skipped)
            verdicts[n].notes.insert(0, "conflicts with the batch")
        for p in prs:
            v = verdicts[p.number]
            if v.state != "PASS":
                continue
            body = pass_comment(v, prep.base[:9])
            if dry:
                print(f"[dry] would comment on #{p.number}: {body}")
            else:
                env.post(p, body)
            posted.append(body)
    finally:
        env.cleanup(tag)
    return {
        "tag": tag,
        "base": prep.base,
        "verdicts": [verdicts[p.number] for p in prs if p.number in verdicts],
        "items": items,
        "posted": posted,
        "known": known,
        "skipped": sorted(skipped),
        "dry": dry,
    }


def pass_comment(v: Verdict, base9: str) -> str:
    """The comment the queue reads: only `qa #N PASS @<head9>` is matched, the parenthesis is for people."""
    counts = f"ran {v.ran} of {v.picked} use cases"
    if v.how == "alone":
        how = f"qa run alone, it conflicts with the batch; develop {base9}, {counts}"
    else:
        how = f"qa batch on develop {base9}, {counts}"
    return f"qa #{v.pr.number} PASS @{v.pr.head[:9]} ({how})"


def table(out: dict[str, Any]) -> str:
    lines = [f"qa batch {out['tag']} on develop {out['base'][:9]}, {len(out['items'])} use cases", ""]
    lines.append("| PR | head | result |")
    lines.append("|---|---|---|")
    for v in out["verdicts"]:
        what = v.state if v.how == "batch" else f"CONFLICT, ran alone: {v.state}"
        detail = "; ".join(v.failures + v.notes)
        lines.append(f"| #{v.pr.number} | {v.pr.head[:9]} | {what}{': ' + detail if detail else ''} |")
    if out["known"]:
        lines += ["", "known reds (quarantined, in the nightly, or red on develop): " + ", ".join(sorted(out["known"]))]
    if out.get("skipped"):
        lines += ["", *out["skipped"]]
    return "\n".join(lines)


def run_log(out: dict[str, Any]) -> str:
    lines = [f"# qa batch {out['tag']}", "", f"base: develop {out['base']}", "", "pull requests:"]
    lines += [f"- #{v.pr.number} head {v.pr.head} {v.state} ({v.how})" for v in out["verdicts"]]
    lines += ["", f"use cases ({len(out['items'])}): " + " ".join(out["items"]), "", "verdicts:", "", table(out), ""]
    lines += ["comments " + ("printed (dry)" if out.get("dry") else "posted") + ":"] + [f"- {b}" for b in out["posted"]]
    return "\n".join(lines) + "\n"


# --- the real environment -------------------------------------------------------------------------------------------


@dataclass
class RunFolder:
    """Where a failed command's whole output goes. main() points `path` at this run's folder, .logs/qa-batch/<tag>/."""

    path: Path = ROOT / ".logs" / "qa-batch"


RUN = RunFolder()
FAIL_LINES = 40
_failed = itertools.count(1)


def sh(*cmd: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    """Every command this script runs, locally or in the box, goes through here, and none may push: a push of the
    evidence branch would start CI on it and could open a pull request."""
    if any(re.search(r"\bpush\b", part) for part in cmd):
        raise SystemExit(f"qa_batch: refusing a command that pushes: {' '.join(cmd[:4])}")
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})}, check=False)
    if check and p.returncode:
        sys.exit(failure(cmd, p))
    return p.stdout


def failure(cmd: tuple[str, ...], p: subprocess.CompletedProcess[str]) -> str:
    """What a failed command says: the last FAIL_LINES lines of its stdout and stderr together, and the file in this
    run's folder that holds all of them (a long run's `Error 1` alone says nothing about what failed)."""
    output = (p.stdout or "") + (p.stderr or "")
    words = re.sub(r"[^A-Za-z0-9]+", "-", " ".join(cmd[:3])).strip("-")[:40]
    log = RUN.path / f"{next(_failed):02d}-{words}.log"
    RUN.path.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The output is kept raw, so what a command printed from its environment is readable by its owner only.
    log.touch(mode=0o600)
    log.write_text(output)
    tail = output.rstrip("\n").splitlines()[-FAIL_LINES:]
    where = log.relative_to(ROOT) if log.is_relative_to(ROOT) else log
    return (
        f"qa_batch: {' '.join(cmd[:4])} failed ({p.returncode}); the last {len(tail)} lines of its output:\n"
        + "\n".join(tail)
        + f"\nfull output: {where}"
    )


class BoxEnv:
    def __init__(self, box: str, wait: bool = True) -> None:
        self.box, self.wait = box, wait
        self._touch: dict[int, list[str]] = {}
        self._layers: dict[str, list[str]] = {}
        self._api: list[str] = []
        self._runnable: list[str] = []
        self._develop = Tree({}, frozenset())
        self._heads: dict[int, Tree] = {}

    def ready(self, only: list[int] | None) -> list[PR]:
        if only:
            got = pr_status.prs(only)
            return [PR(n, got[n]["headRefOid"], got[n]["headRefName"]) for n in only]
        rows = json.loads(
            sh(
                "gh",
                "pr",
                "list",
                "--repo",
                pr_status.REPO,
                "--state",
                "open",
                "--base",
                "develop",
                "--limit",
                "100",
                "--json",
                "number,isDraft,headRefOid,headRefName",
            )
        )
        return [
            PR(r["number"], r["headRefOid"], r["headRefName"])
            for r in rows
            if not r["isDraft"] and pr_status.ci_ok(r["headRefOid"]) == "success"
        ]

    def wait_for_box(self) -> None:
        deadline = time.monotonic() + int(os.environ.get("QA_BATCH_WAIT", "7200"))
        while True:
            status = sh("make", "-s", "box-status", f"NAME={self.box}", check=False)
            m = re.search(r"^branch: (\S+?)@", status, re.M)
            branch = m.group(1) if m else "develop"
            busy = sh("bash", "scripts/sprite-lane.sh", "qa-batch-busy", self.box, check=False).strip()
            if (branch in FREE_BRANCHES or branch.startswith("qa-batch/")) and busy == "free":
                return
            why = busy if busy != "free" else f"the box is on {branch}"
            if not self.wait or time.monotonic() > deadline:
                sys.exit(f"qa_batch: box {self.box} is not free ({why})")
            print(f"qa_batch: waiting for {self.box} ({why})", flush=True)
            time.sleep(60)

    def prepare(self, tag: str, prs: list[PR]) -> Prepared:
        out = sh("bash", "scripts/sprite-lane.sh", "qa-batch-up", self.box, tag, *[f"{p.number}:{p.head}" for p in prs])
        prep = Prepared(base="")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "base":
                prep.base = parts[1]
            elif len(parts) == 3 and parts[0] == "head":
                prep.heads[int(parts[1])] = parts[2]
            elif len(parts) == 3 and parts[0] == "moved":
                prep.moved.append(int(parts[1]))
            elif len(parts) == 2 and parts[0] == "merged":
                prep.merged.append(int(parts[1]))
            elif len(parts) == 2 and parts[0] == "conflict":
                prep.conflicts.append(int(parts[1]))
        if not prep.base:
            sys.exit(f"qa_batch: the box did not report a base sha: {out[-300:]}")
        self._load(prs)
        return prep

    def _load(self, prs: list[PR]) -> None:
        """The registry and each pull request's changed files, read from this checkout's clone of the remote."""
        refs = [f"+refs/pull/{p.number}/head:refs/qa-batch/pr-{p.number}" for p in prs]
        sh("git", "fetch", "-q", "origin", "develop", *refs)
        names = ["origin/develop", *(f"refs/qa-batch/pr-{p.number}" for p in prs)]
        texts = [sh("git", "show", f"{names[0]}:{REGISTRY}")]
        texts += [sh("git", "show", f"{name}:{REGISTRY}", check=False) for name in names[1:]]
        trees = {}
        for name, text in zip(names, texts, strict=True):
            listing = sh("git", "ls-tree", "-r", "--name-only", name, "--", "docs/usecases")
            trees[name] = Tree(registry_services(text), frozenset(listing.splitlines()))
        self._develop = trees[names[0]]
        self._heads = {p.number: trees[f"refs/qa-batch/pr-{p.number}"] for p in prs}
        for t in texts:
            self._layers.update(affected_usecases.registry_layers(t))
        known = sorted({u for t in texts for u in ci_usecases.runnable(t)}, key=ci_usecases._order)
        self._api = [f"{u}:api" for u in known if "api" in self._layers.get(u, [])]
        mapping = affected_usecases.load_map()
        for p in prs:
            paths = ci_usecases.git_changed("origin/develop", f"refs/qa-batch/pr-{p.number}")
            self._touch[p.number] = ci_usecases.pick(paths, mapping, known)

    def api_items(self) -> list[str]:
        return self._api

    def touches(self, pr: PR) -> list[str]:
        return self._touch.get(pr.number, [])

    def layers(self, uc: str) -> list[str]:
        return self._layers.get(uc, [])

    def has_script(self, uc: str, layer: str, heads: list[int]) -> bool:
        return self._develop.has(uc, layer) or any(self._heads[n].has(uc, layer) for n in heads if n in self._heads)

    def on_develop(self, uc: str, layer: str) -> bool:
        return self._develop.has(uc, layer)

    def run(self, tag: str, where: str, items: list[str]) -> list[Result]:
        out = sh(
            "make",
            "-s",
            "box-usecases",
            f"NAME={self.box}",
            f"BRANCH=qa-batch/{tag}/{where}",
            f"UC={' '.join(items)}",
            env={"BOX_LOCAL_BRANCH": "1"},
        )
        m = re.search(r"^logs: (.+)$", out, re.M)
        if not m:
            sys.exit(f"qa_batch: box-usecases printed no logs line: {out[-300:]}")
        logs = ROOT / m.group(1) / ".logs" / "usecases"
        try:
            rows = json.loads((logs / "qa-batch.json").read_text())["results"]
        except (OSError, ValueError, KeyError):
            sys.exit(f"qa_batch: no result file in {logs}; the run did not finish")
        done = {r["id"] for r in rows}
        if missing := [i for i in items if i not in done]:
            sys.exit(f"qa_batch: the run recorded no result for {len(missing)} use cases, first {missing[0]}")
        results = []
        for r in rows:
            fail = self._first_fail(logs, r)
            results.append(Result(r["id"], int(r["code"]), r.get("status") == "quarantined", fail, skip_reason(fail)))
        return results

    @staticmethod
    def _first_fail(logs: Path, row: dict[str, Any]) -> str:
        if not row["code"]:
            return ""
        log = logs / "batch" / f"{row['id'].replace(':', '-')}.log"
        try:
            lines = [x.strip() for x in log.read_text(errors="replace").splitlines() if x.strip()]
        except OSError:
            return "no log copied back"
        for x in lines:
            if SKIPPED.search(x):  # the runner found no script: that line says why, whatever else the log holds
                return x[:200]
        for x in lines:
            if re.match(r"(FAIL|FAILED|Error|AssertionError|Traceback)\b|^[^\w]*FAIL", x):
                return x[:200]
        return lines[-1][:200] if lines else "empty log"

    def known_reds(self) -> set[str]:
        """The FAILED lines of the newest open nightly issue (scripts/ci_usecases.py report writes them)."""
        raw = sh(
            "gh",
            "issue",
            "list",
            "--repo",
            pr_status.REPO,
            "--label",
            "nightly",
            "--state",
            "open",
            "--limit",
            "1",
            "--json",
            "body",
            check=False,
        )
        try:
            body = json.loads(raw)[0]["body"]
        except (ValueError, IndexError, KeyError):
            return set()
        return set(re.findall(r"^FAILED (uc-[a-z0-9:-]+)", body, re.M))

    def post(self, pr: PR, body: str) -> None:
        sh("gh", "pr", "comment", str(pr.number), "--repo", pr_status.REPO, "--body", body)

    def cleanup(self, tag: str) -> None:
        sh("bash", "scripts/sprite-lane.sh", "qa-batch-down", self.box, tag, check=False)
        for ref in sh("git", "for-each-ref", "--format=%(refname)", "refs/qa-batch/", check=False).split():
            sh("git", "update-ref", "-d", ref, check=False)


# --- self-test ------------------------------------------------------------------------------------------------------


class FakeEnv:
    """A box with no box: use cases pass unless the table in `red_on` says where they fail; every call is recorded."""

    def __init__(
        self,
        red_on: dict[str, set[str]] | None = None,
        conflicts: tuple[int, ...] = (),
        nightly: set[str] | None = None,
        api: list[str] | None = None,
        *,
        no_script: set[tuple[str, str]] | None = None,
        skip_on: dict[str, set[str]] | None = None,
        develop_lacks: set[tuple[str, str]] | None = None,
        new_in: dict[tuple[str, str], int] | None = None,
    ) -> None:
        self.api = ["uc-10:api", "uc-20:api"] if api is None else api
        self.no_script = no_script or set()
        self.skip_on = skip_on or {}
        self.develop_lacks = develop_lacks or set()
        self.new_in = new_in or {}  # (use case, layer) -> the one head that adds it; every other tree answers `unknown`
        self.red_on = red_on or {}
        self.conflicts = conflicts
        self.nightly = nightly or set()
        self.posted: list[tuple[int, str]] = []
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.prs = [PR(1, "a" * 40), PR(2, "b" * 40), PR(3, "c" * 40)]
        self.cleaned = False

    def ready(self, only: list[int] | None) -> list[PR]:
        return self.prs

    def wait_for_box(self) -> None:
        pass

    def prepare(self, tag: str, prs: list[PR]) -> Prepared:
        keep = [p.number for p in prs if p.number not in self.conflicts]
        return Prepared("d" * 40, merged=keep, conflicts=list(self.conflicts))

    def api_items(self) -> list[str]:
        return self.api

    def touches(self, pr: PR) -> list[str]:
        return {1: ["uc-10"], 2: ["uc-20"], 3: ["uc-30"]}[pr.number]

    def layers(self, uc: str) -> list[str]:
        return ["api", "ui"] if uc == "uc-30" else ["api"]

    def has_script(self, uc: str, layer: str, heads: list[int]) -> bool:
        owner = self.new_in.get((uc, layer))
        return (uc, layer) not in self.no_script and (owner is None or owner in heads)

    def on_develop(self, uc: str, layer: str) -> bool:
        return (uc, layer) not in self.develop_lacks | self.no_script | set(self.new_in)

    def lacks_row(self, item: str, where: str) -> bool:
        """The runner's `unknown use case`: the tree it reads has no row for an item only one head adds."""
        owner = self.new_in.get((bare(item), layer_of(item)))
        if owner is None:
            return False
        if where.startswith("pr-"):
            return int(where[3:]) != owner
        return where == "develop" or (where == "evidence" and owner in self.conflicts)

    def run(self, tag: str, where: str, items: list[str]) -> list[Result]:
        self.calls.append((where, tuple(items)))
        out = []
        for i in items:
            gone = f"no {i.partition(':')[2]} script" if where in self.skip_on.get(i, set()) else ""
            unknown = self.lacks_row(i, where)
            code = 1 if gone or unknown or where in self.red_on.get(i, set()) else 0
            out.append(
                Result(i, code, first_fail=f"unknown use case {i}" if unknown else f"FAIL {i} on {where}", skipped=gone)
            )
        return out

    def known_reds(self) -> set[str]:
        return self.nightly

    def post(self, pr: PR, body: str) -> None:
        self.posted.append((pr.number, body))

    def cleanup(self, tag: str) -> None:
        self.cleaned = True


def _missing_result_stops() -> bool:
    """BoxEnv.run against a result file that records one of two use cases."""
    global ROOT, sh
    saved = ROOT, sh
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp) / "x" / ".logs" / "usecases"
        logs.mkdir(parents=True)
        (logs / "qa-batch.json").write_text(json.dumps({"results": [{"id": "uc-10:api", "code": 0}]}))
        ROOT, sh = Path(tmp), lambda *a, **k: "logs: x\n"
        try:
            BoxEnv("b").run("t", "evidence", ["uc-10:api", "uc-20:api"])
            return False
        except SystemExit as e:
            return "no result for 1 use cases, first uc-20:api" in str(e)
        finally:
            ROOT, sh = saved


def self_test() -> bool:
    def go(env: FakeEnv, dry: bool = False) -> dict[str, Any]:
        with contextlib.redirect_stdout(io.StringIO()):
            return run_batch(env, None, dry, "t")

    def state(out: dict[str, Any]) -> dict[int, str]:
        return {v.pr.number: v.state for v in out["verdicts"]}

    # A PR that conflicts runs alone on its own head, and its own result is what the table shows.
    env = FakeEnv(red_on={"uc-30:ui": {"pr-3"}}, conflicts=(3,))
    out = go(env)
    alone = next(v for v in out["verdicts"] if v.pr.number == 3)
    c1 = alone.how == "alone" and alone.state == "FAIL" and "CONFLICT, ran alone: FAIL" in table(out)
    c1 = c1 and ("pr-3", ("uc-10:api", "uc-20:api", "uc-30:ui")) in env.calls and state(out)[1] == "PASS"

    # A red on the batch is the PR whose head fails it, found among the ones touching its files first.
    env = FakeEnv(red_on={"uc-20:api": {"evidence", "pr-2"}})
    out = go(env)
    asked = [w for w, items in env.calls if items == ("uc-20:api",)]
    c2 = (
        state(out) == {1: "PASS", 2: "FAIL", 3: "PASS"}
        and asked[:1] == ["pr-2"]
        and "uc-20:api" in out["verdicts"][1].failures[0]
    )
    c2 = c2 and [p for p, _ in env.posted] == [1, 3]
    # The same red also red on develop is develop's: no PR fails.
    env = FakeEnv(red_on={"uc-20:api": {"evidence", "pr-2", "develop"}})
    c2 = c2 and set(state(go(env)).values()) == {"PASS"}

    # A quarantined red (the nightly's list here) is known, not a FAIL, and nothing is re-run for it.
    env = FakeEnv(red_on={"uc-10:api": {"evidence"}}, nightly={"uc-10"})
    out = go(env)
    c3 = set(state(out).values()) == {"PASS"} and out["known"] == ["uc-10:api"] and len(env.calls) == 1

    # --dry prints the comments and posts none; without it each PASS is posted in the agreed form.
    env = FakeEnv()
    go(env, dry=True)
    c5 = env.posted == [] and env.cleaned
    env = FakeEnv()
    go(env)
    c5 = c5 and env.posted[0] == (
        1,
        "qa #1 PASS @" + "a" * 9 + " (qa batch on develop " + "d" * 9 + ", ran 3 of 3 use cases)",
    )

    # No use case to run is a refusal with its reason, never a PASS that says "0 use cases".
    env = FakeEnv(api=[])
    env.prs = env.prs[:2]  # neither touches a ui-layer use case
    try:
        go(env)
        c6 = False
    except SystemExit as e:
        c6 = "no use cases to run" in str(e) and env.posted == [] and env.calls == [] and env.cleaned

    # A run whose result file lacks a use case stops the batch and names the first one missing.
    c7 = _missing_result_stops()

    cases = [
        ("a PR that conflicts runs alone and shows its own result", c1),
        ("a red is blamed on the PR whose head fails it, not on develop's", c2),
        ("a quarantined or nightly red is known, not a FAIL", c3),
        ("--dry posts nothing; a PASS is posted in the agreed form", c5),
        ("an empty use case list refuses with a reason and posts nothing", c6),
        ("a run with no result for a use case stops and names it", c7),
    ]
    for name, ok in cases:
        print(f"{'PASS' if ok else 'FAIL'} {name}")
    return all(ok for _, ok in cases)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--box", default="ops-ai-box-1")
    ap.add_argument("--prs", default="", help="pull request numbers to batch, instead of the ready ones")
    ap.add_argument("--dry", action="store_true", help="print the PASS comments, post nothing")
    ap.add_argument("--no-wait", action="store_true", help="fail when the box is busy instead of waiting")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return 0 if self_test() else 1
    only = [pr_status.number(x) for x in args.prs.split()] or None
    tag = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")
    RUN.path = ROOT / ".logs" / "qa-batch" / tag
    env = BoxEnv(args.box, wait=not args.no_wait)
    out = run_batch(env, only, args.dry, tag)
    if not out["verdicts"]:
        print("qa_batch: no ready pull requests")
        return 0
    print(table(out))
    log = ROOT / ".logs" / "qa-batch" / f"{tag}.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(run_log(out))
    print(f"\nrun log: {log.relative_to(ROOT)}")
    return 1 if any(v.state in ("FAIL", "UNCLEAR", "MOVED") for v in out["verdicts"]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
