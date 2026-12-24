# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-985 a knowledge owner tests a base and reads the answer it writes, api layer:
docs/usecases/kb-service/a-knowledge-base-writes-a-cited.md. The knowledge service on the target, whose models-service
answers from the passages it is sent (the demo fake OpenAI's knowledge rules on a box or staging)."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch, until

NO_ANSWER = "I could not find that in the payments handbook."
# The fee sits past the first 280 characters of its page, where the top passage's snippet ends.
LEAD = "Outgoing wires are sent through the bank's correspondent network and settle the same business day. " * 4
FACT = "An outgoing international wire costs 45 dollars."
# A long fee table: the row asked about sits in the middle, where a chunk boundary would cut it. The currencies repeat
# four times and each row's fee differs from every other row's, so the fee a passage holds names its row.
CURRENCIES = ["Canadian dollar", "Euro", "Pound sterling", "Yen", "Swiss franc", "Rand", "Peso", "Krona", "Dirham", "Won"]
NOTE = "paid from the correspondent account once the desk has released the payment and the bank has confirmed the rate"


def fee(i: int, n: int) -> str:
    return f"fee {20 + i + 10 * (n - 1)} dollars"


ROWS = [f"| {c} {n} | cut-off {9 + i}:00 | settles in {1 + i % 3} days | {fee(i, n)} | {NOTE} |" for n in range(1, 5) for i, c in enumerate(CURRENCIES)]
# The two rows asked about, which differ only by a number, and each one's own fee.
ASKED = {f"Swiss franc {n}": fee(CURRENCIES.index("Swiss franc"), n) for n in (1, 4)}
TABLE = "## Wire cut-offs\n\n| Currency | Cut-off | Settles | Fee | Note |\n|---|---|---|---|---|\n" + "\n".join(ROWS)


def holds_row(text: str, name: str) -> bool:
    """The passage is the row `name` whole, from its first cell to its last, with that row's fee and not the other asked row's."""
    other = next(n for n in ASKED if n != name)
    after_fee = text.split(ASKED[name], 1)[1] if ASKED[name] in text else ""
    return name in text and NOTE in after_fee and other not in text and ASKED[other] not in text


def ask(k: Any, kb_id: str, question: str) -> dict[str, Any]:
    return data(k.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question})) or {}


def first_passage(k: Any, kb_id: str, question: str) -> str:
    chunks = ask(k, kb_id, question).get("chunks", [])
    return chunks[0].get("text", "") if chunks else ""


def write_item(k: Any, source_id: str, **item: str) -> None:
    """Writes one item. While a rebuild holds the source the write answers 202 queued, so this waits for its run."""
    reply = k.post(f"/v1/sources/{source_id}/items", json=item)
    if reply.status_code != 202:
        data(reply)
        return
    run_id = data(reply)["run"]["id"]

    def ended() -> dict[str, Any] | None:
        run = data(k.get(f"/v1/sync-runs/{run_id}"))
        return run if run and run["status"] not in ("queued", "running") else None

    run = until(ended, 600)
    if not run or run["status"] != "success":
        raise RuntimeError(f"queued write of {item['name']}: run {run_id} is {run and run['status']}")


def left_behind(prefix: str) -> list[str]:
    """What the roles team still lists under the run's prefix once the sweep has run."""
    with client("kb", "builder") as k:
        found = []
        for path in ("/v1/knowledge-bases", "/v1/sources"):
            rows = (data(k.get(path, params={"search": prefix, "pageSize": 100})) or {}).get("data", [])
            found += [r["name"] for r in rows if r["name"].startswith(prefix)]
        return found


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("payments"), "owner": person("builder")}))
        # The base names a chat alias that answers from the passages; the install's default query alias may be scripted.
        data(
            k.patch(
                f"/v1/knowledge-bases/{base['id']}",
                json={"answer": {"noAnswerMessage": NO_ANSWER}, "retrieval": {"queryModel": "default"}},
            )
        )
        src = data(
            k.post("/v1/sources", json={"type": "text", "name": run.name("payment-pages"), "kbIds": [base["id"]]})
        )
        text = f"## International wires\n\n{LEAD}{FACT}"
        write_item(k, src["id"], name="wire-fees", title="Wire fees", text=text)

        cost = ask(k, base["id"], "what does an international wire cost")
        check(
            "1 the base writes the fee from past the snippet and cites the page it came from",
            FACT in cost.get("answer", "")
            and "[1]" in cost["answer"]
            and cost.get("shape") == "answer_with_citations"
            and cost["citations"][0]["title"] == "Wire fees"
            and "answerSkipped" not in cost,
            {key: cost.get(key) for key in ("answer", "shape", "synthesisMs", "answerSkipped")},
        )
        uncited = ask(k, base["id"], "who signs off an international wire")
        check(
            "2 an answer that cites no passage is withheld and the base's no-answer message is said",
            uncited.get("answer") == NO_ANSWER and uncited.get("shape") == "answer_with_citations",
            {key: uncited.get(key) for key in ("answer", "shape", "answerSkipped")},
        )
        data(k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"shape": "chunks"}}))
        pieces = ask(k, base["id"], "what does an international wire cost")
        check(
            "3 a base set to give back pieces writes no answer and returns the passages",
            pieces.get("shape") == "chunks" and pieces.get("synthesisMs") == 0 and pieces.get("chunks"),
            {key: pieces.get(key) for key in ("shape", "synthesisMs")},
        )
        # The source is set to one piece per row first: the install's default is the headings-only split. The table's
        # rows differ only by a number (Swiss franc 1 and Swiss franc 4), so unless each row is its own piece every
        # piece of the table matches a question alike; each row's fee differs, so the fee in the first passage says
        # which row it is.
        steps = [s for s in src["ingest"]["strategies"] if s != "table_rows"]
        steps.insert(steps.index("context_headers") + 1, "table_rows")
        data(k.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": steps}}))
        write_item(k, src["id"], name="wire-cut-offs", title="Wire cut-offs", text=TABLE)
        for n in ASKED:
            got = ask(k, base["id"], f"what is the fee for a {n} wire")
            print("PROBE", n, {a: b for a, b in got.items() if a not in ("chunks", "answer", "citations")})
            for c in got.get("chunks", []):
                print("PROBE", c.get("text", "")[:60].replace(chr(10), " "), {a: b for a, b in c.items() if "core" in a or "ank" in a})
        first = {name: first_passage(k, base["id"], f"what is the fee for a {name} wire") for name in ASKED}
        check(
            "4 a question answered by one table row gets the whole row, not a value cut off partway through it",
            all(holds_row(first[name], name) for name in ASKED),
            {name: text[-160:] for name, text in first.items()},
        )
    # The sweep runs when the scratch block ends, so what is left is read after it, from a fresh client.
    check("everything the run made is gone from the roles team", not left_behind(run.prefix), left_behind(run.prefix))
    finish()


if __name__ == "__main__":
    main()
