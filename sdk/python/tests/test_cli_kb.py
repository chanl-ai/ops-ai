"""`opsai kb`, by failure mode, through the command and httpx's mock transport: the changes list shows what was
decided instead of what waits; a list prints a dash where the reply holds a value; a search that was asked to narrow
searches everything; a save with nothing named, or with a value the service does not take, still reaches the service;
a source's settings cannot be set, or are sent along with ones nobody named; a plugin source's values arrive as lists
of text whatever their type; a pushed item loses its address; and a command the guide shows does not parse."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai.cli import main

KB = "/api/kb/v1"


def _client(seen: list[httpx.Request], answer: Any) -> OpsAI:
    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return answer(r)

    return OpsAI(
        api_key="ok_t",
        base_url="https://ops.test",
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def _page(rows: list[dict[str, Any]]) -> httpx.Response:
    return _ok({"data": rows, "pagination": {"page": 1, "hasNext": False}})


def _use(monkeypatch: pytest.MonkeyPatch, ops: OpsAI) -> None:
    monkeypatch.setattr("ops_ai._cli.kb.client", lambda _ns: ops)


def _run(*words: str) -> int:
    """The command's exit status, whether it returns it or the argument parser exits with it."""
    try:
        return main(["kb", *words])
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1


def _bodies(seen: list[httpx.Request], method: str) -> list[Any]:
    return [json.loads(r.content) for r in seen if r.method == method]


# Changes


def test_kb_changes_lists_open_changes_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # The service's own default is the resolved view, so a command that names none lists what is already decided.
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _page([])))

    assert _run("changes") == 0

    assert [(r.url.path, r.url.params.get("view")) for r in seen] == [(f"{KB}/knowledge-changes", "open")]


def test_kb_changes_refuses_a_view_the_service_does_not_have(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _page([])))

    views = ["open", "mine", "resolved", "all"]
    assert [_run("changes", "--view", view) for view in views] == [0, 0, 0, 0]
    assert [r.url.params.get("view") for r in seen] == views
    seen.clear()

    assert _run("changes", "--view", "waiting") == 2
    assert seen == [], "a view the service does not have was asked of it"


def test_kb_changes_prints_origin_document_title_and_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    change = {
        "id": "chg_1",
        "origin": "source_sync",
        "status": "open",
        "documentTitle": "Depot loading rules",
        "summary": "The pallet limit rose from 40 to 48.",
    }
    _use(monkeypatch, _client([], lambda _r: _page([change])))

    assert _run("changes", "--view", "open") == 0

    line = next((line for line in capsys.readouterr().out.splitlines() if "chg_1" in line), "")
    missing = [name for name, value in change.items() if value not in line]
    assert missing == [], f"the change's line leaves out {missing}: {line!r}"


# Items


def test_kb_items_prints_each_items_mime_type(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    items = [
        {"id": "itm_1", "title": "Unit 4 lease", "status": "indexed", "mimeType": "application/pdf"},
        {"id": "itm_2", "title": "Ward shift rota", "status": "indexed", "mimeType": "text/markdown"},
    ]
    _use(monkeypatch, _client([], lambda _r: _page(items)))

    assert _run("items", "src_1") == 0

    lines = capsys.readouterr().out.splitlines()
    printed = {i["id"]: next((line for line in lines if i["id"] in line), "") for i in items}
    assert all(i["mimeType"] in printed[i["id"]] for i in items), printed


# Search


def test_kb_search_sends_collection_filters_and_floors(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"answer": "Sixty days.", "passages": []})))
    question = "How much notice ends a lease?"

    assert _run("search", "kb_1", question) == 0
    assert _bodies(seen, "POST") == [{"question": question}], "a search that names nothing narrows nothing"
    seen.clear()

    narrowed = _run(
        "search",
        "kb_1",
        question,
        *("--collection", "leases"),
        *("--filter", "region=north"),
        *("--filter", "site=hull-depot"),
        *("--match", "any"),
        *("--keyword-floor", "0.3"),
        *("--meaning-floor", "0.5"),
    )
    sent: dict[str, Any] = (_bodies(seen, "POST") or [{}])[-1]
    filters: dict[str, Any] = sent.pop("filters", None) or {}
    conditions = [(c.get("key"), c.get("op"), c.get("value")) for c in filters.pop("conditions", [])]
    assert (narrowed, [r.url.path for r in seen]) == (0, [f"{KB}/knowledge-bases/kb_1/query"])
    assert sent == {"question": question, "collection": "leases", "threshold": 0.3, "meaningThreshold": 0.5}
    assert filters == {"match": "any"}
    assert conditions == [("region", "is", "north"), ("site", "is", "hull-depot")]


def test_kb_search_over_several_bases_sends_the_collection_and_filters_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--kb` adds a base to the search; what the question narrows by goes with it, or the answer comes from documents
    the person meant to leave out."""
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"passages": []})))
    question = "How much notice ends a lease?"

    code = _run("search", "kb_1", question, "--kb", "kb_2", "--collection", "leases", "--filter", "region=north")

    sent: dict[str, Any] = (_bodies(seen, "POST") or [{}])[-1]
    assert (code, [r.url.path for r in seen]) == (0, [f"{KB}/knowledge-bases/search"])
    assert sent == {
        "kbIds": ["kb_1", "kb_2"],
        "question": question,
        "collection": "leases",
        "filters": {"match": "all", "conditions": [{"key": "region", "op": "is", "value": "north"}]},
    }


def test_kb_search_refuses_a_filter_without_a_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"answer": "", "passages": []})))

    code = _run("search", "kb_1", "Who covers the night shift?", "--filter", "region")

    said = capsys.readouterr().err
    assert code in (1, 2) and seen == [], f"exit {code} after {len(seen)} requests"
    # The refusal is of the filter's value, not of an option the command does not know.
    assert "region" in said and "unrecognized arguments" not in said, said


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="the query route's body takes no limit")
def test_kb_search_limit_reaches_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"answer": "", "passages": []})))

    code = _run("search", "kb_1", "What does the clinic charge for a missed visit?", "--limit", "3")

    assert (code, [b.get("limit") for b in _bodies(seen, "POST")]) == (0, [3])


# Retrieval settings


def test_kb_set_with_no_option_is_refused_and_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "kb_1"})))

    code = _run("set", "kb_1")

    assert code != 0 and seen == [], f"exit {code}; sent {_bodies(seen, 'PATCH')}"


def test_kb_set_rewrite_takes_off_or_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "kb_1"})))

    # The service keeps `off` and `rewrite` and refuses any other word, so `none` never turned a rewrite off.
    code = _run("set", "kb_1", "--rewrite", "none")
    assert code == 2 and seen == [], f"exit {code}; sent {_bodies(seen, 'PATCH')}"

    assert [_run("set", "kb_1", "--rewrite", mode) for mode in ("off", "rewrite")] == [0, 0]
    assert _bodies(seen, "PATCH") == [{"retrieval": {"rewrite": "off"}}, {"retrieval": {"rewrite": "rewrite"}}]


def test_kb_set_sends_only_the_retrieval_settings_named(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "kb_1"})))

    codes = [_run("set", "kb_1", "--keyword-floor", "0.3", "--passages", "8"), _run("set", "kb_1", "--rerank", "off")]

    assert codes == [0, 0]
    assert [(r.method, r.url.path) for r in seen] == [("PATCH", f"{KB}/knowledge-bases/kb_1")] * 2
    assert _bodies(seen, "PATCH") == [
        {"retrieval": {"threshold": 0.3, "chunkLimit": 8}},
        {"retrieval": {"rerank": False}},
    ]


# Source settings


def test_kb_set_source_sends_only_the_settings_named(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "src_1"})))

    code = _run("set-source", "src_1", "--ocr", "off", "--sensitivity", "confidential")

    assert (code, [(r.method, r.url.path) for r in seen]) == (0, [("PATCH", f"{KB}/sources/src_1")])
    assert _bodies(seen, "PATCH") == [{"parsing": {"ocr": "off"}, "sensitivity": "confidential"}]


def test_kb_set_source_with_no_option_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "src_1"})))

    code = _run("set-source", "src_1")

    said = capsys.readouterr().err
    assert code != 0 and seen == [], f"exit {code}; sent {_bodies(seen, 'PATCH')}"
    # The refusal is of a save that names nothing, not of a command that is not there.
    assert said.strip() and "invalid choice" not in said, said


def test_kb_add_source_carries_the_same_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "src_1"}, 201)))

    code = _run("add-source", "Leases", "--kb", "kb_1", "--ocr", "off", "--sensitivity", "confidential")

    assert (code, [(r.method, r.url.path) for r in seen]) == (0, [("POST", f"{KB}/sources")])
    assert _bodies(seen, "POST") == [
        {
            "type": "push",
            "name": "Leases",
            "kbIds": ["kb_1"],
            "parsing": {"ocr": "off"},
            "sensitivity": "confidential",
        }
    ]


def test_kb_set_source_settings_file_is_merged_under_the_named_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "src_1"})))
    rule = {"id": "r1", "kind": "exclude", "field": "path", "value": "/archive/**"}
    file = tmp_path / "depot-settings.json"
    file.write_text(json.dumps({"rules": [rule], "parsing": {"ocr": "always"}, "collection": "old-leases"}))

    code = _run("set-source", "src_1", "--settings", f"@{file}", "--ocr", "off", "--collection", "leases")

    # What the file alone names is sent as it is; where an option names the same setting, the option wins.
    assert (code, _bodies(seen, "PATCH")) == (0, [{"rules": [rule], "parsing": {"ocr": "off"}, "collection": "leases"}])


def test_kb_settings_file_that_names_the_source_itself_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "src_1"}, 201)))
    file = tmp_path / "rota-settings.json"
    file.write_text(json.dumps({"name": "Ward rotas", "type": "file", "rules": []}))

    codes = [
        _run("add-source", "Shift rotas", "--kb", "kb_1", "--settings", f"@{file}"),
        _run("set-source", "src_1", "--settings", f"@{file}"),
    ]

    said = capsys.readouterr().err
    assert all(codes) and seen == [], f"exits {codes}; sent {[(r.method, r.url.path) for r in seen]}"
    # The refusal names the keys the file may not hold, in the command's words and not Python's.
    assert "name" in said and "type" in said and "keyword argument" not in said, said


# A plugin source's values

# The website source as Add source lists it: each input with the type its plugin declares.
WEBSITE = {
    "type": "tool",
    "group": "apps",
    "title": "Website",
    "plugin": "opsai.web",
    "source": "site",
    "site": True,
    "kind": "web",
    "inputs": {
        "start": {"type": "array", "required": True},
        "follow_links": {"type": "boolean", "required": False},
        "depth": {"type": "integer", "required": False},
        "max_pages": {"type": "integer", "required": False},
        "include": {"type": "array", "required": False},
        "exclude": {"type": "array", "required": False},
        "rate": {"type": "number", "required": False},
        "render": {"type": "boolean", "required": False},
    },
}
FILES = {"type": "file", "group": "built_in", "title": "Files", "kind": "file", "inputs": {}}


def _sources(r: httpx.Request) -> httpx.Response:
    """kb-service's source routes as a command meets them: the kinds a team can add with what each asks for, the
    team's sources made from a plugin (which state no inputs), and create."""
    if r.method == "GET" and r.url.path == f"{KB}/knowledge/source-kinds":
        return _ok([FILES, WEBSITE])
    if r.method == "GET" and r.url.path == f"{KB}/sources/from-plugin":
        return _ok([{"id": "src_0", "name": "Clinic site", "source": "site", "kbIds": ["kb_1"]}])
    return _ok({"id": "src_1"}, 201)


def _created(seen: list[httpx.Request]) -> list[Any]:
    return [json.loads(r.content) for r in seen if r.method == "POST" and r.url.path == f"{KB}/sources"]


def test_kb_add_source_values_take_the_type_the_source_declares(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, _sources))

    code = _run(
        "add-source",
        "Depot site",
        *("--kb", "kb_1", "--plugin", "opsai.web", "--source", "site"),
        *("--value", "start=https://depot.example/sitemap.xml"),
        *("--value", "render=true"),
        *("--value", "follow_links=false"),
        *("--value", "max_pages=25"),
        *("--value", "rate=0.5"),
        *("--value", "include=/rota/**,/leases/**"),
        *("--value", "labels=a,b"),
    )

    made: list[Any] = _created(seen) or [{}]
    assert (code, len(made)) == (0, 1)
    assert made[0].get("config") == {
        "plugin": "opsai.web",
        "source": "site",
        "values": {
            "start": ["https://depot.example/sitemap.xml"],
            "render": True,
            "follow_links": False,
            "max_pages": 25,
            "rate": 0.5,
            "include": ["/rota/**", "/leases/**"],
            # An input the source does not declare goes as it always did, for the service to judge.
            "labels": ["a", "b"],
        },
    }


def test_kb_add_source_refuses_a_value_that_does_not_fit_its_type(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, _sources))

    code = _run(
        "add-source",
        "Clinic site",
        *("--kb", "kb_1", "--plugin", "opsai.web", "--source", "site"),
        *("--value", "start=https://clinic.example/"),
        *("--value", "max_pages=many"),
    )

    assert code != 0 and _created(seen) == [], f"exit {code}; made {_created(seen)}"
    assert "max_pages" in capsys.readouterr().err


# Push


def test_kb_push_sends_the_items_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"outcome": "created", "item": {"id": "itm_1"}})))
    item = ["push", "src_1", "--name", "fees/overdraft", "--title", "Overdraft fee", "--text", "The fee is 12.00."]
    address = "https://bank.example/fees/overdraft"

    codes = [_run(*item, "--url", address), _run(*item)]

    assert (codes, [r.url.path for r in seen]) == ([0, 0], [f"{KB}/sources/src_1/items"] * 2)
    body = {"name": "fees/overdraft", "title": "Overdraft fee", "text": "The fee is 12.00."}
    assert _bodies(seen, "POST") == [{**body, "url": address}, body]


# The guide's commands

GUIDE = ("docs/guide/knowledge.md", "docs/usecases/knowledge/*.md")
START = re.compile(r"\bopsai kb\s")
PLACEHOLDER = re.compile(r"<([a-z][a-z0-9_-]*)>")
ARRAY = re.compile(r"^\s*([A-Z_][A-Z0-9_]*)=\(([^)]*)\)\s*$", re.MULTILINE)
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _closing(text: str, at: int) -> int:
    """Where the bracket opened at `at` closes."""
    depth = 0
    for i in range(at, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return i
    return len(text) - 1


def _words(text: str) -> str:
    """One command's own words from where it starts: up to the pipe, redirect, semicolon, comment or closing bracket
    that ends it, with each `$(...)` inside it standing as one word."""
    out: list[str] = []
    quote, i = "", 0
    while i < len(text):
        ch = text[i]
        if text.startswith("$(", i):
            out.append("sample")
            i = _closing(text, i + 1) + 1
            continue
        if quote:
            quote = "" if ch == quote and text[i - 1] != "\\" else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "|;&><)" or (ch == "#" and text[i - 1].isspace()):
            break
        out.append(ch)
        i += 1
    words = "".join(out)
    # A redirect's stream number (`2> file`) is not a word of the command.
    return (re.sub(r"\s\d$", "", words) if text[i : i + 1] == ">" else words).strip()


def _block_lines(text: str, block: re.Match[str]) -> list[tuple[int, str]]:
    """A code block's lines with their numbers on the page; a command continued over several lines is one line, at
    the number of its first."""
    lines: list[tuple[int, str]] = []
    for number, line in enumerate(block.group(1).splitlines(), text.count("\n", 0, block.start(1)) + 1):
        if lines and lines[-1][1].endswith("\\"):
            lines[-1] = (lines[-1][0], lines[-1][1][:-1] + " " + line)
        else:
            lines.append((number, line))
    return [(number, line) for number, line in lines if not line.lstrip().startswith("#")]


def _filled(line: str, arrays: dict[str, str]) -> str:
    """The line with a sample value for each `<placeholder>` and each shell array (`"${NAME[@]}"`) written out."""
    line = PLACEHOLDER.sub(lambda m: "1" if m.group(1) in ("n", "page", "number") else "sample-id", line)
    return re.sub(r'"?\$\{([A-Z_][A-Z0-9_]*)\[@\]\}"?', lambda m: arrays.get(m.group(1), m.group(0)), line)


def _guide_commands(root: Path) -> list[tuple[str, list[str]]]:
    """Each `opsai kb` command the guide's code blocks show, with where it is and the words after `opsai kb`."""
    found: list[tuple[str, list[str]]] = []
    for page in sorted(p for pattern in GUIDE for p in root.glob(pattern)):
        text = page.read_text()
        arrays: dict[str, str] = dict(ARRAY.findall(text))
        for block in FENCE.finditer(text):
            for number, line in _block_lines(text, block):
                shown = _filled(line, arrays)
                for start in START.finditer(shown):
                    command = _words(shown[start.start() :])
                    found.append((f"{page.relative_to(root)}:{number}: {command}", shlex.split(command)[2:]))
    return found


def test_every_kb_command_the_guide_shows_parses(capsys: pytest.CaptureFixture[str]) -> None:
    root = next((p for p in Path(__file__).resolve().parents if (p / GUIDE[0]).is_file()), None)
    if root is None:
        pytest.skip("the guide is not beside an installed package")
    # Imported here so the rest of the file runs where the command has no parser of its own to hand out.
    from ops_ai._cli.kb import build_parser  # noqa: PLC0415  # pyright: ignore

    commands = _guide_commands(root)
    assert len(commands) > 10, "the guide's code blocks show its kb commands"
    refused: list[str] = []
    for where, words in commands:
        try:
            build_parser().parse_args(words)
        except SystemExit:
            why = capsys.readouterr().err.strip().splitlines()
            refused.append(f"{where} -> {why[-1] if why else 'refused'}")
    assert refused == [], "\n".join(["the guide shows commands that do not parse:", *refused])


# Folders

PUT = "https://ops.test/put/"


class _Service:
    """What the files and knowledge services receive from one add: each upload's ticket and bytes by file id, and the
    body that adds the files to the base."""

    def __init__(self) -> None:
        self.tickets: dict[str, dict[str, Any]] = {}
        self.stored: dict[str, bytes] = {}
        self.added: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {}

    def answer(self, r: httpx.Request) -> httpx.Response:
        if str(r.url).startswith(PUT):
            self.stored[r.url.path.rsplit("/", 1)[-1]] = r.content
            return httpx.Response(200)
        if r.url.path.endswith("/uploads"):
            file_id = f"fil_{len(self.tickets) + 1}"
            self.tickets[file_id] = json.loads(r.content)
            return _ok({"fileId": file_id, "uploadUrl": f"{PUT}{file_id}"}, 201)
        if r.url.path.endswith("/complete"):
            return _ok({"file": {"id": r.url.path.split("/")[-2]}})
        self.added.append(json.loads(r.content))
        self.reply = {"sourceId": "src_1", "files": [{"fileId": i} for i in self.added[-1].get("fileIds", [])]}
        return _ok(self.reply)

    def kept(self) -> dict[str, bytes]:
        """The bytes stored under each name the base was asked to keep."""
        names: dict[str, str] = {}
        for body in self.added:
            names.update(body.get("names") or {})
        return {name: self.stored.get(file_id, b"") for file_id, name in names.items()}


def _serve(monkeypatch: pytest.MonkeyPatch) -> _Service:
    monkeypatch.delenv("OPS_TEST_DATA", raising=False)
    service = _Service()
    _use(monkeypatch, _client([], service.answer))
    return service


def test_a_link_out_of_the_folder_is_not_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A folder add stands for the files in that folder. A link in it that points at a file beside the folder, or at a
    # directory elsewhere, would send what the person never named; a link back into the folder would send a file twice.
    handbook = tmp_path / "handbook"
    (handbook / "leases").mkdir(parents=True)
    (handbook / "rota.md").write_text("The clinic's night rota changes on the first Monday.")
    (handbook / "leases" / "unit-4.md").write_text("The lease on unit 4 runs to March.")
    (tmp_path / "wages.md").write_text("Depot wages, not for the handbook.")
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / "alarm-codes.md").write_text("The depot's alarm code is 4471.")
    try:
        (handbook / "outside.md").symlink_to(tmp_path / "wages.md")
        (handbook / "shared").symlink_to(tmp_path / "vault", target_is_directory=True)
        (handbook / "again").symlink_to(handbook / "leases", target_is_directory=True)
    except OSError as e:
        pytest.skip(f"links cannot be made here: {e}")
    service = _serve(monkeypatch)

    code = _run("add-file", "kb_1", str(handbook), "--json")

    out, err = capsys.readouterr()
    inside = {
        "handbook/rota.md": b"The clinic's night rota changes on the first Monday.",
        "handbook/leases/unit-4.md": b"The lease on unit 4 runs to March.",
    }
    assert sorted(t["name"] for t in service.tickets.values()) == ["rota.md", "unit-4.md"], "the files uploaded"
    assert service.kept() == inside, "the names kept, each with the bytes stored under it"
    assert sorted(service.stored.values()) == sorted(inside.values()), "the bytes uploaded"
    assert code == 0, err
    skipped = [line for line in err.splitlines() if "outside_folder" in line]
    for link in ("handbook/outside.md", "handbook/shared"):
        assert any(link in line for line in skipped), f"{link} was left out without a line saying so: {err!r}"
    assert json.loads(out) == service.reply, "with --json, stdout is the service's reply and nothing else"


def test_two_folders_of_one_name_keep_their_files_apart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Each folder's files are kept under the folder's name, so two folders called `docs` keep `docs/fees.md` twice and
    # the second replaces the first. They take as many parent folders as it takes to tell the folders apart, as two
    # single files of one name do; one folder alone keeps the short name.
    fees = {"p": b"The Hull depot charges 42.00 a pallet.", "q": b"The Leeds clinic waives fees for a first visit."}
    for parent, text in fees.items():
        (tmp_path / parent / "docs").mkdir(parents=True)
        (tmp_path / parent / "docs" / "fees.md").write_bytes(text)

    alone = _serve(monkeypatch)
    assert _run("add-file", "kb_1", str(tmp_path / "p" / "docs"), "--json") == 0
    assert alone.kept() == {"docs/fees.md": fees["p"]}, "one folder keeps its files under its own name"

    both = _serve(monkeypatch)
    assert _run("add-file", "kb_1", str(tmp_path / "p" / "docs"), str(tmp_path / "q" / "docs"), "--json") == 0
    assert both.kept() == {"p/docs/fees.md": fees["p"], "q/docs/fees.md": fees["q"]}, (
        "two folders of one name, each file's name with the bytes stored under it"
    )
