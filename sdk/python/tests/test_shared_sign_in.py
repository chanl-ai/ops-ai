"""One saved sign-in used by two programs at once, by failure mode: the second program spends a refresh token the
first already used and both are signed out; a save that stops half way cuts the file; a lock left by a dead program
blocks the next; a save writes while another holds the lock; two saves at once lose a profile; the file is readable by
others while it is written; and `opsai logout` leaves the tokens or the sign-in behind.

The lock is the file `<saved file>.lock` beside the saved file, older than 30 seconds meaning its holder is gone. No
assertion here prints a token: each compares first and reports the field's name."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import AsyncOpsAI, OpsAI
from ops_ai._config import save_profile
from ops_ai.cli import main
from ops_ai.errors import OpsError

BASE = "https://ops.test"
REFRESH = "/api/platform/v1/auth/refresh"
SIGN_OUT = "/api/platform/v1/auth/sign-out"


def _saved_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **profiles: dict[str, Any]) -> Path:
    """The saved file holding `profiles` (one named local, signed in, when none is given), as $OPS_CONFIG."""
    held = profiles or {
        "local": {"baseUrl": BASE, "team": "team_a", "accessToken": "at-1", "refreshToken": "ses_1.rt-1"}
    }
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"current": next(iter(held)), "profiles": held}))
    monkeypatch.setenv("OPS_CONFIG", str(config))
    for name in ("OPS_API_KEY", "OPS_TOKEN", "OPS_BASE_URL", "OPS_PROFILE", "OPS_TEAM"):
        monkeypatch.delenv(name, raising=False)
    return config


def _lock_of(config: Path) -> Path:
    return config.with_name(config.name + ".lock")


def _left_lock(config: Path, *, seconds_old: float) -> Path:
    """A lock file another program made `seconds_old` seconds ago and still has not removed."""
    lock = _lock_of(config)
    lock.write_text("")
    made = lock.stat().st_mtime - seconds_old
    os.utime(lock, (made, made))
    return lock


def _profiles(config: Path) -> dict[str, Any]:
    return json.loads(config.read_text())["profiles"]


class Platform:
    """The sign-in service as two programs meet it: the saved access token has lapsed, a refresh token works once, and
    an old one ends the whole sign-in. Every refresh token is `ses_1.<secret>`, one session's, as the platform makes
    them."""

    def __init__(self) -> None:
        self.issued = 1
        self.access = ""
        self.refresh = "ses_1.rt-1"
        self.refreshes = 0
        self.ended = False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        if r.url.path == REFRESH:
            self.refreshes += 1
            if self.ended or json.loads(r.content)["refreshToken"] != self.refresh:
                self.ended, self.access = True, ""
                return httpx.Response(401, json={"success": False, "error": {"code": "unauthorized"}})
            self.issued += 1
            self.access, self.refresh = f"at-{self.issued}", f"ses_1.rt-{self.issued}"
            return httpx.Response(
                200, json={"success": True, "data": {"token": self.access, "refreshToken": self.refresh}}
            )
        if self.access and r.headers.get("authorization") == f"Bearer {self.access}":
            return httpx.Response(200, json={"success": True, "data": {"id": "ag_1"}})
        return httpx.Response(401, json={"success": False, "error": {"code": "unauthorized"}})


def test_a_second_program_goes_on_with_the_pair_the_first_renewed_and_spends_no_refresh_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _saved_login(monkeypatch, tmp_path)
    platform = Platform()
    http = httpx.Client(transport=httpx.MockTransport(platform))
    # Three programs, each with the pair it read from the file before any of them renewed.
    first = OpsAI.from_login("local", http=http)
    second = OpsAI.from_login("local", http=http)
    third = AsyncOpsAI.from_login("local", http=httpx.AsyncClient(transport=httpx.MockTransport(platform)))
    assert first.agents.get("ag_1") == {"id": "ag_1"}
    try:
        answer = second.agents.get("ag_1")
    except OpsError:
        pytest.fail("the second program was signed out: it spent the refreshToken the first had already used")
    assert answer == {"id": "ag_1"}
    assert platform.refreshes == 1, "the second program refreshed instead of reading the pair the first saved"
    try:
        answer = asyncio.run(third.agents.get("ag_1"))
    except OpsError:
        pytest.fail("the async program was signed out: it spent the refreshToken the first had already used")
    assert answer == {"id": "ag_1"}
    assert platform.refreshes == 1 and not platform.ended, "the async program refreshed instead of reading the file"
    assert first.agents.get("ag_1") == {"id": "ag_1"}
    assert second.agents.get("ag_1") == {"id": "ag_1"}


def test_a_save_that_stops_before_it_finishes_leaves_the_saved_file_as_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _saved_login(monkeypatch, tmp_path)
    before = json.loads(config.read_text())

    def stopped(*_: Any, **__: Any) -> None:
        raise OSError("the program stopped before the move")

    monkeypatch.setattr(os, "replace", stopped)
    with contextlib.suppress(OSError):
        save_profile("local", {"accessToken": "at-2", "refreshToken": "rt-2"})
    monkeypatch.undo()
    try:
        after = json.loads(config.read_text())
    except json.JSONDecodeError:
        pytest.fail("a save that did not finish left a saved file that is not JSON")
    unchanged = after == before
    assert unchanged, "a save that did not finish changed the saved file: it wrote in place, not a file moved in"


def test_a_lock_left_longer_than_30_seconds_ago_is_taken_over_and_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _saved_login(monkeypatch, tmp_path)
    lock = _left_lock(config, seconds_old=31)
    save = threading.Thread(target=save_profile, args=("local", {"team": "team_b"}), daemon=True)
    save.start()
    save.join(5)
    assert not save.is_alive(), "a save waited on a lock whose holder is gone"
    assert _profiles(config)["local"]["team"] == "team_b"
    assert not lock.exists(), "the save did not take the lock beside the saved file: the one left behind is still there"


def test_a_save_waits_while_another_program_holds_the_lock_and_writes_once_it_is_released(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _saved_login(monkeypatch, tmp_path)
    before = config.read_text()
    # 20 seconds is a slow renewal, not a dead program: the lock still holds.
    lock = _left_lock(config, seconds_old=20)
    save = threading.Thread(target=save_profile, args=("local", {"team": "team_b"}), daemon=True)
    save.start()
    save.join(0.5)
    waited, untouched = save.is_alive(), config.read_text() == before
    lock.unlink()
    save.join(10)
    assert waited and untouched, "a save wrote the saved file while another program held the lock"
    assert not save.is_alive(), "the save did not go on once the lock was released"
    assert _profiles(config)["local"]["team"] == "team_b"


def test_profiles_saved_at_the_same_moment_are_all_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = _saved_login(monkeypatch, tmp_path)
    names = [f"p{i}" for i in range(6)]
    failed: list[str] = []

    def save(name: str, together: threading.Barrier) -> None:
        together.wait()
        try:
            save_profile(name, {"team": f"team_{name}"})
        except Exception as exc:  # the whole failure is the finding: a reader met a half-written file
            failed.append(type(exc).__name__)

    # Threads change over as often as they can, so two saves overlap as two programs do.
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(15):
            together = threading.Barrier(len(names))
            saves = [threading.Thread(target=save, args=(name, together), daemon=True) for name in names]
            for s in saves:
                s.start()
            for s in saves:
                s.join(20)
            assert not failed, f"a save failed while another was writing the saved file: {sorted(set(failed))}"
            kept = _profiles(config)
            lost = [name for name in names if kept.get(name, {}).get("team") != f"team_{name}"]
            assert not lost, f"profiles saved at the same moment were lost: {lost}"
            assert "local" in kept, "the profile the file already held was lost"
            config.write_text(json.dumps({"current": "local", "profiles": {"local": kept["local"]}}))
    finally:
        sys.setswitchinterval(interval)


@pytest.mark.skipif(sys.platform == "win32", reason="file modes are POSIX")
def test_the_file_moved_into_place_is_already_readable_by_its_owner_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "ops" / "config.json"
    monkeypatch.setenv("OPS_CONFIG", str(config))
    lock = _lock_of(config)
    moves: list[tuple[int, bool, bool]] = []
    move = os.replace

    def watching(src: Any, dst: Any, **kw: Any) -> None:
        if Path(dst) == config:
            said = lock.read_text() if lock.exists() else ""
            moves.append(
                (
                    stat.S_IMODE(os.stat(src).st_mode),
                    Path(src).parent == config.parent,
                    "at-1" in said or "rt-1" in said,
                )
            )
        move(src, dst, **kw)

    monkeypatch.setattr(os, "replace", watching)
    # No mask, so a file made without its mode would be readable by everyone and show here.
    mask = os.umask(0)
    try:
        save_profile("local", {"baseUrl": BASE, "accessToken": "at-1", "refreshToken": "rt-1"}, current=True)
    finally:
        os.umask(mask)
    assert moves, "the saved file was written in place: no finished file was moved over it"
    assert all(mode == 0o600 for mode, _, _ in moves), [oct(mode) for mode, _, _ in moves]
    assert all(beside for _, beside, _ in moves), "the file moved in was not made in the saved file's directory"
    assert not any(leaked for _, _, leaked in moves), "the lock file holds accessToken or refreshToken"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_opsai_logout_ends_that_sign_in_and_removes_only_that_profiles_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    work = {"baseUrl": BASE, "team": "team_a", "accessToken": "at-1", "refreshToken": "rt-1"}
    home = {"baseUrl": "https://home.test", "team": "team_h", "accessToken": "at-9", "refreshToken": "rt-9"}
    config = _saved_login(monkeypatch, tmp_path, home=home, work=work)
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.url.path == REFRESH:
            return httpx.Response(200, json={"success": True, "data": {"token": "at-2", "refreshToken": "rt-2"}})
        return httpx.Response(204) if r.url.path == SIGN_OUT else httpx.Response(404, json={"success": False})

    setup: Any = vars(OpsAI)["_setup"]

    def answered(self: OpsAI, settings: Any, http: Any) -> None:
        setup(self, settings, http or httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr(OpsAI, "_setup", answered)
    try:
        code: Any = main(["logout", "--profile", "work"])
    except SystemExit as stop:
        code = stop.code
    said = capsys.readouterr()
    assert code == 0, "opsai logout --profile work did not run"
    # The saved accessToken may have lapsed, so the sign-in is renewed once and ended with the renewed one.
    calls = [f"{r.method} {r.url.path}" for r in seen]
    assert calls == [f"POST {REFRESH}", f"POST {SIGN_OUT}"], calls
    renewal, sign_out = seen
    as_work = json.loads(renewal.content).get("refreshToken") == "rt-1" and renewal.url.host == "ops.test"
    assert as_work, "the renewal was not sent to the profile's address with the profile's refreshToken"
    renewed = sign_out.headers.get("authorization") == "Bearer at-2" and sign_out.url.host == "ops.test"
    assert renewed, "sign-out was not sent to the profile's address with the renewed accessToken"
    saved = json.loads(config.read_text())
    assert sorted(saved["profiles"]["work"]) == ["baseUrl", "team"], "the profile still holds its tokens"
    kept = saved["profiles"]["work"] == {"baseUrl": BASE, "team": "team_a"}
    assert kept, "logging out changed the profile's address or team"
    untouched = saved["profiles"]["home"] == home and saved["current"] == "home"
    assert untouched, "logging out of one profile changed another profile or the current one"
    printed = [t for t in ("at-1", "rt-1", "at-2", "rt-2", "at-9", "rt-9") if t in said.out + said.err]
    assert not printed, "opsai logout printed a token"
