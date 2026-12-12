"""A model reply that ends early (cut off, empty, declined or filtered), by failure mode: a read failed on the first
cut-off reply instead of asked again once; asks stacked past the bound when an outage follows an early end; a read that
no reply answered saved as fields, sent to the file as its data, or billed into the token estimate; a declined reply
retried or its words leaked; the team's choice to fail ignored or not held on its key; a read of several records
handed to a person; an alias models-service does not offer told as an outage. models-service is faked at HTTP, so the
reading service's own model client reads each reply.

The team's two choices are read through `extractor.retry_policy` (`rule(tenant, team) -> (retries, after)`), set here as
`pageImages` is set on `page_image_policy`."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.extraction import ModelsService
from ops_documents.store.extractions import service_outbox

from .conftest import OPS, Make, Service, tenant_outbox
from .test_extractions import FIELDS, GOOD, NOTICE, Floor

USAGE = {"prompt_tokens": 900, "completion_tokens": 4000}
NOTICE_TYPE = {"id": "notice", "name": "Notice", "fields": FIELDS}


def _reply(message: dict[str, Any], finish: str) -> dict[str, Any]:
    return {
        "choices": [{"index": 0, "message": {"role": "assistant", **message}, "finish_reason": finish}],
        "usage": USAGE,
    }


def whole(answer: dict[str, Any]) -> dict[str, Any]:
    call = {"id": "c1", "type": "function", "function": {"name": "final_result", "arguments": json.dumps(answer)}}
    return _reply({"content": None, "tool_calls": [call]}, "tool_calls")


def cut(arguments: str = '{"invoice": {"val') -> dict[str, Any]:
    call = {"id": "c1", "type": "function", "function": {"name": "final_result", "arguments": arguments}}
    return _reply({"content": None, "tool_calls": [call]}, "length")


def declined(words: str) -> dict[str, Any]:
    return _reply({"content": None, "refusal": words}, "stop")


def filtered() -> dict[str, Any]:
    return _reply({"content": None}, "content_filter")


def plain(words: str) -> dict[str, Any]:
    return _reply({"content": words}, "stop")


def error(status: int, code: str) -> tuple[int, dict[str, Any]]:
    return status, {"success": False, "error": {"code": code, "message": code}}


class Replies:
    """models-service answering each completion with the next reply (a body, or a status with an error body), keeping
    every request body it was sent and each ask's step."""

    def __init__(self, *replies: dict[str, Any] | tuple[int, dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.sent: list[dict[str, Any]] = []
        self.steps: list[str] = []

    def service(self) -> ModelsService:
        def answer(request: httpx.Request) -> httpx.Response:
            self.sent.append(json.loads(request.content))
            self.steps.append(request.headers["x-step-id"])
            nxt = self.replies.pop(0) if self.replies else whole(GOOD)
            return httpx.Response(nxt[0], json=nxt[1]) if isinstance(nxt, tuple) else httpx.Response(200, json=nxt)

        return ModelsService(httpx.AsyncClient(base_url="http://models", transport=httpx.MockTransport(answer)), "key")


class Rule:
    """The team's extractRetries and extractAfterRetry."""

    def __init__(self, retries: int = 1, after: str = "review") -> None:
        self.held = (retries, after)

    async def rule(self, tenant: str, team: str) -> tuple[int, str]:
        return self.held


class Masked:
    async def masks(self, tenant: str, team: str) -> bool:
        return True


async def read(c: httpx.AsyncClient, file_id: str, key: str | None = None, **body: Any) -> dict[str, Any]:
    headers = {**OPS, **({"Idempotency-Key": key} if key else {})}
    r = await c.post("/v1/documents/extractions", json={"fileId": file_id, "fields": FIELDS, **body}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def part(body: dict[str, Any], key: str) -> dict[str, Any]:
    """The object under `key`, or an empty one when the body has none."""
    found: dict[str, Any] = body.get(key) or {}
    return found


def handed_to_a_person(body: dict[str, Any], cause: str, tries: int) -> None:
    """A read no reply answered, ended for a person to fill in: done, review, no value, the required keys named."""
    assert (body["status"], body.get("outcome")) == ("done", "review"), body
    reason = body["reason"]
    assert (reason["code"], reason["cause"], reason["tries"]) == ("incomplete_reply", cause, tries), reason
    assert body["needsReview"] == ["invoice", "amount"], body
    assert [f["value"] for f in body["fields"].values()] == [None, None], body["fields"]


async def event_names(engine: AsyncEngine, s: Service, extraction_id: str) -> set[str]:
    o = service_outbox
    q = sa.select(o.c.name).where(o.c.tenant_id == s.tenant, o.c.event_key == extraction_id)
    return {r["name"] for r in await tenant_outbox(engine, s.tenant, q)}


@pytest.mark.parametrize(("retries", "asks"), [(0, 1), (1, 2), (2, 3)])
async def test_a_cut_off_reply_is_asked_again_as_many_times_as_the_team_allows_then_goes_to_a_person(
    make: Make, retries: int, asks: int
) -> None:
    models = Replies(*[cut() for _ in range(asks)])
    s = make(models.service(), Floor())
    s.extractor.retry_policy = Rule(retries)  # pyright: ignore[reportAttributeAccessIssue]
    async with s.client as c:
        body = await read(c, await s.stored(NOTICE))
    handed_to_a_person(body, "reply_cut_off", asks)
    assert models.steps == ["extract", "extract:retry", "extract:retry:2"][:asks], models.steps


async def test_a_reply_cut_off_once_is_asked_again_at_the_higher_limit_and_its_answer_is_saved(make: Make) -> None:
    models = Replies(cut(), whole(GOOD))
    s = make(models.service(), Floor())
    async with s.client as c:
        body = await read(c, await s.stored(NOTICE))
    assert (body["status"], body.get("outcome")) == ("done", "ok"), body
    assert body["fields"]["invoice"]["value"] == "INV-2207" and not body.get("reason"), body
    first, second = (b["max_completion_tokens"] for b in models.sent)
    assert second > first, "a reply that ran out of room is asked again with more room"
    assert models.sent[0]["messages"] == models.sent[1]["messages"], "the retry asks the same question"


@pytest.mark.parametrize(
    ("replies", "steps"),
    [
        # The first ask ends cut off, then the retry does.
        ([cut(), cut(json.dumps({"invoice": GOOD["invoice"]}))], ["extract", "extract:retry"]),
        # The first ask parses but does not fit, and the re-ask ends cut off; one retry is left.
        ([whole({"invoice": "INV-2207"}), cut(), cut()], ["extract", "extract:reask", "extract:retry"]),
    ],
    ids=["first-ask", "re-ask"],
)
async def test_a_read_no_reply_answered_leaves_no_values_no_file_data_and_no_tokens(
    make: Make, engine: AsyncEngine, replies: list[dict[str, Any]], steps: list[str]
) -> None:
    models = Replies(*replies)
    s = make(models.service(), Floor())
    async with s.client as c:
        assert (await c.post("/v1/document-types", json=NOTICE_TYPE, headers=OPS)).status_code == 201
        body = await read(c, await s.stored(NOTICE), documentTypeId="notice")
        back = (await c.get(f"/v1/documents/extractions/{body['id']}", headers=OPS)).json()["data"]
    for seen in (body, back):
        handed_to_a_person(seen, "reply_cut_off", len(steps))
    assert models.steps == steps, models.steps
    # The file's data is saved from `extraction.read`; a read of nulls must not become it. The step waits on finished.
    assert await event_names(engine, s, body["id"]) == {"extraction.finished"}
    assert await s.extractor.store.tokens_per_call(None) is None, "an unfinished read is not a token measurement"


@pytest.mark.parametrize(
    "after", [error(500, "internal"), error(400, "invalid_request")], ids=["outage", "limit-refused"]
)
async def test_a_cut_off_reply_then_a_failed_retry_ends_after_two_asks_as_a_person_task_not_a_failed_read(
    make: Make, after: tuple[int, dict[str, Any]]
) -> None:
    # A read that failed retryably after the early end would make the engine run the step again: two more asks, four.
    models = Replies(cut(), after)
    s = make(models.service(), Floor())
    async with s.client as c:
        body = await read(c, await s.stored(NOTICE))
    reason = part(body, "reason")
    assert (body["status"], body.get("outcome"), reason.get("code")) == ("done", "review", "incomplete_reply"), body
    assert reason["tries"] == 2 and models.steps == ["extract", "extract:retry"], (reason, models.steps)


@pytest.mark.parametrize("ending", ["declined", "filtered"])
async def test_a_declined_or_filtered_reply_is_not_asked_again_and_goes_to_a_person_with_its_words_masked(
    make: Make, engine: AsyncEngine, ending: str
) -> None:
    words = "I can't read the record of the customer with SSN 123-45-6789."
    models = Replies(declined(words) if ending == "declined" else filtered())
    s = make(models.service(), Floor())
    s.extractor.masking = Masked()
    async with s.client as c:
        body = await read(c, await s.stored(NOTICE))
    handed_to_a_person(body, f"reply_{ending}", 1)
    assert models.steps == ["extract"], "asking again gets the same refusal"
    if ending == "declined":
        said = " ".join(body["reason"]["details"])
        assert said.startswith("I can't read") and "123-45-6789" not in said, said
    q = sa.select(service_outbox.c.payload).where(service_outbox.c.event_key == body["id"])
    assert words not in json.dumps(await tenant_outbox(engine, s.tenant, q), default=str)


@pytest.mark.parametrize(
    ("replies", "code"), [([cut(), cut()], "reply_cut_off"), ([declined("No.")], "reply_declined")]
)
async def test_a_team_that_chose_fail_gets_a_failed_read_with_the_first_endings_code_held_on_its_key(
    make: Make, replies: list[dict[str, Any]], code: str
) -> None:
    models = Replies(*replies)
    s = make(models.service(), Floor())
    s.extractor.retry_policy = Rule(1, "fail")  # pyright: ignore[reportAttributeAccessIssue]
    async with s.client as c:
        fid = await s.stored(NOTICE)
        first = await read(c, fid, "batch-7:NWF-88214")
        asked = len(models.steps)
        again = await read(c, fid, "batch-7:NWF-88214")
    assert (first["status"], part(first, "error").get("code")) == ("failed", code), first
    assert asked == len(replies), "the ask and its one retry, or the one ask a declined reply gets"
    assert (again["id"], again["status"]) == (first["id"], "failed"), again
    assert len(models.steps) == asked, "a repeat of the key asks the model nothing"


async def test_a_read_of_several_records_is_never_handed_over_and_an_empty_reply_is_asked_once_more(
    make: Make,
) -> None:
    said: dict[str, Any] = {}
    for ending, replies in (("cut", [cut()]), ("empty", [plain("Here it is."), plain("Here it is.")])):
        models = Replies(*replies)
        s = make(models.service(), Floor())
        many = {"id": f"lines_{ending}", "name": f"Lines {ending}", "fields": FIELDS, "many": True}
        async with s.client as c:
            assert (await c.post("/v1/document-types", json=many, headers=OPS)).status_code == 201
            body = await read(c, await s.stored(NOTICE), documentTypeId=many["id"])
        said[ending] = (body["status"], part(body, "error").get("code"), len(models.steps))
    assert said == {"cut": ("failed", "reply_cut_off", 1), "empty": ("failed", "reply_empty", 2)}, said


@pytest.mark.parametrize(("status", "code"), [(404, "alias_not_found"), (400, "unknown_model_alias")])
async def test_an_alias_models_service_does_not_offer_is_told_so_and_not_asked_again(
    make: Make, status: int, code: str
) -> None:
    models = Replies(*[error(status, code)] * 6)
    s = make(models.service(), Floor())
    async with s.client as c:
        body = await read(c, await s.stored(NOTICE))
    failed = body["error"]
    assert body["status"] == "failed" and failed["code"] != "model_unavailable", body
    assert "alias" in failed["message"].lower(), failed
    # The client tries `extract`, then `default`, for one ask; a second ask would use another step name.
    assert set(models.steps) == {"extract"}, models.steps
