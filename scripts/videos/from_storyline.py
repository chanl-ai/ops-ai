# ruff: noqa: E501
"""Drafts a story from one series of a storylines page: the story file, a chat script stub and a team seed stub.

    python scripts/videos/from_storyline.py STORYLINES.md [--series N] --out DIR [--slug NAME]

A series section has a heading `## N. Title (team: Team Name, ...)`, numbered steps that name a console screen in bold
(`**Agent Builder, Channels**`) and a `Whole-job take:` line. Each step becomes one video that opens its screen; the
last video replays them all. The routes are read from the table in docs/architecture/console-areas.md and a child page
counts only when its page.tsx exists under apps/console. Whatever the storyline does not settle (a click, a test id, a
step that names no screen, a seed row a team file cannot hold) is printed as a `TODO:` line and left as a comment in the
draft; nothing is guessed. Files go only into --out, and a file that is already there is never replaced.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TEAMS = HERE / "teams"
STORIES = HERE / "stories"
AREAS_PAGE = ROOT / "docs" / "architecture" / "console-areas.md"
CONSOLE_APP = ROOT / "apps" / "console" / "src" / "app"
SEP = chr(0x203A)  # the storylines page writes a screen as Area, this character, Page
QUOTE_OPEN, QUOTE_CLOSE = chr(0x201C), chr(0x201D)

HEADING = re.compile(r"^## (\d+)\. (.+?) \(team: ([^,)]+)(?:,[^)]*)?\)\s*$")
STEP = re.compile(r"^(\d+)\. (.*)$")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
QUESTION = re.compile(rf'["{QUOTE_OPEN}]([^"{QUOTE_CLOSE}]{{15,}}\?)["{QUOTE_CLOSE}]')
PARAGRAPHS = (("Seed to write:", "seed"), ("Seed:", "seed"), ("Waits for:", "waits"), ("Whole-job take:", "whole"))


@dataclass
class Step:
    n: int
    name: str
    body: str
    screens: list[str]
    labels: list[str]
    check: bool


@dataclass
class Series:
    n: int
    title: str
    team: str
    steps: list[Step]
    seed: str
    waits: str
    whole: str


def kebab(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def one_line(value: dict[str, Any]) -> str:
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=10**6, allow_unicode=True).strip()


def key_value(key: str, value: Any) -> str:
    return yaml.safe_dump({key: value}, sort_keys=False, width=10**6, allow_unicode=True).strip()


# ── reading the storylines page ───────────────────────────────────────────────────────────────────────────────────────


def step_of(n: int, text: str) -> Step:
    named = re.match(r"\*\*(.+?)\*\*\s*(.*)", text)
    name, body = (named.group(1), named.group(2)) if named else (f"Step {n}", text)
    bolds = BOLD.findall(body)
    return Step(
        n=n,
        name=name.rstrip(". "),
        body=body.replace("**", "").strip(),
        screens=[b.strip() for b in bolds if SEP in b],
        labels=[b.strip() for b in bolds if SEP not in b and b.strip() != "(check)"],
        check="**(check)**" in body,
    )


def series_of(match: re.Match[str], lines: list[str]) -> Series:
    steps: list[list[Any]] = []
    paragraphs = {"seed": "", "waits": "", "whole": ""}
    current: str | None = None
    for line in lines:
        if not line.strip():
            current = None
            continue
        numbered = STEP.match(line)
        if numbered:
            steps.append([int(numbered.group(1)), numbered.group(2).strip()])
            current = "step"
            continue
        label = next(((key, line[len(text) :]) for text, key in PARAGRAPHS if line.startswith(text)), None)
        if label:
            current = label[0]
            paragraphs[current] = label[1].strip()
        elif current == "step":
            steps[-1][1] += " " + line.strip()
        elif current:
            paragraphs[current] += " " + line.strip()
    return Series(
        n=int(match.group(1)),
        title=match.group(2).strip(),
        team=match.group(3).strip(),
        steps=[step_of(n, text) for n, text in steps],
        seed=paragraphs["seed"],
        waits=paragraphs["waits"],
        whole=paragraphs["whole"],
    )


def read_series(path: Path) -> list[Series]:
    found: list[Series] = []
    start: re.Match[str] | None = None
    body: list[str] = []
    for line in [*path.read_text().splitlines(), "## end"]:
        if line.startswith("## "):
            if start:
                found.append(series_of(start, body))
            start, body = HEADING.match(line), []
        elif start:
            body.append(line)
    return found


def pick_series(path: Path, wanted: int | None) -> Series:
    every = read_series(path)
    if not every:
        raise SystemExit(f"from_storyline: {path} holds no series heading like `## 2. Title (team: Name, ...)`")
    if wanted is None and len(every) > 1:
        names = ", ".join(f"{s.n} {s.title}" for s in every)
        raise SystemExit(f"from_storyline: {path} holds {len(every)} series ({names}); name one with --series N")
    chosen = every[0] if wanted is None else next((s for s in every if s.n == wanted), None)
    if chosen is None:
        raise SystemExit(f"from_storyline: {path} has no series {wanted}")
    if not chosen.steps:
        raise SystemExit(f"from_storyline: series {chosen.n} has no numbered steps; it is not ready to film")
    return chosen


# ── routes ────────────────────────────────────────────────────────────────────────────────────────────────────────────


def load_routes(page: Path = AREAS_PAGE) -> dict[str, dict[str, str]]:
    """{area: {page: route}} from the area table of console-areas.md, which `check-doc-routes.mjs` keeps true."""
    routes: dict[str, dict[str, str]] = {}
    area, in_table = "", False
    for line in page.read_text().splitlines():
        if not line.startswith("|"):
            in_table = False
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[:1] == ["Area"] and "Route" in cells:
            in_table = True
        elif in_table and len(cells) >= 4:
            area = cells[0] or area
            route = re.search(r"`(/[^`]*)`", cells[3])
            if route:
                routes.setdefault(area.lower(), {})[re.sub(r"\s*\(.*$", "", cells[2]).lower()] = route.group(1)
    return routes


def resolve(screen: str, routes: dict[str, dict[str, str]]) -> tuple[str | None, list[str], str]:
    """(route, parts left over, why not): the deepest page the screen names, the rest being actions on it."""
    parts = [p.strip() for p in screen.split(SEP)]
    pages, rest = routes.get(parts[0].lower()), parts[1:]
    if pages is None:  # a path with no area, such as Settings > Publish reviews
        pages, rest = {k: v for area in routes.values() for k, v in area.items()}, parts
    if not rest or rest[0].lower() not in pages:
        return None, [], f'no page called "{rest[0] if rest else parts[0]}" in the area table of console-areas.md'
    route, left = pages[rest[0].lower()], rest[1:]
    while left:
        child = f"{route}/{kebab(left[0])}"
        if not (CONSOLE_APP / child.lstrip("/") / "page.tsx").exists():
            break
        route, left = child, left[1:]
    return route, left, ""


# ── the draft ─────────────────────────────────────────────────────────────────────────────────────────────────────────


def block_of(step: Step, routes: dict[str, dict[str, str]]) -> tuple[list[str], list[dict[str, Any]]]:
    """The TODO lines for a step, and its steps in the story: a caption, one goto per screen it names, the caption off."""
    who = f'TODO: step {step.n} "{step.name}"'
    todos: list[str] = []
    gotos: list[dict[str, Any]] = []
    for screen in step.screens:
        route, left, why = resolve(screen, routes)
        if route is None:
            todos.append(f'{who}: "{screen}" is not a page ({why})')
            continue
        gotos.append({"kind": "goto", "url": route})
        if left:
            todos.append(f'{who}: "{" / ".join(left)}" is not a page under {route}; write its click and test id')
    if not step.screens:
        todos.append(
            f"{who}: names no console screen, so only its caption is filmed; write the clicks and waits for: {step.body[:110]}"
        )
    elif gotos and not any("click and test id" in t for t in todos):
        todos.append(f"{who}: opens {gotos[-1]['url']} and stops; write the clicks and waits for: {step.body[:110]}")
    if step.labels:
        todos.append(f"{who}: bold labels with no screen path are not resolved: {', '.join(step.labels)}")
    if step.check:
        todos.append(f"{who}: marked (check) in the storyline; the rehearsal must prove it before it is filmed")
    caption = {"kind": "caption", "text": f"{step.name}.", "keep": True, "ms": 1800}
    return todos, [caption, *gotos, {"kind": "clearCaption"}]


def team_file_for(team: str) -> tuple[Path, dict[str, Any]] | None:
    for path in sorted(TEAMS.glob("*.json")):
        data = json.loads(path.read_text())
        if (data.get("team") or {}).get("name") == team:
            return path, data
    return None


def seed_stub(series: Series, source: str) -> tuple[dict[str, Any], list[str]]:
    team = kebab(series.team)
    text = " ".join([series.seed, *(s.body for s in series.steps)])
    todos = ["TODO: seed stub: the people have placeholder names and emails"]
    people = [{"key": "builder", "name": "TODO", "email": f"builder@{team}.example", "role": "builder"}]
    stub: dict[str, Any] = {
        "$comment": f"Draft seed for {series.team} from {source}, series {series.n}. Fill every TODO, then move it to "
        "scripts/videos/teams/ (scripts/videos/demo_team.py --team <file name> seed).",
        "team": {"name": series.team},
        "builder": "builder",
        "people": people,
        "knowledge": [],
        "documentTypes": [],
        "secrets": [],
        "toolModules": [],
    }
    if re.search(r"second person", text, re.I):
        people.append({"key": "publisher", "name": "TODO", "email": f"publisher@{team}.example", "role": "admin"})
        stub["publishReview"] = {"workflows" if "workflow" in text.lower() else "agents": "always"}
    seed = re.sub(r"\(([^)]*)\)", lambda m: "(" + m.group(1).replace(",", ";") + ")", series.seed.strip().rstrip("."))
    for item in filter(None, (i.strip() for i in re.split(r",\s*(?:and\s+)?", seed))):
        kind = re.search(r'"([^"]+)"\s+document type', item)
        if kind:
            name = kind.group(1)
            stub["documentTypes"].append(
                {
                    "id": kebab(name).replace("-", "_"),
                    "name": name,
                    "description": "TODO",
                    "sample": "TODO.html",
                    "fields": [],
                }
            )
            todos.append(f'TODO: seed stub: document type "{name}" needs a description, a sample page and its fields')
        elif "knowledge base" in item:
            stub["knowledge"].append(
                {
                    "key": kebab(item),
                    "name": "TODO",
                    "source": "TODO",
                    "description": "TODO",
                    "color": "blue",
                    "documents": [],
                }
            )
            todos.append(f'TODO: seed stub: knowledge base "{item}" needs a name, source, description and documents')
        else:
            todos.append(f'TODO: seed item "{item}" has no field in a team file; seed it in code or make it on camera')
    return stub, todos


def chat_stub(series: Series) -> tuple[str, list[str]]:
    turns = [
        {"say": question, "expect": {"noInternalIds": True, "endsClean": True}}
        for step in series.steps
        for question in QUESTION.findall(step.body)
    ]
    head = (
        f"# Draft chat script for {series.title}: what the rehearsal says to the agent and what it must do. `agent` is\n"
        "# replaced with the rehearsal agent's name. Vocabulary: client-meeting-prep.chat.yaml and `make chat-script`.\n"
    )
    body = yaml.safe_dump({"agent": "TODO", "turns": turns}, sort_keys=False, width=10**6, allow_unicode=True)
    todo = [] if turns else ["TODO: chat script: the section quotes no question to ask, so it has no turns"]
    return head + body, todo


def story_text(
    series: Series, slug: str, source: str, as_key: str, blocks: list[tuple[str, list[str], list[dict[str, Any]]]]
) -> str:
    first = next((s["url"] for _, _, steps in blocks for s in steps if "url" in s), None)
    out = [
        f"# Draft of {series.title} from {source}, series {series.n}, made by scripts/videos/from_storyline.py: not rehearsed,",
        "# not recorded. Each TODO comment is something the storyline does not settle. Once none is left, copy this file to",
        f"# scripts/videos/stories/{slug}.yaml with {slug}.chat.yaml beside it. Step kinds: scripts/videos/record.mjs.",
        key_value("series", slug),
        key_value("team", series.team),
        key_value("as", as_key),
        "betweenSteps: 350",
        f"start: {one_line({'url': first})}"
        if first
        else "# TODO start: no step names a screen; give the page every video opens on",
        "",
        "# TODO agent: rehearse.py reads story['agent'] and this series builds a workflow; add one when the rehearsal can prove it:",
        "# agent: {name: TODO, role: TODO, instructionsFile: " + slug + ".instructions.txt, tools: [], knowledge: []}",
        "# TODO creates: list every row a take makes, by kind and name, so clean can delete them",
        "creates: []",
        "",
        "blocks:",
    ]
    for name, todos, steps in blocks:
        out.append(f"  {name}:")
        out += [f"    # {t}" for t in todos]
        out += [f"    - {one_line(s)}" for s in steps]
    out += ["", "videos:"]
    for (name, _, _), step in zip(blocks, series.steps, strict=True):
        out += [f"  - n: {step.n}", f"    name: {kebab(step.name)}", f"    film: [{name}]", f"    leaves: [{name}]"]
    out += [f"  - n: {len(blocks) + 1}", "    name: whole-job", "    setup: []", "    film:"]
    if series.whole:
        text = series.whole.rstrip(".")
        out.append(
            "      - "
            + one_line({"kind": "caption", "text": f"{text[:1].upper()}{text[1:]}.", "keep": True, "ms": 2400})
        )
    out += [f"      - {name}" for name, _, _ in blocks]
    out.append("      - {kind: clearCaption}")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("storylines", type=Path, help="the storylines page")
    ap.add_argument("--series", type=int, help="the series number, when the page holds several")
    ap.add_argument("--out", type=Path, required=True, help="the folder the draft files go in")
    ap.add_argument("--slug", help="the story's name (default: the series title in kebab case)")
    args = ap.parse_args(argv)

    series = pick_series(args.storylines, args.series)
    slug = args.slug or kebab(series.title)
    out = args.out.resolve()
    if out in (STORIES, TEAMS):
        raise SystemExit(
            f"from_storyline: {out} holds the real stories and seeds; draft elsewhere and copy files in once no TODO is left"
        )
    source = args.storylines.name
    routes = load_routes()
    todos: list[str] = []

    blocks: list[tuple[str, list[str], list[dict[str, Any]]]] = []
    for step in series.steps:
        step_todos, steps = block_of(step, routes)
        todos += step_todos
        blocks.append((f"step-{step.n}-{kebab(step.name)}", step_todos, steps))

    existing = team_file_for(series.team)
    as_key = existing[1].get("builder", "advisor") if existing else "builder"
    notes = (
        [
            f"note: {existing[0].name} already seeds {series.team}; the draft films as {as_key}, and the seed stub is for comparison"
        ]
        if existing
        else []
    )
    if series.waits:
        notes.append(f"note: series {series.n} waits for: {series.waits}")

    seed, seed_todos = seed_stub(series, source)
    chat, chat_todos = chat_stub(series)
    todos += seed_todos + chat_todos
    todos.append(
        "TODO: agent section: rehearse.py reads story['agent'] and this series builds a workflow; see the comment in the story"
    )
    todos.append("TODO: creates: the rows a take makes are not in the storyline")

    files = {
        out / f"{slug}.yaml": story_text(series, slug, source, as_key, blocks),
        out / f"{slug}.chat.yaml": chat,
        out / f"{kebab(series.team)}.team.json": json.dumps(seed, indent=2) + "\n",
    }
    taken = [p for p in files if p.exists()]
    if taken:
        raise SystemExit(
            f"from_storyline: {taken[0]} already exists; nothing was written. Remove it or pick another --out or --slug"
        )
    out.mkdir(parents=True, exist_ok=True)
    for path, text in files.items():
        path.write_text(text)

    for line in [*notes, *todos]:
        print(line)
    print(f"wrote {len(files)} files to {out}: {', '.join(p.name for p in files)} ({len(todos)} TODO lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
