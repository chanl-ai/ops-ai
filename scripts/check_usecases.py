"""Lint every use case under docs/usecases: layout, doc-grade code tabs, a check that can fail, and red evidence.

  python3 scripts/check_usecases.py [--root <tree>] [--baseline <file>] [--ledger <file>]   # the lint (make usecase-lint)
  python3 scripts/check_usecases.py --deployed [--write]   # which api scripts may run on staging; --write marks the safe ones
  python3 scripts/check_usecases.py --self-test            # one bad fixture per rule, and a good one that passes
  python3 scripts/check_usecases.py --commits              # the draft rows added to the baseline, by its history

Rules (each finding is `<rule> <where>: <detail>`):

  layout        A page sits in a job folder (docs/usecases/<area>/<job>/page.md with only the job folder's known files), is named in lower-case kebab-case, carries `| Id | `uc-NNN` |` that the
                registry lists, and has its sections in order: Who is in it, Before you start, Steps, What proves it.
                A page in a service folder (agents-service/ and the rest) or flat as <area>/<topic>.md is the old
                layout: counted, never failed on layout; it moves into a job folder in batches.
  style         The Python, TypeScript and CLI tabs publish as how-to pages (the `usecases` skill, "Doc-grade
                SDK and CLI code"): at most 40 lines a tab block, no placeholder names (test1, foo), no test harness in
                sight, a why-comment in each step's code, and "What proves it" names the step that fails.
  check         A use case names at least one check that can fail. A script or page whose checks are all `True`, or
                all a status 200 test, or that has none, is vacuous.
  red-evidence  The use-case ledger (ledger.json, kept outside this repo) holds last_red for the use case. The
                ledger is private and absent in CI, so the rule runs only when --ledger or OPS_USECASE_LEDGER names it.
  draft         CI and the nightly leave out a row marked draft (ci_usecases.NOT_RUN; `make usecase-test` still runs
                it), so one with a layer script, or a page with code tabs for a layer it lists, is set current. The rows that wait are listed in the baseline; `--commits`
                reads its history, where a `draft` row added needs a maintainer's review.
  deployed-only CI and the nightly leave out a row marked deployed-only as well, so the mark names an issue
                (`deployed-only #12`) and every script of such a row is a
                Node script that refuses to start without STG_ORIGIN (requireStagingOrigin) before it does anything.

  test-id       Every test id a script writes out is one the console, the website chat or a shared package can draw
                (scripts/usecase_test_ids.py): a count of an id nobody draws passes whatever the page shows.

Findings listed in scripts/usecase-lint-baseline.txt (`<rule> <where>: <reason>`) are tolerated; the file only shrinks:
an entry that no longer fails is an error, so it is deleted when the fault is fixed.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docs" / "usecases" / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline_history
from ci_usecases import DEPLOYED_ONLY
from deployed_guard import MODEL_ROUTE, mark_layers
from usecase_test_ids import undrawn

USECASES = "docs/usecases"
BASELINE = "scripts/usecase-lint-baseline.txt"
AREAS = {
    "agents",
    "chat",
    "files-and-documents",
    "human-tasks",
    "knowledge",
    "models",
    "people-and-access",
    "start",
    "team-admin",
    "tools-and-apps",
    "usage-and-billing",
    "workflows",
}
LEGACY = re.compile(r"^(.+-service|console)$")
SECTIONS = ["who is in it", "before you start", "steps", "what proves it"]
JOB_FILES = {"page.md", "ui.mjs", "sdk.py", "sdk.ts", "cli.sh", "api.py", "fixtures.py", "fixtures.ts", "fixtures.sh"}
TABS = {"Python", "TypeScript", "CLI", "MCP"}
# The layer each tab of a page runs as (packages/usecase-runner/src/page.ts, LAYER_TABS).
TAB_LAYER = {"Python": "sdk", "TypeScript": "sdk", "CLI": "cli", "MCP": "mcp"}
# The commit the list of draft rows began at: every `draft` row added after it is a rise.
DRAFTS_BEGAN = "d829d8172f76f217e138833229549240e4c4fa6b"
MAX_TAB_LINES = 40
PLACEHOLDER = re.compile(r"\b(foo|bar|baz|test\d+|asdf|lorem|dummy|my_?agent|myagent)\b", re.IGNORECASE)
HARNESS = re.compile(
    r"usecase_harness|usecase-runner|withUiStack|evidenceDir|evidence_dir|OPS_USECASE_|OPS_EVIDENCE|127\.0\.0\.1|localhost"
    r"|subprocess|tempfile|mkdtemp|scripted_server|fake_openai|\bcheck\(|\bfinish\(\)",
)
FENCE = re.compile(r"^```\w*.*\btab=\"([^\"]+)\"")
COMMENT = {"Python": "#", "CLI": "#", "MCP": "#", "TypeScript": "//"}
ID_ROW = re.compile(r"^\| Id \| `(uc-(?:\d{3,}|[a-z]+-\d+))` \|", re.M)
SCRIPT = re.compile(r"^test-(uc-(?:\d{3,}|[a-z]+-\d+))-([a-z]+)\.(py|mjs)$")


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    detail: str

    def key(self) -> str:
        return f"{self.rule} {self.where}"

    def __str__(self) -> str:
        return f"{self.key()}: {self.detail}"


# ---- registry -----------------------------------------------------------------------------------------------------


def registry_rows(readme: str) -> dict[str, dict[str, str]]:
    """The README registry: id -> columns. Rows end at the first non-table line after the header."""
    rows: dict[str, dict[str, str]] = {}
    lines = readme.splitlines()
    for i, line in enumerate(lines):
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if [c.lower() for c in cells[:5]] == ["id", "service", "title", "layers", "status"]:
            head = [c.lower() for c in cells]
            for row in lines[i + 2 :]:
                if not row.startswith("|"):
                    break
                vals = [c.strip().strip("`") for c in row.strip().strip("|").split("|")]
                rows[vals[0]] = dict(zip(head, vals, strict=False))
            break
    return rows


# ---- pages --------------------------------------------------------------------------------------------------------


@dataclass
class Block:
    tab: str
    code: str
    line: int
    step: int | None  # None under "Before you start"


def parse_page(text: str) -> tuple[list[tuple[str, int]], list[Block], dict[int, str], str]:
    """(sections with their lines, code blocks, step titles, the text of What proves it)."""
    lines = text.splitlines()
    sections: list[tuple[str, int]] = []
    blocks: list[Block] = []
    steps: dict[int, str] = {}
    proves: list[str] = []
    section, step = "", None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^## (.+)", line)
        if m:
            section, step = m.group(1).strip().lower(), None
            sections.append((section, i + 1))
        m = re.match(r"^### (\d+)\. (.+)", line)
        if m and section == "steps":
            step = int(m.group(1))
            steps[step] = m.group(2)
        f = FENCE.match(line)
        if f:
            end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("```")), len(lines))
            blocks.append(Block(f.group(1), "\n".join(lines[i + 1 : end]), i + 2, step if section == "steps" else None))
            if section not in {"before you start", "steps"}:
                blocks.pop()
            i = end
        elif section == "what proves it":
            proves.append(line)
        i += 1
    return sections, blocks, steps, "\n".join(proves)


def trivial_python(test: ast.expr) -> bool:
    """A check that cannot fail: a constant, or only a status 200 comparison."""
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, right = test.left, test.comparators[0]
        status = isinstance(left, ast.Attribute) and left.attr in ("status_code", "status")
        if status and isinstance(test.ops[0], ast.Eq) and isinstance(right, ast.Constant) and right.value == 200:
            return True
        if status and isinstance(test.ops[0], ast.In) and isinstance(right, ast.Tuple | ast.List):
            return all(isinstance(e, ast.Constant) and e.value == 200 for e in right.elts)
    return False


def python_checks(code: str) -> list[bool] | None:
    """For each check( or assert in `code`: can it fail? None when the code does not parse."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    out: list[bool] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            out.append(not trivial_python(node.test))
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name == "check" and len(node.args) >= 2:
                out.append(not trivial_python(node.args[1]))
            elif name == "raises" and isinstance(fn, ast.Attribute):
                out.append(True)
    return out


JS_CHECK = re.compile(r"\bcheck\(\s*(?:`[^`]*`|'[^']*'|\"[^\"]*\")\s*,\s*([^,;\n]+)")
JS_TRIVIAL = re.compile(r"^\s*(true|[\w.?]*\.(?:status|statusCode)\s*===?\s*200)\s*\)?\s*$")


# Playwright's isVisible ignores its timeout and answers at once, so a check on it races the page.
TIMED_PEEK = re.compile(r"\.isVisible\(\s*\{[^}]*\btimeout\b")


def js_checks(code: str) -> list[bool]:
    out = [not JS_TRIVIAL.match(m.group(1).rstrip()) for m in JS_CHECK.finditer(code)]
    out += [not re.match(r"\s*true\s*[,)]", m.group(1)) for m in re.finditer(r"\bassert(?:\.\w+)?\(\s*([^;\n]+)", code)]
    return out


CLI_CHECK = re.compile(r"jq -e|grep -q|\btest -|\[\[|\bexit 1\b|\|\| *(?:exit|false)")


# ---- the lint -----------------------------------------------------------------------------------------------------


def page_paths(root: Path) -> list[Path]:
    base = root / USECASES
    out: list[Path] = []
    if not base.is_dir():
        return out
    for area in sorted(p for p in base.iterdir() if p.is_dir()):
        if area.name in ("lib", "media"):
            continue
        out += sorted(area.glob("*.md"))
        out += sorted(area.glob("*/page.md"))
    return out


# The line packages/usecase-runner/src/scaffold.ts writes into a new script, which fails until the steps are written.
SCAFFOLD_STUB = re.compile(r"""check\(\s*["']1 script written["'],\s*False\b""")


# A call at a script's top level, ahead of everything that waits or starts a browser.
DEPLOYED_GUARD = re.compile(r"^(?:const \w+ = )?requireStagingOrigin\(process\.env\.STG_ORIGIN\);", re.MULTILINE)
WORK = re.compile(r"^(?!\s*//).*?(?:\bawait\b|\.launch\()", re.MULTILINE)


# The mark names the issue that keeps the row's owner: `deployed-only #770`.
DEPLOYED_MARK = re.compile(rf"(?:^|\s){DEPLOYED_ONLY} #\d+(?:\s|$)")


def refuses_first(script: str) -> bool:
    guard = DEPLOYED_GUARD.search(script)
    return guard is not None and WORK.search(script[: guard.start()]) is None


def lint(root: Path, ledger: Mapping[str, Mapping[str, object]] | None = None) -> tuple[list[Finding], dict[str, int]]:
    found: list[Finding] = []
    stats = {"pages": 0, "legacy_pages": 0, "scripts": 0}
    readme = root / USECASES / "README.md"
    registry = registry_rows(readme.read_text()) if readme.exists() else {}
    covered: set[str] = set()  # ids that have a script or page with a real check
    could_run: dict[str, str] = {}  # id -> one file a run would take, were the row not draft
    seen: dict[str, str] = {}
    area_ids: set[str] = set()
    guarded: dict[str, bool] = {}  # id -> every script of it refuses without a deployed origin

    for page in page_paths(root):
        rel = page.relative_to(root).as_posix()
        text = page.read_text()
        m = ID_ROW.search(text)
        rest = page.relative_to(root / USECASES).parts
        area = rest[0]
        job = len(rest) == 3
        is_index = page.name.endswith("-use-cases.md") and not m
        if is_index:
            continue
        legacy = bool(LEGACY.match(area))
        old = (
            legacy or not job
        )  # a service folder or a flat <area>/<topic>.md: the old layout, counted and never failed on layout
        stats["legacy_pages" if old else "pages"] += 1
        uc = m.group(1) if m else ""
        if uc:
            if uc in seen:
                found.append(Finding("layout", rel, f"{uc} is also the id of {seen[uc]}"))
            seen[uc] = rel
            if not LEGACY.match(area):
                area_ids.add(uc)
        if not old:
            if area not in AREAS:
                found.append(Finding("layout", rel, f"{area}/ is not an area folder ({', '.join(sorted(AREAS))})"))
            name = rest[1]
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
                found.append(Finding("layout", rel, "name is not lower-case kebab-case"))
            if job:
                extra = sorted(f.name for f in page.parent.iterdir() if f.is_file() and f.name not in JOB_FILES)
                if extra:
                    found.append(
                        Finding(
                            "layout",
                            rel,
                            f"job folder holds {', '.join(extra)}; known files: page.md, ui.mjs, sdk.py, sdk.ts, cli.sh, api.py",
                        )
                    )
            if not uc:
                found.append(Finding("layout", rel, "no `| Id | `uc-NNN` |` row in the use case table"))
            elif uc not in registry:
                found.append(Finding("layout", rel, f"{uc} is not in the registry of {USECASES}/README.md"))
            sections, _, _, _ = parse_page(text)
            names = [s for s, _ in sections]
            missing = [s for s in SECTIONS if s not in names]
            if missing:
                found.append(Finding("layout", rel, f"missing section: {', '.join(missing)}"))
            order = [names.index(s) for s in SECTIONS if s in names]
            if order != sorted(order):
                found.append(Finding("layout", rel, f"sections out of order; expected {' > '.join(SECTIONS)}"))

        sections, blocks, _steps, proves = parse_page(text)
        code = [b for b in blocks if b.tab in TABS]
        # style
        notes: dict[str, list[str]] = {}
        for b in code:
            n = len(b.code.strip("\n").splitlines())
            at = f"{b.tab} {b.line}"
            if n > MAX_TAB_LINES:
                notes.setdefault("length", []).append(f"{at} is {n} lines (at most {MAX_TAB_LINES})")
            bad = PLACEHOLDER.search(b.code)
            if bad:
                notes.setdefault("placeholder", []).append(f"{at} uses `{bad.group(0)}`, not a real name")
            hid = HARNESS.search(b.code)
            if hid:
                notes.setdefault("harness", []).append(
                    f"{at} shows the harness (`{hid.group(0)}`); move it to a hidden fixture"
                )
        by_step: dict[tuple[int, str], list[Block]] = {}
        for b in code:
            if b.step is not None:
                by_step.setdefault((b.step, b.tab), []).append(b)
        uncommented = sorted(
            {
                n
                for n in {k[0] for k in by_step}
                if not any(
                    re.search(rf"(^|\s){re.escape(COMMENT[tab])}\s*\S", b.code, re.M)
                    for (m, tab), bs in by_step.items()
                    if m == n
                    for b in bs
                )
            }
        )
        if uncommented:
            notes["comments"] = [f"steps {', '.join(map(str, uncommented))} have no why-comment in any tab"]
        if code and not re.search(r"\bsteps?\s+\d+", proves, re.IGNORECASE):
            notes["proves"] = ['What proves it does not name the step that fails ("step N")']
        for kind, details in sorted(notes.items()):
            found.append(
                Finding(
                    "style",
                    f"{rel}#{kind}",
                    "; ".join(details[:4]) + (f"; and {len(details) - 4} more" if len(details) > 4 else ""),
                )
            )

        layers = {part.strip() for part in registry.get(uc, {}).get("layers", "").split(",")}
        if any(b.step is not None and TAB_LAYER[b.tab] in layers for b in code):
            could_run[uc] = rel

        # check
        if code and uc:
            real = False
            for tab in sorted({b.tab for b in code}):
                tab_blocks = [b for b in code if b.tab == tab and b.step is not None]
                if tab in ("Python", "MCP"):
                    res = [r for b in tab_blocks for r in (python_checks(b.code) or [])]
                elif tab == "TypeScript":
                    res = [r for b in tab_blocks for r in js_checks(b.code)]
                else:
                    res = [True for b in tab_blocks if CLI_CHECK.search(b.code)]
                if res and any(res):
                    real = True
                else:
                    found.append(
                        Finding(
                            "check",
                            f"{rel}#{tab}",
                            "the tab has no check that can fail (none, `True`, or only a status 200)",
                        )
                    )
            if real:
                covered.add(uc)

    # scripts of the old layout and job folders
    for script in sorted((root / USECASES).glob("*/scripts/test-uc-*")) if (root / USECASES).is_dir() else []:
        m = SCRIPT.match(script.name)
        if not m:
            continue
        uc, _layer, ext = m.groups()
        stats["scripts"] += 1
        could_run[uc] = script.relative_to(root).as_posix()
        text = script.read_text()
        guarded[uc] = guarded.get(uc, True) and refuses_first(text)
        res = python_checks(text) if ext == "py" else js_checks(text)
        rel = script.relative_to(root).as_posix()
        if res is None:
            found.append(Finding("check", rel, "does not parse"))
        elif SCAFFOLD_STUB.search(text):
            found.append(
                Finding("check", rel, "still the stub `make usecase-new` wrote: the script has no steps (TS5)")
            )
        elif not any(res):
            found.append(Finding("check", rel, "no check that can fail (none, `True`, or only a status 200)"))
        else:
            covered.add(uc)
        if TIMED_PEEK.search(text):
            found.append(
                Finding("check", rel, "isVisible({ timeout }) answers at once; wait with waitFor({ state: 'visible' })")
            )
        if ext == "py" and _layer == "api" and (why := target_findings(text)):
            found.append(Finding("target", rel, "; ".join(why)))
    for uc, row in sorted(registry.items()):
        if uc not in covered and not row.get("status", "").startswith(("retired", "deleted", "superseded")):
            found.append(Finding("check", uc, "no script or page names a check that can fail"))
        status = row.get("status", "").lower()
        if DEPLOYED_ONLY in status.split() and not DEPLOYED_MARK.search(status):
            found.append(
                Finding(DEPLOYED_ONLY, uc, f"the mark names no issue that keeps an owner; write `{DEPLOYED_ONLY} #<n>`")
            )
        if DEPLOYED_ONLY in status.split() and not guarded.get(uc):
            found.append(
                Finding(
                    DEPLOYED_ONLY,
                    uc,
                    "marked deployed-only, so CI and the nightly leave it out, yet not every script of it refuses "
                    "first to start without STG_ORIGIN (requireStagingOrigin, at a Node script's top level)",
                )
            )
        if "draft" in row.get("status", "").lower().split() and uc in could_run:
            found.append(
                Finding(
                    "draft",
                    uc,
                    f"marked draft, so CI and the nightly leave it out, yet {could_run[uc]} can run; set it current",
                )
            )

    for rel, test_id in undrawn(root, root / USECASES):
        found.append(Finding("test-id", f"{rel}#{test_id}", "no source draws this test id"))

    if ledger is not None:
        for uc, row in sorted(registry.items()):
            if row.get("status", "").startswith(("retired", "deleted", "superseded")):
                continue
            entry = ledger.get(uc)
            if entry is None or not entry.get("last_red"):
                if uc in area_ids:
                    found.append(Finding("red-evidence", uc, "the ledger records no red run (last_red)"))
                else:
                    stats["no_red_older"] = stats.get("no_red_older", 0) + 1
    return found, stats


def read_baseline(root: Path) -> dict[str, str]:
    path = root / BASELINE
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                key, _, why = line.partition(":")
                out[key.strip()] = why.strip()
    return out


def run(root: Path, ledger: Mapping[str, Mapping[str, object]] | None) -> tuple[list[str], str]:
    found, stats = lint(root, ledger)
    base = read_baseline(root)
    errors = [f"{f}" for f in found if f.key() not in base]
    live = {f.key() for f in found}
    for key in sorted(base):
        if key.startswith("red-evidence") and ledger is None:
            continue
        if key not in live:
            errors.append(f"stale baseline entry, delete it from {BASELINE}: {key}")
    for key, why in base.items():
        if not why:
            errors.append(f"baseline entry without a reason: {key}")
    older = (
        f"; {stats['no_red_older']} older use cases have no red run in the ledger (listed by the writer, not failed)"
        if "no_red_older" in stats
        else ""
    )
    head = (
        f"usecase-lint: {stats['pages']} job-folder pages, {stats['legacy_pages']} old-layout pages (service folders and flat area pages, not failed), "
        f"{stats['scripts']} scripts; {len(found) - len(errors)} baselined, {len(errors)} to fix{older}"
    )
    return errors, head


def draft_rows(text: str) -> Counter[str]:
    """The baseline's `draft` rows by id, whatever reason each gives."""
    return Counter(line.partition(":")[0] for line in text.splitlines() if line.startswith("draft "))


def commit_problems(root: Path, began: str = DRAFTS_BEGAN) -> list[str]:
    """The `draft` rows a commit after `began` added to the baseline, unless a maintainer approved them."""
    return baseline_history.problems(root, began, [BASELINE], draft_rows)


def load_ledger(path: str | None) -> Mapping[str, Mapping[str, object]] | None:
    path = path or os.environ.get("OPS_USECASE_LEDGER")
    if not path or not Path(path).exists():
        return None
    return json.loads(Path(path).read_text()).get("usecases", {})


# ---- the Deployed column ------------------------------------------------------------------------------------------

# What a script does that the runner's target cannot give it: it starts a stack or a fake, reaches the database or a
# process, or writes a URL or a header itself. `client(service, role, run)` and `scratch()` (usecase_harness) are the only
# way to reach the target and to make data on it; anything else is a "target" finding.
STARTS = re.compile(
    r"(?<![\w.])(?:agents|tools|kb|files|documents|models|platform|people_stack|signin_stack|demo|runner|proxy|engine_worker"
    r"|fake_openai|fake_idp|core_bank|rig|git_rig|apps_stack|bank_stack|skills_stack|ai_stack|worker|salesforce|fake_bank"
    r"|several_accounts|apps_walk|connection_calls|main_chains|shared_default|ai_steps_stack)\(|subprocess|\bsignal\b"
    r"|sqlalchemy|asyncpg|psycopg|^\s*(?:from|import) ops_|mssql|pg_url|http\.server|threading|socket|LOG_DIR|os\.environ"
)
OWN_URL_OR_HEADER = re.compile(
    r"(?:httpx|requests)\.\w+\(\s*f?[\"']https?://|\.(?:get|post|put|patch|delete)\(\s*f?[\"']https?://|127\.0\.0\.1|localhost|headers\s*=|Authorization|X-Api-Key|X-Team-Id|X-Dev-User|\bTEAM\b|dev_user"
    r"|in_team\(|service_headers|\bbearer\(|signed_in\(|as_role\(|base_url\s*="
)
WRITES = re.compile(r"\.(?:post|put|patch|delete)\(")
# Changes the roles team itself (its members, sign-in or settings): never run on staging by a use case.
SHARED_STATE = re.compile(r"/settings/|/members|/auth/|/sign-in|/teams\b|/api-keys|/invites?\b", re.M)
# A script that signs in as the security role (the Security team's account, roles team 3) or names a roles team other
# than 1 for itself or for where it acts acts outside the one walk team a deployed-host run may write to; the harness
# refuses these on a deployed host (usecase_harness _staging_team_one), so such a script runs locally only.
OTHER_TEAM = re.compile(r"""\bclient\([^)]*["']security["']|\b(?:team|acts_in|roles_team)\s*=\s*(?!1\b|None\b)\w""")


def target_findings(text: str) -> list[str]:
    """Why a script is not on the runner's target yet: it starts a stack or reaches the database/a process, writes a
    URL or header itself, or makes data without `scratch()` (a finally that deletes it)."""
    out = []
    if m := STARTS.search(text):
        out.append(f"starts a stack or reaches the machine ({m.group(0).strip()!r})")
    if m := OWN_URL_OR_HEADER.search(text):
        out.append(f"writes a URL or header ({m.group(0).strip()!r}); take them from client(service, role, run)")
    if m := MODEL_ROUTE.search(text):
        out.append(f"makes the model answer ({m.group(0)!r}); a deployed-host run makes no model call")
    if WRITES.search(text) and "scratch(" not in text:
        out.append("makes data without scratch() deleting it in a finally")
    return out


def deployed_safe(text: str) -> tuple[str, str] | None:
    """None when an api script may run on a deployed host: it takes its target from the runner (client), makes its data
    under scratch() and leaves the team's members, sign-in and settings alone. Otherwise ("local" | "unsure", why)."""
    if found := target_findings(text):
        return "local", found[0]
    if "client(" not in text:
        return "local", "does not take its target from client(service, role, run)"
    if other := OTHER_TEAM.search(text):
        return (
            "local",
            f"acts outside roles team 1 ({other.group(0).strip()!r}), the only team a deployed run writes to",
        )
    if shared := SHARED_STATE.search(text):
        return "unsure", f"calls {shared.group(0)!r}, which changes the roles team's members, sign-in or settings"
    return None


def marked_layers(row: dict[str, str]) -> list[str]:
    """The layers a row's Deployed cell allows, in the row's order (deployed_guard.mark_layers decides)."""
    allowed = mark_layers(row.get("deployed") or "", row.get("layers", "")) or set()
    return [x.strip() for x in row.get("layers", "").split(",") if x.strip() in allowed]


def page_text(root: Path, uc: str) -> str:
    """The page whose use case table names `uc` (flat area pages), or ''."""
    mark = f"| Id | `{uc}` |"
    for page in sorted((root / USECASES).glob("*/*.md")):
        text = page.read_text()
        if mark in text:
            return text
    return ""


# What a ui script may import that calls this machine's own stack or signs in as its seeded people.
LOCAL_IMPORT = re.compile(
    r"import \{[^}]*\b(agents|as|JAMES|PRIYA|MAYA|PASSWORD|publishReviewOn|writeApprovalsOn)\b[^}]*\} from '[^']*workflow_ui\.mjs'"
    r"|import \{[^}]*\b(approvePublishRequest|[A-Z]+_PORT)\b[^}]*\} from|from '[^']*(builder_walk)\.mjs'"
)


def layer_unsafe(root: Path, uc: str, layer: str) -> str | None:
    """Why a use case marked safe may not run its `layer` on a deployed host, or None. api: deployed_safe. A page's
    sdk and cli tabs: no address of their own, and every name they create is listed in `Names it makes`. ui: the script
    takes its target from uiTarget and ends with its cleanUp."""
    if layer == "api":
        scripts = sorted((root / USECASES).glob(f"*/scripts/test-{uc}-api.py"))
        verdict = deployed_safe(scripts[0].read_text()) if scripts else ("local", "no api script")
        return verdict[1] if verdict else None
    if layer == "ui":
        scripts = sorted((root / USECASES).glob(f"*/scripts/test-{uc}-ui.mjs"))
        text = scripts[0].read_text() if scripts else ""
        if "uiTarget(" not in text or ".cleanUp()" not in text:
            return "its ui script does not take its target from uiTarget and end with cleanUp()"
        # A line that picks the shared local stack (OPS_UC445_SHARED) may name its address; no other line may.
        if re.search(r"127\.0\.0\.1|localhost", "\n".join(ln for ln in text.splitlines() if "SHARED" not in ln)):
            return "its ui script names a local address"
        if found := LOCAL_IMPORT.search(text):
            return f"its ui script imports {next(filter(None, found.groups()))}, which calls the local stack"
        return None
    page = page_text(root, uc)
    if not page:
        return f"no page holds the {layer} tabs"
    if re.search(r"127\.0\.0\.1|localhost|OPS_BASE_URL|X-Dev-User", page):
        return "a page tab names an address or a dev header of its own"
    if "| Names it makes |" not in page and re.search(
        r"\.(apply|create|upload|run)\(|opsai \w+ --json (apply|create)", page
    ):
        return "the page creates things but has no `Names it makes` row, so its names carry no prefix"
    return None


def deployed_report(root: Path, write: bool) -> list[str]:
    readme = root / USECASES / "README.md"
    registry = registry_rows(readme.read_text())
    safe: list[str] = []
    unsure: list[str] = []
    local: dict[str, int] = {}
    for uc, row in registry.items():
        if "api" not in [s.strip() for s in row.get("layers", "").split(",")] or (row.get("status") or "").startswith(
            ("retired", "deleted", "superseded")
        ):
            continue
        scripts = sorted((root / USECASES).glob(f"*/scripts/test-{uc}-api.py"))
        if not scripts:
            local["no api script"] = local.get("no api script", 0) + 1
            continue
        verdict = deployed_safe(scripts[0].read_text())
        if verdict is None:
            safe.append(uc)
        elif verdict[0] == "unsure":
            unsure.append(f"{uc} ({verdict[1]})")
        else:
            local[verdict[1]] = local.get(verdict[1], 0) + 1
    if write and safe:
        lines = readme.read_text().splitlines()
        head = next(
            i for i, ln in enumerate(lines) if ln.lower().startswith("| id | service | title | layers | status")
        )
        if not lines[head].lower().rstrip().endswith("deployed |"):
            lines[head] += " Deployed |"
            lines[head + 1] += "---|"
        for i in range(head + 2, len(lines)):
            if not lines[i].startswith("|"):
                break
            cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            if cells[0] in safe:
                # Only the api script was judged, so a row with other layers is safe for api alone.
                api_only = [x.strip() for x in cells[3].split(",")] == ["api"]
                lines[i] = "| " + " | ".join([*cells[:5], "safe" if api_only else "safe: api"]) + " |"
        readme.write_text("\n".join(lines) + "\n")
    # Every row already marked safe is held to the same rule on each layer it lists.
    marked = {uc: row for uc, row in registry.items() if marked_layers(row)}
    wrong = [
        f"{uc} {layer}: {why}"
        for uc, row in marked.items()
        for layer in marked_layers(row)
        if (why := layer_unsafe(root, uc, layer))
    ]
    safe = [uc for uc in safe if not any(w.startswith(f"{uc} ") for w in wrong)]
    for uc in marked:
        if not any(w.startswith(f"{uc} ") for w in wrong) and uc not in safe:
            safe.append(uc)
    out = [f"marked safe but not safe: {w}" for w in wrong]
    out += [f"unsure, left unmarked: {u}" for u in unsure]
    out += [f"local only, unmarked: {n} use cases, {why}" for why, n in sorted(local.items(), key=lambda kv: -kv[1])]
    out.append(
        f"deployed: {len(safe)} safe ({', '.join(safe) or 'none'}), {len(unsure)} unsure, {sum(local.values())} local only"
    )
    return out


# ---- self-test ----------------------------------------------------------------------------------------------------

GOOD_PAGE = """# Refuse a late payee

Status: current.

| Use case | |
|---|---|
| Id | `uc-900` |
| Area | Agents |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| A branch manager | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
manager = OpsAI.from_login("builder")
```

```ts tab="TypeScript"
import { OpsAI } from '@chanl-ai/ops-ai';
const manager = OpsAI.fromLogin('builder');
```

```bash tab="CLI"
export OPS_PROFILE=builder
```

## Steps

### 1. Draft the agent

```python tab="Python" tab-group="language"
# A draft is not live, so nobody can chat with it yet.
agent = manager.agents.apply({"name": "Payee checker"})
assert agent["availability"] == "not_published"
```

```ts tab="TypeScript"
// A draft is not live, so nobody can chat with it yet.
const agent = await manager.agents.apply({ name: 'Payee checker' });
assert.equal(agent.availability, 'not_published');
```

```bash tab="CLI"
# A draft is not live, so nobody can chat with it yet.
opsai agents --json apply payee.yaml | jq -e '.availability == "not_published"'
```

## What proves it

Step 1: the draft is not published.
"""

GOOD_SCRIPT = 'from usecase_harness import check, finish\ncheck("1 refused", r.status_code == 403, r.text)\nfinish()\n'
GOOD_README = (
    "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
    "| uc-900 | agents-service | Refuse a late payee | sdk, cli | passing |\n"
    "| uc-901 | agents-service | Old script | api | passing |\n"
)


# One id of each way the source puts an id together, and a script that names them all.
GOOD_SOURCE = """<input accept="image/*" />
<Button data-testid="new-skill" />
await page.route("**/x", stop);
<Scope idPrefix="as" />
<Choices name="kb-preset" options={['precise']} />
<List testId="role-holder" />
const picker = `${idPrefix}-${input.name}`;
<div data-testid={`${picker}-picker`} />
<li data-testid={`${testId}-option-${item.id}`} />
<tr data-testid={`case-row-${row.id}`} />
"""
GOOD_UI = """page.getByTestId('new-skill'); page.getByTestId('as-sites-picker'); page.getByTestId('kb-preset-precise');
page.getByTestId(`case-row-${id}`); page.getByTestId('case-row-' + id); page.locator('[data-testid^="role-holder-option-"]');
"""


def fixture(
    root: Path,
    page: str = GOOD_PAGE,
    script: str = GOOD_SCRIPT,
    area: str = "agents",
    name: str = "refuse-a-late-payee",
    *,
    ui: str = GOOD_UI,
    source: str = GOOD_SOURCE,
) -> None:
    (root / "apps" / "console" / "src").mkdir(parents=True, exist_ok=True)
    (root / "apps" / "console" / "src" / "page.tsx").write_text(source)
    (root / USECASES / area / name).mkdir(parents=True, exist_ok=True)
    (root / USECASES / "README.md").write_text(GOOD_README)
    (root / USECASES / area / name / "page.md").write_text(page)
    scripts = root / USECASES / "agents-service" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "test-uc-901-api.py").write_text(script)
    (scripts / "walk.mjs").write_text(ui)


GOOD_PAGE_DEPLOYED = """| Id | `uc-990` |\n| Names it makes | `x_flow` |\n\nbuilder.workflows.apply(SCHEMA)\n"""


def page_root(text: str) -> Path:
    """A throwaway tree holding one page, for the Deployed classifier's checks."""
    root = Path(tempfile.mkdtemp(prefix="deployed-page-"))
    (root / USECASES / "area").mkdir(parents=True)
    (root / USECASES / "area" / "page.md").write_text(text)
    return root


def self_test() -> int:
    ledger = {"uc-900": {"last_red": "2026-11-29"}, "uc-901": {"last_red": None}}
    plants = {
        "layout": {"area": "agent-pages"},
        "layout:name": {"name": "Refuse_A_Late_Payee"},
        "layout:section": {"page": GOOD_PAGE.replace("## What proves it", "## Notes")},
        "layout:id": {"page": GOOD_PAGE.replace("`uc-900`", "`uc-777`")},
        "style:length": {
            "page": GOOD_PAGE.replace(
                "agent = manager", "\n".join(f"x{i} = {i}" for i in range(42)) + "\nagent = manager", 1
            )
        },
        "style:placeholder": {"page": GOOD_PAGE.replace("Payee checker", "foo", 1)},
        "style:harness": {
            "page": GOOD_PAGE.replace(
                "manager = OpsAI.from_login(", "import subprocess\nmanager = OpsAI.from_login(", 1
            )
        },
        "style:comment": {
            "page": GOOD_PAGE.replace("# A draft is not live, so nobody can chat with it yet.\n", "").replace(
                "// A draft is not live, so nobody can chat with it yet.\n", ""
            )
        },
        "style:proves": {"page": GOOD_PAGE.replace("Step 1: the draft", "The draft")},
        "target:stack": {"script": GOOD_SCRIPT + "with agents() as api:\n    pass\n"},
        "target:header": {"script": GOOD_SCRIPT + 'api.get("/x", headers=TEAM)\n'},
        "target:cleanup": {"script": GOOD_SCRIPT + 'api.post("/v1/agents", json={})\n'},
        "check:true": {"script": 'from usecase_harness import check, finish\ncheck("1 ok", True)\nfinish()\n'},
        "check:stub": {
            "script": 'from usecase_harness import check, finish\ncheck("1 script written", False, "no steps yet")\nfinish()\n'
        },
        "check:status": {
            "script": 'from usecase_harness import check, finish\ncheck("1 ok", r.status_code == 200, "")\nfinish()\n'
        },
        "check:none": {"script": "print('PASS nothing')\n"},
        "check:peek": {"script": GOOD_SCRIPT + "# await page.getByText('x').isVisible({ timeout: 5_000 })\n"},
        "test-id:gone": {"ui": GOOD_UI + "await page.getByTestId('import-skill').count();\n"},
        "test-id:selector": {"ui": GOOD_UI + "page.locator('[data-testid=chat-rail]');\n"},
        "test-id:python": {"script": GOOD_SCRIPT + 'page.get_by_test_id("viewer-role")\n'},
        "test-id:comment": {
            "source": GOOD_SOURCE + '// data-testid="new-skill-import"\n',
            "ui": "page.getByTestId('new-skill-import');\n",
        },
        "check:page": {"page": GOOD_PAGE.replace('assert agent["availability"] == "not_published"', "assert True")},
    }
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "good"
        fixture(good)
        errors, _ = run(good, ledger)
        if errors:
            print("FAIL the good fixture is not green:\n  " + "\n  ".join(errors))
            failed += 1
        else:
            print("PASS good fixture is green")
        for i, (name, kw) in enumerate(plants.items()):
            root = Path(tmp) / f"p{i}"
            fixture(root, **kw)
            rule = name.split(":")[0]
            errors, _ = run(root, ledger)
            if any(e.startswith(rule + " ") for e in errors):
                print(f"PASS {name} is red: {next(e for e in errors if e.startswith(rule + ' '))[:110]}")
            else:
                print(f"FAIL {name} stayed green")
                failed += 1
        root = Path(tmp) / "red"
        fixture(root)
        errors, _ = run(root, {"uc-900": {"last_red": None}, "uc-901": {"last_red": "x"}})
        if any(e.startswith("red-evidence uc-900") for e in errors):
            print("PASS red-evidence is red: " + next(e for e in errors if e.startswith("red-evidence")))
        else:
            print("FAIL red-evidence stayed green")
            failed += 1
        # A baseline entry tolerates a finding, and goes stale when the fault is fixed.
        root = Path(tmp) / "base"
        fixture(root, script='from usecase_harness import check, finish\ncheck("1 ok", True)\nfinish()\n')
        key = "check docs/usecases/agents-service/scripts/test-uc-901-api.py"
        (root / BASELINE).parent.mkdir(parents=True, exist_ok=True)
        (root / BASELINE).write_text(f"{key}: waits for its real assertions\ncheck uc-901: same script\n")
        errors, _ = run(root, ledger)
        if errors:
            print("FAIL a baselined finding still fails:", errors)
            failed += 1
        else:
            print("PASS a baselined finding is tolerated")
        fixture(root)
        errors, _ = run(root, ledger)
        if any(e.startswith("stale baseline") for e in errors):
            print("PASS a baseline entry that no longer fails is an error")
        else:
            print("FAIL a stale baseline entry passed")
            failed += 1
        # deployed
        mine = 'from usecase_harness import check, client, scratch\nwith scratch() as run, client("agents", "admin", run) as api:\n    api.get("/v1/me")\n'
        verdicts = {
            "a script on client() is safe": deployed_safe(mine) is None,
            "starting a stack is local": (deployed_safe("with agents() as api:\n    api.get('/x')\n") or ("",))[0]
            == "local",
            "its own header is local": (deployed_safe(mine + 'api.get("/x", headers=dev_user("Maya"))\n') or ("",))[0]
            == "local",
            "its own url is local": (deployed_safe(mine + 'httpx.get("https://x.example/v1/me")\n') or ("",))[0]
            == "local",
            "a write without scratch is local": (
                deployed_safe('with client("agents") as api:\n    api.post("/v1/x")\n') or ("",)
            )[0]
            == "local",
            "a write under scratch is safe": deployed_safe(mine + 'api.post("/v1/agents", json={})\n') is None,
            "members and settings are unsure": (deployed_safe(mine + 'api.put("/v1/settings/x")\n') or ("",))[0]
            == "unsure",
            "safe: api allows api only": marked_layers({"layers": "api, ui", "deployed": "safe: api"}) == ["api"],
            "safe allows every layer of the row": marked_layers({"layers": "api, ui", "deployed": "safe"})
            == ["api", "ui"],
            "a page that lists its names is safe": layer_unsafe(page_root(GOOD_PAGE_DEPLOYED), "uc-990", "sdk") is None,
            "a page that creates unlisted names is not": layer_unsafe(
                page_root(GOOD_PAGE_DEPLOYED.replace("| Names it makes | `x_flow` |\n", "")), "uc-990", "sdk"
            )
            is not None,
            "a page with an address of its own is not": layer_unsafe(
                page_root(GOOD_PAGE_DEPLOYED + "\nhttp://127.0.0.1:8700\n"), "uc-990", "cli"
            )
            is not None,
        }
        for what, ok in verdicts.items():
            if ok:
                print(f"PASS the Deployed classifier: {what}")
            else:
                print(f"FAIL the Deployed classifier: {what}")
                failed += 1
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--ledger")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--commits", action="store_true")
    ap.add_argument("--deployed", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    root = Path(args.root)
    if args.commits:
        missing = commit_problems(root)
        print("\n".join(missing) if missing else baseline_history.outcome("usecase-drafts"))
        return 1 if missing else 0
    if args.deployed:
        report = deployed_report(root, args.write)
        print("\n".join(report))
        return 1 if any(line.startswith("marked safe but not safe") for line in report) else 0
    errors, head = run(root, load_ledger(args.ledger))
    print(head)
    for e in errors:
        print(f"  {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
