"""Lint every use case under docs/usecases: layout, doc-grade code tabs, a check that can fail, and red evidence.

  python3 scripts/check_usecases.py [--root <tree>] [--baseline <file>] [--ledger <file>]   # the lint (make usecase-lint)
  python3 scripts/check_usecases.py --deployed [--write]   # which api scripts may run on staging; --write marks the safe ones
  python3 scripts/check_usecases.py --self-test            # one bad fixture per rule, and a good one that passes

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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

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
MAX_TAB_LINES = 40
PLACEHOLDER = re.compile(r"\b(foo|bar|baz|test\d+|asdf|lorem|dummy|my_?agent|myagent)\b", re.IGNORECASE)
HARNESS = re.compile(
    r"usecase_harness|usecase-runner|withUiStack|evidenceDir|evidence_dir|OPS_USECASE_|OPS_EVIDENCE|127\.0\.0\.1|localhost"
    r"|subprocess|tempfile|mkdtemp|scripted_server|fake_openai|\bcheck\(|\bfinish\(\)",
)
FENCE = re.compile(r"^```\w*.*\btab=\"([^\"]+)\"")
COMMENT = {"Python": "#", "CLI": "#", "MCP": "#", "TypeScript": "//"}
ID_ROW = re.compile(r"^\| Id \| `(uc-(?:\d{3}|[a-z]+-\d+))` \|", re.M)
SCRIPT = re.compile(r"^test-(uc-(?:\d{3}|[a-z]+-\d+))-([a-z]+)\.(py|mjs)$")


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


def lint(root: Path, ledger: Mapping[str, Mapping[str, object]] | None = None) -> tuple[list[Finding], dict[str, int]]:
    found: list[Finding] = []
    stats = {"pages": 0, "legacy_pages": 0, "scripts": 0}
    readme = root / USECASES / "README.md"
    registry = registry_rows(readme.read_text()) if readme.exists() else {}
    covered: set[str] = set()  # ids that have a script or page with a real check
    seen: dict[str, str] = {}
    area_ids: set[str] = set()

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
        text = script.read_text()
        res = python_checks(text) if ext == "py" else js_checks(text)
        rel = script.relative_to(root).as_posix()
        if res is None:
            found.append(Finding("check", rel, "does not parse"))
        elif not any(res):
            found.append(Finding("check", rel, "no check that can fail (none, `True`, or only a status 200)"))
        else:
            covered.add(uc)
    for uc, row in sorted(registry.items()):
        if uc not in covered and not row.get("status", "").startswith(("retired", "deleted", "superseded")):
            found.append(Finding("check", uc, "no script or page names a check that can fail"))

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
            errors.append(f"stale baseline entry, delete it: {key}")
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


def load_ledger(path: str | None) -> Mapping[str, Mapping[str, object]] | None:
    path = path or os.environ.get("OPS_USECASE_LEDGER")
    if not path or not Path(path).exists():
        return None
    return json.loads(Path(path).read_text()).get("usecases", {})


# ---- the Deployed column ------------------------------------------------------------------------------------------

# Needs something only this machine has (a process, a database, a fake provider, a dev-auth header): never safe on a
# deployed host, whose services run with OPS_AUTH_MODE=platform and the real model.
LOCAL_ONLY = re.compile(
    r"service_headers|subprocess|\bsignal\b|smtplib|socket|sqlalchemy|asyncpg|psycopg|^\s*(?:from|import) ops_|mssql|fake_|ai_steps_stack"
    r"|apps_walk|several_accounts|shared_default|main_chains|connection_calls|http\.server|threading|engine_worker|proxy\(|signin_stack"
    r"|core_bank|demo\(|seed_|pg_url|127\.0\.0\.1|localhost|os\.environ|scripted|runner\(|people_stack|sso_|assistant_sign_in"
    r"|time\.sleep|LOG_DIR|OPS_|dev_user|X-Dev-User|\bTEAM\b|signed_in\(|team_\w+",
    re.M,
)
# A URL or credential a script builds itself instead of taking from the harness (as_role signs in as the staging role
# account; the harness picks the service address and attaches the session).
OWN_URL_OR_AUTH = re.compile(r"https?://|Authorization|X-Api-Key|X-API-Key|X-Team-Id|\bbearer\(|base_url\s*=", re.I)
# Reaches another team than the role account's own, or a person the staging install does not have.
OTHER_TEAM = re.compile(r"as_role\([^)]*team\s*=|in_team\(")
# Can run there but writes shared state, spends a model call or touches a seeded person: left for a person to decide.
SHARED_STATE = re.compile(
    r"/settings/|/chat/|/test\b|/messages|/runs|publish|/members|\.(?:post|put|patch|delete)\(", re.M
)


def deployed_safe(text: str) -> tuple[str, str] | None:
    """None when an api script may run on a deployed host: it touches only the team of the role it signs in as, takes
    its address and credentials only from the harness (as_role) and changes nothing. Otherwise ("local" | "unsure", why)."""
    bad = LOCAL_ONLY.search(text)
    if bad:
        return "local", f"needs {bad.group(0).strip()!r}"
    own = OWN_URL_OR_AUTH.search(text)
    if own:
        return "local", f"builds its own url or credential ({own.group(0).strip()!r}), not through the harness"
    if "as_role(" not in text:
        return "local", "does not sign in through the harness (as_role)"
    other = OTHER_TEAM.search(text)
    if other:
        return "unsure", f"names another team ({other.group(0).strip()!r}); a role account holds one team"
    shared = SHARED_STATE.search(text)
    if shared:
        return "unsure", f"calls {shared.group(0)!r}, which writes shared state or spends a model call"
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
                lines[i] = "| " + " | ".join([*cells[:5], "safe"]) + " |"
        readme.write_text("\n".join(lines) + "\n")
    out = [f"unsure, left unmarked: {u}" for u in unsure]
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
manager = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import { OpsAI } from '@chanl-ai/ops-ai';
const manager = new OpsAI({ profile: 'builder' });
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


def fixture(
    root: Path,
    page: str = GOOD_PAGE,
    script: str = GOOD_SCRIPT,
    area: str = "agents",
    name: str = "refuse-a-late-payee",
) -> None:
    (root / USECASES / area / name).mkdir(parents=True, exist_ok=True)
    (root / USECASES / "README.md").write_text(GOOD_README)
    (root / USECASES / area / name / "page.md").write_text(page)
    scripts = root / USECASES / "agents-service" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "test-uc-901-api.py").write_text(script)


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
        "style:harness": {"page": GOOD_PAGE.replace("manager = OpsAI(", "import subprocess\nmanager = OpsAI(", 1)},
        "style:comment": {
            "page": GOOD_PAGE.replace("# A draft is not live, so nobody can chat with it yet.\n", "").replace(
                "// A draft is not live, so nobody can chat with it yet.\n", ""
            )
        },
        "style:proves": {"page": GOOD_PAGE.replace("Step 1: the draft", "The draft")},
        "check:true": {"script": 'from usecase_harness import check, finish\ncheck("1 ok", True)\nfinish()\n'},
        "check:status": {
            "script": 'from usecase_harness import check, finish\ncheck("1 ok", r.status_code == 200, "")\nfinish()\n'
        },
        "check:none": {"script": "print('PASS nothing')\n"},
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
        unsafe = 'from usecase_harness import check, finish, dev_user\nwith agents() as api:\n    api.get("/x", headers=dev_user("Maya"))\n'
        safe = 'from usecase_harness import as_role, check, finish, platform\nme = api.get("/v1/me", headers=as_role(api, "viewer"))\n'
        own = safe + 'api.get("/v1/me", headers={"Authorization": "Bearer x"})\n'
        own_url = safe + 'httpx.get("https://staging.example/v1/me")\n'
        sure = deployed_safe(unsafe)
        verdicts = {
            "dev headers are local": sure and sure[0] == "local",
            "a read through as_role is safe": deployed_safe(safe) is None,
            "its own Authorization header is local": (deployed_safe(own) or ("",))[0] == "local",
            "its own url is local": (deployed_safe(own_url) or ("",))[0] == "local",
            "another team is unsure": (deployed_safe(safe + 'as_role(api, "admin", team="x")') or ("",))[0] == "unsure",
            "a write is unsure": (deployed_safe(safe + 'api.post("/v1/x", json={})') or ("",))[0] == "unsure",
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
    ap.add_argument("--deployed", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    root = Path(args.root)
    if args.deployed:
        print("\n".join(deployed_report(root, args.write)))
        return 0
    errors, head = run(root, load_ledger(args.ledger))
    print(head)
    for e in errors:
        print(f"  {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
