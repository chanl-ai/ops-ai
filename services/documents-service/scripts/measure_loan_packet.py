"""Measures document extraction on the generated faxed loan packet through the public API of a running stack, and
prints accuracy per document type and per field (`make docs-accuracy`).

    uv run python services/documents-service/scripts/measure_loan_packet.py [--as admin] [--out FILE] [--small]
        [--allow-fake] [--packet DIR]

It draws the packet (`make_loan_packet.py`), uploads it to files-service as the signed-in person
(the Security admin reads which model is in use), asks
documents-service for its reading (OCR, in the background) and waits for it, then runs one extraction per document
type over the whole file, as the product reads a packet today: there is no split, so the ground truth's page ranges
are never sent. Each expected field is scored as one of:

    correct  the value matches (the service's own comparison, `document_types.matches`) and its cited page, when it
             names one, lies inside that document's pages
    wrong    a value that does not match, or a matching value cited from a page outside the document
    missing  no value, though the field's page was read
    unread   the field's page never reached the model: OCR read nothing there, the read stopped before it
             (`readPages`, `partial`), or the extraction failed

A field whose page was not read is never correct, whatever the model answered. A type read as several records (six
bank statements, two pay stubs) has its records paired with the expected documents by most fields in common.

The result is written as JSON (default `.logs/docs-accuracy/<time>.json`, and `latest.json` beside it) so a later
change compares against it. The extraction model is checked first: unless the stack's `extract` alias (or `default`,
which it falls back to) is shown to call a real provider, the output says "fake model" and the script exits 3, since
a scripted model's answers measure nothing; `--allow-fake` still runs it, for the pipeline only."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STATUSES = ("correct", "wrong", "missing", "unread")
EXTRACT_ALIAS = "extract"
Json = dict[str, Any]
Matches = Callable[[Any, Any, Any], bool]
LOOPBACK = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal"}


def _obj(value: object) -> Json:
    """A JSON object from an answer, or an empty one when it is anything else."""
    return cast(Json, value) if isinstance(value, dict) else {}


def _items(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ── scoring (no network) ──


def page_read(reading: Json, extraction: Json, page: int) -> bool:
    """Whether a page's words reached the model: OCR read text there and the read did not stop before it."""
    if extraction.get("status") != "done":
        return False
    sent = extraction.get("readPages")
    if isinstance(sent, int) and page > sent:
        return False
    found = next((p for p in map(_obj, _items(reading.get("pages"))) if p.get("number") == page), None)
    if found is None or found.get("unreadReason"):
        return False
    return bool(str(found.get("text") or "").strip())


def _records(extraction: Json) -> list[Json]:
    """Each record's fields ({key: {value, citation}}): one for a single read, several for `many`."""
    if extraction.get("status") != "done":
        return []
    if isinstance(extraction.get("records"), list):
        return [_obj(_obj(r).get("fields")) for r in _items(extraction["records"])]
    return [_obj(extraction.get("fields"))]


def _cited_page(got: Json) -> int | None:
    page = _obj(got.get("citation")).get("page")
    if isinstance(page, int):
        return page
    boxes = _items(got.get("boxes"))
    first = _obj(boxes[0]) if boxes else {}
    found = first.get("page")
    return found if isinstance(found, int) else None


def score_field(
    definition: dict[str, Any],
    want: dict[str, Any],
    doc_pages: tuple[int, int],
    got: dict[str, Any] | None,
    *,
    read: bool,
    matches: Matches,
) -> dict[str, Any]:
    """One expected field's status, with what was expected and what came back."""
    value = (got or {}).get("value")
    cited = _cited_page(got or {})
    row = {"field": want["field"], "page": want["page"], "expected": want["value"], "got": value, "citedPage": cited}
    if not read:
        return {**row, "status": "unread"}
    if value is None or value == "":
        return {**row, "status": "missing"}
    if not matches(definition, want["value"], value):
        return {**row, "status": "wrong"}
    first, last = doc_pages
    if cited is not None and not first <= cited <= last:
        return {**row, "status": "wrong", "why": "cited a page outside the document"}
    return {**row, "status": "correct"}


def _pair(docs: list[Json], records: list[Json], fields: dict[str, Json], matches: Matches) -> dict[str, Json | None]:
    """Each expected document's record: the pairs with most matching fields first, each record used once."""
    scored: list[tuple[int, str, int]] = []
    for d in docs:
        for i, rec in enumerate(records):
            hits = 0
            for f in d["fields"]:
                got = _obj(rec.get(f["field"])).get("value")
                if f["field"] in fields and got not in (None, "") and matches(fields[f["field"]], f["value"], got):
                    hits += 1
            scored.append((-hits, str(d["id"]), i))
    paired: dict[str, Json | None] = {str(d["id"]): None for d in docs}
    used: set[int] = set()
    for _, doc_id, i in sorted(scored):
        if paired[doc_id] is None and i not in used:
            paired[doc_id] = records[i]
            used.add(i)
    return paired


def score(
    truth: dict[str, Any],
    reading: dict[str, Any],
    extractions: dict[str, dict[str, Any]],
    definitions: dict[str, list[dict[str, Any]]],
    matches: Matches,
) -> dict[str, Any]:
    """Every expected field scored, with counts per document type, per field and in total."""
    rows: list[dict[str, Any]] = []
    for kind in truth["types"]:
        docs = [d for d in truth["documents"] if d["type"] == kind]
        extraction = extractions.get(kind) or {"status": "not run"}
        fields = {f["key"]: f for f in definitions.get(kind) or []}
        paired = _pair(docs, _records(extraction), fields, matches)
        for d in docs:
            record = paired[d["id"]] or {}
            for want in d["fields"]:
                definition = fields.get(want["field"], {"key": want["field"], "type": "text"})
                read = page_read(reading, extraction, want["page"])
                row = score_field(
                    definition, want, tuple(d["pages"]), record.get(want["field"]), read=read, matches=matches
                )
                rows.append({"type": kind, "document": d["id"], **row})

    def tally(selected: list[dict[str, Any]]) -> dict[str, Any]:
        counts = {s: sum(1 for r in selected if r["status"] == s) for s in STATUSES}
        total = len(selected)
        return {**counts, "total": total, "accuracy": round(counts["correct"] / total, 4) if total else 0.0}

    by_type = {k: tally([r for r in rows if r["type"] == k]) for k in truth["types"]}
    keys = sorted({(r["type"], r["field"]) for r in rows})
    by_field = {f"{t}.{f}": tally([r for r in rows if (r["type"], r["field"]) == (t, f)]) for t, f in keys}
    faint = set(truth["fax"]["faint"])
    return {
        "total": tally(rows),
        "byType": by_type,
        "byField": by_field,
        "onFaintPages": tally([r for r in rows if r["page"] in faint]),
        "fields": rows,
        "extractions": {
            k: {key: e.get(key) for key in ("id", "status", "outcome", "readPages", "partial", "error", "reason")}
            for k, e in extractions.items()
        },
    }


def report(result: dict[str, Any]) -> str:
    """The printed summary: the model line, totals, each type, each field, then what was not correct."""
    t = result["total"]
    lines = [
        f"model: {result['model']['line']}",
        f"packet: {result['packet']['pages']} pages, seed {result['packet']['seed']}, develop {result['commit']}",
        f"total: {t['correct']}/{t['total']} correct ({t['accuracy']:.1%}); wrong {t['wrong']}, "
        f"missing {t['missing']}, unread {t['unread']}",
        "",
        "by document type:",
    ]
    for kind, c in result["byType"].items():
        lines.append(f"  {kind:<20} {c['correct']:>3}/{c['total']:<3} {c['accuracy']:>6.1%}  "
                     f"wrong {c['wrong']} missing {c['missing']} unread {c['unread']}")  # fmt: skip
    lines += ["", "by field:"]
    for key, c in result["byField"].items():
        lines.append(f"  {key:<42} {c['correct']:>2}/{c['total']:<2} {c['accuracy']:>6.1%}")
    for status in ("wrong", "missing", "unread"):
        hits = [r for r in result["fields"] if r["status"] == status]
        if hits:
            lines += ["", f"{status} ({len(hits)}):"]
            for r in hits:
                got = f" got {r['got']!r}" if status == "wrong" else ""
                why = f" ({r['why']})" if r.get("why") else ""
                lines.append(f"  {r['document']}.{r['field']} p{r['page']}: want {r['expected']!r}{got}{why}")
    return "\n".join(lines)


# ── the model in use ──


def _rows(r: httpx.Response) -> list[Json]:
    return [_obj(x) for x in _items(_obj(_obj(r.json()).get("data")).get("data"))] if r.status_code == 200 else []


def _catalogued(models: httpx.Client) -> set[str]:
    """The provider types the models service catalogues; none when it cannot be read, so the check stays closed."""
    r = models.get("/v1/models/provider-types")
    # The route answers a plain list under data, not a page.
    types = _items(_obj(r.json()).get("data")) if r.status_code == 200 else []
    return {str(_obj(t).get("id")) for t in types if _obj(t).get("catalogued") is True}


def model_in_use(models: httpx.Client) -> dict[str, Any]:
    """Which model the extract alias serves, and whether it is shown to be a real provider. Fails closed: anything
    not proven real (a loopback base URL, a model named after its alias as the fake's rules are, a connection this
    person cannot see) counts as fake."""
    alias, rows = EXTRACT_ALIAS, list[Json]()
    for alias in (EXTRACT_ALIAS, "default"):
        rows = _rows(models.get("/v1/models/aliases", params={"ids": alias}))
        if rows:
            break
    if not rows:
        return {"fake": True, "line": "fake model (no extract or default alias found)"}
    a = rows[0]
    base: object = None
    kind: object = None
    if a.get("providerId"):
        found = _rows(models.get("/v1/models/providers", params={"ids": str(a["providerId"])}))
        base, kind = (found[0].get("baseUrl"), found[0].get("type")) if found else (None, None)
    if base is None and kind is None and a.get("shared"):
        s = models.get("/v1/models/providers/shared")
        base = _obj(_obj(s.json()).get("data")).get("baseUrl") if s.status_code == 200 else None
    model = a.get("modelId")
    host = urlparse(base).hostname if isinstance(base, str) else None
    if host is None and isinstance(kind, str) and kind in _catalogued(models):
        # A catalogued provider's own connection (OpenAI, Anthropic, ...) has no base URL: it calls that provider.
        host = kind
    real = bool(host) and host not in LOOPBACK and model not in (alias, EXTRACT_ALIAS, "default", "fake")
    where = f"{model} on {host or 'an unseen connection'} (alias {alias} v{a.get('version')})"
    return {
        "fake": not real,
        "alias": alias,
        "modelId": model,
        "host": host,
        "line": f"real model {where}" if real else f"fake model: {where} is not shown to call a real provider",
    }


# ── the stack ──


def _data(r: httpx.Response) -> Any:
    if r.status_code >= 300:
        raise SystemExit(f"docs-accuracy: {r.request.method} {r.request.url.path} answered {r.status_code}: "
                         f"{r.text[:300]}")  # fmt: skip
    return r.json()["data"]


def _wait(get: Callable[[], dict[str, Any]], done: tuple[str, ...], timeout: float, what: str) -> dict[str, Any]:
    end = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < end:
        last = get()
        if last.get("status") in done:
            return last
        time.sleep(5)
    print(f"docs-accuracy: {what} still {last.get('status')} after {timeout:.0f}s; scored as not read")
    return last


def upload(files: httpx.Client, name: str, body: bytes) -> str:
    meta = {"name": name, "size": len(body), "mime": "application/pdf", "purpose": "case_attachment"}
    ticket = _data(files.post("/v1/files/uploads", json=meta))
    files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body).raise_for_status()
    return str(_data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])


def definitions_for(truth: dict[str, Any], documents: httpx.Client) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, spec in truth["types"].items():
        if spec.get("fieldsFrom"):
            r = documents.get(f"/v1/document-types/{spec['fieldsFrom']}")
            if r.status_code == 404:
                raise SystemExit(
                    f"docs-accuracy: document type {spec['fieldsFrom']} is not on this stack; "
                    "start it with sample data "
                    "(make up, SAMPLE left on) or run services/documents-service/scripts/seed_document_types.py"
                )
            found = _obj(_data(r))
            versions = [_obj(v) for v in _items(found.get("versions"))]
            latest = [v for v in versions if v.get("version") == found.get("latestVersion")]
            fields = [_obj(f) for f in _items(latest[0].get("fields"))] if latest else []
            if not fields:
                raise SystemExit(
                    f"docs-accuracy: document type {spec['fieldsFrom']} has no fields in its latest version"
                )
            out[kind] = fields
        else:
            out[kind] = list(spec["fields"])
    return out


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--as", dest="role", default="admin")
    p.add_argument("--model-as", dest="model_role", default="security", help="who reads the model connections")
    p.add_argument("--out", type=Path)
    p.add_argument("--small", action="store_true", help="the one-page-per-document packet, for a quick pipeline run")
    p.add_argument("--allow-fake", action="store_true", help="run on a scripted model anyway (exit 0, marked fake)")
    p.add_argument("--timeout", type=float, default=3600, help="seconds to wait for the reading and each read")
    a = p.parse_args(argv)

    packet_mod = _module(HERE / "make_loan_packet.py", "make_loan_packet")
    api = _module(ROOT / "scripts" / "api_as.py", "api_as")
    sys.path.insert(0, str(HERE.parent / "src"))
    from ops_documents.document_types import dated, matches  # noqa: PLC0415

    urls = api.addresses("local")
    session = api.token("local", a.role, urls)
    headers = {"Authorization": f"Bearer {session['token']}"}
    if session.get("team"):
        headers["X-Team-Id"] = session["team"]
    # Model connections are read in the Security team, so the check signs in as its admin (--model-as).
    watcher = api.token("local", a.model_role, urls)
    model_headers = {"Authorization": f"Bearer {watcher['token']}", "X-Team-Id": str(watcher.get("team") or "")}
    with httpx.Client(base_url=urls["models"], headers=model_headers, timeout=30) as models:
        model = model_in_use(models)
    print(f"model: {model['line']}")
    if model["fake"] and not a.allow_fake:
        print("docs-accuracy: stopped before any read; a fake model's answers measure nothing (--allow-fake runs it)")
        return 3

    packet = packet_mod.build(small=a.small)
    truth = packet.truth
    pdf = packet_mod.fax(packet.pdf, truth)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with (
        httpx.Client(base_url=urls["files"], headers=headers, timeout=300) as files,
        httpx.Client(base_url=urls["documents"], headers=headers, timeout=600) as documents,
    ):
        definitions = definitions_for(truth, documents)
        file_id = upload(files, f"loan-packet-{stamp}.pdf", pdf)
        print(f"uploaded: {file_id}, {len(pdf) / 1e6:.1f} MB, {truth['pages']} pages")
        _data(documents.post("/v1/documents/readings", json={"fileId": file_id, "ocr": "auto"}))
        started = time.monotonic()
        reading = _wait(
            lambda: _data(documents.get(f"/v1/documents/readings/{file_id}")),
            ("done", "failed"),
            a.timeout,
            "the reading",
        )
        print(f"reading: {reading.get('status')} in {time.monotonic() - started:.0f}s {reading.get('error') or ''}")
        extractions: dict[str, dict[str, Any]] = {}
        for kind, spec in truth["types"].items():
            body = {"fileId": file_id, "ocr": True, "many": spec["many"], "fields": definitions[kind]}
            started = time.monotonic()
            r = documents.post("/v1/documents/extractions", json=body)
            if r.status_code >= 300:
                extractions[kind] = {"status": "failed", "error": {"code": str(r.status_code), "message": r.text[:300]}}
            else:
                first = r.json()["data"]
                extractions[kind] = _wait(
                    lambda i=first["id"]: _data(documents.get(f"/v1/documents/extractions/{i}")),
                    ("done", "failed", "unreadable"),
                    a.timeout,
                    f"the {kind} read",
                ) if first.get("status") not in ("done", "failed", "unreadable") else first  # fmt: skip
            e = extractions[kind]
            print(
                f"read {kind}: {e.get('status')} in {time.monotonic() - started:.0f}s, readPages {e.get('readPages')}"
                + (f", {e['error']}" if e.get("error") else "")
            )
        if all(e.get("status") == "failed" for e in extractions.values()):
            # Every read refused (no provider key, no alias, a 4xx): the numbers would measure the stack, not the model.
            print("docs-accuracy: every extraction failed, so no accuracy was measured")
            return 4

    dated_defs = {k: dated(v, None) for k, v in definitions.items()}
    result = score(truth, reading, extractions, dated_defs, matches)
    commit = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    )
    result |= {
        "measuredAt": stamp,
        "commit": commit.stdout.strip() or "unknown",
        "model": model,
        "packet": {"seed": truth["seed"], "pages": truth["pages"], "small": truth["small"], "fileId": file_id},
        "readingStatus": reading.get("status"),
    }
    out = a.out or ROOT / ".logs" / "docs-accuracy" / f"{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n")
    (out.parent / "latest.json").write_text(out.read_text())
    print(report(result))
    print(f"\nresult: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
