"""Rehearsal before a take: the agent a story films is built through the API and asked what the video will ask, against
the real model, twice. A take starts only on a stamp from two clean rehearsals of this exact story.

    rehearse.py run STORY [--times 2] [--run-dir DIR]    build, publish, chat, delete; write the log and the stamp
    rehearse.py stamp STORY [--run-dir DIR]              stamp the log if it holds two clean rehearsals
    rehearse.py gate STORY [--run-dir DIR]               exit 1 (with why) unless the stamp is current and the log clean

The log is <run-dir>/<series>/rehearsal.log: `PASS rehearsal i of N`, `FAIL ...`, `HTTP 4xx/5xx METHOD path`,
`CONSOLE error ...`. A story or chat script edited after its rehearsals changes the stamp's hash, so it counts as
unrehearsed. `gate` and `stamp` read files only; `run` needs the stack.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import story as stories  # noqa: E402

NEEDED = 2
PASS = re.compile(r"^PASS rehearsal (\d+) of (\d+)\b")
PROBLEM = re.compile(r"^(FAIL\b|HTTP [45]\d\d\b|CONSOLE error\b)")
DEFAULT_RUN_DIR = Path(os.environ.get("VIDEO_RUN_DIR") or ROOT / ".run" / "videos")


def series_of(story: Path) -> str:
    found = re.search(r"^series:\s*([\w.-]+)", story.read_text(), re.MULTILINE)
    if not found:
        raise SystemExit(f"rehearse: {story} names no series")
    return found.group(1)


def files(story: str, run_dir: Path) -> tuple[Path, Path, Path]:
    path = stories.path_of(story)
    where = run_dir / series_of(path)
    return path, where / "rehearsal.log", where / "rehearsal.stamp"


def read_log(log: Path) -> tuple[int, list[str]]:
    passes, problems = 0, []
    for raw in log.read_text().splitlines() if log.exists() else []:
        line = raw.strip()
        if PASS.match(line):
            passes += 1
        elif PROBLEM.match(line):
            problems.append(line)
    return passes, problems


def stamp(story: str, run_dir: Path) -> int:
    path, log, mark = files(story, run_dir)
    passes, problems = read_log(log)
    if problems:
        print(f"rehearse: not stamped, the log holds {problems[0]!r}", file=sys.stderr)
        return 1
    if passes < NEEDED:
        print(f"rehearse: not stamped, {passes} clean rehearsal(s) of {NEEDED} needed", file=sys.stderr)
        return 1
    mark.write_text(
        json.dumps({"hash": stories.fingerprint(path), "passes": passes, "at": datetime.now(UTC).isoformat()}) + "\n"
    )
    print(f"stamped {mark.name}: {passes} clean rehearsals of {path.name}")
    return 0


def gate(story: str, run_dir: Path) -> int:
    path, log, mark = files(story, run_dir)
    command = f"make video-rehearse STORY={path.name.removesuffix('.yaml')}"
    if not mark.exists():
        print(f"refused: {path.name} has no rehearsal stamp; run `{command}`", file=sys.stderr)
        return 1
    held = json.loads(mark.read_text())
    if held.get("hash") != stories.fingerprint(path):
        print(
            f"refused: {path.name} (or its chat script) changed since its rehearsals; run `{command}`", file=sys.stderr
        )
        return 1
    passes, problems = read_log(log)
    if problems:
        print(f"refused: the rehearsal log holds {problems[0]!r}; run `{command}`", file=sys.stderr)
        return 1
    if passes < NEEDED:
        print(f"refused: {passes} clean rehearsal(s) in the log, {NEEDED} needed; run `{command}`", file=sys.stderr)
        return 1
    print(f"rehearsed: {passes} clean rehearsals of {path.name}")
    return 0


# ── The rehearsal itself ─────────────────────────────────────────────────────────────────────────────────────────────


def tools_picked(story: dict[str, Any]) -> list[str]:
    """The tool ids the film's own steps pick, so the rehearsed agent holds exactly what the video shows.

    A click on a match only ticks the tool; the agent holds it once the picker's Add is clicked, so ticks that no Add
    follows in the same video are not counted.
    """
    out: list[str] = []
    for v in story.get("videos") or []:
        ticked: list[str] = []
        for step in stories.expand(story, v.get("film")) + stories.expand(story, v.get("leaves")):
            testid = str(step.get("testid") or "")
            match = re.fullmatch(r"tools-match-(.+)", testid)
            if match and match.group(1) not in ticked:
                ticked.append(match.group(1))
            elif testid == "tools-app-add":
                out.extend(t for t in ticked if t not in out)
                ticked = []
    return out


def run(story_arg: str, times: int, run_dir: Path) -> int:
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_team as team  # noqa: PLC0415
    from sample_team import Refused, data, decide_publish, save_agent  # noqa: PLC0415

    path = stories.path_of(story_arg)
    story = stories.load(path)
    agent = story["agent"]
    chat_file = path.with_name(f"{story['_stem']}.chat.yaml")
    if not chat_file.exists():
        raise SystemExit(f"rehearse: {chat_file.name} is missing: a story needs a chat script to rehearse")
    log_path = files(story_arg, run_dir)[1]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("")

    def say(line: str) -> None:
        print(line, flush=True)
        with log_path.open("a") as out:
            out.write(line + "\n")

    picked = tools_picked(story)
    if sorted(picked) != sorted(agent["tools"]):
        say(f"FAIL the film picks {picked} but the agent section lists {agent['tools']}")
        return 1
    seed = team.read_seed(run_dir, stories.team_file(story))
    advisor = team.person(seed, story["as"])
    publisher = team.person(seed, "publisher")
    knowledge = [seed["knowledge"][name] for name in agent["knowledge"]]
    instructions = stories.instructions_of(story)
    failed = 0
    for i in range(1, times + 1):
        made: str | None = None
        name = f"[test] {agent['name']} rehearsal {i}"
        try:
            api = advisor("agents")
            body = {"name": name, "role": agent["role"], "instructions": instructions, "channels": ["chat"]}
            made = str(data(api.post("/v1/agents", json=body))["id"])
            data(
                save_agent(
                    api,
                    made,
                    {
                        "role": agent["role"],
                        "instructions": instructions,
                        "toolIds": agent["tools"],
                        "collections": knowledge,
                        "note": "Rehearsal before a take.",
                    },
                )
            )
            version = data(api.get(f"/v1/agents/{made}"))["version"]
            review = data(
                api.post(f"/v1/agents/{made}/publish-requests", json={"version": version, "note": "Rehearsal."})
            )
            decide_publish(publisher, review, f"rehearsal agent {i}")
            scripted = chat_script_for(chat_file, str(made), run_dir / story["series"])
            chat = ["make", "-C", str(ROOT), "chat-script", f"FILE={scripted}", f"AS={advisor.email}"]
            done = subprocess.run(
                [*chat, f"TEAM={seed['team']['id']}"],
                capture_output=True,
                check=False,
                text=True,
                timeout=900,
            )
            lines = [ln for ln in (done.stdout + done.stderr).splitlines() if ln.strip()]
            for line in lines:
                print(f"  {line}", flush=True)
            bad = [ln for ln in lines if re.match(r"^\s*(FAIL|HTTP [45]\d\d)\b", ln)]
            if done.returncode != 0 or bad:
                why = bad[0].strip() if bad else f"chat-script exited {done.returncode}"
                say(f"FAIL rehearsal {i} of {times}: {why}")
                failed += 1
            else:
                say(f"PASS rehearsal {i} of {times}")
        except Refused as refused:
            say(f"HTTP {refused.status} {str(refused).split(' answered ')[0]}")
            say(f"FAIL rehearsal {i} of {times}: {str(refused)[:240]}")
            failed += 1
        finally:
            if made:
                gone = advisor("agents").delete(f"/v1/agents/{made}")
                if gone.status_code >= 400:
                    say(f"FAIL could not delete rehearsal agent {made}: {gone.status_code}")
                    failed += 1
        time.sleep(1)
    if failed:
        print(f"{failed} problem(s); no stamp", file=sys.stderr)
        return 1
    return stamp(story_arg, run_dir)


def chat_script_for(chat_file: Path, agent_id: str, where: Path) -> Path:
    """The story's chat script aimed at the rehearsal agent, written beside the log. The agent is named by id: New
    chat's list carries a label and no name, so a name never matches there."""
    import yaml  # noqa: PLC0415

    script = yaml.safe_load(chat_file.read_text())
    script["agent"] = agent_id
    where.mkdir(parents=True, exist_ok=True)
    out = where / "rehearsal.chat.yaml"
    out.write_text(yaml.safe_dump(script, sort_keys=False))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["run", "stamp", "gate"])
    ap.add_argument("story")
    ap.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    ap.add_argument("--times", type=int, default=NEEDED)
    args = ap.parse_args()
    if args.command == "gate":
        return gate(args.story, args.run_dir)
    if args.command == "stamp":
        return stamp(args.story, args.run_dir)
    return run(args.story, max(args.times, NEEDED), args.run_dir)


if __name__ == "__main__":
    raise SystemExit(main())
