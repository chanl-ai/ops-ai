"""Reads a story file (scripts/videos/stories/<series>.yaml): what a video series shows, and every step in it.

A story is data: `blocks` hold named lists of steps, a video's `film`, `leaves` and `setup` name blocks or list steps
inline, and `{use: block, args: {...}}` inserts a block with `{{name}}` filled in. `@agent.name|role|instructions` in
a step stands for the story's own `agent` section, so the film and the rehearsal build the same agent. The recorder,
the rehearsal, the check and the clean all read it through here, so none of them guesses what a story means.

    python scripts/videos/story.py plan STORY N     the steps of video N as JSON, for the recorder
    python scripts/videos/story.py numbers STORY    the numbers of the story's videos, in order
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

SHOWN = {"caption", "type", "fill", "paste"}  # steps whose text a viewer can read in the video
# Steps that only show something: setup that runs before the mark drops them, so a take opens where the last one ended.
SHOW_ONLY = {"caption", "clearCaption", "highlight", "pause", "screenshot"}
SLOT = re.compile(r"\{\{(\w+)\}\}")
REF = re.compile(r"^@agent\.(name|role|instructions)$")
STORIES = Path(__file__).resolve().parent / "stories"
TEAMS = Path(__file__).resolve().parent / "teams"
WORKFLOWS = Path(__file__).resolve().parent / "workflows"
ASSETS = Path(__file__).resolve().parent / "assets"
KB_NAME = re.compile(r"\{kb:([^}]+)\}")
REQUIRED = ("series", "team", "as")  # what `plan` hands the recorder besides the steps


def team_dirs() -> list[Path]:
    """Where team files are read from: the folder VIDEO_TEAMS_DIR names, when set, then teams/. A private folder lets a
    team's file stay out of the repository."""
    extra = os.environ.get("VIDEO_TEAMS_DIR")
    return [*([Path(extra)] if extra else []), TEAMS]


def team_file(story: dict[str, Any]) -> str:
    """The team file (<name>.json, named without .json) whose team the story's `team` names. Each team keeps
    its own seed, so a story reads the seed of the team it films and never the last one seeded."""
    for folder in team_dirs():
        for path in sorted(folder.glob("*.json")):
            if json.loads(path.read_text())["team"]["name"] == story["team"]:
                return path.stem
    raise SystemExit(f"{story.get('_path', story.get('series'))}: no team file under teams/ is named {story['team']!r}")


def path_of(story: str | Path) -> Path:
    """A story named by its file, or by its name in scripts/videos/stories/."""
    text = str(story)
    return Path(text) if "/" in text or text.endswith((".yaml", ".yml")) else STORIES / f"{text}.yaml"


def siblings(path: Path) -> list[Path]:
    """The files a story's behaviour depends on, beside it: its chat script and its agent's instructions."""
    stem = path.name.removesuffix(".yaml").removesuffix(".yml")
    return [path.with_name(f"{stem}.chat.yaml"), path.with_name(f"{stem}.instructions.txt")]


def workflow_files(spec: dict[str, Any]) -> list[Path]:
    """The files a workflow story's behaviour depends on: the workflow definition and each claim form it runs on."""
    return [WORKFLOWS / spec["file"], *(ASSETS / run["attachment"] for run in spec.get("runs") or [])]


def fingerprint(story: str | Path) -> str:
    """One hash of the story and of every file it depends on: beside it (its chat script and agent instructions) and,
    for a workflow story, the workflow definition and the forms the rehearsal runs it on."""
    import yaml  # noqa: PLC0415

    path = path_of(story)
    digest = hashlib.sha256(path.read_bytes())
    held = (yaml.safe_load(path.read_text()) or {}).get("workflow")
    for other in [*siblings(path), *(workflow_files(held) if held else [])]:
        if other.exists():
            digest.update(other.name.encode())
            digest.update(other.read_bytes())
    return digest.hexdigest()


def workflow_definition(spec: dict[str, Any], knowledge: dict[str, str], mailbox: str) -> dict[str, Any]:
    """The workflow the story rehearses, from its file: `{kb:Name}` becomes that seeded knowledge base's id and
    `{mailbox}` the mailbox address. A name the seed does not hold stops the rehearsal, because an empty id would let
    the workflow run on no knowledge and still look right."""
    text = (WORKFLOWS / spec["file"]).read_text()
    for name in KB_NAME.findall(text):
        if name not in knowledge:
            raise SystemExit(f"{spec['file']}: knowledge base {name!r} is not in the seed ({sorted(knowledge)})")
    text = KB_NAME.sub(lambda found: knowledge[found.group(1)], text).replace("{mailbox}", mailbox)
    return json.loads(text)


def load(story: str | Path) -> dict[str, Any]:
    import yaml  # noqa: PLC0415

    path = path_of(story)
    loaded = yaml.safe_load(path.read_text())
    if not isinstance(loaded, dict) or not loaded.get("series"):
        raise SystemExit(f"{path}: not a story (no series)")
    for key in REQUIRED:
        if not loaded.get(key):
            raise SystemExit(f"{path}: not a story (no {key})")
    for number, one in enumerate(loaded.get("videos") or [], 1):
        for key in ("n", "name"):
            if key not in one:
                raise SystemExit(f"{path}: video {number} has no {key}")
    loaded["_dir"] = str(path.parent)
    loaded["_stem"] = path.name.removesuffix(".yaml").removesuffix(".yml")
    loaded["_path"] = str(path)
    return loaded


def instructions_of(story: dict[str, Any]) -> str:
    name = (story.get("agent") or {}).get("instructionsFile")
    if not name:
        return ""
    return (Path(story["_dir"]) / name).read_text().strip()


def refs(story: dict[str, Any], value: Any) -> Any:
    """Replaces `@agent.<field>` with that field of the story's agent section."""
    if isinstance(value, str):
        found = REF.match(value)
        if not found:
            return value
        field = found.group(1)
        return instructions_of(story) if field == "instructions" else (story.get("agent") or {})[field]
    if isinstance(value, list):
        return [refs(story, v) for v in value]
    if isinstance(value, dict):
        return {k: refs(story, v) for k, v in value.items()}
    return value


def fill(value: Any, args: dict[str, Any]) -> Any:
    if isinstance(value, str):
        whole = SLOT.fullmatch(value)
        if whole:
            return args[whole.group(1)]
        return SLOT.sub(lambda m: str(args[m.group(1)]), value)
    if isinstance(value, list):
        return [fill(v, args) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, args) for k, v in value.items()}
    return value


def expand(story: dict[str, Any], what: Any, depth: int = 0) -> list[dict[str, Any]]:
    """The steps a block name, a step, or a list of those stands for."""
    if depth > 8:
        raise SystemExit("story: blocks use each other more than 8 deep")
    if what is None:
        return []
    if isinstance(what, str):
        blocks = story.get("blocks") or {}
        if what not in blocks:
            raise SystemExit(f"story: no block named {what}")
        return expand(story, blocks[what], depth + 1)
    if isinstance(what, dict):
        if "use" in what:
            blocks = story.get("blocks") or {}
            if what["use"] not in blocks:
                raise SystemExit(f"story: no block named {what['use']}")
            return expand(story, fill(blocks[what["use"]], what.get("args") or {}), depth + 1)
        return [what]
    return [step for part in what for step in expand(story, part, depth + 1)]


def video(story: dict[str, Any], n: int) -> dict[str, Any]:
    found = next((v for v in story.get("videos") or [] if v.get("n") == n), None)
    if found is None:
        raise SystemExit(f"story {story['series']}: no video {n}")
    return found


def setup_of(story: dict[str, Any], n: int) -> list[dict[str, Any]]:
    """What runs unfilmed before video `n`: its own `setup`, else what videos 1..n-1 each leave behind."""
    own = video(story, n)
    if own.get("setup") is not None:
        return expand(story, own["setup"])
    steps: list[dict[str, Any]] = []
    for earlier in sorted(story.get("videos") or [], key=lambda v: v["n"]):
        if earlier["n"] < n:
            steps += expand(story, earlier.get("leaves"))
    return steps


def quiet(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for step in steps:
        kind = step.get("kind")
        if kind in SHOW_ONLY:
            continue
        if kind == "click":
            out.append({**step, "highlight": False})
        elif kind == "type":
            out.append({**step, "delay": 5})
        else:
            out.append(step)
    return out


def with_files(story: dict[str, Any], steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A step that names a `file` gets that file's text as its `value`, read from beside the story."""
    out = []
    for step in steps:
        if "file" in step and "value" not in step:
            out.append({**step, "value": (Path(story["_dir"]) / step["file"]).read_text().strip()})
        else:
            out.append(step)
    return out


def plan(story: dict[str, Any], n: int) -> dict[str, Any]:
    """Everything the recorder needs for video `n`, with every block expanded and every reference filled in."""
    try:
        return _plan(story, n)
    except KeyError as missing:
        # A block slot no call fills, or an @agent field the story's agent section lacks.
        raise SystemExit(
            f"{story.get('_path', story.get('series'))}: the story uses {missing.args[0]!r} and does not define it"
        ) from None


def _plan(story: dict[str, Any], n: int) -> dict[str, Any]:
    own = video(story, n)
    prepared = refs(story, {"setup": quiet(setup_of(story, n)), "film": expand(story, own.get("film"))})
    return {
        "series": story["series"],
        "n": n,
        "name": own["name"],
        "title": f"{story['series']}-{n}-{own['name']}",
        "team": story["team"],
        "teamFile": team_file(story),
        "as": story["as"],
        "betweenSteps": story.get("betweenSteps"),
        "start": story.get("start"),
        "setup": with_files(story, prepared["setup"]),
        "film": with_files(story, prepared["film"]),
    }


def shown_texts(story: dict[str, Any]) -> list[tuple[str, str]]:
    """(where, text) for every string a viewer can read: captions and what a step types or pastes."""
    out: list[tuple[str, str]] = []
    for v in story.get("videos") or []:
        for step in with_files(story, expand(story, v.get("film"))):
            out += _texts(f"video {v.get('n')}", refs(story, step))
    for name, steps in (story.get("blocks") or {}).items():
        for step in with_files(story, _inline(steps)):
            out += _texts(f"block {name}", refs(story, step))
    return out


def _texts(where: str, step: dict[str, Any]) -> list[tuple[str, str]]:
    if step.get("kind") not in SHOWN:
        return []
    return [
        (f"{where} {step['kind']}.{key}", step[key])
        for key in ("text", "kicker", "value")
        if isinstance(step.get(key), str)
    ]


def _inline(what: Any) -> list[dict[str, Any]]:
    if isinstance(what, dict):
        return [what]
    if isinstance(what, list):
        return [step for part in what for step in _inline(part)]
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    one = sub.add_parser("plan")
    one.add_argument("story")
    one.add_argument("n", type=int)
    many = sub.add_parser("numbers")
    many.add_argument("story")
    args = ap.parse_args()
    story = load(args.story)
    if args.command == "numbers":
        print(" ".join(str(v["n"]) for v in sorted(story.get("videos") or [], key=lambda v: v["n"])))
        return 0
    print(json.dumps(plan(story, args.n)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
