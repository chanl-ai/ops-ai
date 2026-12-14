"""Demo-video tooling (scripts/videos): the three ways a take goes wrong before anyone watches it.

1. The overlay frames an element that is cut off by the window edge, or one too wide to frame at all.
2. A take starts on an agent that was never rehearsed twice against the real model.
3. A caption or frame shows a home path, a host name or test leftovers, or a clean removes a row it did not make.

None of these reaches the stack: the overlay runs on a page the self-test builds, the stamp and the scan read files,
and the clean plan is a function of rows handed to it.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VIDEOS = ROOT / "scripts" / "videos"

STORY = """\
series: demo
team: Wealth Advisory Desk
as: advisor@example.test
creates:
  - {kind: agent, name: Client Meeting Prep}
videos:
  - n: 1
    name: create
    film:
      - {kind: caption, text: "Create a new agent and give it a name."}
"""


def python(script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VIDEOS / script), *args],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        timeout=60,
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_overlay_frames_a_clipped_element_whole_and_refuses_one_wider_than_the_window() -> None:
    # fails-when: a highlight of an element cut off by the window edge is drawn on the clipped part only
    # fails-when: an element wider than the window is framed anyway, so the take films a cropped box
    done = subprocess.run(
        ["node", str(VIDEOS / "record.mjs"), "--self-test"],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS clipped element framed whole" in done.stdout
    assert "PASS wider than the viewport fails" in done.stdout


def test_take_is_refused_without_two_clean_rehearsals_of_the_current_story(tmp_path: Path) -> None:
    # fails-when: a rehearsal log with an HTTP error line still lets a take start
    # fails-when: a story edited after its rehearsals still counts as rehearsed
    story, chat, run = tmp_path / "demo.yaml", tmp_path / "demo.chat.yaml", tmp_path / "run"
    story.write_text(STORY)
    chat.write_text("agent: Client Meeting Prep\nturns: []\n")
    log = run / "demo" / "rehearsal.log"
    log.parent.mkdir(parents=True)
    clean = "PASS rehearsal 1 of 2\nPASS rehearsal 2 of 2\n"

    def gate() -> subprocess.CompletedProcess[str]:
        return python("rehearse.py", "gate", str(story), "--run-dir", str(run))

    log.write_text("PASS rehearsal 1 of 2\n")
    assert python("rehearse.py", "stamp", str(story), "--run-dir", str(run)).returncode == 1, "one rehearsal is not two"

    log.write_text(clean)
    assert python("rehearse.py", "stamp", str(story), "--run-dir", str(run)).returncode == 0
    assert gate().returncode == 0, "control: two clean rehearsals of this story pass the gate"

    log.write_text(clean + "HTTP 422 POST /v1/agents\n")
    refused = gate()
    assert refused.returncode == 1 and "422" in refused.stdout + refused.stderr

    log.write_text(clean)
    assert gate().returncode == 0
    story.write_text(STORY.replace("give it a name", "name it"))
    stale = gate()
    assert stale.returncode == 1 and "changed" in stale.stdout + stale.stderr

    made = subprocess.run(
        ["make", "-C", str(ROOT), "video", f"STORY={story}", f"VIDEO_RUN_DIR={run}"],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    assert made.returncode != 0 and "refused" in made.stdout + made.stderr, "make video must stop at its first line"


def test_video_check_fails_on_leaks_and_clean_removes_only_what_the_story_made(tmp_path: Path) -> None:
    # fails-when: a caption naming a home path, a host name or a [test] row passes the text scan
    # fails-when: clean deletes the seed's rows, another team's rows or a row the story did not make
    home, user = str(Path.home()), getpass.getuser()
    host = "-".join(["studio", "mac", "7"])
    story = tmp_path / "leaky.yaml"
    story.write_text(
        STORY.replace(
            'text: "Create a new agent and give it a name."',
            f'text: "Open {home}/notes on {host} as {user}, then [test] probe"',
        )
    )
    env = {"VIDEO_FORBIDDEN": host}
    found = python("check_video.py", str(story), "--text-only", env=env)
    out = found.stdout + found.stderr
    assert found.returncode == 1, out
    for kind in ("home path", "host name", "user name", "test leftover"):
        assert kind in out, f"{kind!r} not reported:\n{out}"

    fine = tmp_path / "fine.yaml"
    fine.write_text(STORY)
    assert python("check_video.py", str(fine), "--text-only", env=env).returncode == 0, "control: a clean story passes"

    rows = [
        {"kind": "agent", "id": "ag_made", "name": "Client Meeting Prep", "teamId": "team_desk"},
        {"kind": "agent", "id": "ag_probe", "name": "[test] probe", "teamId": "team_desk"},
        {"kind": "agent", "id": "ag_assistant", "name": "Desk Assistant", "teamId": "team_desk"},
        {"kind": "kb", "id": "kb_seed", "name": "Wealth Advisory Guide", "teamId": "team_desk"},
        {"kind": "agent", "id": "ag_other", "name": "Client Meeting Prep", "teamId": "team_other"},
        {"kind": "thread", "id": "th_made", "name": "Client Meeting Prep", "teamId": "team_desk"},
        {"kind": "thread", "id": "th_assistant", "name": "Desk Assistant", "teamId": "team_desk"},
    ]
    rows_file = tmp_path / "rows.json"
    rows_file.write_text(json.dumps(rows))
    plan = python("demo_team.py", "plan-clean", str(rows_file), "--story", str(fine), "--team-id", "team_desk")
    assert plan.returncode == 0, plan.stdout + plan.stderr
    assert {r["id"] for r in json.loads(plan.stdout)} == {"ag_made", "ag_probe", "th_made"}

    clash = tmp_path / "clash.yaml"
    clash.write_text(STORY.replace("name: Client Meeting Prep", "name: Wealth Advisory Guide").replace("agent", "kb"))
    refused = python("demo_team.py", "plan-clean", str(rows_file), "--story", str(clash), "--team-id", "team_desk")
    assert refused.returncode != 0, "a story may not name a row the seed made"
