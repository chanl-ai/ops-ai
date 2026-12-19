"""The demo video tooling (scripts/videos): a story is checked before it films, a take waits for two clean rehearsals of
the story as it stands, nothing a viewer should not see reaches a published video, and the seed and clean steps only
ever write to the team's own rows. The recorder's overlay and probes have their own check: `record.mjs --self-test`.

Names, hosts and paths are invented. The operating system's answers (host name, user name, home folder) and ffmpeg are
faked at the edge; the platform's services are a loopback server that records every call it receives."""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "videos"))
import check_video
import demo_team
import findings
import rehearse
import sample_team
import story as stories

VIDEOS = Path(__file__).resolve().parents[1] / "videos"
HOST, USER = "halcyon-mbp", "quillmoor"
# Built from parts so this file holds no real path.
HOME_PATH = "/".join(["", "Users", "jdoe", "Projects", "ops"])
TEAM = "team_wealth_desk"
OTHER_TEAM = "team_other"
ADVISOR = "advisor@desk.example"
Cli = Callable[..., tuple[int, str]]


# ── helpers ───────────────────────────────────────────────────────────────────────────────────────────────────────────


def write_story(folder: Path, name: str = "demo", **parts: Any) -> Path:
    """A story file in `folder`; a part given as None is left out of it."""
    story: dict[str, Any] = {
        "series": name,
        "team": "Wealth Advisory Desk",
        "as": "advisor",
        "creates": [{"kind": "agent", "name": "Client Meeting Prep"}],
        "blocks": {"open": [{"kind": "pause", "ms": 100}]},
        "videos": [{"n": 1, "name": "intro", "film": ["open"]}],
    }
    for key, value in parts.items():
        if value is None:
            story.pop(key, None)
        else:
            story[key] = value
    path = folder / f"{name}.yaml"
    path.write_text(yaml.safe_dump(story, sort_keys=False))
    return path


def film(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"videos": [{"n": 1, "name": "intro", "film": list(steps)}]}


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Cli:
    """Runs a tool's own `main()` on the given command line; returns its exit code and everything it printed."""

    def call(module: Any, *argv: object) -> tuple[int, str]:
        monkeypatch.setattr(sys, "argv", [f"{module.__name__}.py", *map(str, argv)])
        try:
            code = module.main()
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
            if isinstance(stop.code, str):
                print(stop.code, file=sys.stderr)
        seen = capsys.readouterr()
        return code, seen.out + seen.err

    return call


@pytest.fixture
def this_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """check_video asks the operating system who and where it is; these tests answer with invented names."""
    monkeypatch.setattr(check_video.socket, "gethostname", lambda: f"{HOST}.local")
    monkeypatch.setattr(check_video.getpass, "getuser", lambda: USER)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("VIDEO_FORBIDDEN", raising=False)


def rehearsed(folder: Path, passes: int = 2) -> tuple[Path, Path]:
    """A story with its chat script and instructions, and a run folder whose log holds `passes` clean rehearsals."""
    story_file = write_story(folder, agent={"instructionsFile": "demo.instructions.txt"})
    (folder / "demo.chat.yaml").write_text("steps:\n  - say: Prep me for tomorrow.\n")
    (folder / "demo.instructions.txt").write_text("Ask which client first.\n")
    run = folder / "run"
    (run / "demo").mkdir(parents=True)
    (run / "demo" / "rehearsal.log").write_text("".join(f"PASS rehearsal {i} of 2\n" for i in range(1, passes + 1)))
    return story_file, run


# ── a loopback stand-in for the platform's services ───────────────────────────────────────────────────────────────────


class Stack:
    """The rows and calls of the services the tooling talks to. Every list answers with every team's rows, as the
    knowledge-base list does, so the tooling's own team check is what keeps another team's rows safe."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {
            "agents": [],
            "knowledge-bases": [],
            "tool-modules": [],
            "app-credentials": [],
            "document-types": [],
        }
        # Per-team switches as the policies route holds them: {key: {team id: on}}.
        self.policies: dict[str, dict[str, bool]] = {}
        self.threads: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.origin = ""

    def deleted(self) -> list[str]:
        return sorted(path for method, path, _ in self.calls if method == "DELETE")

    def written(self) -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] in ("POST", "PUT")]


def handler_for(stack: Stack) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            return

        def answer(self, status: int, body: Any = None) -> None:
            payload = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def route(self) -> None:
            path = unquote(urlsplit(self.path).path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            stack.calls.append((self.command, path, body))
            if path == "/api/platform/v1/health":
                return self.answer(200, {})
            if path == "/api/platform/v1/auth/sign-in":
                return self.answer(200, {"data": {"token": body["email"]}})
            policy = re.fullmatch(r"/api/platform/v1/policies/(\w+)", path)
            if policy:
                switches = stack.policies.setdefault(policy[1], {})
                if self.command == "PUT":
                    switches[self.headers.get("X-Team-Id", "")] = bool((body or {}).get("value"))
                return self.answer(200, {"data": {"value": dict(switches)}})
            if path == "/api/files/v1/files/uploads":
                return self.answer(200, {"data": {"fileId": "file_1"}})
            if path == "/api/files/v1/files/uploads/file_1/complete":
                return self.answer(200, {"data": {"file": {"id": "file_1"}}})
            thread = re.fullmatch(r"/api/agents/v1/threads(?:/(\w+))?", path)
            if thread:
                if self.command == "DELETE":
                    mine = stack.threads.get(token, [])
                    stack.threads[token] = [t for t in mine if t["threadId"] != thread[1]]
                    return self.answer(204)
                return self.answer(200, {"data": stack.threads.get(token, [])})
            row = re.fullmatch(r"/api/\w+/v1/([a-z-]+)(?:/([\w.-]+))?", path)
            if row and row[1] in stack.rows:
                rows = stack.rows[row[1]]
                if row[2] is None:
                    if self.command == "POST":
                        made = {"id": f"{row[1]}_made", **(body or {})}
                        rows.append(made)
                        return self.answer(201, {"data": made})
                    return self.answer(200, {"data": rows})
                found = next((r for r in rows if r["id"] == row[2]), None)
                if found is None:
                    return self.answer(404, {"error": {"code": "not_found"}})
                if self.command == "DELETE":
                    rows.remove(found)
                    return self.answer(204)
                return self.answer(200, {"data": found})
            return self.answer(200, {"data": {}})

        do_GET = do_POST = do_PUT = do_DELETE = route  # noqa: N815

    return Handler


def serving(fake: Stack) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_for(fake))
    fake.origin = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def decoy() -> Iterator[Stack]:
    """A second stand-in on its own port: the origin a stale seed.json names. It must never be called."""
    fake = Stack()
    server = serving(fake)
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> Iterator[Stack]:
    fake = Stack()
    server = serving(fake)
    port = server.server_address[1]
    # If the health probe ever failed, the tooling would fall back to the real stack's ports: aim those at the fake too.
    for service in sample_team.SERVICES:
        monkeypatch.setenv(f"OPS_{service.upper()}_PORT", str(port))
    monkeypatch.setenv("OPS_PLATFORM_DEMO_PASSWORD", "not-a-real-password")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setattr(sample_team, "FAILED", [])
    yield fake
    server.shutdown()
    server.server_close()


def seeded(folder: Path, fake: Stack) -> tuple[Path, Path]:
    """The seed.json and the admin env file that clean and scrub read, for a team on `fake`."""
    run = folder / "run"
    run.mkdir(exist_ok=True)
    people = {k: {"email": f"{k}@desk.example", "name": k.title()} for k in ("advisor", "publisher")}
    seed = {
        "origin": fake.origin,
        "team": {"id": TEAM, "name": "Wealth Advisory Desk"},
        "people": people,
        "knowledge": {"Wealth Advisory Guide": "kb_1"},
        "baseline": [{"kind": "kb", "name": "Wealth Advisory Guide"}, {"kind": "module", "name": "wealth-portfolios"}],
    }
    (run / "seeds").mkdir(exist_ok=True)
    (run / "seeds" / "wealth-desk.json").write_text(json.dumps(seed))
    env = folder / "admin.env"
    env.write_text("OPS_DEMO_ADMIN_EMAIL=admin@desk.example\nOPS_DEMO_ADMIN_PASSWORD=not-a-real-password\n")
    return run, env


# ── tests ─────────────────────────────────────────────────────────────────────────────────────────────────────────────


def test_a_story_missing_a_field_gives_the_recorder_no_plan_and_names_the_field(tmp_path: Path) -> None:
    """A story without a series, team, person or video name, with an unknown block or a missing slot, is refused."""
    blocks = {"ask": [{"kind": "type", "label": "Message", "value": "{{question}}"}]}
    cases: list[tuple[dict[str, Any], int, str]] = [
        ({"series": None}, 1, "series"),
        ({"team": None}, 1, "team"),
        ({"as": None}, 1, "as"),
        ({"videos": [{"n": 1, "film": ["open"]}]}, 1, "name"),
        (film({"use": "no-such-block"}), 1, "no-such-block"),
        ({}, 2, "video 2"),
        ({"blocks": blocks} | film({"use": "ask"}), 1, "question"),
    ]
    for parts, n, field in cases:
        path = write_story(tmp_path, **parts)
        with pytest.raises(SystemExit) as refused:
            stories.plan(stories.load(path), n)
        assert re.search(rf"\b{field}\b", str(refused.value)), f"{parts}: {refused.value!r} does not name {field!r}"
        if field in {"team", "as", "name", "question"}:
            assert path.name in str(refused.value), f"{parts}: {refused.value!r} does not name the file {path.name}"
    path = tmp_path / "list.yaml"
    path.write_text("- not\n- a story\n")
    with pytest.raises(SystemExit, match="series"):
        stories.load(path)


def test_a_take_is_refused_until_two_clean_rehearsals_are_stamped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No stamp, one clean rehearsal, or a failed rehearsal in the log after the stamp all keep the gate shut."""
    story_file, run = rehearsed(tmp_path, passes=1)
    log = run / "demo" / "rehearsal.log"
    assert rehearse.gate(str(story_file), run) == 1
    assert "no rehearsal stamp" in capsys.readouterr().err
    assert rehearse.stamp(str(story_file), run) == 1
    assert "1 clean rehearsal(s) of 2" in capsys.readouterr().err
    log.write_text("PASS rehearsal 1 of 2\nPASS rehearsal 2 of 2\n")
    assert rehearse.stamp(str(story_file), run) == 0
    assert rehearse.gate(str(story_file), run) == 0
    log.write_text(log.read_text() + "HTTP 500 POST /v1/agents\n")
    capsys.readouterr()
    assert rehearse.gate(str(story_file), run) == 1
    assert "HTTP 500" in capsys.readouterr().err


def test_the_stamp_goes_stale_when_the_story_its_chat_script_or_instructions_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A take on an agent that differs from the rehearsed one is refused; the known-findings file is not part of it."""
    story_file, run = rehearsed(tmp_path)
    assert rehearse.stamp(str(story_file), run) == 0
    assert rehearse.gate(str(story_file), run) == 0
    for edited in (story_file, tmp_path / "demo.chat.yaml", tmp_path / "demo.instructions.txt"):
        before = edited.read_text()
        edited.write_text(before + "\n# edited after the rehearsal\n")
        capsys.readouterr()
        assert rehearse.gate(str(story_file), run) == 1, f"editing {edited.name} left the stamp valid"
        assert "changed since its rehearsals" in capsys.readouterr().err
        edited.write_text(before)
        assert rehearse.gate(str(story_file), run) == 0
    (tmp_path / "demo.known.yaml").write_text("- {match: HTTP 404, why: probed before it is made}\n")
    assert rehearse.gate(str(story_file), run) == 0


@pytest.mark.usefixtures("this_machine")
def test_a_path_host_user_or_test_row_in_a_caption_or_typed_text_fails_the_check(tmp_path: Path, cli: Cli) -> None:
    """Captions, kickers, typed or pasted values and unused blocks are scanned for what a viewer must not read."""
    caption: Callable[[str], dict[str, Any]] = lambda text: {"kind": "caption", "text": text}  # noqa: E731
    leaks: list[tuple[str, dict[str, Any]]] = [
        ("home path", film(caption(f"Open {HOME_PATH}"))),
        ("host name", film({"kind": "type", "testid": "search", "value": f"Signed in from {HOST}"})),
        ("user name", film({"kind": "caption", "text": "Your desk", "kicker": f"{USER}'s team"})),
        ("test leftover", film({"kind": "paste", "value": "[test] Client Meeting Prep rehearsal 1"})),
        ("test leftover", {"blocks": {"unused": [caption("Lorem ipsum dolor sit amet")]}} | film()),
    ]
    for kind, parts in leaks:
        path = write_story(tmp_path, **parts)
        code, out = cli(check_video, path, "--text-only")
        assert code == 1 and f"FAIL {kind}" in out, f"{kind}: exit {code}, printed {out!r}"
    clean = write_story(tmp_path, **film(caption("Create a new agent and give it a name.")))
    code, out = cli(check_video, clean, "--text-only")
    assert code == 0 and "check: no path, host, user or test row" in out, out


@pytest.mark.usefixtures("this_machine")
def test_a_path_host_user_test_row_or_local_address_in_page_text_fails_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: Cli
) -> None:
    """The page text the recorder dumps after each step is scanned, with ffmpeg faked, and a clean page passes."""
    monkeypatch.setattr(check_video.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(check_video.subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, "", ""))
    story_file = write_story(tmp_path)
    run = tmp_path / "run"
    where = run / "demo"
    (where / "1-intro.frames").mkdir(parents=True)
    (where / "1-intro.mp4").write_bytes(b"not a real video")
    (where / "1-intro.findings.json").write_text("[]")
    page = where / "1-intro.frames" / "step-001.txt"
    leaks = {
        "home path": f"Saved to {HOME_PATH}",
        "host name": f"Connected to {HOST}",
        "user name": f"Welcome back, {USER}",
        "test leftover": "[test] Client Meeting Prep rehearsal 1",
        "local address": "Open http://localhost:3016/build/agents",
    }
    for kind, text in leaks.items():
        page.write_text(f"Agents\n{text}\n")
        code, out = cli(check_video, story_file, "--run-dir", run)
        assert code == 1 and f"FAIL {kind}: 1-intro frame step-001" in out, f"{kind}: exit {code}, printed {out!r}"
    page.write_text("Agents\nClient Meeting Prep\nWealth Advisory Guide\n")
    code, out = cli(check_video, story_file, "--run-dir", run)
    assert code == 0 and "check: no path, host, user or test row" in out, out


def test_a_bug_or_privacy_finding_the_story_does_not_list_fails_and_a_listed_one_does_not(
    tmp_path: Path, cli: Cli
) -> None:
    """An unlisted bug or privacy finding fails; a UX finding, or one the story lists as known, does not."""
    bug = {"t": 4.2, "kind": "bug", "severity": "high", "what": "request failed: HTTP 500 POST /v1/agents"}
    privacy = {"t": 7, "kind": "privacy", "severity": "medium", "what": "a raw record id is on screen: ag_0123456789ab"}
    ux = {"t": 9, "kind": "UX", "severity": "medium", "what": "the page scrolls sideways"}
    story_file = write_story(tmp_path)
    run = tmp_path / "run"
    (run / "demo").mkdir(parents=True)
    known = tmp_path / "demo.known.yaml"

    def check(rows: list[dict[str, Any]], listed: list[dict[str, Any]]) -> tuple[int, str]:
        (run / "demo" / "1-intro.findings.json").write_text(json.dumps(rows))
        known.write_text(yaml.safe_dump(listed))
        return cli(findings, "check", story_file, "--run-dir", run)

    code, out = check([bug], [])
    assert code == 1 and "FAIL finding 1-intro 0:04 [bug, high] request failed: HTTP 500" in out, out
    code, out = check([privacy], [])
    assert code == 1 and "FAIL finding 1-intro 0:07 [privacy, medium]" in out, out
    code, out = check([ux], [])
    assert code == 0 and "FAIL" not in out and "UX 1" in out, out
    why = "the console probes for a record made later in the take"
    code, out = check([bug, privacy], [{"video": 1, "match": "http 500 post /v1/agents", "kind": "bug", "why": why}])
    assert code == 1 and "FAIL finding 1-intro 0:07" in out and "0:04" not in out, out
    assert f"(known: {why})" in (run / "demo" / "1-intro.findings.md").read_text()
    for listed in (
        {"video": 2, "match": "HTTP 500", "kind": "bug", "why": why},
        {"video": 1, "match": "HTTP 500", "kind": "privacy", "why": why},
    ):
        code, out = check([bug], [listed])
        assert code == 1 and "FAIL finding 1-intro 0:04" in out, f"{listed} excused a finding it does not match: {out}"


def test_scrub_refuses_a_stray_row_on_the_team_and_passes_a_clean_team(tmp_path: Path, stack: Stack, cli: Cli) -> None:
    """A row that is neither the seed nor made by the story fails the scrub; a clean team passes."""
    story_file = write_story(tmp_path)
    run, env = seeded(tmp_path, stack)
    stack.rows["knowledge-bases"] = [{"id": "kb_1", "name": "Wealth Advisory Guide", "owner": ADVISOR}]
    stack.rows["tool-modules"] = [{"id": "mod_1", "name": "wealth-portfolios", "teamId": TEAM}]
    stack.rows["agents"] = [{"id": "ag_1", "name": "Client Meeting Prep", "teamId": TEAM}]
    code, out = cli(demo_team, "--run-dir", run, "--admin-env", env, "scrub", story_file)
    assert code == 0 and "holds only the seed and what" in out, out
    for stray in ("Weekend Draft", "[test] Client Meeting Prep rehearsal 1"):
        stack.rows["agents"].append({"id": "ag_9", "name": stray, "teamId": TEAM})
        code, out = cli(demo_team, "--run-dir", run, "--admin-env", env, "scrub", story_file)
        assert code == 1 and f"FAIL scrub: agent {stray!r}" in out, f"{stray}: exit {code}, printed {out!r}"
        stack.rows["agents"].pop()


def test_clean_deletes_only_what_the_story_made_on_its_own_team(tmp_path: Path, stack: Stack, cli: Cli) -> None:
    """A clean leaves the seed, the team's other rows and another team's same-named row alone."""
    story_file = write_story(tmp_path)
    run, env = seeded(tmp_path, stack)
    stack.rows["agents"] = [
        {"id": "ag_1", "name": "Client Meeting Prep", "teamId": TEAM},
        {"id": "ag_2", "name": "[test] Client Meeting Prep rehearsal 1", "teamId": TEAM},
        {"id": "ag_3", "name": "Client Meeting Prep", "teamId": OTHER_TEAM},
        {"id": "ag_4", "name": "Quarterly Draft", "teamId": TEAM},
    ]
    stack.rows["knowledge-bases"] = [{"id": "kb_1", "name": "Wealth Advisory Guide", "owner": ADVISOR}]
    stack.threads = {
        ADVISOR: [
            {"threadId": "th_1", "metadata": {"agentName": "Client Meeting Prep"}},
            {"threadId": "th_2", "metadata": {"agentName": "Quarterly Draft"}},
        ]
    }
    args = ("--run-dir", run, "--admin-env", env, "clean")
    code, out = cli(demo_team, *args, story_file)
    assert code == 0 and "WOULD DELETE" in out and stack.deleted() == [], f"a clean without --confirm deleted: {out}"
    code, out = cli(demo_team, *args, story_file, "--confirm")
    assert code == 0, out
    assert stack.deleted() == [
        "/api/agents/v1/agents/ag_1",
        "/api/agents/v1/agents/ag_2",
        "/api/agents/v1/threads/th_1",
    ], stack.deleted()
    assert [r["id"] for r in stack.rows["agents"]] == ["ag_3", "ag_4"]
    assert [r["id"] for r in stack.rows["knowledge-bases"]] == ["kb_1"]
    greedy = write_story(tmp_path, "greedy", creates=[{"kind": "kb", "name": "Wealth Advisory Guide"}])
    code, out = cli(demo_team, *args, greedy, "--confirm")
    assert code != 0 and "which the seed makes" in out, out
    assert len(stack.deleted()) == 3 and [r["id"] for r in stack.rows["knowledge-bases"]] == ["kb_1"]


def test_clean_reads_the_seed_of_the_storys_own_team_when_two_teams_are_seeded(
    tmp_path: Path, stack: Stack, cli: Cli
) -> None:
    """Seeding a second team once overwrote the first team's seed, so a clean for the first team's story deleted on the
    second team. Each team keeps its own seed file, and a story names its team."""
    run, env = seeded(tmp_path, stack)
    claims = json.loads((run / "seeds" / "wealth-desk.json").read_text())
    claims["team"] = {"id": OTHER_TEAM, "name": "Claims Operations"}
    claims["baseline"] = []
    (run / "seeds" / "claims-ops.json").write_text(json.dumps(claims))
    stack.rows["agents"] = [
        {"id": "ag_1", "name": "Client Meeting Prep", "teamId": TEAM},
        {"id": "ag_2", "name": "Client Meeting Prep", "teamId": OTHER_TEAM},
    ]
    args = ("--run-dir", run, "--admin-env", env, "clean")
    code, out = cli(demo_team, *args, write_story(tmp_path), "--confirm")
    assert code == 0 and stack.deleted() == ["/api/agents/v1/agents/ag_1"], f"wealth clean: {out!r}, {stack.deleted()}"
    code, out = cli(demo_team, *args, write_story(tmp_path, "claims", team="Claims Operations"), "--confirm")
    assert code == 0 and stack.deleted()[1:] == ["/api/agents/v1/agents/ag_2"], f"claims clean: {out!r}"
    code, out = cli(demo_team, *args, write_story(tmp_path, "nowhere", team="No Such Team"), "--confirm")
    assert code != 0 and "no team file under teams/ is named 'No Such Team'" in out, out


def test_a_team_file_in_the_folder_video_teams_dir_names_is_found_and_without_it_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private team file (kept out of the repository) seeds, cleans and films like a shipped one."""
    private = tmp_path / "private-teams"
    private.mkdir()
    (private / "private-desk.json").write_text(json.dumps({"team": {"name": "Private Desk"}, "people": []}))
    story = stories.load(write_story(tmp_path, "private", team="Private Desk"))
    monkeypatch.delenv("VIDEO_TEAMS_DIR", raising=False)
    with pytest.raises(SystemExit, match="no team file under teams/ is named 'Private Desk'"):
        stories.team_file(story)
    with pytest.raises(SystemExit, match=r"no team file private-desk\.json"):
        demo_team.manifest("private-desk")
    monkeypatch.setenv("VIDEO_TEAMS_DIR", str(private))
    assert stories.team_file(story) == "private-desk"
    assert demo_team.manifest("private-desk")["team"]["name"] == "Private Desk"
    assert demo_team.manifest("wealth-desk")["team"]["name"] == "Wealth Advisory Desk", "the shipped teams still load"


def test_clean_and_scrub_use_the_origin_given_on_the_command_line_not_the_one_the_seed_recorded(
    tmp_path: Path, stack: Stack, decoy: Stack, cli: Cli
) -> None:
    """The seed file may name a stale origin; an explicit --origin wins and the recorded one is never called."""
    story_file = write_story(tmp_path)
    run, env = seeded(tmp_path, decoy)
    stack.rows["agents"] = [
        {"id": "ag_1", "name": "Client Meeting Prep", "teamId": TEAM},
        {"id": "ag_9", "name": "Weekend Draft", "teamId": TEAM},
    ]
    args = ("--run-dir", run, "--admin-env", env, "--origin", stack.origin)
    code, out = cli(demo_team, *args, "scrub", story_file)
    assert code == 1 and "FAIL scrub: agent 'Weekend Draft'" in out, (
        f"scrub read the wrong origin: exit {code}, {out!r}"
    )
    code, out = cli(demo_team, *args, "clean", story_file, "--confirm")
    assert code == 0 and stack.deleted() == ["/api/agents/v1/agents/ag_1"], f"clean: {out!r}, {stack.deleted()}"
    assert decoy.calls == [], f"the seed file's origin was called: {decoy.calls[:3]}"


def test_the_seed_reuses_only_its_own_teams_tool_module_of_a_name(stack: Stack) -> None:
    """The module list answers for every team: another team's published module of the same name is not this team's."""
    spec = {"name": "wealth-portfolios", "displayName": "Wealth Portfolios", "operations": [], "source": {"url": "x"}}
    urls = sample_team.service_urls(stack.origin)
    builder = sample_team.sign_in(urls, ADVISOR, "not-a-real-password", TEAM)
    admin = sample_team.sign_in(urls, "admin@desk.example", "not-a-real-password", TEAM)
    row = {"id": "mod_1", "name": "wealth-portfolios", "teamId": OTHER_TEAM, "status": "published"}
    stack.rows["tool-modules"] = [row]
    demo_team.ensure_module(builder, admin, spec)
    assert ("POST", "/api/tools/v1/tool-modules/discover") in [(m, p) for m, p, _ in stack.written()], (
        f"the seed took another team's module as its own: {stack.calls}"
    )
    stack.calls.clear()
    row.pop("teamId")
    row["ownerTeam"] = TEAM
    demo_team.ensure_module(builder, admin, spec)
    assert stack.written() == [], f"the seed rewrote its own team's published module: {stack.written()}"


def test_the_seed_writes_the_salesforce_secret_only_to_its_own_teams_credential(stack: Stack) -> None:
    """Another team's credential for the app is in the list; the seed makes its own and writes the secret there."""
    stack.rows["app-credentials"] = [{"id": "cred_other", "teamId": OTHER_TEAM, "app": demo_team.SALESFORCE_APP}]
    admin = sample_team.sign_in(
        sample_team.service_urls(stack.origin), "admin@desk.example", "not-a-real-password", TEAM
    )
    demo_team.ensure_salesforce(admin, "fake")
    writes = {(method, path): body for method, path, body in stack.written()}
    mine = "app-credentials_made"
    assert ("PUT", f"/api/tools/v1/app-credentials/{mine}/secret") in writes, list(writes)
    assert not [path for _, path in writes if "cred_other" in path], (
        f"wrote into another team's credential: {list(writes)}"
    )
    team_setting = writes[("PUT", f"/api/tools/v1/apps/{demo_team.SALESFORCE_APP}/team")]
    assert team_setting["credentialId"] == mine, team_setting


def test_a_wrong_brand_file_stops_a_take_before_anything_on_the_team_is_cleaned(tmp_path: Path) -> None:
    """The brand is checked first: a take with a bad brand file calls the seed tool for nothing, not even a clean."""
    log = tmp_path / "calls.log"
    stub = tmp_path / "python-stub"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "open(os.environ['VIDEO_STUB_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "print('1' if 'numbers' in sys.argv else json.dumps({'series': 'demo'}) if 'plan' in sys.argv else '')\n"
    )
    stub.chmod(0o755)
    brand = tmp_path / "brand.json"
    brand.write_text(
        json.dumps({"productName": "Acme", "companyName": "Acme Corp", "primary": "#0b5d3b", "accent": "orange"})
    )
    env = {**os.environ, "VIDEO_PY": str(stub), "VIDEO_RUN_DIR": str(tmp_path / "run"), "VIDEO_BRAND": str(brand)}
    env["VIDEO_STUB_LOG"] = str(log)
    done = subprocess.run(
        ["bash", str(VIDEOS / "take.sh"), "demo"], capture_output=True, check=False, env=env, text=True, timeout=120
    )
    assert done.returncode == 1 and "FAIL brand" in done.stdout + done.stderr, (
        done.returncode,
        done.stdout,
        done.stderr,
    )
    assert not log.exists() or log.read_text() == "", (
        f"the take called the tools before the brand check: {log.read_text()}"
    )


def test_no_committed_video_asset_carries_the_machine_that_made_it() -> None:
    """A PDF printed on a laptop records its operating system in /Creator; a published asset must not."""
    leaks = [
        f"{path.name}: {needle}"
        for path in sorted((VIDEOS / "assets").iterdir())
        for needle in ("/Users/", "/home/", "Mac OS X", "Macintosh")
        if needle.encode() in path.read_bytes()
    ]
    assert not leaks, f"video assets that name the machine that made them: {leaks}"


def test_seeding_the_claims_team_twice_changes_nothing_the_second_time(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The document type and the AI-steps switch are found, not made again: a second seed after a broken take adds no
    second type and writes no switch."""
    monkeypatch.setattr(demo_team, "render_pdf", lambda _html, _out: b"%PDF-sample")
    spec = demo_team.manifest("claims-ops")
    admin = sample_team.sign_in(sample_team.service_urls(stack.origin), "admin@desk.example", "x", TEAM)
    builder = sample_team.sign_in(sample_team.service_urls(stack.origin), ADVISOR, "x", TEAM)

    def seed_once() -> None:
        for kind in spec["documentTypes"]:
            demo_team.ensure_document_type(builder, kind, tmp_path)
        demo_team.ensure_team_switches(admin, TEAM, spec["teamSwitches"])

    seed_once()
    first = len(stack.written())
    seed_once()
    assert len(stack.written()) == first, f"the second seed wrote again: {stack.written()[first:]}"
    assert [r["name"] for r in stack.rows["document-types"]] == ["Claim form"], stack.rows["document-types"]
    assert stack.policies["aiSteps"] == {TEAM: True}


def test_a_seed_aimed_at_a_stack_that_is_not_local_makes_no_team(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The refusal comes before the team is made: 0.0.0.0 reaches the stand-in but is not a local host to the seed."""
    port = stack.origin.rsplit(":", 1)[1]
    monkeypatch.setattr(
        sample_team, "service_urls", lambda _origin: {s: f"http://0.0.0.0:{port}/api/{s}" for s in sample_team.SERVICES}
    )
    env = tmp_path / "admin.env"
    env.write_text("OPS_DEMO_ADMIN_EMAIL=admin@desk.example\nOPS_DEMO_ADMIN_PASSWORD=x\n")
    args = demo_team.argparse.Namespace(
        run_dir=tmp_path / "run", admin_env=env, origin=stack.origin, team="claims-ops", salesforce="fake"
    )
    with pytest.raises(SystemExit, match="local stack only"):
        demo_team.seed(args)
    wrote = [call for call in stack.written() if not call[1].endswith("/auth/sign-in")]
    assert wrote == [], f"the seed wrote before refusing: {wrote}"


def test_the_rehearsed_workflow_reads_the_seeded_knowledge_base_and_refuses_a_name_the_seed_lacks() -> None:
    """An empty id would let the claim workflow run on no knowledge and still look right, so a missing name stops it."""
    spec = {"file": "claim_intake.json"}
    made = stories.workflow_definition(spec, {"Home Policy Wording": "kb_9"}, "claims@desk.example")
    nodes = {node["id"]: node for node in made["nodes"]}
    assert nodes["policy"]["parameters"]["kbIds"] == ["kb_9"], nodes["policy"]
    assert nodes["start"]["parameters"]["mailbox"] == "claims@desk.example", nodes["start"]
    with pytest.raises(SystemExit, match="Home Policy Wording"):
        stories.workflow_definition(spec, {"Another Base": "kb_1"}, "claims@desk.example")


def test_a_workflow_stories_stamp_goes_stale_when_its_workflow_or_a_claim_form_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rehearsal runs the workflow file on the claim forms; a take after editing either is unrehearsed."""
    for folder in ("workflows", "assets"):
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(stories, "WORKFLOWS", tmp_path / "workflows")
    monkeypatch.setattr(stories, "ASSETS", tmp_path / "assets")
    (tmp_path / "workflows" / "flow.json").write_text('{"nodes": []}')
    (tmp_path / "assets" / "form.html").write_text("<p>Claim</p>")
    story_file = write_story(tmp_path, workflow={"file": "flow.json", "runs": [{"attachment": "form.html"}]})
    run = tmp_path / "run"
    (run / "demo").mkdir(parents=True)
    (run / "demo" / "rehearsal.log").write_text("PASS rehearsal 1 of 2\nPASS rehearsal 2 of 2\n")
    assert rehearse.stamp(str(story_file), run) == 0
    assert rehearse.gate(str(story_file), run) == 0
    for edited in (tmp_path / "workflows" / "flow.json", tmp_path / "assets" / "form.html"):
        before = edited.read_text()
        edited.write_text(before + "\n")
        capsys.readouterr()
        assert rehearse.gate(str(story_file), run) == 1, f"editing {edited.name} left the stamp valid"
        edited.write_text(before)
        assert rehearse.gate(str(story_file), run) == 0
