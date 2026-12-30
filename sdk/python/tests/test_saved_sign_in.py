"""A saved sign-in over its whole life, by failure mode: `opsai logout` long after the last call removes the tokens and
leaves the sign-in open on the server; a slow renewal outlasts its lock and a second program sends the same refresh
token; a program whose lock was taken over saves over the other's pair; a saved file that cannot be locked or moved
over loses the renewed pair; a running program goes on as whoever signed in to its profile since; a Python and a Node
program sign each other out; a half-saved file with tokens stays on disk; printing the settings shows the tokens;
`opsai logout` is silent about a credential the environment still holds; a program started on a file that does not say
who signed in goes on with a new sign-in it cannot place; and `opsai logout` leaves a sign-in open whose renewal was
refused, drops the tokens of one the server never ended, or removes them after another program took its lock over.

Every test talks to the sign-in service of `sign_in_service.py`, on this machine. Tokens are `at-N` and
`<session id>.rt-N`. No assertion prints one: each compares first and reports the field's name."""

from __future__ import annotations

import contextlib
import errno
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI, _saved_file, _transport
from ops_ai._config import login_config, save_profile
from ops_ai.cli import main
from ops_ai.errors import Unauthorized
from sign_in_service import AGENT, REFRESH, Platform, start

__all__ = ["start"]  # the fixture that starts a sign-in service

TYPESCRIPT_SDK = Path(__file__).resolve().parents[2] / "typescript" / "dist" / "index.js"


def _no_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """$OPS_CONFIG naming a saved file that is not there yet, with no credential in the environment."""
    folder = tmp_path / "ops"
    folder.mkdir()
    monkeypatch.setenv("OPS_CONFIG", str(folder / "config.json"))
    for name in ("OPS_API_KEY", "OPS_TOKEN", "OPS_BASE_URL", "OPS_PROFILE", "OPS_TEAM"):
        monkeypatch.delenv(name, raising=False)
    return folder / "config.json"


def _saved_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: Platform, *, lapsed: bool = True) -> Path:
    """The saved file with the profile `local` signed in as usr_a on `platform`; its access token has lapsed unless
    `lapsed` is False."""
    config = _no_login(monkeypatch, tmp_path)
    access, refresh = platform.open("usr_a", lapsed=lapsed)
    local = {
        "baseUrl": platform.base,
        "team": "team_a",
        "personId": "usr_a",
        "accessToken": access,
        "refreshToken": refresh,
    }
    config.write_text(json.dumps({"current": "local", "profiles": {"local": local}}))
    config.chmod(0o600)
    return config


def _profiles(config: Path) -> dict[str, Any]:
    return json.loads(config.read_text())["profiles"]


def _holds(config: Path, pair: tuple[str, str]) -> bool:
    local = _profiles(config)["local"]
    return (local.get("accessToken"), local.get("refreshToken")) == pair


def _lock_of(config: Path) -> Path:
    return config.with_name(config.name + ".lock")


def _busy(*_: Any, **__: Any) -> None:
    """What a move onto a file mounted on its own answers, as a container mounts one file."""
    raise OSError(errno.EBUSY, "Device or resource busy")


@functools.cache
def _modes_ignored() -> str:
    """Why a read-only folder cannot be made here, or nothing when one can: file modes do not bind root, nor a user or
    a file system set up to pass them."""
    if getattr(os, "geteuid", lambda: -1)() == 0:
        return "the tests run as root, whom file modes do not bind"
    with tempfile.TemporaryDirectory() as folder:
        os.chmod(folder, 0o500)
        try:
            (Path(folder) / "new").touch()
        except PermissionError:
            return ""
        finally:
            os.chmod(folder, 0o700)
    return "a file can be made in a folder of mode 500 here: this platform does not enforce file modes for this user"


@contextlib.contextmanager
def _read_only(path: Path) -> Iterator[None]:
    """`path` taking no write while the block runs: a folder takes no new file, a file cannot be written. Skips the
    test where the platform does not enforce it."""
    if _modes_ignored():
        pytest.skip(_modes_ignored())
    mode = path.stat().st_mode
    path.chmod(0o500 if path.is_dir() else 0o400)
    try:
        yield
    finally:
        path.chmod(mode)


def _opsai(*argv: str) -> Any:
    try:
        return main(list(argv))
    except SystemExit as stop:
        return stop.code


def _opsai_login(monkeypatch: pytest.MonkeyPatch, platform: Platform, email: str) -> None:
    """`opsai login` as `email` into the profile `local`, as a person at another terminal runs it."""
    with monkeypatch.context() as typed:
        typed.setattr(sys, "stdin", io.StringIO("a password\n"))
        code = _opsai(
            "login", "--profile", "local", "--base-url", platform.base, "--email", email, "--password-stdin", "--quiet"
        )
    assert code == 0, f"opsai login as {email} did not run"


def _printed_a_token(said: Any, platform: Platform) -> bool:
    text = said.out + said.err
    return any(f"at-{n}" in text or f"rt-{n}" in text for n in range(1, platform.issued + 1))


def test_opsai_logout_renews_once_ends_that_sign_in_and_removes_only_that_profiles_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform], capsys: pytest.CaptureFixture[str]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    # A second profile, signed in somewhere else, is the file's current one.
    home = {"baseUrl": "https://home.test", "team": "team_h", "accessToken": "at-90", "refreshToken": "ses_9.rt-90"}
    held = json.loads(config.read_text())
    held["profiles"]["home"], held["current"] = home, "home"
    config.write_text(json.dumps(held))
    first = platform.pair()
    kept_first: list[bool] = []
    platform.at_sign_out = lambda: kept_first.append(_holds(config, platform.pair()))
    code = _opsai("logout", "--profile", "local")
    said = capsys.readouterr()
    assert code == 0, "opsai logout --profile local did not run"
    assert platform.signed_out == 1, (
        "opsai logout left the sign-in open on the server: its accessToken had lapsed, and it did not renew it with "
        "the saved refreshToken before signing out"
    )
    assert platform.refreshes == 1, f"opsai logout renewed {platform.refreshes} times, not once"
    assert kept_first == [True], "the renewed pair was not in the saved file when sign-out was sent"
    copy = httpx.post(platform.base + REFRESH, json={"refreshToken": first[1]})
    assert copy.status_code == 401, "a copy of the refreshToken still renews after opsai logout"
    saved = json.loads(config.read_text())
    kept = saved["profiles"]["local"] == {"baseUrl": platform.base, "team": "team_a", "personId": "usr_a"}
    assert kept, f"after opsai logout the profile holds {sorted(saved['profiles']['local'])}, or its values changed"
    untouched = saved["profiles"]["home"] == home and saved["current"] == "home"
    assert untouched, "logging out of one profile changed another profile or the current one"
    text = said.out + said.err
    printed = _printed_a_token(said, platform) or "at-90" in text or "rt-90" in text
    assert not printed, "opsai logout printed a token"


@pytest.mark.parametrize("still_open", [True, False], ids=["the sign-in is still open", "the sign-in is already over"])
def test_opsai_logout_whose_renewal_is_refused_tries_one_sign_out_with_the_saved_access_token_then_removes_the_tokens(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    start: Callable[..., Platform],
    capsys: pytest.CaptureFixture[str],
    still_open: bool,
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform, lapsed=not still_open)
    if still_open:
        # The service refuses a refresh token it does not recognise and leaves the sign-in open: the saved access
        # token still answers.
        held = json.loads(config.read_text())
        held["profiles"]["local"]["refreshToken"] = "ses_0.rt-0"
        config.write_text(json.dumps(held))
    else:
        platform.sessions["ses_1"]["ended"] = True
    code = _opsai("logout", "--profile", "local")
    said = capsys.readouterr()
    assert code == 0, "opsai logout did not exit 0 after its renewal was refused"
    assert platform.refreshes == 1, (
        f"opsai logout sent the saved refreshToken {platform.refreshes} times before giving the renewal up, not once"
    )
    assert platform.sign_outs == 1, (
        f"after its renewal was refused, opsai logout sent sign-out {platform.sign_outs} times, not once with the "
        "saved accessToken: a refused renewal does not say the sign-in is over"
    )
    assert platform.signed_out == still_open, "opsai logout left a sign-in open on the server that its accessToken ends"
    left = sorted(_profiles(config)["local"])
    assert left == ["baseUrl", "personId", "team"], f"after opsai logout the profile holds {left}"
    assert not _printed_a_token(said, platform), "opsai logout printed a token"


@pytest.mark.parametrize("failing", ["refresh", "sign-out"])
def test_opsai_logout_keeps_the_tokens_and_says_why_in_plain_words_when_the_sign_in_was_neither_ended_nor_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    start: Callable[..., Platform],
    capsys: pytest.CaptureFixture[str],
    failing: str,
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    platform.failing = failing
    code = _opsai("logout", "--profile", "local")
    said = capsys.readouterr()
    assert code not in (0, None), f"opsai logout exited 0 although the {failing} request failed: the sign-in is open"
    assert platform.signed_out == 0
    assert _holds(config, platform.pair()), (
        f"opsai logout did not keep the newest pair in the saved file after the {failing} request failed: the sign-in "
        "is still open and can no longer be ended from here"
    )
    assert not _printed_a_token(said, platform), "opsai logout printed a token"
    assert "local" in said.err, "opsai logout did not say which profile is still signed in"
    internal = re.search(r"\(\w+\)|(?<!\w)_[A-Za-z]\w*", said.err)
    assert internal is None, (
        f"opsai logout shows {internal.group(0)}, a name from the program's code, where a person reads why they are "
        "still signed in"
    )


def test_opsai_logout_removes_nothing_once_another_program_has_taken_its_lock_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    lock = _lock_of(config)
    after: list[str] = []

    def taken_over() -> None:
        # opsai logout has stalled past the lock's limit: another program takes the lock as left behind, signs the same
        # person in again and saves that pair, and still holds the lock when sign-out is answered.
        lock.write_text("another program")
        held = json.loads(config.read_text())
        held["profiles"]["local"].update(accessToken="at-90", refreshToken="ses_9.rt-90")
        config.write_text(json.dumps(held))
        after.append(config.read_text())

    platform.at_sign_out = taken_over
    code = _opsai("logout", "--profile", "local", "--quiet")
    assert len(after) == 1, "opsai logout sent no sign-out, so its lock was never taken over"
    unchanged = config.read_text() == after[0]
    assert unchanged, (
        "opsai logout changed the saved file after another program took its lock over: the sign-in that program saved "
        "is gone"
    )
    assert code not in (0, None), "opsai logout exited 0 although it removed nothing"
    kept = lock.exists() and lock.read_text() == "another program"
    assert kept, "opsai logout removed or replaced the lock of the program that took it over"


def test_a_renewal_gives_up_before_its_lock_counts_as_left_behind_however_slowly_the_answer_comes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    # The shipped limits, shortened: the whole refresh may take 0.5 s and a lock is left behind after 1.5 s.
    monkeypatch.setattr(_transport, "REFRESH_TIMEOUT_S", 0.5)
    monkeypatch.setattr(_saved_file, "LOCK_STALE_S", 1.5)
    monkeypatch.setattr(_saved_file, "LOCK_WAIT_S", 4.0)
    # The answer takes 3 s in parts 0.25 s apart: no single wait is over the limit, the whole of it is six times over.
    platform = start(answer_in=3.0)
    _saved_login(monkeypatch, tmp_path, platform)
    took: dict[str, float] = {}
    ended: dict[str, float] = {}

    def program(name: str, after: float) -> None:
        ops = OpsAI.from_login("local")
        time.sleep(after)
        began = time.monotonic()
        with contextlib.suppress(Exception):
            ops.agents.get("ag_1")
        ended[name] = time.monotonic()
        took[name] = ended[name] - began

    programs = [threading.Thread(target=program, args=who, daemon=True) for who in (("first", 0.0), ("second", 0.2))]
    for p in programs:
        p.start()
    for p in programs:
        p.join(20)
    assert set(took) == {"first", "second"}, "a program was still waiting after 20 seconds"
    assert took["first"] < 1.5, (
        f"the first program waited {took['first']:.1f} s for its renewal: longer than the 1.5 s after which its lock "
        "counts as left behind, with the whole refresh limited to 0.5 s"
    )
    alone = len(platform.refresh_at) < 2 or platform.refresh_at[1] > ended["first"] - 0.1
    assert alone, "a second program took the lock and sent the refreshToken while the first still waited for its answer"


def test_a_program_whose_lock_was_taken_over_while_it_waited_does_not_save_over_the_other_programs_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    lock = _lock_of(config)
    ops = OpsAI.from_login("local")
    theirs = ("at-90", "ses_9.rt-90")

    def taken_over() -> None:
        # This program has stalled past the lock's limit (a laptop that slept): another takes the lock as left behind,
        # signs the same person in again and saves that pair, and still holds the lock when this one wakes.
        lock.write_text("another program")
        held = json.loads(config.read_text())
        held["profiles"]["local"].update(accessToken=theirs[0], refreshToken=theirs[1])
        config.write_text(json.dumps(held))

    platform.at_refresh = taken_over
    with contextlib.suppress(Exception):
        ops.agents.get("ag_1")
    assert platform.refreshes == 1, "the program did not renew, so it never held the lock that was taken over"
    assert _holds(config, theirs), (
        "a program that had lost the lock saved its accessToken and refreshToken over the pair the lock's new holder "
        "wrote"
    )
    kept = lock.exists() and lock.read_text() == "another program"
    assert kept, "a program that had lost the lock removed or replaced the lock of the program that took it over"


def test_a_saved_file_in_a_folder_that_takes_no_new_file_still_renews_and_keeps_the_new_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    ops = OpsAI.from_login("local")
    # The file can be written; nothing can be made beside it: no lock file, no file to move in.
    with _read_only(config.parent):
        try:
            answer = ops.agents.get("ag_1")
        except Exception as exc:
            pytest.fail(
                f"a renewal failed with {type(exc).__name__} where the saved file can be written and its folder takes "
                "no new file: writing the file in place worked before"
            )
    assert answer == AGENT
    assert _holds(config, platform.pair()), (
        "the renewed pair was not written into the saved file: the refreshToken it holds is spent"
    )
    assert platform.replays == 0


def test_a_saved_file_that_cannot_be_moved_over_is_written_in_place_and_no_token_is_lost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    first = OpsAI.from_login("local")
    monkeypatch.setattr(os, "replace", _busy)
    try:
        answer = first.agents.get("ag_1")
    except Exception as exc:
        pytest.fail(
            f"a renewal failed with {type(exc).__name__} where the saved file cannot be moved over but can be "
            "written: the refreshToken was spent and its replacement lost"
        )
    assert answer == AGENT
    assert _holds(config, platform.pair()), (
        "the renewed pair was not written into the saved file: the refreshToken it holds is spent"
    )
    assert platform.replays == 0


def test_a_saved_file_that_can_be_neither_moved_over_nor_written_is_found_before_the_refresh_token_is_spent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform)
    ops = OpsAI.from_login("local")
    monkeypatch.setattr(os, "replace", _busy)
    with _read_only(config), pytest.raises(Exception) as stopped:
        ops.agents.get("ag_1")
    assert platform.refreshes == 0, (
        "the refreshToken was spent before finding that its replacement cannot be saved: the sign-in is lost"
    )
    said = str(stopped.value)
    assert str(config) in said and "\n" not in said, "the refusal is not one sentence naming the saved file"


@pytest.mark.parametrize(
    "says_who", [True, False], ids=["its file says who signed in", "its file is an older opsai's and does not say who"]
)
def test_a_running_program_stops_when_another_person_signs_in_to_its_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform], says_who: bool
) -> None:
    platform = start()
    config = _no_login(monkeypatch, tmp_path)
    _opsai_login(monkeypatch, platform, "a@ops.test")
    if not says_who:
        # As an older opsai saved it: the tokens and no `personId`. Whose the next sign-in is cannot be told from it.
        held = json.loads(config.read_text())
        del held["profiles"]["local"]["personId"]
        config.write_text(json.dumps(held))
    ops = OpsAI.from_login("local")
    assert ops.agents.get("ag_1") == AGENT and platform.served == ["usr_a"]
    platform.lapse("usr_a")
    _opsai_login(monkeypatch, platform, "b@ops.test")
    after = config.read_text()
    try:
        ops.agents.get("ag_1")
    except Exception as exc:
        stopped = exc
    else:
        pytest.fail(
            "a program running as one person went on as the person who signed in to its profile afterwards"
            if platform.served[-1] == "usr_b"
            else "the call went on although its person's accessToken had lapsed"
        )
    assert platform.served == ["usr_a"], "a call was answered as the person who signed in afterwards"
    assert platform.refreshes == 0, "the program sent a refreshToken although the saved sign-in is another person's"
    assert config.read_text() == after, "the program changed the saved file, which now holds another person's sign-in"
    typed = isinstance(stopped, Unauthorized) and stopped.code == "sign_in_changed"
    assert typed, f"the program stopped with {type(stopped).__name__}, not Unauthorized with the code sign_in_changed"
    assert isinstance(stopped, Unauthorized)
    one_sentence = "local" in stopped.message and "\n" not in stopped.message
    assert one_sentence, "the refusal is not one sentence naming the profile"
    who = _profiles(config)["local"].get("personId")
    assert who == "usr_b", "opsai login did not save who signed in as the profile's personId"


def test_a_running_program_goes_on_when_its_own_person_signs_in_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    _no_login(monkeypatch, tmp_path)
    _opsai_login(monkeypatch, platform, "a@ops.test")
    ops = OpsAI.from_login("local")
    assert ops.agents.get("ag_1") == AGENT
    platform.lapse("usr_a")
    # The same person, a new session: its refresh token starts with another session id.
    _opsai_login(monkeypatch, platform, "a@ops.test")
    try:
        answer = ops.agents.get("ag_1")
    except Exception as exc:
        pytest.fail(f"the program stopped with {type(exc).__name__} after its own person signed in again")
    assert answer == AGENT and platform.served == ["usr_a", "usr_a"]
    assert platform.refreshes == 0, "the program renewed instead of taking the pair its person's new sign-in saved"


PYTHON_PROGRAM = """
import sys
from ops_ai import OpsAI
ops = OpsAI.from_login("local")
try:
    for _ in range(int(sys.argv[1])):
        ops.agents.get("ag_1")
except Exception as exc:
    print(type(exc).__name__)
else:
    print("done")
"""
NODE_PROGRAM = """
import { OpsAI } from %s;
const ops = OpsAI.fromLogin('local');
try {
  for (let i = 0; i < Number(process.argv[2]); i++) await ops.agents.get('ag_1');
  console.log('done');
} catch (e) {
  console.log(e?.name ?? 'Error');
}
"""


def test_a_python_and_a_node_program_renewing_one_saved_sign_in_at_the_same_moment_both_finish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: the Node program cannot run")
    if not TYPESCRIPT_SDK.is_file():
        pytest.skip(f"{TYPESCRIPT_SDK} is not built: run `pnpm --filter @chanl-ai/ops-ai build`")
    # An access token answers four calls of each program and a renewal takes 0.1 s, so both meet lapsed tokens together.
    platform = start(calls_per_token=4, refresh_takes=0.1)
    config = _saved_login(monkeypatch, tmp_path, platform)
    script = tmp_path / "program.mjs"
    script.write_text(NODE_PROGRAM % json.dumps(TYPESCRIPT_SDK.as_uri()))
    commands = {"python": [sys.executable, "-B", "-c", PYTHON_PROGRAM, "12"], "node": [node, str(script), "12"]}
    running = {
        name: subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for name, command in commands.items()
    }
    try:
        ended = {
            name: (p.communicate(timeout=60)[0].strip().splitlines() or ["nothing"])[-1] for name, p in running.items()
        }
    finally:
        for p in running.values():
            p.kill()
    assert ended == {"python": "done", "node": "done"}, f"a program did not finish its calls: {ended}"
    assert platform.replays == 0, "a refreshToken was sent twice: one program spent the token the other had used"
    # Twelve calls each, four to a token: no program finishes on fewer than three pairs, and both renewing for
    # themselves alone would take six.
    assert 3 <= platform.refreshes < 6, f"{platform.refreshes} renewals for two programs sharing one sign-in"
    assert _holds(config, platform.pair()), "the saved file does not hold the newest pair"


def test_a_file_left_half_saved_by_a_killed_program_is_removed_by_the_next_save(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform, lapsed=False)
    # As this SDK names the file it moves into place, then as the TypeScript SDK does.
    for random in ("0123456789abcdef", "1b4e28ba-2fa1-41d2-883f-0016d3cca427"):
        # What a program killed between writing and moving leaves: the whole saved file, tokens included.
        left = config.with_name(f"{config.name}.{random}.tmp")
        left.write_text(config.read_text())
        an_hour_ago = time.time() - 3600
        os.utime(left, (an_hour_ago, an_hour_ago))
        save_profile("local", {"team": "team_b"})
        assert not left.exists(), "the next save left a half-saved file holding accessToken and refreshToken"


def test_printing_a_session_or_a_clients_settings_shows_neither_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform]
) -> None:
    platform = start()
    _saved_login(monkeypatch, tmp_path, platform)
    access, refresh = platform.pair()
    config = login_config("local")
    assert config.session is not None
    printed = {"repr(Config)": repr(config), "repr(Session)": repr(config.session)}
    shows = sorted(what for what, text in printed.items() if access in text or refresh in text)
    assert not shows, f"accessToken or refreshToken is shown by {shows}"


def test_opsai_logout_says_that_later_commands_still_use_the_credential_in_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Callable[..., Platform], capsys: pytest.CaptureFixture[str]
) -> None:
    variable, value = "OPS_TOKEN", "a-value-set-outside"
    platform = start()
    config = _saved_login(monkeypatch, tmp_path, platform, lapsed=False)
    monkeypatch.setenv(variable, value)
    code = _opsai("logout", "--profile", "local")
    said = capsys.readouterr()
    text = said.out + said.err
    assert code == 0 and "accessToken" not in _profiles(config)["local"], "opsai logout did not sign the profile out"
    assert variable in text, f"opsai logout did not say that later commands still use {variable}"
    assert value not in text, f"opsai logout printed the value of {variable}"


@pytest.mark.parametrize("breaks", ["on the way", "by the time limit"])
def test_a_read_whose_sign_in_renewal_broke_says_to_try_again(
    start: Callable[..., Platform],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    breaks: str,
) -> None:
    """The renewal is a write, but the only thing it changes is the sign-in: nobody has a change to look for."""
    platform = start()
    _saved_login(monkeypatch, tmp_path, platform)
    monkeypatch.setattr(_transport, "_backoff", lambda _attempt: 0.0)
    real = httpx.Client.post

    def post(self: httpx.Client, url: Any, **sent: Any) -> httpx.Response:
        if breaks == "by the time limit":
            time.sleep(0.5)
        elif str(url).endswith(REFRESH):
            raise httpx.ReadError("the line broke", request=httpx.Request("POST", url))
        return real(self, url, **sent)

    monkeypatch.setattr(httpx.Client, "post", post)
    if breaks == "by the time limit":
        monkeypatch.setattr(_transport, "REFRESH_TIMEOUT_S", 0.1)
    assert _opsai("agents", "list") == 2
    said = capsys.readouterr().err
    assert "Try again" in said and "may have gone through" not in said, said
