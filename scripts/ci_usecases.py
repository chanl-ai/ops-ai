#!/usr/bin/env python3
"""Which use cases CI runs, and a run that honours the quarantine.

    ci_usecases.py pick [--base REF] [--head REF]        use case ids the changed files affect, one per line
                        [--full-run --owed "ID ..."]     on a full run of develop (scripts/ci_clock.py since): the owed
                                                         ids too, and over the limit the newest merges' first
                                                         (--own: only the use cases the diff frees from the skip list
                                                         or edits, whose shared helper it edits, or whose index row
                                                         is new or gains a layer, by layer: a pull
                                                         request's and a queue group's run)
                                                         (REF: the commit the change starts from, which
                                                         scripts/ci-own-base.sh prints in CI; `git merge-base` locally)
    ci_usecases.py all [--shard I/N]                     every runnable use case, or the Ith of N slices of them
    ci_usecases.py run [--shard I/N] [--slots N] [--out FILE] [--no-gate] [--quarantine-ref REF] [--base SHA] ID...
    ci_usecases.py needs-stack ID...                     exit 0 when one of them has a scratch() script, else 1
    ci_usecases.py --self-test

`pick` is scripts/agents/affected_usecases.py (the file-to-use-case map `make agent-affected-usecases` prints) cut down
to the use cases that have a script and are not retired. `run` runs each id with scripts/usecase_batch.py, so the slot
guard and per-run databases still apply, prints one line per id, writes the result as JSON, and exits 1 only for a
failure that config/quarantine.json does not cover. A quarantined failure is printed and recorded as "quarantined".
Stdlib only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "agents"))

import affected_usecases  # noqa: E402
import atomic_json  # noqa: E402
import quarantine  # noqa: E402
import usecase_batch  # noqa: E402

REGISTRY = ROOT / "docs/usecases/README.md"
ROW = re.compile(r"^\|\s*(uc-[a-z0-9]+(?:-[a-z0-9]+)*)\s*\|[^|]*\|[^|]*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|")
# Rows CI and the nightly leave out: a page is documentation, draft waits for its first run (check_usecases.py holds
# which rows may), machine runs only through its own target on a paid machine (uc-565: `make uc-sql-server`), and
# deployed-only needs a console that is already running, named by STG_ORIGIN, which CI does not set (check_usecases.py
# holds which rows may).
DEPLOYED_ONLY = "deployed-only"
NOT_RUN = ("retired", "superseded", "draft", "page", "machine", DEPLOYED_ONLY)


def _order(uc: str) -> tuple[int, int, str]:
    """Numbered ids first in number order, then the named ones (uc-workflows-1) in name order."""
    n = uc.split("-")[1]
    return (0, int(n), "") if n.isdigit() else (1, 0, uc)


def runnable(registry: str) -> list[str]:
    """Ids of the registry rows with at least one layer and a status other than the ones above, in id order."""
    ids = []
    for line in registry.splitlines():
        m = ROW.match(line)
        if m and m.group(2) and not any(w in m.group(3).lower().split() for w in NOT_RUN):
            ids.append(m.group(1))
    return sorted(ids, key=_order)


def layers_of(registry: str) -> dict[str, list[str]]:
    """Each registry row's layers, keyed by the normalised id (affected_usecases.registry_layers reads the rows)."""
    return {quarantine.norm(uc): ls for uc, ls in affected_usecases.registry_layers(registry).items()}


# Use cases one pull request run may pick: 45 minutes on three slots fits about this many; a wider pick (a diff that
# touches shared code) is cut to this many and the rest is left to the nightly, which runs every one.
MAX_PICK = 40
# A shared helper that more use cases than one runner takes (scripts/ci-plan.sh) reach is left to the nightly.
MAX_HELPER_PICK = 12
PAGE_ID = re.compile(r"^\|\s*Id\s*\|\s*`(uc-[a-z0-9]+(?:-[a-z0-9]+)*)`", re.MULTILINE)


LAYER_SCRIPT = re.compile(r"^test-(uc-[a-z0-9]+(?:-[a-z0-9]+)*?)-([a-z]+)\.[a-z]+$")
PAGE_TS = Path("packages/usecase-runner/src/page.ts")


def page_layers(root: Path = ROOT) -> set[str] | None:
    """The layers the runner takes from a page's code tabs: the keys of LAYER_TABS in page.ts. None when they cannot
    be read, so a page change then lifts every layer."""
    try:
        m = re.search(r"LAYER_TABS[^=]*=\s*\{([^}]*)\}", (root / PAGE_TS).read_text(encoding="utf-8"))
    except OSError:
        return None
    keys = set(re.findall(r"(\w+)\s*:", m.group(1))) if m else set()
    return keys or None


def loaders(script: Path, uc: str) -> set[str] | None:
    """The layers whose own scripts load `script` (uc-957's ui and cli scripts run its api script), found by its file
    name in the use case's other layer scripts under docs/usecases. None when the script is gone, so its readers
    cannot be told and every layer is lifted."""
    if not script.is_file():
        return None
    found: set[str] = set()
    for other in script.parents[2].glob(f"**/test-{uc}-*.*") if len(script.parents) > 2 else []:
        m = LAYER_SCRIPT.match(other.name)
        if (
            m
            and m.group(1) == uc
            and other != script
            and script.name in other.read_text(encoding="utf-8", errors="replace")
        ):
            found.add(m.group(2))
    return found


def own_layers(paths: list[str], known: list[str], root: Path = ROOT) -> dict[str, set[str] | None]:
    """The use cases the diff itself adds or changes, each with the layers it touched: a layer script
    (test-uc-951-api.py) touches its layer and every layer whose script loads it, a page touches the layers it runs
    (page_layers), and any other file named for an id touches every layer (None)."""
    found: dict[str, set[str] | None] = {}
    page_run = page_layers(root)

    def touch(uc: str, layers: set[str] | None) -> None:
        if uc in found and found[uc] is None:
            return
        found[uc] = None if layers is None else (found.get(uc) or set()) | set(layers)

    for path in paths:
        if not path.startswith("docs/usecases/"):
            continue
        name = Path(path).name
        page = path.endswith(".md")
        script = LAYER_SCRIPT.match(name)
        if script and script.group(1) in known:
            readers = loaders(root / path, script.group(1))
            touch(script.group(1), None if readers is None else {script.group(2)} | readers)
        else:
            # A file named for an id is matched on the id as a whole token.
            for uc in known:
                if re.search(rf"(?<![a-z0-9]){re.escape(uc)}(?![a-z0-9])", name):
                    touch(uc, page_run if page else None)
        if page and (root / path).is_file():
            for uc in PAGE_ID.findall((root / path).read_text(encoding="utf-8")):
                touch(uc, page_run)
    return {uc: found[uc] for uc in known if uc in found}


PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+(\w+)", re.MULTILINE)
JS_IMPORT = re.compile(r"""^\s*(?:import|export)\b[^'";]*['"](\.{1,2}/[^'"]+)['"]""", re.MULTILINE)
QUOTED_FILE = re.compile(r"""['"](?:[^'"\n]*/)?([\w.-]+\.(?:py|mjs))['"]""")


def readers_of(root: Path) -> dict[Path, set[Path]]:
    """Each Python or JavaScript file under docs/usecases with the files there that read it: import it, or name it in
    quotes to start it, as `loaders` reads it. A Python module is one beside its importer or in docs/usecases/lib, the
    two folders a script's imports are read from."""
    base = root / "docs/usecases"
    files = [file for file in base.rglob("*") if file.suffix in (".py", ".mjs")]
    named: dict[str, list[Path]] = {}
    for file in files:
        named.setdefault(file.name, []).append(file)
    found: dict[Path, set[Path]] = {}
    for file in files:
        text = file.read_text(encoding="utf-8", errors="replace")
        read = [module for name in QUOTED_FILE.findall(text) for module in named.get(name, [])]
        if file.suffix == ".py":
            read += [
                folder / f"{name}.py" for name in PY_IMPORT.findall(text) for folder in (file.parent, base / "lib")
            ]
        else:
            read += [Path(os.path.normpath(file.parent / name)) for name in JS_IMPORT.findall(text)]
        for module in read:
            found.setdefault(module, set()).add(file)
    return found


def helper_layers(paths: list[str], known: list[str], root: Path) -> dict[str, set[str] | None]:
    """The layers whose script reads a changed module under docs/usecases that is no layer script itself, straight or
    through another module. A module more than MAX_HELPER_PICK use cases read picks none, and one line says so; one line
    also names a module no use case reads."""
    modules = [
        root / p
        for p in paths
        if p.startswith("docs/usecases/") and p.endswith((".py", ".mjs")) and not LAYER_SCRIPT.match(Path(p).name)
    ]
    if not modules:
        return {}
    readers = readers_of(root)
    picked: dict[str, set[str] | None] = {}
    for module in modules:
        seen: set[Path] = set()
        todo = [module]
        while todo:
            new = readers.get(todo.pop(), set()) - seen
            seen |= new
            todo += new
        reached: dict[str, set[str] | None] = {}
        for script in filter(None, (LAYER_SCRIPT.match(file.name) for file in seen)):
            if script.group(1) in known:
                reached = merge_own(reached, {script.group(1): {script.group(2)}})
        if not reached:
            print(f"ci_usecases: no use case reads {module.relative_to(root)}, so it picks none", file=sys.stderr)
        elif len(reached) > MAX_HELPER_PICK:
            print(
                f"ci_usecases: {module.relative_to(root)} is read by {len(reached)} use cases, more than the "
                f"{MAX_HELPER_PICK} a pull request runs for one helper: the nightly runs them",
                file=sys.stderr,
            )
        else:
            picked = merge_own(picked, reached)
    return picked


def own_cases(paths: list[str], known: list[str], root: Path = ROOT) -> list[str]:
    """The use cases the diff itself adds or changes. The nightly runs develop, so a branch's own use case runs nowhere
    else before it merges."""
    return list(own_layers(paths, known, root))


# The Gherkin stories (packages/usecase-bdd) are not registry rows: each is named `story-<tag>` after the tag
# `make uc` selects it by, its use case id, or else `sanity`.
STORIES = "packages/usecase-bdd/"
STORY_UC = re.compile(r"@uc-[a-z0-9]+(?:-[a-z0-9]+)*")
GHERKIN = {"Feature", "Rule", "Scenario", "Example", "Scenario Outline", "Scenario Template", "Examples", "Scenarios"}


def story_units(text: str) -> list[tuple[int, set[str]]]:
    """Each thing Playwright can select in one feature file, with its line and its tags: a scenario, or each Examples
    block of an outline, carrying what it inherits from the feature and the rule."""
    units: list[tuple[int, set[str]]] = []
    feature: set[str] = set()
    rule: set[str] = set()
    pending: set[str] = set()
    outline: tuple[int, set[str]] | None = None  # an outline with no Examples yet
    quoted = False
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith(('"""', "```")):
            quoted = not quoted
        if quoted:
            continue
        keyword = line.partition(":")[0] if ":" in line else ""
        if line.startswith("@"):
            pending |= set(line.split(" #")[0].split())
            continue
        if keyword not in GHERKIN:
            continue
        if keyword == "Feature":
            feature = pending
        elif keyword == "Rule":
            rule = pending
        elif keyword in ("Examples", "Scenarios") and outline:
            units.append((number, outline[1] | pending))
        else:  # a scenario or an outline
            if outline and not any(line_no > outline[0] for line_no, _ in units):
                units.append(outline)
            own = (number, feature | rule | pending)
            outline = own if keyword in ("Scenario Outline", "Scenario Template") else None
            if not outline:
                units.append(own)
        pending = set()
    if outline and not any(line_no > outline[0] for line_no, _ in units):
        units.append(outline)
    return units


def _story_ids(tags: set[str]) -> list[str]:
    names = [t[1:] for t in tags if STORY_UC.fullmatch(t)] or (["sanity"] if "@sanity" in tags else [])
    return [f"story-{n}" for n in names]


def _features(root: Path) -> dict[str, list[tuple[int, set[str]]]]:
    paths = sorted((root / STORIES / "features").glob("**/*.feature"))
    return {p.relative_to(root).as_posix(): story_units(p.read_text(encoding="utf-8")) for p in paths}


def story_files(root: Path) -> dict[str, list[str]]:
    """Each feature file with the ids that run its scenarios; none means no job can select it."""
    return {p: sorted({i for _, tags in units for i in _story_ids(tags)}) for p, units in _features(root).items()}


def own_stories(paths: list[str], root: Path) -> list[str]:
    """The stories a diff adds or reaches. A step, an ability or the runner may serve any story, so a change there
    picks every one; a changed feature file picks its own."""
    mine = [p for p in paths if p.startswith(STORIES) and not p.endswith((".md", ".test.mjs"))]
    shared = any(not p.startswith(f"{STORIES}features/") for p in mine)
    files = story_files(root)
    return sorted({i for path, ids in files.items() if shared or path in mine for i in ids})


def loose_stories(root: Path) -> int:
    """1, naming each, when a scenario or Examples block has no tag a job can select it by."""
    loose = [
        f"{path}:{line}"
        for path, units in _features(root).items()
        for line, tags in units or [(1, set[str]())]
        if not _story_ids(tags)
    ]
    for where in loose:
        print(f"ci_usecases: {where} has no @uc-<n> or @sanity tag, so no job can run it", file=sys.stderr)
    return 1 if loose else 0


def cap(
    chosen: list[str], own: list[str] | None = None, limit: int = MAX_PICK, newest: list[str] | None = None
) -> tuple[list[str], str]:
    """The pick when it fits. Over the limit: the diff's own use cases (all of them, even past the limit), then the rest
    up to the limit, and the message names what was left out. The rest goes in the order of `newest` (a full run: the
    newest merges' cases first), else in a fixed order (by hash of the id, so it does not shift when ids are added)."""
    own = list(own or [])
    merged = sorted(set(chosen) | set(own), key=_order)
    if len(merged) <= limit:
        return merged, ""
    rank = {uc: i for i, uc in enumerate(newest or [])}
    rest = sorted(
        (uc for uc in merged if uc not in own),
        key=lambda uc: (rank.get(uc, len(rank)), hashlib.sha1(uc.encode()).hexdigest()),
    )
    kept = set(own) | set(rest[: max(0, limit - len(own))])
    skipped = [uc for uc in merged if uc not in kept]
    return (
        [uc for uc in merged if uc in kept],
        f"{len(merged)} use cases affected, more than the {limit} one run fits: running the {len(own)} the diff adds "
        f"or changes{' or that are red on a full run' if newest is not None else ''} and {len(kept) - len(own)} "
        f"{'of the newest merges' if newest is not None else 'sampled'}; {len(skipped)} left to the nightly "
        "(nightly-usecases.yml): " + " ".join(skipped),
    )


def own_pick(paths: list[str], known: list[str], freed: dict[str, set[str] | None]) -> list[str]:
    """What a pull request has to show passing before it merges: the use cases it frees from the skip list and the ones
    whose script, page, story or shared helper it edits, as `uc` or, when only some of its layers, `uc:layer`. Nothing
    the file map or a shared step reaches."""
    stories = own_stories([p for p in paths if p.startswith(f"{STORIES}features/")], ROOT)
    own = merge_own(merge_own(own_layers(paths, known), freed), dict.fromkeys(stories))
    own = merge_own(own, helper_layers(paths, known, ROOT))
    rows = layers_of(REGISTRY.read_text(encoding="utf-8"))
    items: list[str] = []
    for uc in sorted(own, key=_order):
        row, touched = rows.get(quarantine.norm(uc), []), own[uc]
        run = row if touched is None else [layer for layer in row if layer in touched]
        items += [uc] if run == row else [f"{uc}:{layer}" for layer in run]
    return items


def pick(paths: list[str], mapping: dict[str, Any], known: list[str]) -> list[str]:
    chosen = affected_usecases.select(mapping, paths)["chosen"]
    return [uc for uc in known if uc in chosen]


def newest_merges(base: str, head: str, mapping: dict[str, Any], known: list[str]) -> list[str]:
    """The use cases of each merge from `head` back to `base`, newest merge first, each once."""
    log = ["git", "rev-list", "--first-parent", f"{base}..{head}"]
    commits = subprocess.run(log, cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    ordered: list[str] = []
    for commit in commits:
        paths = git_changed(f"{commit}^1", commit)
        ordered += [*own_layers(paths, known), *pick(paths, mapping, known)]
    return list(dict.fromkeys(ordered))


# A script that reaches the shared stack: through scratch(), by the default port of a service
# (`os.environ.get('OPS_AGENTS_PORT', '8700')`), by a literal address on those ports, or through the harness's local
# address book (`addresses("local")`, which `service_url` reads); only `make up` binds them.
SHARED_STACK = re.compile(
    r"\bscratch\(|OPS_[A-Z_]+_PORT['\"],\s*['\"]87\d{2}['\"]|127\.0\.0\.1:87\d{2}|\baddresses\(['\"]local['\"]\)|\bservice_url\("
)


def needs_stack(ids: list[str], root: Path = ROOT) -> bool:
    """True when a script of one of the ids reaches the shared stack: the runner starts nothing for it, it reaches the
    stack `make up` started, so a CI job starts that stack first and skips it when no id needs it. `uc-1:api` names
    one layer, `uc-1` every layer."""
    for item in ids:
        if item.startswith("story-"):
            return True  # `make uc` starts nothing
        uc, _, layer = item.partition(":")
        for path in (root / "docs/usecases").glob(f"**/scripts/test-{uc}-{layer or '*'}.*"):
            if SHARED_STACK.search(path.read_text(encoding="utf-8", errors="replace")):
                return True
    return False


def shard(items: list[str], spec: str) -> list[str]:
    """`I/N`: every Nth item from the Ith (1-based), so slices stay balanced as ids grow."""
    i, _, n = spec.partition("/")
    if not (i.isdigit() and n.isdigit() and 1 <= int(i) <= int(n)):
        raise SystemExit(f"ci_usecases: shard '{spec}' is not I/N with 1 <= I <= N")
    return items[int(i) - 1 :: int(n)]


def without_own(
    held: set[str],
    own: list[str] | dict[str, set[str] | None],
    layers: dict[str, list[str]] | None = None,
    keep: set[str] | None = None,
) -> set[str]:
    """The quarantine minus what the diff itself touched.

    A pull request's own use case gates it even while the nightly's red list holds it, but only on the layers the
    diff touched: an id it touched as a whole (a list names whole ids) loses every entry, and an id it touched on some
    layers loses those layers' entries while a bare entry becomes one per untouched layer of `layers`. An entry in
    `keep` (keep_when_touched) stays held whatever the diff touched."""
    mine = (
        {quarantine.norm(uc): None for uc in own}
        if isinstance(own, list)
        else {quarantine.norm(uc): lifted for uc, lifted in own.items()}
    )
    kept: set[str] = set()
    for h in held:
        base, _, layer = quarantine.norm(h).partition(":")
        if base not in mine or quarantine.norm(h) in (keep or set()):
            kept.add(h)
            continue
        lifted = mine[base]
        if lifted is not None:
            kept.update(f"{base}:{x}" for x in ([layer] if layer else (layers or {}).get(base, [])) if x not in lifted)
    return kept


def by_layer(ids: list[str], held: set[str], layers: dict[str, list[str]]) -> list[str]:
    """`ids` with each bare id that has a layer entry in `held` run as one item per layer. CI passes bare ids, and a
    bare run is covered only by a whole-use-case entry (quarantine.covers), so a use case with one parked layer runs
    its layers one at a time: the parked layer's run is covered and every other layer's run gates. A use case with no
    layer entry, or with a whole-use-case entry, runs bare as before, which keeps the number of runs where it was."""
    parked = {quarantine.norm(h).partition(":")[0] for h in held if ":" in h}
    whole = {quarantine.norm(h) for h in held if ":" not in h}
    out: list[str] = []
    for uc in ids:
        base = quarantine.norm(uc)
        split = ":" not in uc and base in parked and base not in whole and bool(layers.get(base))
        out += [f"{uc}:{x}" for x in layers[base]] if split else [uc]
    return out


def classify(results: list[dict[str, Any]], held: set[str]) -> list[dict[str, Any]]:
    for r in results:
        r["status"] = "passed" if r["code"] == 0 else ("quarantined" if quarantine.covers(held, r["id"]) else "failed")
    return results


RUN_HEADER = re.compile(r"^== \S+ (\w+): ")
# `FAIL <check>: <detail>` from a script, or the runner's `  FAILED  <reason>` for a script that died without one.
RED_LINE = re.compile(r"^(?:FAIL|  FAILED) +(.+)")
# What follows a check's name: `: <detail>`, or `  [<detail>]` from the scripts that print it in brackets.
DETAIL = re.compile(r": |  \[")
# An address, a mail address, or a run of 12 and more characters that is no plain lowercase word (a token, a key, an id,
# a path). A name such as agents-service is hidden too: a token can be made of letters and hyphens alone.
PRIVATE = re.compile(r"\S*(?:@|://)\S*|\d{1,3}(?:\.\d{1,3}){3}|(?![a-z]+(?![\w./+=-]))[\w./+=-]{12,}")
# The mask's time grows with the square of an unbroken run, so a name is cut before it is masked and again after.
NAME_LENGTH = 1_000
WHY_LENGTH = 120


def why(log: Path, code: int) -> str:
    """The first check that failed in a use case's log, with its layer and line. The night's issue is public and a
    check's detail can hold a reply, a person's data or a token, so the check's name is all that is taken, with
    addresses and long codes masked and cut to WHY_LENGTH. A log that cannot be read is said to be so: the shard's
    other cases still run."""
    layer = ""
    try:
        lines = log.read_text(errors="replace").splitlines() if log.exists() else []
    except OSError:
        return "log could not be read"
    for number, line in enumerate(lines, 1):
        if header := RUN_HEADER.match(line):
            layer = f"{header[1]}, "
        elif red := RED_LINE.match(line):
            name = PRIVATE.sub("[hidden]", DETAIL.split(red[1])[0][:NAME_LENGTH]).replace("`", "'")
            return f"{layer}line {number}: {name[:WHY_LENGTH].rstrip()}"
    return "cut off at its time limit" if code == 124 else "no failed check in its log"


def report_md(results: list[dict[str, Any]], shards_seen: int, shards_expected: int, run_url: str = "") -> str:
    """The night's record: failures first, one `FAILED` line each and under it the check that failed first, then the
    quarantined ones and the counts."""
    failed = [r for r in results if r["status"] == "failed"]
    held = [r for r in results if r["status"] == "quarantined"]
    lines = [f"Nightly use cases on develop: {len(results)} ran, {len(failed)} failed, {len(held)} quarantined."]
    if run_url:
        lines.append(f"Run: {run_url}")
    if shards_seen < shards_expected:
        lines.append(f"FAILED shards: only {shards_seen} of {shards_expected} wrote a result file.")
    for r in failed:
        lines.append(f"FAILED {r['id']}  log {r.get('log', '')}")
        if r.get("why"):
            # A code span, so a name in it mentions nobody and links no issue.
            lines.append(f"  `{r['why']}`")
    lines += [f"quarantined {r['id']}" for r in held]
    return "\n".join(lines)


def git_changed(base: str, head: str) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...{head}"], cwd=ROOT, check=True, capture_output=True, text=True
    )
    return [p for p in out.stdout.splitlines() if p]


def write_results(path: str | None, results: list[dict[str, Any]]) -> None:
    if path:
        atomic_json.write_json(path, {"results": results})


def run_ids(
    ids: list[str], slots: int, timeout: int, *, held: set[str], out: str | None = None
) -> list[dict[str, Any]]:
    """Runs the ids and rewrites the result file after each one finishes, so a run cut off by the job's time limit
    still leaves every result so far."""
    usecase_batch.LOGS.mkdir(parents=True, exist_ok=True)

    # A story run writes fixed paths (result.json, the generated specs), so stories take turns.
    turn = threading.Lock()

    def one(item: str) -> dict[str, Any]:
        with turn if item.startswith("story-") else contextlib.nullcontext():
            _, code, waited, ran, log = usecase_batch.run(item, timeout)
        done = {"id": item, "code": code, "seconds": round(waited + ran), "log": usecase_batch.shown(log)}
        return done if code == 0 else {**done, "why": why(log, code)}

    # What ci_clock.py reads as picked, by layer: the line stops a case whose layers all passed from being owed again,
    # since the shard's own pick names the case alone and no result line does.
    print(f"ci_usecases: running use cases: {' '.join(ids)}", flush=True)
    done: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=slots) as pool:
        for fut in as_completed([pool.submit(one, i) for i in ids]):
            done.append(fut.result())
            classify([done[-1]], held)
            print(
                f"{done[-1]['status'].upper():13} {done[-1]['id']:12} {done[-1]['seconds']:5}s  {done[-1]['log']}",
                flush=True,
            )
            if "why" in done[-1]:
                print(f"  `{done[-1]['why']}`", flush=True)
            write_results(out, done)
    return done


QUARANTINE_FILE = "config/quarantine.json"


def quarantine_data(ref: str) -> dict[str, Any]:
    """The quarantine list a run honours. A pull request run names `ref` (its base branch) and reads only that branch's
    list, so a quarantine merged there helps open pull requests without a merge, and a pull request's own additions
    take effect after it merges. With no `ref` (merge queue and develop runs, whose tree is develop-based) the
    checked-out list is read. A ref that cannot supply the file stops the run."""
    if not ref:
        return quarantine.load(ROOT / QUARANTINE_FILE)
    shown = subprocess.run(
        ["git", "show", f"{ref}:{QUARANTINE_FILE}"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if shown.returncode != 0:
        raise SystemExit(f"ci_usecases: cannot read {QUARANTINE_FILE} from {ref}: {shown.stderr.strip()}")
    return json.loads(shown.stdout)


def unparked(
    was: dict[str, Any], now: dict[str, Any], registry: str, *, known: list[str]
) -> dict[str, set[str] | None]:
    """The use cases whose parking a diff removes or narrows, each with the layers it frees. A pull request that
    unparks a use case has to show it passing, so these run like the diff's own use cases. An entry the diff adds,
    extends or widens parks, and runs nothing: a layer another entry of the new list still holds stays held."""
    held_was, held_now = quarantine.active(was), quarantine.active(now)
    layers = layers_of(registry)
    still: dict[str, set[str]] = {}
    for held in held_now:
        uc, _, layer = quarantine.norm(held).partition(":")
        still.setdefault(uc, set()).add(layer)  # "" is the whole use case
    freed: dict[str, set[str] | None] = {}
    for entry in held_was - held_now:
        uc, _, layer = quarantine.norm(entry).partition(":")
        # A story is no registry row; `make uc` runs it at every layer.
        row = set(layers.get(uc, [])) or ({"api", "sdk", "ui"} if uc.startswith("story-") else set[str]())
        got = ({layer} if layer else row) & row
        got = set() if "" in still.get(uc, set()) else got - still.get(uc, set())
        if got:
            freed[uc] = (freed.get(uc) or set()) | got
    return {uc: freed[quarantine.norm(uc)] for uc in known if quarantine.norm(uc) in freed}


def re_rowed(was_registry: str, now_registry: str, now: dict[str, Any], *, known: list[str]) -> list[str]:
    """The use cases whose registry row (layers or status) a diff changes while no entry of the new list parks them.
    They are picked like any affected use case, so the cap may leave some for the nightly. A ref that cannot supply
    the registry says nothing about its rows."""
    if not was_registry or not now_registry:
        return []
    parked = {quarantine.norm(h).partition(":")[0] for h in quarantine.active(now)}
    was_rows = {uc: (lay, status) for uc, lay, status in _rows(was_registry)}
    changed = {uc for uc, lay, status in _rows(now_registry) if was_rows.get(uc) != (lay, status)} - parked
    return [uc for uc in known if quarantine.norm(uc) in changed]


def new_layers(
    was_registry: str, now_registry: str, now: dict[str, Any], *, known: list[str]
) -> dict[str, set[str] | None]:
    """The layers a diff's index rows add: every layer of a row that is new or had a status in NOT_RUN, else the ones
    the row gained, less what the new skip list holds. Nothing else runs them before the merge. A ref that cannot
    supply the index says nothing about its rows."""
    if not was_registry or not now_registry:
        return {}
    ran = {quarantine.norm(uc) for uc in runnable(was_registry)}
    was, rows, held = layers_of(was_registry), layers_of(now_registry), quarantine.active(now)
    added: dict[str, set[str] | None] = {}
    for uc in known:
        key = quarantine.norm(uc)
        gained = set(rows.get(key, [])) - (set(was.get(key, [])) if key in ran else set[str]())
        free = {layer for layer in gained if not quarantine.covers(held, f"{uc}:{layer}")}
        if free:
            added[uc] = free
    return added


def _rows(registry: str) -> list[tuple[str, str, str]]:
    """Each registry row as (normalised id, layers, status)."""
    return [(quarantine.norm(m.group(1)), m.group(2), m.group(3)) for m in map(ROW.match, registry.splitlines()) if m]


def merge_own(a: dict[str, set[str] | None], b: dict[str, set[str] | None]) -> dict[str, set[str] | None]:
    """Two sets of touched layers joined: a use case touched as a whole (None) stays whole."""
    out = dict(a)
    for uc, layers in b.items():
        whole = layers is None or (uc in out and out[uc] is None)
        out[uc] = None if whole else (out.get(uc) or set()) | (layers or set())
    return out


def reopened_between(base: str, head: str, known: list[str]) -> tuple[dict[str, set[str] | None], list[str]]:
    """What the lists and registries at `base` and at `head` change: the use cases unparked, with the layers freed, and
    the ones whose row changed. `base` is the commit the change's own diff starts from (scripts/ci-own-base.sh), so an
    entry or row develop gained since the branch forked is not the branch's change."""
    was, now = quarantine_data(base), quarantine_data(head)
    known = known + sorted({i for ids in story_files(ROOT).values() for i in ids})
    was_registry, now_registry = affected_usecases.registry_text(base), affected_usecases.registry_text(head)
    return (
        unparked(was, now, now_registry, known=known),
        re_rowed(was_registry, now_registry, now, known=known),
    )


def _quarantine_cases() -> list[bool]:
    """develop gains a quarantine after the branch forked, and the branch adds one of its own."""

    def g(tmp: str, *a: str) -> str:
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a]
        return subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, check=True).stdout.strip()

    def ids(d: dict[str, Any]) -> list[str]:
        return [e["id"] for e in d["entries"]]

    def write(path: Path, *uids: str) -> None:
        path.write_text(json.dumps({"entries": [{"id": u, "owner": "a", "expires": "2999-01-01"} for u in uids]}))

    global ROOT  # noqa: PLW0603 (the temp repo stands in for the checkout)
    real_root = ROOT
    with tempfile.TemporaryDirectory() as tmp:
        qf = Path(tmp) / QUARANTINE_FILE
        qf.parent.mkdir()
        write(qf)
        g(tmp, "init", "-q", "-b", "develop")
        g(tmp, "add", ".")
        g(tmp, "commit", "-q", "-m", "base")
        fork = g(tmp, "rev-parse", "HEAD")
        write(qf, "uc-9")
        g(tmp, "commit", "-q", "-am", "develop quarantines uc-9")
        g(tmp, "checkout", "-q", "-b", "feature", fork)
        (Path(tmp) / "x.txt").write_text("x")
        g(tmp, "add", ".")
        g(tmp, "commit", "-q", "-m", "feature work")
        ROOT = Path(tmp)
        try:
            checked_out = ids(quarantine_data(""))  # merge queue and develop runs: the tree is develop-based
            from_develop = ids(quarantine_data("develop"))  # pull request: develop's list
            write(qf, "uc-7")
            g(tmp, "commit", "-q", "-am", "feature quarantines uc-7")
            own = ids(quarantine_data("develop"))  # the branch's own additions are never read
            seen: list[set[str]] = []
            real_run_ids = run_ids
            globals()["run_ids"] = lambda _ids, _slots, _timeout, held, out: seen.append(held) or []
            try:
                main(["run", "--quarantine-ref", "develop", "--base", fork, "uc-1"])  # the real entry point
            finally:
                globals()["run_ids"] = real_run_ids
            own_through_main = [r["status"] for r in classify([{"id": "uc-7", "code": 1}], seen[0])] == ["failed"]
        finally:
            ROOT = real_root
    return [checked_out == [], from_develop == ["uc-9"], own == ["uc-9"], own_through_main]


def self_test() -> int:
    registry = (
        "| uc-001 | s | A | api | passing |\n| uc-002 | s | B | api, ui | draft |\n| uc-010 | s | C | ui | failing |\n"
        "| uc-003 | s | D | api | retired |\n| uc-004 | s | E |  | page |\n"
        "| uc-005 | s | F | api | api passing machine |\n"
    )
    mapping = {
        "ignore": ["docs/**"],
        "rules": [
            {"row": "kb", "globs": ["services/kb/**"], "usecases": ["uc-001", "uc-002"]},
            {"row": "ui", "globs": ["apps/console/src/app/a/**"], "usecases": ["uc-010"]},
        ],
    }
    known = runnable(registry)
    named = runnable("| uc-workflows-2 | s | A | api | passing |\n| uc-007 | s | B | ui | failing |\n")
    held = quarantine.active(
        {
            "entries": [
                {"id": "uc-010:ui", "owner": "a", "expires": "2999-01-01"},
                {"id": "uc-1", "owner": "a", "expires": "2999-01-01"},
                {"id": "uc-2", "owner": "a", "expires": "2000-01-01"},
            ]
        }
    )
    results = classify(
        [
            {"id": "uc-010:ui", "code": 1},
            {"id": "uc-010:api", "code": 1},
            {"id": "uc-001", "code": 0},
            {"id": "uc-1", "code": 1},
            {"id": "uc-010", "code": 1},  # a bare run is not covered by a layer entry
            {"id": "uc-2", "code": 1},  # an entry past its date covers nothing
        ],
        held,
    )
    ok = [
        known == ["uc-001", "uc-010"],  # draft, retired, page and machine rows have nothing to run
        pick(["services/kb/x.py"], mapping, known) == ["uc-001"],  # uc-002 is draft, so it is dropped
        pick(["apps/console/src/app/a/page.tsx", "services/kb/y.py"], mapping, known) == ["uc-001", "uc-010"],
        pick(["docs/x.md", "README.md"], mapping, known) == [],  # a docs-only diff runs no use case
        [r["status"] for r in results]
        == ["quarantined", "failed", "passed", "quarantined", "failed", "failed"],  # layer-exact; a passed date gates
        by_layer(["uc-010", "uc-1", "uc-001"], held, {"uc-10": ["api", "ui"], "uc-1": ["api"]})
        == ["uc-010:api", "uc-010:ui", "uc-1", "uc-001"],  # only a use case with a parked layer runs layer by layer
        named == ["uc-007", "uc-workflows-2"],  # a named id runs too, after the numbered ones
        cap(["uc-1", "uc-2", "uc-3"], [], 5) == (["uc-1", "uc-2", "uc-3"], ""),
        cap(["uc-1", "uc-2", "uc-3"], [], 2)[0] == cap(["uc-1", "uc-2", "uc-3"], [], 2)[0]
        and len(cap(["uc-1", "uc-2", "uc-3"], [], 2)[0]) == 2
        and "nightly" in cap(["uc-1", "uc-2", "uc-3"], [], 2)[1],
        "uc-3" in cap(["uc-1", "uc-2", "uc-3"], ["uc-3"], 2)[0],  # the diff's own use case is never the one left out
        shard(["a", "b", "c", "d", "e"], "2/3") == ["b", "e"],
        sorted(x for i in (1, 2, 3) for x in shard(list("abcdefg"), f"{i}/3")) == list("abcdefg"),
    ]
    rep = report_md(results, 1, 2)
    ok.append(rep.count("FAILED uc-") == 3 and "quarantined uc-010:ui" in rep and "FAILED shards: only 1 of 2" in rep)
    ok += _quarantine_cases()
    ok.append("FAILED" not in report_md([{"id": "uc-1", "status": "passed", "log": ""}], 2, 2))
    try:
        shard(["a"], "4/3")
        ok.append(False)
    except SystemExit:
        ok.append(True)
    with tempfile.TemporaryDirectory() as tmp:
        seen: list[int] = []
        real_run, real_logs = usecase_batch.run, usecase_batch.LOGS
        out = Path(tmp) / "r.json"

        def fake(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
            # uc-2 waits (at most 5 s) for uc-1's result to reach the file while the run is still going.
            if item == "uc-2":
                for _ in range(100):
                    if out.exists() and json.loads(out.read_text())["results"]:
                        seen.append(1)
                        break
                    time.sleep(0.05)
            return item, 0, 0.0, 0.0, Path(tmp) / "x.log"

        usecase_batch.run, usecase_batch.LOGS = fake, Path(tmp)  # type: ignore[assignment]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(
                    ["run", "--slots", "1", "--out", str(out), "uc-1", "uc-2"]
                )  # the real entry, arguments and all
        except TypeError:
            code = -1
        finally:
            usecase_batch.run, usecase_batch.LOGS = real_run, real_logs
        ok.append(code == 0 and seen == [1] and len(json.loads(out.read_text())["results"]) == 2)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "none.json"
        real_changed, real_reopened = globals()["git_changed"], globals()["reopened_between"]
        globals()["git_changed"] = lambda base, head: ["docs/x.md"]  # a diff that affects no use case
        globals()["reopened_between"] = lambda base, head, known: ({}, [])  # nor unparks or re-rows one
        buf, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                pick_code = main(["pick"])
                picked = buf.getvalue()
                run_code = main(["run", "--out", str(out)])  # no ids: what CI passes when the pick is empty
        except SystemExit as e:  # argparse refusing the empty list
            pick_code = run_code = int(e.code or 0)
        finally:
            globals()["git_changed"], globals()["reopened_between"] = real_changed, real_reopened
        # An empty pick prints nothing: a blank line becomes the output " ", which is not empty to the workflow's `if`.
        ok.append(picked == "" and pick_code == 0 and run_code == 0)
        ok.append(out.exists() and json.loads(out.read_text())["results"] == [])
    with tempfile.TemporaryDirectory() as tmp:
        scripts = Path(tmp) / "docs/usecases/svc/scripts"
        scripts.mkdir(parents=True)
        (scripts / "test-uc-7-api.py").write_text("with scratch() as run, client('kb') as api: pass\n")
        (scripts / "test-uc-7-ui.ts").write_text("// no data of its own\n")
        (scripts / "test-uc-70-api.py").write_text("with scratch() as run: pass\n")
        (scripts / "test-uc-8-api.py").write_text("with own_stack() as api: pass\n")
        (scripts / "test-uc-11-api.py").write_text(
            "AGENTS = f\"http://127.0.0.1:{os.environ.get('OPS_AGENTS_PORT', '8700')}\"\n"
        )
        (scripts / "test-uc-12-api.py").write_text("MAIL = os.environ.get('OPS_MAILPIT_PORT', '8025')\n")
        (scripts / "test-uc-13-sdk.py").write_text('urls = api_as.addresses("local")\n')
        (scripts / "test-uc-14-api.py").write_text("r = httpx.get(f\"{service_url('platform')}/v1/me\")\n")
        (scripts / "test-uc-15-ui.mjs").write_text("const agents = SHARED ? 'http://127.0.0.1:8700' : T.agents;\n")
        ok += [
            needs_stack(["uc-13"], Path(tmp)),  # the local address book is the shared stack's ports
            needs_stack(["uc-14"], Path(tmp)),  # so is a service url, which reads it
            needs_stack(["uc-15"], Path(tmp)),  # and a literal address on the stack's ports
            not needs_stack(["uc-12"], Path(tmp)),  # Mailpit's port is not one of the stack's service ports
            needs_stack(["uc-11"], Path(tmp)),  # a service reached by its default port is the shared stack too
            needs_stack(["uc-7"], Path(tmp)),  # one layer holds scratch(): the stack is needed
            not needs_stack(["uc-7:ui"], Path(tmp)),  # a named layer is judged alone
            not needs_stack(["uc-8", "uc-9"], Path(tmp)),  # a script that starts its own services, and one with no file
            not needs_stack(["uc-70x"], Path(tmp)) and not needs_stack([], Path(tmp)),  # ids match whole, none is none
        ]
    bad = [i for i, good in enumerate(ok) if not good]
    print("ci_usecases self-test: " + ("ok" if not bad else f"FAILED assertions {bad}"))
    return 0 if all(ok) else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick")
    p.add_argument("--base", default="origin/develop")
    p.add_argument("--head", default="HEAD")
    p.add_argument(
        "--shard", default="1/1", help="print only the Ith of N slices of the pick (the job's parallel runners)"
    )
    p.add_argument("--full-run", action="store_true", help="a full run of develop: over the limit, newest merges first")
    p.add_argument("--owed", default="", help="use case ids red on a full run since the base, run whatever changed")
    p.add_argument("--own", action="store_true", help="only what the diff frees, edits, edits a helper of or adds")
    p.add_argument(
        "--paths", help="--own on the changed paths this file lists, with no base to read a freed or added one from"
    )
    a = sub.add_parser("all")
    a.add_argument("--shard", default="1/1")
    r = sub.add_parser("run")
    r.add_argument("--shard", default="1/1")
    r.add_argument("--slots", type=int, default=3)
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--out")
    r.add_argument("--quarantine-ref", default="", help="read the quarantine list from this ref (a pull request run)")
    r.add_argument("--base", help="the pull request's base: the layers its diff adds or changes are never quarantined")
    r.add_argument(
        "--no-gate", action="store_true", help="exit 0 whatever failed (the nightly records, it does not gate)"
    )
    r.add_argument("ids", nargs="*")
    sub.add_parser("stories", help="red when a feature file has no tag a job can select it by")
    ns = sub.add_parser("needs-stack")
    ns.add_argument("ids", nargs="*")
    n = sub.add_parser("report")
    n.add_argument("dir")
    n.add_argument("--expected", type=int, default=8)
    n.add_argument("--run-url", default="")
    args = ap.parse_args(argv)
    if args.cmd == "needs-stack":
        return 0 if needs_stack(args.ids) else 1
    if args.cmd == "stories":
        return loose_stories(ROOT)
    known = runnable(REGISTRY.read_text(encoding="utf-8"))
    if args.cmd == "pick" and args.own:
        paths = (
            Path(args.paths).read_text(encoding="utf-8").split() if args.paths else git_changed(args.base, args.head)
        )
        freed: dict[str, set[str] | None] = {}
        if QUARANTINE_FILE in paths and not args.paths:
            freed = reopened_between(args.base, args.head, known)[0]
        if affected_usecases.REGISTRY in paths:
            if args.paths:
                print(
                    f"ci_usecases: {affected_usecases.REGISTRY} changed, and a list of paths has no base to tell a new "
                    "row or layer from: none is picked for it",
                    file=sys.stderr,
                )
            else:
                was, now = (affected_usecases.registry_text(ref) for ref in (args.base, args.head))
                freed = merge_own(freed, new_layers(was, now, quarantine_data(args.head), known=known))
        items = own_pick(paths, known, freed)
        print(f"ci_usecases: the change's own use cases: {' '.join(items) or 'none'}", file=sys.stderr)
        cases = list(dict.fromkeys(i.partition(":")[0] for i in items))
        if len(cases) > MAX_PICK:
            print(
                f"ci_usecases: {len(cases)} use cases, more than the {MAX_PICK} one run fits: all run, none is left "
                f"out: {' '.join(cases)}",
                file=sys.stderr,
            )
        for item in shard(items, args.shard):
            print(item)
        return 0
    if args.cmd == "pick":
        paths = git_changed(args.base, args.head)
        chosen = pick(paths, affected_usecases.load_map(), known)
        freed, re_rowed_ids = reopened_between(args.base, args.head, known)
        stories = own_stories(paths, ROOT)
        if any(p.startswith(STORIES) for p in paths) and loose_stories(ROOT):
            return 1
        own = list(dict.fromkeys([*merge_own(own_layers(paths, known), freed), *stories]))
        stories_known = {i for ids in story_files(ROOT).values() for i in ids}
        owed = [uc for uc in args.owed.split() if uc in known or uc in stories_known]
        chosen = sorted(set(chosen) | set(own) | set(re_rowed_ids) | set(owed), key=_order)
        print(
            f"ci_usecases: {len(paths)} files changed, {len(chosen)} use cases, {len(own)} of them the diff's own"
            + (f", {len(owed)} red on a full run since: {' '.join(owed)}" if owed else ""),
            file=sys.stderr,
        )
        newest = newest_merges(args.base, args.head, affected_usecases.load_map(), known) if args.full_run else None
        chosen, why = cap(chosen, list(dict.fromkeys([*own, *owed])), newest=newest)
        if why:
            print(f"ci_usecases: {why}", file=sys.stderr)
        chosen = shard(chosen, args.shard)
        if chosen:
            print("\n".join(chosen))
        return 0
    if args.cmd == "all":
        every = known + sorted({i for ids in story_files(ROOT).values() for i in ids})
        print("\n".join(shard(every, args.shard)))
        return 0
    if args.cmd == "report":
        files = sorted(Path(args.dir).glob("**/shard.json"))
        rows = [x for f in files for x in json.loads(f.read_text(encoding="utf-8"))["results"]]
        print(report_md(rows, len(files), args.expected, args.run_url))
        return 0
    ids = shard(args.ids, args.shard)
    if not ids:
        print("ci_usecases: no use cases to run")
        write_results(args.out, [])
        return 0
    listed = quarantine_data(args.quarantine_ref)
    held = quarantine.active(listed)
    layers = layers_of(REGISTRY.read_text(encoding="utf-8"))
    if args.base:
        changed = git_changed(args.base, "HEAD")
        own = merge_own(own_layers(changed, known), reopened_between(args.base, "HEAD", known)[0])
        # A story is the change's own when its feature file changed, not when a step every story shares did.
        features = [p for p in changed if p.startswith(f"{STORIES}features/")]
        own.update(dict.fromkeys(own_stories(features, ROOT)))
        # A case the branch takes off the list is not kept held by the base's keep_when_touched on the removed entry.
        removed = quarantine.active(quarantine_data(args.base)) - quarantine.active(quarantine_data("HEAD"))
        keep = quarantine.kept_when_touched(listed) - {quarantine.norm(e) for e in removed}
        held = without_own(held, own, layers, keep)
    ids = by_layer(ids, held, layers)
    # A cloud box (OPS_BOX=1) has 8 cores and 8 GB: more than two runs at once drove one to load 123.
    slots = min(args.slots, 2) if os.environ.get("OPS_BOX") == "1" else args.slots
    results = run_ids(ids, slots, args.timeout, held=held, out=args.out)
    failed = [x for x in results if x["status"] == "failed"]
    print(
        f"{sum(x['status'] == 'passed' for x in results)} passed, {len(failed)} failed, "
        f"{sum(x['status'] == 'quarantined' for x in results)} quarantined"
    )
    return 1 if failed and not args.no_gate else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
