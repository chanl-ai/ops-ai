"""`opsai kb`, by failure mode, through the command and httpx's mock transport: the changes list shows what was
decided instead of what waits; a list prints a dash where the reply holds a value; a search that was asked to narrow
searches everything; a save with nothing named, or with a value the service does not take, still reaches the service;
a source's settings cannot be set, or are sent along with ones nobody named; a plugin source's values arrive as lists
of text whatever their type; and a pushed item loses its address."""

from __future__ import annotations

import json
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


def test_kb_search_limit_reaches_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"answer": "", "passages": []})))

    code = _run("search", "kb_1", "What does the clinic charge for a missed visit?", "--limit", "3")

    assert (code, [b.get("limit") for b in _bodies(seen, "POST")]) == (0, [3])


def test_kb_search_says_each_step_it_left_out_and_why(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = {
        "answer": "The answer is taking longer than expected.",
        "passages": [],
        "lanes": {"asked": ["keyword", "meaning"], "ran": ["keyword"],
                  "skipped": [{"lane": "meaning", "reason": "no_embedding_model"}]},
        "rewrite": {"asked": "q", "rewritten": None, "skipped": "timeout"},
        "rerank": {"ran": False, "model": "query", "skipped": "model_unavailable: provider_unreachable"},
        "answerSkipped": "timeout",
    }  # fmt: skip
    _use(monkeypatch, _client([], lambda _r: _ok(reply)))

    assert _run("search", "kb_1", "How much notice ends a lease?") == 0

    said = [line for line in capsys.readouterr().out.splitlines() if line.startswith("skipped")]
    assert said == [
        "skipped meaning search: no embedding model",
        "skipped rewrite: timeout",
        "skipped rerank: model unavailable: provider unreachable",
        "skipped answer: timeout",
    ]


def test_kb_search_prints_the_tokens_of_each_step_that_ran(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cost = {
        "embeddingTokens": 6,
        "rerank": {"calls": 1, "inputTokens": 1900, "outputTokens": 40, "model": "query"},
        "answer": {"calls": 2, "inputTokens": 400, "outputTokens": 10, "model": "query", "unreported": 1},
    }
    _use(monkeypatch, _client([], lambda _r: _ok({"answer": "Sixty days. [1]", "passages": [], "cost": cost})))

    assert _run("search", "kb_1", "How much notice ends a lease?") == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert last == "cost: 6 embedding, 1,940 rerank, 410 answer tokens (1 of 2 answer calls gave no count)"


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


def test_kb_preview_split_prints_both_counts_the_chunks_and_what_cleaning_removes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    chunk = {"position": 0, "title": "Leases", "section": "Terms", "page": 2, "pageEnd": None, "tokens": 9}
    reply = {
        "now": {"count": 7, "averageTokens": 40, "chunks": []},
        "then": {
            "count": 3,
            "averageTokens": 90,
            "chunks": [{**chunk, "text": "A lease runs for a year.", "change": "new"}],
        },
        "same": False,
        "removed": {"count": 4, "added": 1, "blocks": [{"page": 1, "text": "Back to top", "rule": "boilerplate"}]},
        "notApplied": ["faq"],
        "notes": ["AI cleaning found nothing to leave out."],
    }
    _use(monkeypatch, _client(seen, lambda _r: _ok(reply)))

    code = _run("preview-split", "src_1", "--item", "itm_1", "--furniture", "on", "--split", "fixed")

    assert (code, [(r.method, r.url.path) for r in seen]) == (0, [("POST", f"{KB}/sources/src_1/preview-split")])
    assert _bodies(seen, "POST") == [
        {
            "itemId": "itm_1",
            "aiCleaning": False,
            "cleaning": {"furniture": True},
            "ingest": {"strategies": ["fixed"]},
        }
    ]
    said = capsys.readouterr().out
    assert "now 7 chunks of 40 tokens on average, with these settings 3 of 90" in said, said
    assert "#1 [p2 9 tokens, new] A lease runs for a year." in said and "4, 1 only with these settings" in said, said
    assert "and 2 more" in said and "[boilerplate line] Back to top" in said and "faq" in said, said
    assert "AI cleaning found nothing to leave out." in said, said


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


# Sync


def test_kb_sync_full_of_a_base_is_refused_and_syncs_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The service syncs a whole base for what changed only; a full read is asked of one source.
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok([])))

    code = _run("sync", "kb_1", "--full")

    assert code != 0 and seen == [], f"exit {code}; asked {[r.url.path for r in seen]}"
    assert "--full" in capsys.readouterr().err


@pytest.mark.parametrize(
    "words",
    [("sync", "src_1", "--wait"), ("sync", "kb_1", "--wait"), ("source", "retry-failed", "src_1", "--wait")],
    ids=["a source", "a base", "a retry"],
)
def test_kb_sync_that_failed_exits_non_zero_and_says_why(
    words: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queued = {"id": "run_1", "sourceId": "src_1", "status": "queued", "counts": {}, "errors": []}
    ended = {
        **queued,
        "status": "failed",
        "counts": {"added": 2, "failed": 1},
        "errors": [{"phase": "list", "errorClass": "unreachable", "message": "The clinic's site did not answer."}],
    }

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/sync-runs/run_1"):
            return _ok(ended)
        return _ok([queued] if r.url.path.endswith("/refresh") else queued, 202)

    _use(monkeypatch, _client([], answer))
    monkeypatch.setattr("ops_ai._cli.kb.time.sleep", lambda _s: None)

    code = _run(*words, "--json")

    out, err = capsys.readouterr()
    assert code != 0, "a failed sync exited 0"
    missing = [w for w in ("src_1", "failed", "added 2", "The clinic's site did not answer.") if w not in err]
    assert missing == [], f"the error line leaves out {missing}: {err!r}"
    printed = json.loads(out)
    assert (printed[0] if isinstance(printed, list) else printed) == ended, "stdout is the run, as before"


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


def _refusal(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"success": False, "error": {"code": code, "message": message}})


def test_a_folder_add_sends_the_rest_and_names_each_file_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Files refuses one file, the base refuses another as not scanned yet, and a third has a path longer than a
    # document's name may be. What an operating system or a package manager leaves in a folder is no document.
    depot = tmp_path / "depot"
    deep = depot / ("a" * 200) / ("b" * 200)
    deep.mkdir(parents=True)
    (deep / "gates.md").write_text("Gate 3 is shut on Sundays.")
    for name in ("fees.md", "hours.md", "logo.bin", "waiting.md", "Thumbs.db", "~$fees.docx"):
        (depot / name).write_text(f"The text of {name}.")
    (depot / "node_modules" / "left-pad").mkdir(parents=True)
    (depot / "node_modules" / "left-pad" / "README.md").write_text("Pads a string.")
    service = _serve(monkeypatch)
    plain = service.answer

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/uploads") and json.loads(r.content)["name"] == "logo.bin":
            return _refusal(422, "unsupported_type", "Files takes no file of this type.")
        if r.url.path.endswith("/documents"):
            for file_id in json.loads(r.content)["fileIds"]:
                if service.tickets[file_id]["name"] == "waiting.md":
                    return _refusal(409, "file_not_ready", f"{file_id} is not scanned clean yet.")
        return plain(r)

    _use(monkeypatch, _client([], answer))
    code = _run("add-file", "kb_1", str(depot), "--json")

    out, err = capsys.readouterr()
    assert sorted(service.kept()) == ["depot/fees.md", "depot/hours.md"], f"the documents added; stderr: {err}"
    assert sorted(t["name"] for t in service.tickets.values()) == ["fees.md", "hours.md", "waiting.md"], "uploaded"
    for name in ("depot/logo.bin", "depot/waiting.md", "gates.md"):
        assert [line for line in err.splitlines() if name in line], f"nothing says {name} was not added: {err!r}"
    assert code == 3, "an add that left a file out is not a clean one"
    assert json.loads(out) == service.reply


def test_an_add_past_fifty_files_answers_every_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The route takes 50 files at a time, so 51 are two adds and two syncs. The first sync fails, the last does not.
    rota = tmp_path / "rota"
    rota.mkdir()
    for week in range(51):
        (rota / f"week-{week:02}.md").write_text(f"Week {week}: the Leeds clinic opens at 08:00.")
    service = _serve(monkeypatch)
    plain = service.answer

    def answer(r: httpx.Request) -> httpx.Response:
        done = plain(r)
        if not r.url.path.endswith("/documents"):
            return done
        nth = len(service.added)
        run = {"id": f"run_{nth}", "sourceId": "src_1", "status": "failed" if nth == 1 else "success"}
        return _ok({**service.reply, "run": run})

    _use(monkeypatch, _client([], answer))
    code = _run("add-file", "kb_1", str(rota), "--json")

    out, err = capsys.readouterr()
    reply = json.loads(out)
    assert [r["id"] for r in reply.get("runs", [])] == ["run_1", "run_2"], reply.get("runs")
    assert len(reply["files"]) == 51
    assert code == 4, "the first run failed"
    assert "51 of 51" in err, f"no line says how far the upload is: {err!r}"
