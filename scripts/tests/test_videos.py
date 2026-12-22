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


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_page_probes_find_what_a_viewer_trips_on_and_nothing_on_a_clean_page() -> None:
    # fails-when: a raw id, placeholder, off-screen text, clipped line or red error on a page goes unreported
    # fails-when: a clean page reports a finding, or a spinner is not taken for progress
    done = subprocess.run(
        ["node", str(VIDEOS / "record.mjs"), "--self-test"],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    for line in (
        "PASS probes report a raw id, a placeholder, off-screen text, a clipped line and a red error",
        "PASS probes report nothing on a clean page",
        "PASS a spinner counts as progress and a plain page does not",
    ):
        assert line in done.stdout, done.stdout


def test_findings_fail_a_take_on_a_bug_or_privacy_finding_unless_it_is_known(tmp_path: Path) -> None:
    # fails-when: a console error or a raw id in a take does not fail the check, or a UX finding does
    # fails-when: a known entry hides a finding it does not match, or a finding the story lists as known still fails
    # fails-when: the findings file leaves out a finding, a note read by eye or the time in the video
    story = tmp_path / "demo.yaml"
    story.write_text(STORY)
    where = tmp_path / "run" / "demo"
    where.mkdir(parents=True)
    (where / "1-create.findings.json").write_text(
        json.dumps(
            [
                {"t": 3.2, "kind": "bug", "severity": "high", "what": "request failed: HTTP 404 GET /v1/agents/ag_x"},
                {
                    "t": 12.0,
                    "kind": "privacy",
                    "severity": "medium",
                    "what": "a raw record id is on screen: ag_0123456789ab",
                },
                {
                    "t": 20.5,
                    "kind": "UX",
                    "severity": "low",
                    "what": "text is cut off with an ellipsis: Wealth Advisory Gu",
                },
            ]
        )
    )
    (where / "1-create.review.yaml").write_text(
        "- {t: 7, kind: UX, severity: medium, what: the Role box has no hint}\n"
    )

    def check() -> subprocess.CompletedProcess[str]:
        return python("findings.py", "check", str(story), "--n", "1", "--run-dir", str(tmp_path / "run"))

    first = check()
    out = first.stdout + first.stderr
    assert first.returncode == 1, out
    assert "FAIL finding 1-create 0:03 [bug, high] request failed: HTTP 404" in out
    assert "FAIL finding 1-create 0:12 [privacy, medium] a raw record id" in out
    assert "findings 1-create: 4 (bug 1, privacy 1, UX 2; known 0)" in out
    sheet = (where / "1-create.findings.md").read_text()
    assert sheet.count("\n- ") == 4 and "0:07 [UX, medium] the Role box has no hint" in sheet, sheet

    (tmp_path / "demo.known.yaml").write_text(
        "- {video: 1, match: 'HTTP 404 GET /v1/agents', why: the agent is gone on purpose}\n"
    )
    second = check()
    assert second.returncode == 1, "the privacy finding is not listed as known"
    assert "FAIL finding 1-create 0:03" not in second.stdout and "FAIL finding 1-create 0:12" in second.stdout

    (tmp_path / "demo.known.yaml").write_text(
        "- {video: 1, match: 'HTTP 404', why: the agent is gone on purpose}\n"
        "- {video: 1, match: 'raw record id', kind: privacy, why: shown by design}\n"
    )
    third = check()
    assert third.returncode == 0, third.stdout + third.stderr
    assert "known 2" in third.stdout
    assert "known: the agent is gone on purpose" in (where / "1-create.findings.md").read_text()


def test_a_team_write_inside_a_take_is_named_as_the_cause_of_the_401s_after_it(tmp_path: Path) -> None:
    # fails-when: a role, member or policy write inside the take's window passes the check
    # fails-when: a 401 after such a write does not name it, or one before it does, or a write outside the take fails it
    story = tmp_path / "demo.yaml"
    story.write_text(STORY)
    run = tmp_path / "run"
    where = run / "demo"
    where.mkdir(parents=True)
    rows = [
        {"t": 4, "kind": "bug", "severity": "medium", "what": "request failed: HTTP 401 GET /v1/agents"},
        {
            "t": 18,
            "kind": "bug",
            "severity": "medium",
            "what": "request failed: HTTP 401 GET /v1/knowledge-bases/options",
        },
    ]
    (where / "1-create.findings.json").write_text(json.dumps(rows))
    (where / "1-create.take.json").write_text(json.dumps({"from": 1_000_000, "mark": 1_010_000, "to": 1_060_000}))
    writes = run / "team-writes.jsonl"

    def write(what: str, start: int, end: int) -> str:
        return json.dumps({"what": what, "from": start, "to": end}) + "\n"

    def check() -> str:
        done = python("findings.py", "check", str(story), "--n", "1", "--run-dir", str(run))
        assert done.returncode == 1, "the 401s are bug findings, so the check fails either way"
        return done.stdout + done.stderr

    writes.write_text(write("publish review policy", 900_000, 901_000))
    outside = check()
    assert "team write" not in outside, outside

    writes.write_text(
        write("publish review policy", 900_000, 901_000) + write("publish review policy", 1_025_000, 1_025_400)
    )
    inside = check()
    assert (
        "FAIL finding 1-create 0:15 [bug, high] a team write changed the publish review policy during the take"
        in inside
    )
    assert "HTTP 401 GET /v1/knowledge-bases/options (after the team write at 0:15)" in inside, inside
    assert "HTTP 401 GET /v1/agents (after" not in inside, inside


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


def test_a_tool_counts_as_picked_only_when_the_film_adds_it_after_ticking() -> None:
    # fails-when: a tool ticked in the picker but never added still counts as one the rehearsed agent holds
    # fails-when: the client-meeting-prep film ticks its tools and never clicks the picker's Add
    sys.path.insert(0, str(VIDEOS))
    import rehearse  # noqa: PLC0415
    import story as stories  # noqa: PLC0415

    def tick(tool: str) -> dict[str, str]:
        return {"kind": "click", "testid": f"tools-match-{tool}"}

    add = {"kind": "click", "testid": "tools-app-add"}
    shown = {"videos": [{"n": 1, "film": [tick("a"), tick("b"), add]}, {"n": 2, "film": [tick("c")]}]}
    assert rehearse.tools_picked(shown) == ["a", "b"], "c is ticked and never added"

    real = stories.load(stories.path_of("client-meeting-prep"))
    assert sorted(rehearse.tools_picked(real)) == sorted(real["agent"]["tools"])
