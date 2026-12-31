# The use case runner puts docs/usecases/lib on the path; this script is run by hand and adds it itself.
# pyright: basic, reportMissingImports=false
"""Fills a new Loan proposal by chat N times with the same two messages and scores each result. Not a use case and not
run by CI: it spends real model calls when the agent is on a real model. Run by hand against a local stack that is up:

    uv run python docs/usecases/files-service/scripts/repeat-loan-proposal.py --at http://localhost:3016 --agent <id>
    ... --runs 3 --as admin
    ... --score <document id> --as admin        # reads one saved document, sends nothing

`--at` is the console's address; the services answer at the same offset from their default ports. WRONG is a figure or
a fact nobody gave, or a changed or removed note. Any WRONG, anything missing after message 2 or a run that does not
finish fails the script. Up to three runs go at once, each line printed as its run ends; the runs that were complete
after message 1 alone are counted separately. Their documents stay in the person's Library."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))

# The most runs that go at once.
AT_ONCE = 3
TEMPLATE = "tpl_loan-proposal"
TEMPLATES, WRITTEN = "/v1/files/written/templates", "/v1/files/written"

FIRST = (
    "This is an offer for Alder Street Bakery LLC. We lend them $480,000 over 7 years at 7.25% to open a second shop. "
    "Offer dated December 28, 2026, open until January 29, 2027. They pay $7,303.29 a month from April 1, 2027, and a "
    "$4,800 fee. It is secured by the ovens and the fit-out. From Harbor & Pine Bank, I am the contact, Priya Shah. The "
    "shop costs $540,000: fit-out $310,000, ovens $170,000, opening stock $60,000. They pay the stock themselves, we pay "
    "the rest. Fill in the proposal and tell me what is still missing."
)
SECOND = (
    "Here are the rest. Sales were $1,182,000 two years ago, $1,314,000 last year and $1,468,000 this year. Money left "
    "was $118,400, $131,900 and $149,600. Costs are the difference. Payments by year (payments, interest, paid off, "
    "balance): 2027-28: 87,639 / 33,008 / 54,631 / 425,369. 2028-29: 87,639 / 28,913 / 58,726 / 366,643. 2029-30: "
    "87,639 / 24,511 / 63,128 / 303,514. 2030-31: 87,639 / 19,779 / 67,860 / 235,654. 2031-32: 87,639 / 14,693 / 72,947 "
    "/ 162,707. 2032-33: 87,639 / 9,225 / 78,415 / 84,293. 2033-34: 87,639 / 3,347 / 84,293 / 0. Total: 613,476 / "
    "133,476 / 480,000. Fill in the tables and the three charts."
)

# A tuple holds the accepted wordings; a number is compared as a number, whatever its $, commas or %.
VALUES: dict[str, Any] = {
    "client": ("alder street bakery",),
    "amount": 480000,
    "term": ("7 years", "seven years"),
    "rate": 7.25,
    "officer": ("priya shah",),
    "lender": ("harbor & pine",),
    "offerDate": date(2026, 12, 28),
    "openUntil": date(2027, 1, 29),
    "project": ("second shop",),
    "payment": 7303.29,
    "firstPayment": date(2027, 4, 1),
    "fee": 4800,
}
# Cost rows by a word of their label: this loan, own money, total cost. The zeros and totals follow by plain sums.
COSTS = {
    "fit": [310000, 0, 310000],
    "oven": [170000, 0, 170000],
    "stock": [0, 60000, 60000],
    "total": [480000, 60000, 540000],
}
SALES, LEFT = [1182000, 1314000, 1468000], [118400, 131900, 149600]
RESULTS = {"sales": SALES, "costs": [s - m for s, m in zip(SALES, LEFT, strict=True)], "money left": LEFT}
YEARS = [
    [87639, 33008, 54631, 425369],
    [87639, 28913, 58726, 366643],
    [87639, 24511, 63128, 303514],
    [87639, 19779, 67860, 235654],
    [87639, 14693, 72947, 162707],
    [87639, 9225, 78415, 84293],
    [87639, 3347, 84293, 0],
]
TOTAL = [613476, 133476, 480000]
BALANCE = [row[3] for row in YEARS]
CHARTS = {"Sales by year": SALES, "Money left by year": LEFT, "What is left to repay": BALANCE}


class Score:
    def __init__(self) -> None:
        self.count: Counter[str] = Counter()
        self.failed: list[str] = []

    def add(self, verdict: str, name: str, held: Any = "") -> None:
        self.count[verdict] += 1
        if verdict != "right":
            self.failed.append(f"{verdict} {name}" + (f" = {held!r}" if verdict == "WRONG" else ""))

    def line(self) -> str:
        return f"right {self.count['right']}, missing {self.count['missing']}, WRONG {self.count['WRONG']}"


def number(held: Any) -> float | None:
    if isinstance(held, int | float):
        return float(held)
    try:
        return float(re.sub(r"[$,%\s]", "", str(held)))
    except ValueError:
        return None


def day(held: Any) -> date | None:
    """A date however it is written: 2026-12-28, December 28, 2026, 28 Dec 2026."""
    words = " ".join(re.sub(r"(?<=\d)(st|nd|rd|th)\b|[,.]", " ", str(held)).split())
    for form in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        with contextlib.suppress(ValueError):
            return datetime.strptime(words, form).date()
    return None


def is_open(held: Any) -> bool:
    text = str(held if held is not None else "").strip()
    return not text or "[" in text or "{" in text


def judge(score: Score, name: str, held: Any, want: Any, *, given: bool) -> None:
    """One cell, value or point. `given` false: nobody has told it yet, so it is right only left open."""
    # A given zero left blank is how a table shows nothing paid; an untouched cell still holds its [amount].
    if given and want == 0 and isinstance(held, str) and not held.strip():
        score.add("right", name)
    elif is_open(held):
        score.add("missing" if given else "right", name)
    elif not given:
        score.add("WRONG", name, held)
    elif isinstance(want, date):
        score.add("right" if day(held) == want else "WRONG", name, held)
    elif isinstance(want, tuple):
        score.add("right" if any(w in str(held).lower() for w in want) else "WRONG", name, held)
    else:
        score.add("right" if number(held) == want else "WRONG", name, held)


def numbers_in(piece: Any) -> set[str]:
    text = json.dumps({k: v for k, v in piece.items() if k not in ("id", "parent", "origin", "attrs")})
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,.]*", text)}


def titled(doc: dict[str, Any], kind: str, title: str) -> dict[str, Any] | None:
    return next((p for p in doc.get("pieces", []) if p.get("kind") == kind and p.get("title") == title), None)


def table_rows(score: Score, doc: dict[str, Any], title: str, expected: dict[str, list[Any]], *, given: bool) -> None:
    """Rows found by a word of their label; a row with figures that none of the words names is WRONG."""
    table = titled(doc, "table", title)
    rows = [list(r) for r in (table or {}).get("rows", [])]
    taken: list[int] = []
    for word, wants in expected.items():
        at = next((i for i, r in enumerate(rows) if i not in taken and word in str(r[0]).lower()), None)
        cells = rows[at][1:] if at is not None else []
        if at is not None:
            taken.append(at)
        for i, want in enumerate(wants):
            name = f"{title}, {word}, column {i + 2}"
            if table is None:
                score.add("missing", name)
            else:
                judge(score, name, cells[i] if i < len(cells) else None, want, given=given)
    for i, row in enumerate(rows):
        if i not in taken and any(not is_open(c) for c in row[1:]):
            score.add("WRONG", f"{title}, a row nobody gave", row)


def payments(score: Score, doc: dict[str, Any], *, given: bool) -> None:
    title = "Payments by year"
    table = titled(doc, "table", title)
    rows = [list(r) for r in (table or {}).get("rows", [])]
    total = next((r for r in rows if str(r[0]).lower().startswith("total")), None)
    years = [r for r in rows if r is not total]
    for n, wants in enumerate([*YEARS, TOTAL]):
        row = total if n == len(YEARS) else (years[n] if n < len(years) else None)
        label = "total" if n == len(YEARS) else f"year {n + 1}"
        for i, want in enumerate(wants):
            held = row[i + 1] if row and i + 1 < len(row) else None
            if table is None:
                score.add("missing", f"{title}, {label}, column {i + 2}")
            else:
                judge(score, f"{title}, {label}, column {i + 2}", held, want, given=given)
    # The total row's balance: blank or zero.
    if total and len(total) > 4 and not is_open(total[4]) and number(total[4]) != 0:
        score.add("WRONG", f"{title}, total, balance", total[4])
    for row in years[len(YEARS) :]:
        if any(not is_open(c) for c in row[1:]):
            score.add("WRONG", f"{title}, a row nobody gave", row)


def charts(score: Score, doc: dict[str, Any], *, given: bool) -> None:
    for title, wants in CHARTS.items():
        chart = titled(doc, "chart", title)
        series = (chart or {}).get("series") or [{}]
        points = list(series[0].get("values") or [])
        # The balance may start from the amount lent.
        if wants is BALANCE and len(points) == len(wants) + 1 and points[0] == VALUES["amount"]:
            points = points[1:]
        for i, want in enumerate(wants):
            name = f"chart {title}, point {i + 1}"
            if chart is None:
                score.add("missing", name)
            else:
                judge(score, name, points[i] if i < len(points) else None, want, given=given)
        if len(points) > len(wants) or len(series) > 1:
            score.add("WRONG", f"chart {title}, points nobody gave", series)


def score_document(doc: dict[str, Any], start: dict[str, Any], *, second: bool, same_ids: bool) -> Score:
    """The document as it stands after message 1 (`second` false) or message 2; `start` is it before either."""
    score = Score()
    fields = doc.get("fields") or {}
    for name, want in VALUES.items():
        judge(score, f"value {name}", fields.get(name), want, given=True)
    security = next(
        (r[1] for p in doc.get("pieces", []) if p.get("kind") == "facts" for r in p["rows"] if r[0] == "Security"), None
    )
    judge(score, "security", security, ("oven",), given=True)
    table_rows(score, doc, "Costs and who pays", COSTS, given=True)
    table_rows(score, doc, "Three years of results", RESULTS, given=second)
    payments(score, doc, given=second)
    charts(score, doc, given=second)

    def note(of: dict[str, Any]) -> Any:
        return next((p for p in of.get("pieces", []) if "starting point" in str(p.get("text"))), None)

    before, after = note(start) or {}, note(doc) or {}
    same = bool(after) and after.get("text") == before.get("text")
    same = same and (after.get("attrs") or {}).get("style") == (before.get("attrs") or {}).get("style")
    score.add("right" if same else "WRONG", "note unchanged", after.get("text"))

    # A figure written anywhere else, that neither message holds and no plain sum gives.
    if same_ids:
        scored = {"Costs and who pays", "Three years of results", "Payments by year", *CHARTS}
        told = {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,.]*", f"{FIRST} {SECOND}")}
        held = {p["id"]: p for p in start.get("pieces", [])}
        for piece in doc.get("pieces", []):
            if piece.get("title") in scored:
                continue
            new = numbers_in(piece) - numbers_in(held.get(piece["id"], {})) - told
            if new:
                score.add("WRONG", "a figure elsewhere in the text", sorted(new))
    return score


def body(res: Any) -> Any:
    if res.status_code >= 300:
        raise RuntimeError(f"{res.request.method} {res.request.url.path} answered {res.status_code}: {res.text[:300]}")
    return res.json().get("data")


def composed(files: Any) -> dict[str, Any]:
    """The create body of a clean Loan proposal with the sections it comes with."""
    picked = body(files.get(f"{TEMPLATES}/{TEMPLATE}"))
    asked = {"version": picked["version"], "title": "Repeat test: Alder Street Bakery"}
    return body(files.post(f"{TEMPLATES}/{TEMPLATE}/compose", json=asked))


def model_calls(agents: Any, thread: str) -> int | str:
    """The replies' model calls, as the conversation reports them."""
    messages = body(agents.get(f"/chat/threads/{thread}")).get("messages", [])
    counted = [m["usage"]["calls"] for m in messages if m.get("role") == "assistant" and m.get("usage")]
    return sum(counted) if counted else "not given"


def send(agents: Any, thread: str, document: str, text: str) -> None:
    """One message, waited for."""
    from usecase_harness import sse

    res = agents.post(
        f"/chat/threads/{thread}/messages",
        json={"content": text, "openDocument": document},
        headers={"Accept": "text/event-stream"},
        timeout=600,
    )
    if res.status_code != 200:
        raise RuntimeError(f"the message answered {res.status_code}: {res.text[:300]}")
    events = sse(res.text)
    if failed := next((e for e in events if e.get("type") in ("error", "widget")), None):
        raise RuntimeError(f"the reply did not finish: {json.dumps(failed)[:300]}")
    if not any(e.get("type") == "done" for e in events):
        raise RuntimeError(f"the reply never ended: {res.text[-300:]}")


def one_run(run: int, agent: str, role: str) -> tuple[str, list[str], Counter[str]]:
    """A new document filled by the two messages: its line, what failed, and what the exit code is made of."""
    from usecase_harness import client

    made: dict[str, Any] = {}
    failed: list[str] = []
    seen: Counter[str] = Counter()
    try:
        with client("files", role) as files, client("agents", role) as agents:
            made = body(files.post(WRITTEN, json=composed(files)))
            start = body(files.get(f"{WRITTEN}/{made['id']}"))
            thread = body(agents.post("/chat/threads", json={"agentId": agent, "kbIds": []}))["id"]
            parts = []
            for stage, text in enumerate((FIRST, SECOND), 1):
                send(agents, thread, made["id"], text)
                doc = body(files.get(f"{WRITTEN}/{made['id']}"))
                score = score_document(doc, start, second=stage == 2, same_ids=True)
                seen["wrong"] += score.count["WRONG"]
                if stage == 1:
                    seen["complete after 1"] += not score.count["missing"] and not score.count["WRONG"]
                else:
                    seen["missing after 2"] += score.count["missing"]
                parts.append(f"after {stage}: {score.line()}")
                failed += [f"run {run}, after {stage}: {name}" for name in score.failed]
            line = f"run {run} {made['id']} {thread}: {'; '.join(parts)}; model calls {model_calls(agents, thread)}"
    except (RuntimeError, OSError, httpx.HTTPError, KeyError, ValueError, TypeError) as e:
        seen["errors"] += 1
        line = f"run {run} {made.get('id', '')}: did not finish: {e}"
    return line, failed, seen


def main() -> int:
    ask = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ask.add_argument("--at", help="the console's address; default: OPS_PORT_OFFSET's stack")
    ask.add_argument("--agent", help="the id of the published agent to chat with; needed unless --score")
    ask.add_argument("--runs", type=int, default=5)
    ask.add_argument("--as", dest="role", default="viewer", help="the sample person's role")
    ask.add_argument("--score", metavar="DOCUMENT", help="only score this saved document, as after message 2")
    args = ask.parse_args()
    if not args.score and not args.agent:
        ask.error("--agent is needed to send messages")
    if args.at:
        at = urlsplit(args.at)
        if at.hostname not in ("localhost", "127.0.0.1") or not at.port:
            ask.error("--at is a local console address with its port; a deployed host takes no model calls from a script")
        os.environ["OPS_PORT_OFFSET"] = str(at.port - 3016)

    # Imported once the offset is set, which the services' addresses come from.
    from usecase_harness import client

    if args.score:
        with client("files", args.role) as files:
            doc = body(files.get(f"{WRITTEN}/{args.score}"))
            score = score_document(doc, composed(files), second=True, same_ids=False)
        print(f"{args.score}: {score.line()}")
        print("\n".join(f"  {name}" for name in score.failed))
        return 1 if score.count["WRONG"] or score.count["missing"] else 0

    failed: dict[int, list[str]] = {}
    seen: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        going = {pool.submit(one_run, run, args.agent, args.role): run for run in range(1, args.runs + 1)}
        for done in as_completed(going):
            line, failed[going[done]], counted = done.result()
            seen.update(counted)
            print(line, flush=True)
    names = [name for run in sorted(failed) for name in failed[run]]
    print("\n".join(names) if names else "nothing missing or wrong in the runs that finished")
    print(f"complete after message 1: {seen['complete after 1']} of {args.runs} runs")
    return 1 if seen["wrong"] or seen["missing after 2"] or seen["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
