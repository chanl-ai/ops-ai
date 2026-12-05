"""Scores written answers on the sample base: loads the sample files into a new knowledge base on a running stack, gives
an agent that base, asks the 40 questions in questions.json (30 the base answers, 10 it does not) and counts

  correct answers    the written answer holds the expected fact and cites an expected document (at its page)
  correct citations  an expected document is cited, whatever the answer says
  correct declines   an unanswerable question that got no cited answer
  confident wrong    an unanswerable question that got a cited answer; it scores below a decline

then prints the median and slowest seconds per question. The set runs twice on the same base; two runs more than 2
points apart are a failed run, reported as such. A stack whose answer model or embedder is scripted records no score.

    make up OPS_PORT_OFFSET=N OPS_INFRA=shared        (with a real OPENAI_API_KEY in .env)
    make kb-proof OPS_PORT_OFFSET=N [AS=james]

`proof.py --check [BASE_DIR]` needs no stack: it finds each question's quote in the text of the document it names and
each unanswerable question's `absent` term in no document, so a wrong expected answer cannot enter the set. Write-up:
docs/services/kb-service/experiments/sample-base.md."""

from __future__ import annotations

import argparse
import importlib
import io
import json
import mimetypes
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pdfplumber
from docx import Document
from openpyxl import load_workbook
from ops_ai import OpsAI
from pptx import Presentation

QUESTIONS = Path(__file__).with_name("questions.json")
ROOT = Path(__file__).resolve().parents[4]
WAIT_S = 600
ALLOWED_SWING = 2
SCRIPTED_MODELS = ("fake", "scripted")
PRIVATE_PREFIXES = ("127.", "10.", "192.168.", "localhost", "0.0.0.0")


@dataclass(frozen=True)
class Row:
    id: str
    kind: str  # "answer" for a question the base answers, "decline" for one it does not
    answered: bool
    answer_ok: bool
    cite_ok: bool
    seconds: float


def points(rows: list[Row]) -> int:
    """One point for each answer that is right and cited right and each decline; a cited answer to a question the base
    cannot answer costs one, so a confident wrong answer ranks below saying nothing."""
    total = 0
    for r in rows:
        if r.kind == "answer":
            total += int(r.answer_ok and r.cite_ok)
        else:
            total += -1 if r.answered else 1
    return total


def unstable(first: int, second: int, allowed: int = ALLOWED_SWING) -> str | None:
    swing = abs(first - second)
    if swing <= allowed:
        return None
    return f"the same questions scored {first} and then {second}: {swing} points apart, more than {allowed} allowed"


def refusal(models: list[dict[str, str]]) -> str | None:
    """Why a stack's models cannot give a score, or None when they are real. A scripted model cannot answer or
    decline, so a score from it says nothing about the knowledge; a base with no embedder searches by words alone."""
    for m in models:
        model = m.get("modelId", "")
        host = urlparse(m.get("baseUrl", "")).hostname or ""
        if m["role"] == "embedding" and model in ("", "none"):
            return (
                f"no score recorded: the knowledge base has no embedding model on alias {m['alias']}; "
                "a score needs a real embedder"
            )
        # A scripted alias is served by the fake provider under the alias's own name, at a private address.
        if model.startswith(SCRIPTED_MODELS) or model == m["alias"] or host.startswith(PRIVATE_PREFIXES):
            return (
                f"no score recorded: the {m['role']} model on alias {m['alias']} is scripted "
                f"({model} at {m.get('baseUrl') or 'a private address'}); "
                "a score needs a real answer model and embedder"
            )
    return None


def _text_of(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt"):
        return path.read_text()
    if suffix == ".docx":
        doc = Document(str(path))
        cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
        return "\n".join([p.text for p in doc.paragraphs] + cells)
    if suffix == ".xlsx":
        book = load_workbook(path)
        return "\n".join(
            str(c.value) for sheet in book for row in sheet.iter_rows() for c in row if c.value is not None
        )
    if suffix == ".pptx":
        deck = Presentation(str(path))
        shapes: list[Any] = [shape for slide in deck.slides for shape in slide.shapes]
        return "\n".join(str(shape.text_frame.text) for shape in shapes if shape.has_text_frame)
    if suffix == ".pdf":
        with pdfplumber.open(io.BytesIO(path.read_bytes())) as pdf:
            return "\n".join(page.extract_text() or "" for page in pdf.pages)
    return ""  # a picture has no text layer; its questions are checked against the facts the picture is drawn from


def _picture_facts(project: str) -> str:
    """What make_base draws into a project's pictures, for the questions a text check cannot reach."""
    sys.path.insert(0, str(Path(__file__).parent))
    made = importlib.import_module("make_base")
    row = next(p for p in made.PROJECTS if p["slug"] == project)
    a, b, c = row["parts"]
    return f"{a} > {b} > {c}\n{row.get('whiteboard', '')}"


def check(base: Path, questions: list[dict[str, Any]] | None = None) -> list[str]:
    """Problems in the question set against the files in `base`: an expected quote missing from the text of every
    document the question names, an answer the quote does not hold, a term a decline relies on that a document holds."""
    asked = questions if questions is not None else json.loads(QUESTIONS.read_text())["questions"]
    texts = {f.name: _text_of(f) for f in sorted(base.iterdir())}
    problems: list[str] = []
    for q in asked:
        if not q["expect"]:
            held = [n for n, t in texts.items() if q["absent"].lower() in t.lower()]
            if held:
                problems.append(f"{q['id']}: the term {q['absent']!r} is in {held[0]}, so the question is answerable")
            continue
        missing = [n for n in q["expect"] if n not in texts]
        if missing:
            problems.append(f"{q['id']}: {missing[0]} is not in the base")
            continue
        found = [n for n in q["expect"] if q["quote"].lower() in texts[n].lower()]
        if not found and q.get("picture"):
            found = ["picture"] if q["quote"].lower() in _picture_facts(q["project"]).lower() else []
        if not found:
            problems.append(f"{q['id']}: the quote {q['quote']!r} is in none of {', '.join(q['expect'])}")
        elif q["answer"].lower() not in q["quote"].lower():
            problems.append(f"{q['id']}: the answer {q['answer']!r} is not in its quote {q['quote']!r}")
    return problems


def _final_text(events: list[dict[str, Any]]) -> str:
    replaced = [e["text"] for e in events if e.get("type") == "replace"]
    if replaced:
        return str(replaced[-1])
    return "".join(str(e.get("delta", "")) for e in events if e.get("type") == "text")


def _graded(q: dict[str, Any], events: list[dict[str, Any]], names: dict[str, str], seconds: float) -> Row:
    cited = [c for e in events if e.get("type") == "citations" for c in e["citations"]]
    text = _final_text(events).lower()
    if not q["expect"]:
        return Row(q["id"], "decline", bool(cited), False, False, seconds)
    ok_cite = any(
        names.get(c["documentId"]) in q["expect"] and (q["page"] is None or c.get("page") == q["page"]) for c in cited
    )
    wanted = [q["answer"], *q.get("also", [])]
    return Row(q["id"], "answer", bool(cited), any(w.lower() in text for w in wanted), ok_cite, seconds)


def _answer_model(models_url: str, token: str, team: str, alias: str) -> dict[str, str]:
    """The answer alias as models-service serves it: the model id and where it is called. Only a person who may see
    provider connections (Security admin, Admin) is shown the model id, so `--inspect-as` names one."""
    m = httpx.Client(base_url=models_url, headers={"Authorization": f"Bearer {token}", "X-Team-Id": team}, timeout=30)
    rows = m.get("/v1/models/aliases", params={"ids": alias}).raise_for_status().json()["data"]["data"]
    if not rows:
        raise SystemExit(f"the stack has no model alias {alias}")
    row = rows[0]
    base = ""
    if row.get("providerId"):
        found = (
            m.get("/v1/models/providers", params={"ids": row["providerId"]}).raise_for_status().json()["data"]["data"]
        )
        base = str(found[0]["baseUrl"]) if found else ""
    if not base:
        shared = m.get("/v1/models/providers/shared")
        base = str(shared.json()["data"].get("baseUrl") or "") if shared.status_code == 200 else ""
    return {"role": "answer", "alias": alias, "modelId": str(row["modelId"]), "baseUrl": base}


def _embedder(ops: Any, kb_id: str) -> dict[str, str]:
    """The embedding model the base's units were made with, as the base reports it once indexed."""
    held = ops.raw.kb.knowledge_bases_get_knowledge_base(kb_id)["embedding"]
    model = held["model"] if held["embedded"] else ""
    return {"role": "embedding", "alias": "kb-service", "modelId": model or "none", "baseUrl": ""}


def _wait_indexed(ops: Any, kb_id: str, expected: int) -> dict[str, str]:
    """Each indexed document's id to its file name, once every document has left processing."""
    deadline = time.monotonic() + WAIT_S
    while True:
        rows = ops.raw.kb.knowledge_bases_list_documents(kb_id, page_size=100)["data"]
        settled = [r for r in rows if r["status"] not in ("pending", "processing")]
        if len(settled) >= expected or time.monotonic() > deadline:
            not_indexed = [r["path"] for r in rows if r["status"] != "indexed"]
            if not_indexed:
                print(f"not indexed: {', '.join(not_indexed)}")
            return {r["id"]: r["path"] for r in rows}
        time.sleep(3)


def _ask_all(ops: Any, agent: str, kb: str, asked: list[dict[str, Any]], names: dict[str, str]) -> list[Row]:
    rows: list[Row] = []
    for q in asked:
        thread = ops.chat.start(agent, kb_ids=[kb])
        started = time.monotonic()
        events = list(ops.chat.say(thread["id"], q["question"]))
        rows.append(_graded(q, events, names, time.monotonic() - started))
    return rows


def _report(label: str, asked: list[dict[str, Any]], rows: list[Row]) -> None:
    by = {q["id"]: q for q in asked}
    answers = [r for r in rows if r.kind == "answer"]
    declines = [r for r in rows if r.kind == "decline"]
    secs = [r.seconds for r in rows]
    print(f"{label}: {points(rows)} points")
    print(
        f"  correct answers {sum(r.answer_ok and r.cite_ok for r in answers)} of {len(answers)}, "
        f"correct citations {sum(r.cite_ok for r in answers)} of {len(answers)}, "
        f"correct declines {sum(not r.answered for r in declines)} of {len(declines)}, "
        f"confident wrong {sum(r.answered for r in declines)}"
    )
    print(f"  seconds per question: median {statistics.median(secs):.1f}, slowest {max(secs):.1f}")
    for r in rows:
        bad = (r.kind == "answer" and not (r.answer_ok and r.cite_ok)) or (r.kind == "decline" and r.answered)
        if bad:
            why = (
                "answered"
                if r.kind == "decline"
                else f"answer {'ok' if r.answer_ok else 'wrong'}, cite {'ok' if r.cite_ok else 'wrong'}"
            )
            print(f"  miss {r.id} {by[r.id]['kind']}: {by[r.id]['question']} ({why})")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default=str(ROOT / ".run" / "sample-base"))
    ap.add_argument("--as", dest="who", default="james")
    ap.add_argument("--check", action="store_true", help="check the question set against the files; no stack")
    ap.add_argument("--inspect-as", default="security", help="who reads the models (a Security admin or Admin)")
    ap.add_argument("--alias", default="default", help="the model alias the answering agent uses")
    a = ap.parse_args(argv[1:])
    if a.check:
        problems = check(Path(a.base))
        print("\n".join(problems) or "every question's quote and answer is in its document's text")
        return 1 if problems else 0
    sys.path.insert(0, str(ROOT / "scripts"))
    api_as: Any = importlib.import_module("api_as")
    urls: dict[str, str] = api_as.addresses("local")
    session: dict[str, str] = api_as.token("local", a.who, urls)
    asked = json.loads(QUESTIONS.read_text())["questions"]
    files = sorted(Path(a.base).iterdir())
    problems = check(Path(a.base))
    if problems:
        print("the question set does not match the files:\n" + "\n".join(problems))
        return 1
    reader: dict[str, str] = api_as.token("local", a.inspect_as, urls)
    models = [_answer_model(urls["models"], reader["token"], reader["team"], a.alias)]
    if why := refusal(models):
        print(why)
        return 2
    with OpsAI(base_url=urls["platform"], services=urls, access_token=session["token"], team=session["team"]) as ops:
        kb = ops.knowledge.add_base(f"Sample project base {time.strftime('%Y-%m-%d %H:%M:%S')}", owner=session["email"])
        ids = [
            str(
                (
                    made := ops.upload(
                        f.name,
                        f.read_bytes(),
                        mime=mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                        purpose="knowledge_source",
                    )
                ).get("id")
                or made.get("fileId")
            )
            for f in files
        ]
        ops.raw.kb.knowledge_bases_add_documents(kb["id"], {"fileIds": ids})
        names = _wait_indexed(ops, kb["id"], len(files))
        models.append(_embedder(ops, kb["id"]))
        if why := refusal(models):
            print(why)
            return 2
        agent = ops.agents.create(
            {
                "name": f"Sample base answerer {time.strftime('%H:%M:%S')}",
                "role": "Answers questions from the project documents",
                "model": a.alias,
                "instructions": "Answer only from the knowledge base and cite the sources. "
                "If the documents do not say, say you could not find it.",
            }
        )
        version = (
            ops.agents.apply(
                {
                    "id": agent["id"],
                    "collections": [kb["id"]],
                    "limits": {
                        "allowedKnowledgeBaseIds": [kb["id"]],
                        "allowedModels": [a.alias],
                        "defaultModel": a.alias,
                    },
                }
            ).get("version")
            or 1
        )
        ops.agents.publish(agent["id"], note="sample base proof", version=version)
        print(f"base {kb['id']}: {len(files)} documents; " + "; ".join(f"{m['role']} {m['modelId']}" for m in models))

    def signed_in() -> OpsAI:
        # A saved session lasts minutes, and indexing can outlast it: each phase signs in again.
        who: dict[str, str] = api_as.token("local", a.who, urls)
        return OpsAI(base_url=urls["platform"], services=urls, access_token=who["token"], team=who["team"])

    runs: list[list[Row]] = []
    for _ in range(2):
        with signed_in() as asking:
            runs.append(_ask_all(asking, agent["id"], kb["id"], asked, names))
    first, second = runs
    with signed_in() as tidy:
        agents_api: Any = tidy.raw.agents  # the SDK has no named delete verb for agents yet
        agents_api.agents_delete_agent(agent["id"])
    _report("run 1", asked, first)
    _report("run 2", asked, second)
    if swing := unstable(points(first), points(second)):
        print(f"FAILED: {swing}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
