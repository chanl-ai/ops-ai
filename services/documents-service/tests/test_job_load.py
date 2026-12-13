"""The job queue load run (scripts/measure_job_load.py, `make docs-load`) by failure mode, driven through main() against
fake platform, models, files and documents services behind one transport, a fake `psql`, and a clock only sleeping
moves. L1: the first upload after the page-picture policy change is refused 401 permissions_changed, because the
sign-in came before the change (and a session cached by an earlier run is as stale). L2: the default account is a
team admin, who cannot set a provider (403 admin_only), and the policy it must set is its own team's. L3: a FAKE host
with no /v1 makes every page call a bad request while the run still ends done. L4: the model calls line vanishes when
the database cannot be read, so a run that counted nothing reads as a pass. L5: a kill run that does not say the page
its takeover resumed from, or says the page the new worker had already reached. L6: a run that read a page twice, or
counted no model call for a file, ends done and exits 0 although it prints the counts that say it did not. L7: a run
that outlasts the session it signed in with polls with an expired one, is refused 401 on every reading and runs to its
timeout although every reading is done. L8: a reading that ends in the moment between the last look and the signal is
counted as one the takeover owes, and the run fails for a takeover that nothing needed."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from .test_loan_packet import script

job_load = script("measure_job_load")
# Kept before any test patches them: a World built twice in one test subclasses the real client, not the last stand-in.
RealClient = httpx.Client
real_run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run

FAKE = "http://127.0.0.1:8747/v1"
FUTURE = "2099-01-01T00:00:00Z"
# Who holds settings.manage: the install's Owner (admin and Security admin in every team) and the Security team's admin.
SETTINGS_MANAGERS = {"w.kamau@harborpine.example", "s.adeyemi@harborpine.example"}
# Seconds a dead worker keeps its reading before another may take it, and before the fake reading ends.
LAPSE, ENDS = 5, 8
ARGS = ["--files", "1", "--pages", "1"]


def reply(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def refuse(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"success": False, "error": {"code": code}})


class Stack:
    """The four services a load run calls. A token is good while the permission version is the one it was issued at, and
    a policy change raises it, as platform-service does."""

    def __init__(self, status: Callable[[], str], clock: Callable[[], float], session_s: float | None = None) -> None:
        self.status = status
        self.clock = clock
        # Seconds a session lasts, by `clock`; None leaves it good for good.
        self.session_s = session_s
        self.expires: dict[str, float] = {}
        self.version = 1
        self.stale_tokens = True
        self.sessions: dict[str, tuple[str, int]] = {}
        self.providers: list[dict[str, Any]] = []
        self.policy_teams: list[str | None] = []
        self.files = 0
        self.transport = httpx.MockTransport(self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/auth/sign-in":
            email = str(json.loads(request.content)["email"])
            token = f"token-{len(self.sessions)}"
            self.sessions[token] = (email, self.version)
            team = "team_platform" if email.startswith("w.kamau") else "team_ops"
            expires_at = FUTURE
            if self.session_s is not None:
                self.expires[token] = self.clock() + self.session_s
                expires_at = datetime.fromtimestamp(self.expires[token], UTC).isoformat().replace("+00:00", "Z")
            return reply({"token": token, "expiresAt": expires_at, "principal": {"teamId": team}})
        if not path.startswith("/v1/"):
            return httpx.Response(200)  # the signed upload URL
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        held = self.sessions.get(bearer)
        if held is None:
            return refuse(401, "invalid_token")
        if self.session_s is not None and self.clock() >= self.expires[bearer]:
            return refuse(401, "token_expired")
        email, version = held
        if self.stale_tokens and version != self.version:
            return refuse(401, "permissions_changed")
        sets_models = path.startswith("/v1/models/") and request.method != "GET"
        if (sets_models or path.startswith("/v1/policies/")) and email not in SETTINGS_MANAGERS:
            return refuse(403, "admin_only")
        if path == "/v1/models/providers":
            self.providers.append(json.loads(request.content))
            return reply({"id": "provider-1"})
        if path == "/v1/models/aliases" and request.method == "GET":
            return reply({"data": []})
        if path.startswith("/v1/models/"):
            return reply({})
        if path == "/v1/policies/pageImages":
            self.policy_teams.append(request.headers.get("x-team-id"))
            self.version += 1
            return reply({})
        if path == "/v1/files/uploads":
            self.files += 1
            return reply({"uploadUrl": f"http://127.0.0.1:8750/blob/{self.files}", "fileId": f"file{self.files}"})
        if path.endswith("/complete"):
            return reply({"file": {"id": path.split("/")[-2]}})
        if path == "/v1/documents/readings":
            return reply({}, 202)
        if path.startswith("/v1/documents/readings/"):
            return reply({"status": self.status()})
        return refuse(404, "no_route")


class World:
    """One test's stack: the services, a clock that only sleeping moves, `psql`, and a documents process that can be
    stopped. `database` is up, "no psql" (not installed here) or "refused" (installed, nothing answers). `calls` is the
    model calls the call log holds for the file: one per page unless given, and none leaves the file with no row. The
    reading stays `processing` for `busy_s` seconds from the start, and a session lasts `session_s` seconds if given.
    With `held`, the last `ended_first` of `files` readings end under the stopped process before the signal lands."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        pages: int = 1,
        database: str = "up",
        held: bool = False,
        calls: int | None = None,
        busy_s: float = 0,
        session_s: float | None = None,
        files: int = 1,
        ended_first: int = 0,
    ) -> None:
        self.stack = Stack(self.reading_status, lambda: self.now, session_s)
        self.now = 1_800_000_000.0
        self.busy_until = self.now + busy_s
        self.pages, self.database, self.held, self.calls = pages, database, held, calls
        self.count, self.ended_first = files, ended_first
        self.killed_at: float | None = None
        self.signalled: list[int] = []
        stack = self.stack

        class OnTheStack(RealClient):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, transport=stack.transport, **kwargs)

        def post(url: str, **kwargs: Any) -> httpx.Response:
            with OnTheStack() as client:
                return client.post(url, **kwargs)

        # Sessions are cached per stack: one test's second World must not find the first one's tokens.
        monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path / f"tokens-{id(self)}"))
        monkeypatch.setattr(httpx, "Client", OnTheStack)
        monkeypatch.setattr(httpx, "post", post)
        monkeypatch.setattr(subprocess, "run", self.psql)
        monkeypatch.setattr(job_load.os, "kill", self.kill)
        monkeypatch.setattr(job_load.time, "time", lambda: self.now)
        monkeypatch.setattr(job_load.time, "sleep", self.sleep)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def kill(self, pid: int, _signal: int) -> None:
        # The process is never signalled; the world only notes when it stopped.
        self.signalled.append(pid)
        self.killed_at = self.now

    def reading_status(self) -> str:
        if self.now < self.busy_until:
            return "processing"
        return "processing" if self.killed_at is not None and self.now < self.killed_at + ENDS else "done"

    def reading_row(self, n: int) -> str:
        file = f"file{n}"
        if not self.held:
            return f"{file}|w1|done|done|{self.pages}|0|1"
        if self.killed_at is None:
            return f"{file}|w1|claimed|processing|2|0|1"  # w1 holds it, pages 1 and 2 read
        if n > self.count - self.ended_first:
            return f"{file}|w1|done|done|{self.pages}|0|1"  # w1 read the last page before the signal landed
        if self.now < self.killed_at + LAPSE:
            return f"{file}|w1|claimed|processing|2|0|1"
        return f"{file}|w2|claimed|processing|3|1|2"  # w2 took it over and has read page 3 since

    def psql(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] != "psql":
            return real_run(cmd, **kwargs)
        if self.database == "no psql":
            raise FileNotFoundError("psql")
        if self.database == "refused":
            return subprocess.CompletedProcess(cmd, 2, "", "connection refused")
        query = cmd[-1]
        if "model_call_log" in query:
            made = self.pages if self.calls is None else self.calls
            rows = [f"reading:abc{n}|{made}" for n in range(self.count)] if made else []  # no call, no row
        elif "documents_reading_files" in query:
            rows = [f"reading:abc{n}" for n in range(self.count)]
        else:
            rows = [self.reading_row(n) for n in range(1, self.count + 1)]
        return subprocess.CompletedProcess(cmd, 0, "\n".join(rows) + "\n", "")


def test_l1_the_first_upload_after_the_policy_change_is_not_refused_on_either_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch, tmp_path)
    # The second run starts with the sessions the first one cached, which the first one's policy change ended.
    for _ in range(2):
        assert job_load.main([*ARGS, "--as", "platform", "--fake", FAKE]) == 0
    assert len(world.stack.providers) == 2


def test_l2_the_default_accounts_set_the_fake_up_and_the_policy_is_the_readers_teams(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch, tmp_path)
    world.stack.stale_tokens = False
    assert job_load.main([*ARGS, "--fake", FAKE]) == 0
    # The reading account is the admin of team_ops, and the policy is per team: set for team_platform it would leave
    # the readings in team_ops with no page pictures.
    assert world.stack.policy_teams == ["team_ops"]


def test_l3_a_fake_host_with_no_v1_is_given_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    world = World(monkeypatch, tmp_path)
    world.stack.stale_tokens = False
    given = ["http://fake.test:8747", "http://fake.test:8747/", "http://fake.test:8747/v1/", "http://fake.test:8747/v1"]
    for url in given:
        assert job_load.main([*ARGS, "--as", "platform", "--fake", url]) == 0
    assert [p["baseUrl"] for p in world.stack.providers] == ["http://fake.test:8747/v1"] * len(given)
    # No scheme: the host would be read as one, and the provider made with a URL no call can use.
    with pytest.raises(SystemExit, match="http"):
        job_load.main([*ARGS, "--as", "platform", "--fake", "fake.test:8747"])


def test_l4_the_model_calls_line_says_when_it_could_not_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for database in ("up", "no psql", "refused"):
        world = World(monkeypatch, tmp_path, database=database)
        world.stack.stale_tokens = False
        status = job_load.main(ARGS)
        out = capsys.readouterr().out
        line = next((x for x in out.splitlines() if x.startswith("model calls per file")), "")
        if database == "up":
            assert status == 0 and "exactly 1: 1" in line, out
        else:
            assert status != 0 and "not counted" in line, (database, out)


def test_l5_a_killed_reading_says_the_page_it_resumed_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(monkeypatch, tmp_path, pages=4, held=True)
    world.stack.stale_tokens = False
    status = job_load.main(["--files", "1", "--pages", "4", "--kill", "4242", "--kill-owner", "w1"])
    out = capsys.readouterr().out
    assert status == 0 and world.signalled == [4242], out
    line = next(x for x in out.splitlines() if "taken over by w2" in x)
    # Two pages were read when it stopped, so the reading goes on from page 3. By the poll that saw the takeover the new
    # worker had read page 3 itself, which a count taken then would turn into page 4.
    assert re.search(r"\bpage 3\b", line) and "page 4" not in line, line


@pytest.mark.parametrize(
    ("calls", "counted"), [(2, "more: 1, fewer: 0"), (0, "more: 0, fewer: 1")], ids=["read-twice", "none-counted"]
)
def test_l6_a_page_read_twice_or_a_file_with_no_model_call_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], calls: int, counted: str
) -> None:
    world = World(monkeypatch, tmp_path, calls=calls)
    world.stack.stale_tokens = False
    status = job_load.main(ARGS)
    out = capsys.readouterr().out
    # The counts are printed either way; the run has to act on them, since `make docs-load` is read by its exit status.
    assert f"exactly 1: 0, {counted}" in out, out
    assert status != 0, out


def test_l7_a_run_that_outlasts_its_session_signs_in_again_to_see_the_readings_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The reading ends 20 minutes in and a session lasts 15, as in a 300-file run.
    world = World(monkeypatch, tmp_path, busy_s=1200, session_s=900)
    world.stack.stale_tokens = False
    status = job_load.main(ARGS)
    out = capsys.readouterr().out
    assert status == 0 and "all readings ended" in out, out


@pytest.mark.parametrize(("ended_first", "outcome"), [(1, "taken over: 1 of 1"), (2, "no takeover was exercised")])
def test_l8_a_reading_that_ended_before_the_signal_landed_is_not_one_the_takeover_owes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], ended_first: int, outcome: str
) -> None:
    # Two readings are held at the last look and the last `ended_first` of them end before the process is stopped.
    world = World(monkeypatch, tmp_path, pages=4, held=True, files=2, ended_first=ended_first)
    world.stack.stale_tokens = False
    status = job_load.main(["--files", "2", "--pages", "4", "--kill", "4242", "--kill-owner", "w1"])
    out = capsys.readouterr().out
    assert outcome in out, out
    # Only the reading the process still held at its stop is owed a takeover; when none was, the run did not test one.
    assert (status == 0) == (ended_first == 1), out
