"""`opsai workflows apply` on the version a file was exported at, by failure mode: an exported file applied later
names no version, so the service cannot refuse it once someone saved a newer draft; `base` reaches the service inside
the definition from a command or an SDK call that did not take it out; a working copy is saved on the copy of that
moment instead of the file's; a refused apply does not say which version is newer or who saved it, or is sent again; an
applied file still names the version before its own, so its next apply is refused; keeping the new version in the file
rewrites what a person wrote by hand, or fails an apply that was stored; a definition read from a pipe arrives empty,
because the pipe is read twice, or a web address in it gets its text taken for a path, or is answered with a line about
a file nobody has; without PyYAML an exported YAML file is sent with `base` in it; a file that reads back empty, or a
YAML error, is answered with a traceback's worth of words; a read-only file is replaced all
the same; a file that already says what was stored is written again; a version a person put in quotes is sent as text
and fails the command after the apply was stored; a one-line `base` with the copy first keeps its old version; a saved
copy keeps the version the file held, not the one the service answered."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from ops_ai import AsyncOpsAI, OpsAI
from ops_ai._io import dump_definition, load_definition
from ops_ai.cli import main

WID = "normalize_support_request"
DEFINITION = {
    "schemaVersion": 2,
    "id": WID,
    "name": "Normalize a support request",
    "nodes": [{"id": "start", "type": "ops.trigger.request", "typeVersion": 1}],
}
DIGEST = "d" * 64
# What GET /v1/workflows/definitions/{id} answers for the newest version, as far as export reads it.
STORED = {
    "workflowId": WID,
    "name": DEFINITION["name"],
    "version": 4,
    "digest": DIGEST,
    "definition": DEFINITION,
    "saveBase": {"version": 4, "digest": DIGEST},
}
APPLIED = "e" * 64


def _acting_through(monkeypatch: pytest.MonkeyPatch, handler: Any) -> OpsAI:
    """Every `opsai workflows` call in the test, and the client returned, is answered by `handler`."""
    http = httpx.Client(transport=httpx.MockTransport(handler))
    ops = OpsAI(api_key="ok_test", base_url="https://ops.test", team="team_a", http=http)
    monkeypatch.setattr("ops_ai._cli.workflows.client", lambda _ns: ops)
    return ops


def _ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def _write_of(r: httpx.Request) -> tuple[str, Any, Any, Any]:
    """The route a request writes to, the version and digest it names, and its definition (sent parsed or as text)."""
    body = json.loads(r.content)
    sent = body["definition"] if body.get("definition") is not None else yaml.safe_load(body["yaml"] or "{}")
    return r.url.path.rsplit("/", 1)[-1], body.get("baseVersion"), body.get("baseDigest"), sent


def test_cli_apply_of_an_exported_file_names_the_version_and_digest_it_was_exported_at(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    copies = iter(["a" * 64, "b" * 64])

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "GET":
            return _ok(STORED)
        if r.url.path.endswith("/validate"):
            return _ok({"ok": True, "workflowId": WID, "digest": DIGEST, "checks": []})
        if r.url.path.endswith("/working-copy"):
            # The copy keeps the version it was made on; its digest is what the next save-copy must name.
            copy: dict[str, Any] = {
                "definition": json.loads(r.content)["definition"],
                "digest": next(copies),
                "baseVersion": 4,
                "checks": [],
                "updatedAt": "2026-03-02T09:00:00Z",
                "updatedBy": "maya@harborpine.example",
            }
            return _ok({"workingCopy": copy, "saveBase": {"version": 4, "digest": copy["digest"]}})
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    ops = _acting_through(monkeypatch, handler)
    assert main(["workflows", "export", WID]) == 0
    file = tmp_path / "workflow.yaml"
    exported = "# Kept by the support desk\n" + capsys.readouterr().out
    file.write_text(exported)
    seen.clear()
    assert main(["workflows", "apply", str(file)]) == 0
    # The file alone carries what it was read at: apply reads nothing before it writes.
    assert [(r.method, r.url.path.endswith("/v1/workflows/definitions")) for r in seen] == [("POST", True)], seen
    # The definition is applied as it was exported, the base apart from it.
    assert _write_of(seen[0]) == ("definitions", 4, DIGEST, DEFINITION)

    def asked(call: Callable[[], Any]) -> tuple[list[tuple[str, Any, Any, Any]], int]:
        """What `call` writes when it is given the exported file, and how many reads it makes."""
        file.write_text(exported)
        seen.clear()
        call()
        return [_write_of(r) for r in seen if r.method != "GET"], sum(r.method == "GET" for r in seen)

    wf, given = ops.workflows, {"version": 9, "digest": "9" * 64}
    unnamed = ("validate", None, None, DEFINITION)
    assert {
        "opsai validate": asked(lambda: main(["workflows", "validate", str(file)])),
        "opsai plan": asked(lambda: main(["workflows", "plan", str(file)])),
        "sdk validate": asked(lambda: wf.validate(file)),
        "sdk plan": asked(lambda: wf.plan(file)),
        "sdk apply": asked(lambda: wf.apply(file)),
        "sdk apply, base given": asked(lambda: wf.apply(file, base=given)),
        "opsai save-copy": asked(lambda: main(["workflows", "save-copy", WID, str(file)])),
    } == {
        "opsai validate": ([unnamed], 0),
        # A plan reads the workflow to compare with it.
        "opsai plan": ([unnamed], 1),
        "sdk validate": ([unnamed], 0),
        "sdk plan": ([unnamed], 1),
        "sdk apply": ([("definitions", 4, DIGEST, DEFINITION)], 0),
        "sdk apply, base given": ([("definitions", 9, "9" * 64, DEFINITION)], 0),
        "opsai save-copy": ([("working-copy", 4, DIGEST, DEFINITION)], 0),
    }

    # The file the last save-copy left holds that copy's digest beside its version's, for the next save-copy alone.
    kept, seen[:] = [load_definition(file).get("base")], []
    for argv in (["save-copy", WID, str(file)], ["apply", str(file)]):
        assert main(["workflows", *argv]) == 0
        kept.append(load_definition(file).get("base"))
    assert kept == [
        {"version": 4, "digest": DIGEST, "copy": "a" * 64},
        {"version": 4, "digest": DIGEST, "copy": "b" * 64},
        {"version": 5, "digest": APPLIED},
    ]
    assert [(r.method, *_write_of(r)[:3]) for r in seen] == [
        ("PUT", "working-copy", 4, "a" * 64),
        ("POST", "definitions", 4, DIGEST),
    ]
    assert file.read_text().startswith("# Kept by the support desk\n")

    # A base no export wrote is refused before anything is sent.
    file.write_text(json.dumps({**DEFINITION, "base": 4}))
    seen.clear()
    capsys.readouterr()
    assert main(["workflows", "apply", str(file)]) == 1
    assert "`base` holds the version and digest export wrote" in capsys.readouterr().err
    assert seen == []


def _edited_by_hand(exported: str, form: str, version: int, digest: str) -> str:
    """An exported file as a person leaves it, its base naming `version` and `digest`: `base` moved to the top with its
    keys turned round and its digest quoted and, in YAML, comments, one of which holds the version first read."""
    if form == "json":
        rest = exported.split(',\n  "base"', maxsplit=1)[0].removeprefix("{\n") + "\n}\n"
        return f'{{\n  "base" : {{"digest":"{digest}",  "version":{version}}},\n{rest}'
    rest = exported.split("base:\n", maxsplit=1)[0].replace("name: ", "name:   ")
    return (
        f"# Kept by the support desk. First read at version: 4, digest: {DIGEST}\n"
        f'base:   # what export read\n    digest: "{digest}"\n    version: {version}  # the newest that day\n\n'
        f"{rest}# the end\n"
    )


@pytest.mark.parametrize(
    ("form", "writable"),
    [("yaml", True), ("json", True), ("yaml", False)],
    ids=["yaml", "json", "read-only file"],
)
def test_cli_apply_keeps_the_version_it_stored_in_the_file_and_changes_nothing_else_there(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, form: str, writable: bool
) -> None:
    writes: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "GET":
            return _ok(STORED)
        writes.append(r)
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    assert main(["workflows", "export", WID, "--format", form]) == 0
    file = tmp_path / f"workflow.{form}"
    exported = capsys.readouterr().out
    before = _edited_by_hand(exported, form, 4, DIGEST)
    file.write_text(before)
    assert load_definition(file) == {**DEFINITION, "base": {"version": 4, "digest": DIGEST}}, "the edit broke the file"

    if not writable:
        file.chmod(0o444)
        if os.access(file, os.W_OK):
            pytest.skip("this user writes read-only files")
    mode = file.stat().st_mode
    # The version is stored whether or not the file can say so: the command succeeds and names the file it left behind.
    assert main(["workflows", "apply", str(file)]) == 0
    said = capsys.readouterr()
    assert said.out == f"{WID} v5 {APPLIED} created\n"
    told = [str(file) in line and "`base` was not updated" in line for line in said.err.splitlines()]
    assert told == ([] if writable else [True]), said.err

    after = _edited_by_hand(exported, form, 5, APPLIED) if writable else before
    assert file.read_bytes().decode() == after
    assert file.stat().st_mode == mode

    file.chmod(0o644)
    file.write_text(after.replace("Normalize a support request", "Normalize any request"))
    assert main(["workflows", "apply", str(file)]) == 0
    named = (5, APPLIED) if writable else (4, DIGEST)
    assert _write_of(writes[-1]) == ("definitions", *named, {**DEFINITION, "name": "Normalize any request"})

    # The file now says what the service answers, so applying it once more leaves it alone. The old time shows a write
    # in place, the inode a file moved over it.
    os.utime(file, ns=(10**18, 10**18))
    left = file.stat()
    assert main(["workflows", "apply", str(file)]) == 0
    assert (file.stat().st_ino, file.stat().st_mtime_ns) == (left.st_ino, left.st_mtime_ns), "written again"


# A "/" in YAML text is what a path looks like.
PIPED = {**DEFINITION, "description": "Sorted as https://help.example.test/requests says"}
BASED = {"version": 4, "digest": DIGEST}
STORE = ("definitions", 4, DIGEST, PIPED)
CHECK = ("validate", None, None, PIPED)
COPIED = ("working-copy", 4, DIGEST, PIPED)


def _piped(handler: Any, call: str, path: str) -> None:
    """Runs `call` on `path`: a command, or a method of the Python or asynchronous Python client."""
    how, _, name = call.partition(" ")
    if how == "opsai":
        argv = ["save-copy", WID, path] if name == "save-copy" else [name, path]
        assert main(["workflows", *argv]) == 0
        return
    args = (WID, path) if name == "save_working_copy" else (path,)
    if how == "sdk":
        http = httpx.Client(transport=httpx.MockTransport(handler))
        ops = OpsAI(api_key="ok_test", base_url="https://ops.test", team="team_a", http=http)
        getattr(ops.workflows, name)(*args)
        return

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            ops = AsyncOpsAI(api_key="ok_test", base_url="https://ops.test", team="team_a", http=http)
            await getattr(ops.workflows, name)(*args)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("call", "base", "written"),
    [
        ("opsai apply", BASED, STORE),
        ("opsai apply", None, ("definitions", None, None, PIPED)),
        ("opsai plan", BASED, CHECK),
        ("opsai save-copy", BASED, COPIED),
        ("sdk apply", BASED, STORE),
        ("sdk plan", BASED, CHECK),
        ("sdk save_working_copy", BASED, COPIED),
        ("async apply", BASED, STORE),
        ("async plan", BASED, CHECK),
        ("async save_working_copy", BASED, COPIED),
    ],
)
def test_a_piped_definition_is_sent_whole_and_nothing_is_said_about_a_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    call: str,
    base: dict[str, Any] | None,
    written: tuple[str, Any, Any, Any],
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "GET":
            return _ok(STORED)
        seen.append(r)
        if r.url.path.endswith("/validate"):
            return _ok({"ok": True, "workflowId": WID, "digest": DIGEST, "checks": []})
        if r.url.path.endswith("/working-copy"):
            return _ok(
                {"workingCopy": {"digest": APPLIED, "checks": []}, "saveBase": {"version": 4, "digest": APPLIED}}
            )
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    reads, feeds = os.pipe()
    try:
        # Closed once written, so a second read finds the end of the pipe instead of waiting.
        with os.fdopen(feeds, "w") as f:
            f.write(dump_definition({**PIPED, "base": base} if base else PIPED, "yaml"))
        _piped(handler, call, f"/dev/fd/{reads}")
        written_back = os.read(reads, 1)
    finally:
        os.close(reads)
    assert [_write_of(r) for r in seen] == [written]
    assert (capsys.readouterr().err, written_back) == ("", b"")


def test_cli_apply_says_nothing_about_a_file_that_reads_back_empty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    file = tmp_path / "workflow.yaml"
    file.write_text(dump_definition({**DEFINITION, "base": BASED}, "yaml"))

    def handler(_r: httpx.Request) -> httpx.Response:
        # As `apply /dev/stdin < file` reads it where the second open shares the first one's place: at the end.
        file.write_text("")
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    assert main(["workflows", "apply", str(file)]) == 0
    assert (capsys.readouterr().err, file.read_text()) == ("", "")


def test_cli_apply_of_an_exported_yaml_file_without_pyyaml_asks_for_it_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    plain, exported = tmp_path / "plain.yaml", tmp_path / "exported.yaml"
    plain.write_text(dump_definition(DEFINITION, "yaml"))
    exported.write_text(dump_definition({**DEFINITION, "base": BASED}, "yaml"))
    monkeypatch.setitem(sys.modules, "yaml", None)
    assert main(["workflows", "apply", str(exported)]) == 1
    assert "YAML needs PyYAML" in capsys.readouterr().err
    assert seen == []
    # A file with no `base` needs no reading here: the service reads it.
    assert main(["workflows", "apply", str(plain)]) == 0
    assert [json.loads(r.content)["yaml"] for r in seen] == [plain.read_text()]


def test_cli_says_what_is_wrong_with_a_yaml_file_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _acting_through(monkeypatch, lambda _r: _ok({}))
    file = tmp_path / "workflow.yaml"
    file.write_text("id: a\nname: [x\n")
    assert main(["workflows", "plan", str(file)]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "while parsing a flow sequence (line 2, column 7): "
        "expected ',' or ']', but got '<stream end>' (line 3, column 1)"
    ]


@pytest.mark.parametrize(
    "text",
    [
        dump_definition(DEFINITION, "yaml") + f"base:\n  version: '4'\n  digest: {DIGEST}\n",
        json.dumps({**DEFINITION, "base": {"version": "4", "digest": DIGEST}}, indent=2),
        dump_definition(DEFINITION, "yaml") + f"base: {{copy: {'a' * 64}, version: 4, digest: {DIGEST}}}\n",
    ],
    ids=["yaml, version in quotes", "json, version in quotes", "yaml on one line, copy first"],
)
def test_cli_apply_reads_and_updates_a_base_a_person_wrote_another_way(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, text: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return _ok({"workflowId": WID, "version": 5, "digest": APPLIED, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    file = tmp_path / "workflow.txt"
    file.write_text(text)
    code = main(["workflows", "apply", str(file)])
    assert (code, capsys.readouterr().err) == (0, "")
    # The version is sent as the number the service takes, quoted in the file or not.
    assert [_write_of(r) for r in seen] == [("definitions", 4, DIGEST, DEFINITION)]
    held = load_definition(file)
    kept = held.pop("base")
    assert {**kept, "version": int(str(kept["version"]))} == {"version": 5, "digest": APPLIED}
    assert held == DEFINITION


def test_cli_save_copy_keeps_the_version_the_service_answered_in_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copy = "a" * 64

    def handler(_r: httpx.Request) -> httpx.Response:
        return _ok({"workingCopy": {"digest": copy, "checks": []}, "saveBase": {"version": 6, "digest": copy}})

    _acting_through(monkeypatch, handler)
    file = tmp_path / "workflow.yaml"
    file.write_text(dump_definition({**DEFINITION, "base": {"version": 4, "digest": DIGEST}}, "yaml"))
    assert main(["workflows", "save-copy", WID, str(file)]) == 0
    kept = load_definition(file)["base"]
    assert (kept["version"], kept["copy"]) == (6, copy)


def test_cli_apply_refused_as_stale_exits_3_naming_the_newer_version_and_who_saved_it_and_asks_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    refused = {
        "code": "stale_base",
        "message": "The draft was saved after it was read; reload and try again.",
        "details": {"version": 5, "savedBy": "kim@harborpine.example", "savedAt": "2026-03-02T09:00:00Z"},
    }

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(409, json={"success": False, "error": refused})

    _acting_through(monkeypatch, handler)
    file = tmp_path / "workflow.json"
    file.write_text(json.dumps(DEFINITION))
    assert main(["workflows", "apply", str(file)]) == 3
    said = capsys.readouterr()
    assert said.err == (
        "stale_base: version 5 was saved by kim@harborpine.example after this file was read; "
        "export to another file and carry your change over, or remove `base` to replace version 5\n"
    ), said.err
    assert said.out == "" and [r.method for r in seen] == ["POST"], (said.out, seen)
