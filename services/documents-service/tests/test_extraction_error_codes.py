"""What a failed extraction keeps and tells, by failure mode: a read the model declined, and a read whose reply never
fits the fields, each store and serve the error's code and the fixed words for it, and none of the model's reply or of
the file's lines it repeats. That a failure stored with the reply's text is read back without it, the row left as it
was, is a case of test_masked_structure_only.py.

The quoted lines hold no number, email or id, so masking by pattern cannot be what hides them. models-service is faked
at HTTP, so the reading service's own model client reads each reply."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.extractions import extractions
from ops_store import isolation

from .conftest import OPS, Make, Service, tenant_outbox
from .test_extractions import Floor
from .test_incomplete_replies import Replies, Rule, declined, whole


@dataclass(frozen=True)
class Sample:
    """A file, the one field asked of it, and the line of it a model's reply repeats."""

    name: str
    key: str
    line: str

    @property
    def page(self) -> bytes:
        return f"{self.name}\n{self.line}\n".encode()

    @property
    def fields(self) -> list[dict[str, Any]]:
        return [{"key": self.key, "type": "text", "required": True}]


CLINIC = Sample("Clinic letter for Amara Nwosu", "patient", "Next visit in March with Dr Okafor")
FREIGHT = Sample("Freight invoice from Northway Haulage", "carrier", "Two pallets held at Leeds dock")

# The fixed words a person reads for each code.
WORDS = {
    "reply_declined": "The model declined to read this file.",
    "schema_error": "The answer did not match the fields asked for.",
}


def replies(code: str, sample: Sample) -> Replies:
    """models-service ending the read with `code`: one declined reply whose refusal quotes the file, or two replies
    (the ask and its one re-ask) that give the field as the file's line where a value with its quote was asked."""
    if code == "reply_declined":
        return Replies(declined(f"I will not read a patient's or a shipper's record: {sample.line}"))
    return Replies(*[whole({sample.key: sample.line})] * 2)


async def fail(s: Service, c: httpx.AsyncClient, sample: Sample) -> httpx.Response:
    """A read of the sample's file, which the scripted replies fail; the team chose a failed read over a person's."""
    s.extractor.retry_policy = Rule(1, "fail")  # pyright: ignore[reportAttributeAccessIssue]
    asked = {"fileId": await s.stored(sample.page), "fields": sample.fields}
    return await c.post("/v1/documents/extractions", json=asked, headers=OPS)


async def stored(engine: AsyncEngine, s: Service, extraction_id: str) -> dict[str, str]:
    """What the extraction's row holds about its failure: the three columns a failure writes, as text."""
    [row] = await tenant_outbox(engine, s.tenant, sa.select(extractions).where(extractions.c.id == extraction_id))
    return {k: str(row[k]) for k in ("error_code", "error", "result")}


def holding(line: str, texts: dict[str, str]) -> dict[str, str]:
    """The texts that hold `line`, each cut to the line and the few words before it."""
    return {k: t[max(0, t.index(line) - 40) : t.index(line) + len(line)] for k, t in texts.items() if line in t}


def told(r: httpx.Response) -> tuple[int, Any, Any, bool]:
    """A reply's status, the read's status, its error code, and whether its message is some text."""
    body: dict[str, Any] = r.json().get("data") or {}
    error: dict[str, Any] = body.get("error") or {}
    return r.status_code, body.get("status"), error.get("code"), isinstance(error.get("message"), str)


@pytest.mark.parametrize(
    ("code", "sample"), [("reply_declined", CLINIC), ("schema_error", FREIGHT)], ids=["declined", "misfit"]
)
async def test_a_failed_extraction_stores_a_code_and_none_of_the_text_its_reply_or_its_file_held(
    make: Make, engine: AsyncEngine, code: str, sample: Sample
) -> None:
    s = make(replies(code, sample).service(), Floor())
    async with s.client as c:
        posted = await fail(s, c, sample)
        got = await c.get(f"/v1/documents/extractions/{posted.json()['data']['id']}", headers=OPS)
    assert [told(posted), told(got)] == [(200, "failed", code, True)] * 2, (posted.text[:300], got.text[:300])
    row = await stored(engine, s, got.json()["data"]["id"])
    kept = holding(sample.line, row)
    assert kept == {}, f"the stored row holds the model's words: {kept}"
    served = holding(sample.line, {"POST": posted.text, "GET": got.text})
    assert served == {}, f"the read's answer holds the model's words: {served}"
    # What is stored and served is the code and the fixed words for it.
    said = [row["error"], *(r.json()["data"]["error"]["message"] for r in (posted, got))]
    assert row["error_code"] == code and all(m.startswith(WORDS[code]) for m in said), (row, said)


@pytest.mark.parametrize("earlier", [False, True], ids=["new", "stored-earlier"])
async def test_a_declined_read_sent_to_a_person_keeps_the_code_and_none_of_the_models_words(
    make: Make, engine: AsyncEngine, earlier: bool
) -> None:
    """The team's own rule hands a read the model declined to a person: done, for review, with a reason. The reason
    tells the code, how the ask ended and fixed words; the model's refusal, which can repeat a line of the file, is
    neither stored nor served, and a row stored earlier with it is read back without it and left as it was."""
    sample = CLINIC
    words = f"I will not read a patient's or a shipper's record: {sample.line}"
    said = (words.split(":", maxsplit=1)[0], sample.line)
    s = make(Replies(declined(words)).service(), Floor())
    async with s.client as c:
        fid = await s.stored(sample.page)
        posted = await c.post("/v1/documents/extractions", json={"fileId": fid, "fields": sample.fields}, headers=OPS)
        assert posted.status_code == 200, posted.text[:300]
        eid = posted.json()["data"]["id"]
        if earlier:
            # A row in an older form.
            result = json.loads((await stored(engine, s, eid))["result"])
            result["reason"] = {**result["reason"], "details": [words]}
            with isolation.tenant_wide("test: a declined read in an older form", tenant_id=s.tenant):
                async with isolation.isolated_tx(engine) as conn:
                    rewritten = await conn.execute(
                        sa.update(extractions).where(extractions.c.id == eid).values(result=json.dumps(result))
                    )
            assert rewritten.rowcount == 1
        before = await stored(engine, s, eid)
        got = await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)
        listed = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
    assert (got.status_code, listed.status_code) == (200, 200), (got.text[:300], listed.text[:300])
    if earlier:
        assert all(part in before["result"] for part in said), "the earlier row holds the model's words"
    else:
        kept = [part for part in said if part in before["result"]]
        assert not kept, f"the stored row holds the model's words: {kept}"
    answers = {"GET": got, "GET ?fileId=": listed} | ({} if earlier else {"POST": posted})
    served = {route: [part for part in said if part in r.text] for route, r in answers.items()}
    served = {route: parts for route, parts in served.items() if parts}
    assert not served, f"the read's answer holds the model's words: {served}"
    # What a person still reads: the read is theirs to finish, with the code, how the ask ended and the fixed words.
    [row] = listed.json()["data"]["data"]
    reads = {"GET": got.json()["data"], "GET ?fileId=": row} | ({} if earlier else {"POST": posted.json()["data"]})
    for route, read in reads.items():
        reason: dict[str, Any] = read.get("reason") or {}
        assert (read["id"], read["status"], read.get("outcome")) == (eid, "done", "review"), (route, read)
        assert (reason.get("code"), reason.get("cause"), reason.get("tries")) == (
            "incomplete_reply",
            "reply_declined",
            1,
        ), (route, reason)
        assert str(reason.get("message")).startswith(WORDS["reply_declined"]), (route, reason)
        assert not reason.get("details"), f"{route}: the reason carries no details"
    assert await stored(engine, s, eid) == before, "reading a declined read must not rewrite its row"
