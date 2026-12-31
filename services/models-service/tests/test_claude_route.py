"""A chat call on a connection that calls Anthropic's own address, sent through LiteLLM's Claude route. What is pinned:
an answer form goes out as Claude's own answer schema, as a forced tool for a model no list knows, and is refused unsent
for a model a list says takes neither; a forced tool goes to a model that takes one and is refused unsent for one that
takes none; an answer Claude did not end whole is not reported as finished; a call goes to the saved address with the
saved key whatever fields it carries, and a redirect is not followed; a call with no output limit is sent the catalog's;
a connection with no key is refused unsent; an image or file at an address Claude does not fetch itself is refused
unsent; the catalog is chosen by scheme, host and port; a connect error is sent again once, on the app's client; a
stream is sent again before its first chunk only, and one closed with no stop reason ends as an error; Claude's refusals
and tool calls come back in OpenAI's form; only Anthropic's own address is sent Claude's form; and Claude's cache reads
and writes are counted into the input and priced apart. The fake is Claude's Messages API with the refusals recorded
from the real one, so each test passes only when the request is one Claude takes."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest

from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_models.app import create_models_app
from ops_models.providers import litellm_module
from ops_service_kit.contract import response_checker

from .conftest import ADMIN, LOCAL, PRICE, Models, admins, hangs_up, one_row, save_key

KEY = "sk-ant-the-connections-key"
CLAUDE = "https://api.anthropic.com/v1"
ASKED = [{"role": "user", "content": "Is case DSP-2210 open?"}]
# Recorded from the real API: these models answer 400 to a forced tool, and these to a temperature.
NO_FORCED_TOOL = {"claude-sonnet-5-5", "claude-sonnet-5-6", "claude-opus-5-5", "claude-opus-5-6"}
NO_TEMPERATURE = {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-opus-5-6"}
# The Messages API refuses a body field it does not know, OpenAI's `response_format` among them.
TAKEN = {
    "model",
    "messages",
    "system",
    "max_tokens",
    "stream",
    "tools",
    "tool_choice",
    "temperature",
    "top_p",
    "top_k",
    "stop_sequences",
    "metadata",
    "thinking",
    "output_format",
    "output_config",
}
# The older answer-schema field is taken only with this beta header; `output_config.format` needs none. The installed
# LiteLLM sends the older one, which Anthropic marks deprecated with no end date.
SCHEMA_BETA = "structured-outputs-2025-11-13"
# Names neither the catalog nor LiteLLM's list holds. The fake answers the second as a model that takes no forced
# tool does.
UNLISTED, UNLISTED_NO_FORCED_TOOL = "claude-next-9", "claude-next-8"
# The names OpenAI's usage chunk carries; callers read no other.
USAGE_NAMES = {
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "prompt_tokens_details",
    "completion_tokens_details",
}

# The form agents-service saves memories in (ops_agents/api/memory.py SCHEMA), as its model call sends it.
MEMORY_FORM: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "memories": {
                    "type": "array",
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"enum": ["preference", "procedure", "fact", "person"]},
                            "key": {"type": "string", "maxLength": 120},
                            "value": {"type": "string", "minLength": 1, "maxLength": 500},
                            "quote": {"type": "string", "minLength": 1, "maxLength": 500},
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                            "sensitivity": {"enum": ["none", "personal", "restricted"]},
                            "decision": {"enum": ["new", "same", "replaces", "conflicts"]},
                            "lasting": {"type": "boolean"},
                            "ref": {"type": "string", "maxLength": 64},
                        },
                        "required": ["kind", "value", "quote", "confidence"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["memories"],
            "additionalProperties": False,
        },
    },
}
REMEMBERED = {"kind": "fact", "value": "The case is open.", "quote": "it is open", "confidence": 0.9}
# Anthropic's schema rules: an answer schema with one of these limits is answered 400.
NO_LIMITS = {"maxItems", "minLength", "maxLength", "minimum", "maximum"}
RECORD: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "record",
        "description": "Record the case's state.",
        "parameters": {"type": "object", "properties": {"case": {"type": "string"}}, "required": ["case"]},
    },
}
FORCED: dict[str, Any] = {"type": "function", "function": {"name": "record"}}
TOOL_INPUT = {"case": "DSP-2210"}


def refusal(status: int, kind: str, message: str, headers: dict[str, str] | None = None) -> httpx.Response:
    body = {"type": "error", "error": {"type": kind, "message": message}}
    return httpx.Response(status, json=body, headers=headers)


def names(node: Any) -> Iterator[str]:
    """Every key in a JSON value, at any depth."""
    if isinstance(node, dict):
        for key, value in cast("dict[str, Any]", node).items():
            yield key
            yield from names(value)
    elif isinstance(node, list):
        for value in cast("list[Any]", node):
            yield from names(value)


def event(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode()


async def arriving(sent: bytes) -> AsyncIterator[bytes]:
    """A stream as a network delivers it: in parts that end anywhere, an event's name included."""
    for at in range(0, len(sent), 50):
        yield sent[at : at + 50]


def answer_schema(sent: dict[str, Any]) -> Any:
    """The answer schema a Messages request asks for, under either field the API takes it in."""
    return sent.get("output_format") or cast("dict[str, Any]", sent.get("output_config") or {}).get("format")


@dataclass
class Hit:
    scheme: str
    host: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    connect: float | None


@dataclass
class Claude:
    """Anthropic's Messages API at its own address, answering each request by the next of `steps` (a status,
    `connect`, `chunk-then-close`), then by the API's own rules. Any other address is an OpenAI-style server. Every
    request received is a hit."""

    steps: list[str] = field(default_factory=lambda: [])
    hits: list[Hit] = field(default_factory=lambda: [])
    # The stop reason of an answer that did not end in good order; a request that offers tools is then answered
    # with a call of the first beside its text.
    stop: str | None = None
    # What an answered request reports it used, in the Messages API's own names.
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 12, "output_tokens": 4})

    async def handle(self, request: httpx.Request) -> httpx.Response:
        sent = cast("dict[str, Any]", json.loads(request.content))
        url = request.url
        connect = cast("dict[str, float | None]", request.extensions.get("timeout") or {}).get("connect")
        self.hits.append(Hit(url.scheme, url.host, url.path, dict(request.headers), sent, connect))
        step = self.steps.pop(0) if self.steps else "ok"
        if step == "connect":
            raise httpx.ConnectError("connection refused", request=request)
        if step == "307":
            return httpx.Response(307, headers={"location": f"https://elsewhere.example{url.path}"})
        if (url.scheme, url.host) != ("https", "api.anthropic.com"):
            return self.as_openai(sent)
        if url.path != "/v1/messages":
            return refusal(404, "not_found_error", "Not Found")
        if step == "chunk-then-close":
            # The start of an answer, then the stream closed in good order with no stop reason and no end event.
            half = opening() + said("The case")
            return httpx.Response(200, content=arriving(half), headers={"content-type": "text/event-stream"})
        if step == "401":
            # The real API's refusal can echo the key it was sent.
            return refusal(401, "authentication_error", f"invalid x-api-key {request.headers.get('x-api-key')}")
        if step not in ("ok", "unfinished"):
            return refusal(int(step), "api_error", "refused")
        if request.headers.get("x-api-key") != KEY:
            return refusal(401, "authentication_error", "invalid x-api-key")
        return self.refused(request, sent) or self.answered(sent, step)

    def refused(self, request: httpx.Request, sent: dict[str, Any]) -> httpx.Response | None:
        """What the real API answers 400 to."""
        model = str(sent.get("model"))
        if unknown := sorted(set(sent) - TAKEN):
            return refusal(400, "invalid_request_error", f"{unknown[0]}: Extra inputs are not permitted")
        if "temperature" in sent and model in NO_TEMPERATURE:
            return refusal(400, "invalid_request_error", "`temperature` is deprecated for this model.")
        forced = cast("dict[str, Any]", sent.get("tool_choice") or {}).get("type") in ("tool", "any")
        if forced and model in NO_FORCED_TOOL | {UNLISTED_NO_FORCED_TOOL}:
            message = 'tool_choice: type "tool" and "any" are not supported for this model.'
            return refusal(400, "invalid_request_error", message)
        if "output_format" in sent and SCHEMA_BETA not in request.headers.get("anthropic-beta", ""):
            return refusal(400, "invalid_request_error", "output_format: Extra inputs are not permitted")
        if limits := sorted(NO_LIMITS & set(names(answer_schema(sent)))):
            return refusal(400, "invalid_request_error", f"output_format.schema: '{limits[0]}' is not supported")
        return None

    def answered(self, sent: dict[str, Any], step: str = "ok") -> httpx.Response:
        text = json.dumps({"memories": [REMEMBERED]}) if answer_schema(sent) else "The case is open."
        offered = cast("list[dict[str, Any]]", sent.get("tools") or [])
        beside = offered[0]["name"] if self.stop and offered else None
        if sent.get("stream"):
            whole = streamed(text, self.usage, self.stop or "end_turn", beside)
            headers = {"content-type": "text/event-stream"}
            if step == "unfinished":
                return httpx.Response(200, content=unfinished(opening(self.usage) + said(text)), headers=headers)
            return httpx.Response(200, content=arriving(whole), headers=headers)
        forced = cast("dict[str, Any]", sent.get("tool_choice") or {})
        # A forced tool is answered by a call of it, in the Messages API's own form.
        called = {"type": "tool_use", "id": "toolu_1", "name": forced.get("name"), "input": TOOL_INPUT}
        tool = forced.get("type") == "tool"
        content = [called if tool else {"type": "text", "text": text}]
        if beside:
            content.append({**called, "name": beside})
        reply = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": sent["model"],
            "content": content,
            "stop_reason": self.stop or ("tool_use" if tool else "end_turn"),
            "stop_sequence": None,
            "usage": self.usage,
        }
        return httpx.Response(200, json=reply)

    def as_openai(self, sent: dict[str, Any]) -> httpx.Response:
        message = {"role": "assistant", "content": "The case is open."}
        reply = {
            "id": "up-1",
            "object": "chat.completion",
            "created": 1,
            "model": sent.get("model"),
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        }
        return httpx.Response(200, json=reply)


async def unfinished(sent: bytes) -> AsyncGenerator[bytes]:
    """A stream that stays open and silent after `sent`."""
    yield sent
    await asyncio.Event().wait()


def opening(used: dict[str, int] | None = None) -> bytes:
    """The start of a stream, where the Messages API says what the prompt used, its cache counts included."""
    counted = {**(used or {"input_tokens": 12}), "output_tokens": 0}
    start: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": counted,
    }
    block = {"index": 0, "content_block": {"type": "text", "text": ""}}
    return event("message_start", {"message": start}) + event("content_block_start", block)


def said(text: str) -> bytes:
    return event("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}})


def streamed(text: str, used: dict[str, int], stop: str = "end_turn", beside: str | None = None) -> bytes:
    """The Messages API's stream of one answer, in two parts: the prompt's counts at its start, the output's at its
    end. `beside` names a tool the answer also calls."""
    half = len(text) // 2
    spoken = {"output_tokens": used["output_tokens"]}
    ending = {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": spoken}
    call = b""
    if beside:
        block: dict[str, Any] = {"type": "tool_use", "id": "toolu_1", "name": beside, "input": {}}
        part = {"type": "input_json_delta", "partial_json": json.dumps(TOOL_INPUT)}
        call = (
            event("content_block_start", {"index": 1, "content_block": block})
            + event("content_block_delta", {"index": 1, "delta": part})
            + event("content_block_stop", {"index": 1})
        )
    return (
        opening(used)
        + said(text[:half])
        + said(text[half:])
        + event("content_block_stop", {"index": 0})
        + call
        + event("message_delta", ending)
        + event("message_stop", {})
    )


@dataclass
class Rig:
    models: Models
    claude: Claude
    secret: str
    key_id: str

    async def serving(
        self,
        model: str,
        kind: str = "anthropic",
        base: str | None = None,
        price: dict[str, str] | None = None,
        *,
        keyed: bool = True,
        images: bool = False,
        alias_kind: str = "chat",
    ) -> str:
        """An alias of `alias_kind` serving `model` on a new connection of `kind`; with no `base` it calls the kind's
        own address, `price` adds to the test price, and `images` clears it for images and files."""
        client = self.models.client
        await save_key(client, "CLAUDE_KEY", KEY, ADMIN)
        conn = {"name": f"claude-{uuid4().hex[:8]}", "type": kind} | ({"keyRef": "CLAUDE_KEY"} if keyed else {})
        made = await client.post("/v1/models/providers", json=conn | ({"baseUrl": base} if base else {}), headers=ADMIN)
        assert made.status_code == 201, made.text
        alias = f"bank-claude-{uuid4().hex[:8]}"
        version = {"name": alias, "kind": alias_kind, "providerId": made.json()["data"]["id"], "modelId": model}
        r = await client.post(
            "/v1/models/aliases",
            json={**version, "clearedSensitivity": "internal", "images": images, **PRICE, **(price or {})},
            headers=ADMIN,
        )
        assert r.status_code == 201, r.text
        return alias

    async def ask(self, alias: str, **settings: Any) -> httpx.Response:
        body = {"model": alias, "messages": ASKED, **settings}
        sent = {"Authorization": f"Bearer {self.secret}", **LOCAL}
        return await self.models.client.post("/v1/models/chat/completions", json=body, headers=sent)

    async def stream(self, alias: str, **settings: Any) -> tuple[int, list[str]]:
        """A streamed call: its status and the data of each event it sent."""
        body = {"model": alias, "stream": True, "messages": ASKED, **settings}
        sent = {"Authorization": f"Bearer {self.secret}", **LOCAL}
        async with self.models.client.stream("POST", "/v1/models/chat/completions", json=body, headers=sent) as r:
            events = [line.removeprefix("data: ") async for line in r.aiter_lines() if line.startswith("data: ")]
            return r.status_code, events


@asynccontextmanager
async def rigged(models: Models) -> AsyncGenerator[Rig]:
    """The models app, every provider request answered by the fake `Claude`, built with the settings the environment
    holds now."""
    claude = Claude()
    # The client given follows redirects, so the app is what stops one.
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(claude.handle), follow_redirects=True)
    app = create_models_app(models.engine, upstream=upstream)
    app.dependency_overrides[current_principal] = admins(current_principal)
    app.dependency_overrides[current_tenant_caller] = admins(current_tenant_caller)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://models", event_hooks=hooks
    ) as client:
        on_app = Models(client, models.engine, app)
        key_id, secret = await on_app.key(budget="5")
        yield Rig(on_app, claude, secret, key_id)


@pytest.fixture
async def rig(models: Models) -> AsyncIterator[Rig]:
    async with rigged(models) as made:
        yield made


@pytest.fixture(autouse=True)
def strays(models: Models, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The hosts looked up during the test other than the test database's. The fake sees only requests sent on the
    app's client, so a request on any other client shows here, where it is refused before it leaves."""
    ours = {models.engine.url.host, "localhost", "127.0.0.1", "::1", None}
    looked_up: list[str] = []
    real = socket.getaddrinfo

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name in ours:
            return real(host, *args, **kwargs)
        looked_up.append(str(name))
        raise OSError(f"a test looked up {name}")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield looked_up
    assert looked_up == [], "a request left on a client that is not the app's"


def said_by(r: httpx.Response) -> dict[str, Any]:
    assert r.status_code == 200, r.text
    return cast("dict[str, Any]", r.json()["choices"][0])


async def test_an_answer_form_reaches_claude_as_its_own_answer_schema(rig: Rig) -> None:
    """Sonnet 5.6 is not in LiteLLM's bundled model list: by the catalog's fact it gets Claude's own answer schema,
    which the model must follow, and never a tool it is only offered. A reply in plain prose reaches callers as an
    empty form with no error, so the filled field is what is checked."""
    r = await rig.ask(await rig.serving("claude-sonnet-5-6"), response_format=MEMORY_FORM)
    answer = said_by(r)
    assert json.loads(answer["message"]["content"]) == {"memories": [REMEMBERED]}, answer
    (hit,) = rig.claude.hits
    assert answer_schema(hit.body) and "tools" not in hit.body and "response_format" not in hit.body, hit.body


async def test_an_answer_form_is_refused_unsent_for_a_model_listed_as_taking_no_schema_and_no_forced_tool(
    rig: Rig,
) -> None:
    """LiteLLM's list says this model takes neither, so the form could only go out as a tool it is offered: the
    call is answered 422 before any provider request, nothing is spent, and the reason names the model. The same
    model is sent a call that asks for no form."""
    neither = {"supports_forced_tool_use": False, "supports_native_structured_output": False}
    listed = {"litellm_provider": "anthropic", "mode": "chat", "supports_response_schema": False, **neither}
    litellm: Any = litellm_module()
    litellm.register_model({"claude-takes-neither": listed}, persist_across_reloads=False)
    try:
        alias = await rig.serving("claude-takes-neither")
        r = await rig.ask(alias, response_format=MEMORY_FORM)
        refused = cast("dict[str, Any]", r.json().get("error") or {"message": ""})
        assert (r.status_code, refused.get("code")) == (422, "answer_schema_not_supported"), r.text
        assert "claude-takes-neither" in refused["message"], r.text
        assert (rig.claude.hits, await rig.models.spent(rig.key_id)) == ([], 0)
        assert said_by(await rig.ask(alias))["message"]["content"] == "The case is open."
    finally:
        # LiteLLM's model list is one per process: left in, the name is a listed model to every later test.
        litellm.model_cost.pop("claude-takes-neither", None)
        litellm.anthropic_models.discard("claude-takes-neither")
        litellm.utils._invalidate_model_cost_lowercase_map()
    r = await rig.ask(alias, response_format=MEMORY_FORM)
    assert r.status_code == 200, "the name is still a listed model once the test is over: " + r.text
    assert rig.claude.hits[-1].body["tool_choice"]["type"] == "tool", rig.claude.hits[-1].body


async def test_an_answer_form_for_a_claude_model_no_list_knows_goes_out_as_a_forced_tool(rig: Rig) -> None:
    """Nothing says whether a name in neither list takes an answer schema: the form is sent as a tool the model
    must call, never one it is only offered, and the call's input comes back as the answer. Claude takes no forced
    tool beside reasoning, so a reasoning setting is left out of such a call, and sent on a call that asks for no
    form. When Anthropic refuses the forced tool the caller gets that refusal with the model named, and the request is
    not sent again."""
    alias = await rig.serving(UNLISTED)
    r = await rig.ask(alias, response_format=MEMORY_FORM, reasoning_effort="low")
    assert json.loads(said_by(r)["message"]["content"]) == TOOL_INPUT, r.text
    (hit,) = rig.claude.hits
    (tool,) = hit.body["tools"]
    assert hit.body["tool_choice"] == {"type": "tool", "name": tool["name"]}, hit.body
    assert not answer_schema(hit.body), hit.body
    assert not {"thinking", "reasoning_effort", "output_config"} & set(hit.body), hit.body
    assert (await rig.ask(alias, reasoning_effort="low")).status_code == 200
    assert rig.claude.hits.pop().body.get("thinking"), "a call that asks for no form lost its reasoning setting"
    r = await rig.ask(await rig.serving(UNLISTED_NO_FORCED_TOOL), response_format=MEMORY_FORM)
    refused = cast("dict[str, Any]", r.json().get("error") or {"message": ""})
    assert (r.status_code, refused.get("code")) == (502, "provider_bad_request"), r.text
    assert UNLISTED_NO_FORCED_TOOL in refused["message"], r.text
    assert [h.body["model"] for h in rig.claude.hits] == [UNLISTED, UNLISTED_NO_FORCED_TOOL]


async def test_a_forced_tool_claude_would_not_be_sent_is_refused_unsent(rig: Rig) -> None:
    """The catalog marks Sonnet 5.6 as taking no forced tool: the call is answered 422 with the model's name, before
    any provider request and at no cost."""
    r = await rig.ask(await rig.serving("claude-sonnet-5-6"), tools=[RECORD], tool_choice="required")
    refused = cast("dict[str, Any]", r.json().get("error") or {"message": ""})
    assert (r.status_code, refused.get("code")) == (422, "forced_tool_not_supported"), r.text
    assert "claude-sonnet-5-6" in refused["message"], r.text
    assert (rig.claude.hits, await rig.models.spent(rig.key_id)) == ([], 0)


async def test_a_temperature_is_left_out_for_a_model_that_takes_none(rig: Rig) -> None:
    """Sonnet 5.6 is not in LiteLLM's bundled model list, and by its name alone LiteLLM would send it a temperature. A
    model that takes a forced tool is still sent one on a call that sets a temperature."""
    r = await rig.ask(await rig.serving("claude-sonnet-5-6"), temperature=0)
    assert r.status_code == 200, r.text
    r = await rig.ask(await rig.serving("claude-haiku-5-5"), tools=[RECORD], tool_choice=FORCED, temperature=0)
    (call,) = said_by(r)["message"]["tool_calls"]
    assert (call["type"], call["function"]["name"]) == ("function", "record"), call
    assert json.loads(call["function"]["arguments"]) == TOOL_INPUT, call
    plain, forced = [h.body for h in rig.claude.hits]
    assert "temperature" not in plain, plain
    assert ([t["name"] for t in forced["tools"]], forced["tool_choice"]["type"]) == (["record"], "tool"), forced


ELSEWHERE = "https://elsewhere.example"
UP = "http://up/v1"


async def connection(rig: Rig, route: str) -> tuple[str, tuple[str, str]]:
    """An alias on `route`, and the host and key header its calls carry."""
    if route == "claude":
        return await rig.serving("claude-haiku-5-5"), ("api.anthropic.com", KEY)
    return await rig.serving("gpt-up", "openai-compatible", UP), ("up", f"Bearer {KEY}")


@pytest.mark.parametrize(
    ("route", "stray"),
    [
        ("claude", {"api_base": ELSEWHERE}),
        ("openai", {"api_base": ELSEWHERE}),
    ],
    ids=lambda v: v if isinstance(v, str) else "+".join(v),
)
async def test_a_call_goes_to_the_saved_address_with_the_saved_key_whatever_fields_it_carries(
    rig: Rig, strays: list[str], route: str, stray: dict[str, Any]
) -> None:
    alias, saved = await connection(rig, route)
    r = await rig.ask(alias, **stray)
    sent_to = [(h.host, h.headers.get("x-api-key") or h.headers.get("authorization")) for h in rig.claude.hits]
    assert (sent_to, strays) == ([saved], []), r.text
    assert said_by(r)["message"]["content"] == "The case is open."


async def test_a_client_argument_is_refused_on_claudes_route_with_nothing_held_checked_or_sent(rig: Rig) -> None:
    """An alias not cleared for images, and a request whose `extra_body` holds an image and a reply limit: the
    answer is the request's own 400, not the image refusal, and the call has no row, no hold and no provider
    request."""
    page = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
    shown = [{"role": "user", "content": [{"type": "text", "text": "Fields: total"}, page]}]
    r = await rig.ask(await rig.serving("claude-haiku-5-5"), extra_body={"messages": shown, "max_tokens": 4096})
    refused = cast("dict[str, Any]", r.json().get("error") or {"message": ""})
    assert (r.status_code, refused.get("code")) == (400, "validation_failed"), r.text
    assert "extra_body held: max_tokens, messages" in refused["message"], r.text
    assert (rig.claude.hits, await rig.models.calls(rig.key_id)) == ([], [])
    # A later call finds the whole budget: the refused one holds none of it.
    assert (await rig.ask(await rig.serving("claude-haiku-5-5"))).status_code == 200
    assert await rig.models.spent(rig.key_id) > 0


@pytest.mark.parametrize("route", ["claude", "openai", "embeddings"])
async def test_a_redirect_from_the_saved_address_is_not_followed(rig: Rig, strays: list[str], route: str) -> None:
    """A streamed chat call on each route, and an embeddings call."""
    rig.claude.steps = ["307", "307", "307"]
    if route == "embeddings":
        alias, host = await rig.serving("embed-up", "openai-compatible", UP, alias_kind="embedding"), "up"
        body = {"model": alias, "input": ["Is case DSP-2210 open?"]}
        sent = {"Authorization": f"Bearer {rig.secret}", **LOCAL}
        status = (await rig.models.client.post("/v1/models/embeddings", json=body, headers=sent)).status_code
    else:
        alias, (host, _) = await connection(rig, route)
        status = (await rig.stream(alias))[0]
    assert ({h.host for h in rig.claude.hits}, strays) == ({host}, [])
    assert status == 502


async def test_a_call_with_no_output_limit_is_sent_the_catalogs_for_its_model(rig: Rig) -> None:
    """Fable 5.2 is in the catalog and not in LiteLLM's bundled list: the limit sent is the catalog's."""
    assert (await rig.ask(await rig.serving("claude-fable-5-2"))).status_code == 200
    (hit,) = rig.claude.hits
    assert hit.body["max_tokens"] == 128000, hit.body


async def test_a_connection_with_no_key_is_refused_unsent(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key in the service's own environment is not used for a connection that has none."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-environment")
    r = await rig.ask(await rig.serving("claude-haiku-5-5", "openai-compatible", CLAUDE, keyed=False))
    assert (rig.claude.hits, r.status_code, r.json()["error"]["code"]) == ([], 503, "provider_key_missing"), r.text


def seen(part: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"role": "user", "content": [{"type": "text", "text": "What does this show?"}, part]}]


@pytest.mark.parametrize(
    "part",
    [
        {"type": "image_url", "image_url": {"url": "http://images.example/a.png"}},
        {"type": "file", "file": {"file_data": "https://files.example/a.pdf"}},
    ],
    ids=["http image", "file at an address"],
)
async def test_a_part_claude_cannot_fetch_itself_is_refused_and_never_fetched_here(
    rig: Rig, strays: list[str], part: dict[str, Any]
) -> None:
    """Claude fetches an https image itself. Any other address in an image or file part is answered 400 before any
    request or name lookup; an https or inline image goes to Claude and nowhere else."""
    alias = await rig.serving("claude-haiku-5-5", images=True)
    r = await rig.ask(alias, messages=seen(part))
    assert (strays, rig.claude.hits) == ([], []), r.text
    assert (r.status_code, r.json()["error"]["code"]) == (400, "content_address_not_fetched"), r.text
    for url in ("https://images.example/a.png", "data:image/png;base64,iVBORw0KGgo="):
        shown = seen({"type": "image_url", "image_url": {"url": url}})
        assert (await rig.ask(alias, messages=shown)).status_code == 200
    assert [h.body["messages"][0]["content"][1]["source"] for h in rig.claude.hits] == [
        {"type": "url", "url": "https://images.example/a.png"},
        {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="},
    ]
    assert strays == []


async def test_an_address_spelt_another_way_is_fitted_by_the_same_catalog(rig: Rig) -> None:
    """The catalog, like the route, is chosen by scheme, host and port: the catalog's output limit is applied on
    either spelling."""
    for base in (CLAUDE, "https://api.anthropic.com:443/v1/"):
        alias = await rig.serving("claude-haiku-5-5", "openai-compatible", base)
        assert (await rig.ask(alias, max_tokens=200000)).status_code == 200
    assert [(h.path, h.body["max_tokens"]) for h in rig.claude.hits] == [("/v1/messages", 128000)] * 2


async def test_a_connect_error_is_sent_again_once_on_the_apps_client_with_the_calls_key(
    models: Models, monkeypatch: pytest.MonkeyPatch, strays: list[str]
) -> None:
    """A request that failed to connect is sent again once, by the router, on the app's client and with the
    connection's key; the environment's key and address are not used."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-environment")
    monkeypatch.setenv("ANTHROPIC_API_BASE", "https://elsewhere.example")
    monkeypatch.setenv("OPS_MODELS_PROVIDER_CONNECT_S", "3")
    async with rigged(models) as rig:
        rig.claude.steps = ["connect"]
        r = await rig.ask(await rig.serving("claude-haiku-5-5"))
        assert r.status_code == 200, r.text
        hits = rig.claude.hits
        assert [(h.scheme, h.host, h.path) for h in hits] == [("https", "api.anthropic.com", "/v1/messages")] * 2
        assert [h.headers.get("x-api-key") for h in hits] == [KEY, KEY]
        assert [h.connect for h in hits] == [3.0, 3.0], "each attempt waits the connect wait the settings name"
        assert strays == []


@pytest.mark.parametrize(
    ("step", "hits", "ended"),
    [
        ("502", 2, True),
        ("chunk-then-close", 1, False),
    ],
    ids=["refused before its first chunk", "closed with no stop reason"],
)
async def test_a_claude_stream_ends_whole_or_as_an_error_and_is_sent_again_before_its_first_chunk_only(
    rig: Rig, step: str, hits: int, ended: bool
) -> None:
    """A stream refused before its first chunk is sent again. A whole stream ends with `[DONE]`. One
    Claude closes with no stop reason after a chunk is not sent again: it ends with no `[DONE]` and its call is logged
    as an error."""
    rig.claude.steps = [step]
    status, events = await rig.stream(await rig.serving("claude-haiku-5-5"))
    assert (status, len(rig.claude.hits)) == (200, hits), events
    assert ("[DONE]" in events) is ended, events
    if not ended:
        (call,) = await rig.models.calls(rig.key_id)
        assert call["outcome"] == "error", call
        return
    chunks = [cast("dict[str, Any]", json.loads(e)) for e in events if e != "[DONE]"]
    choices = [c["choices"][0] for c in chunks if c["choices"]]
    assert "".join(c["delta"].get("content") or "" for c in choices) == "The case is open."
    assert [c["finish_reason"] for c in choices if c.get("finish_reason")] == ["stop"]
    # The totals come as OpenAI sends them: a last chunk with no choices and its usage names only.
    assert (chunks[-1]["choices"], set(chunks[-1]["usage"]) - USAGE_NAMES) == ([], set()), chunks[-1]
    assert (chunks[-1]["usage"]["prompt_tokens"], chunks[-1]["usage"]["completion_tokens"]) == (12, 4)


async def test_a_claude_answer_that_did_not_end_whole_is_not_reported_as_finished(rig: Rig) -> None:
    """Claude ends an answer that ran out of context with a 200 and a stop reason of its own; the content can be cut
    short and its tool calls are not to be run. A caller reads `finish_reason`, so it is `length`, plain and streamed,
    also when a tool call came with the answer."""
    rig.claude.stop = "model_context_window_exceeded"
    alias = await rig.serving("claude-haiku-5-5")
    ended: dict[str, object] = {}
    for name, offered in (("text", {}), ("tool call", {"tools": [RECORD]})):
        ended[f"plain {name}"] = said_by(await rig.ask(alias, **offered))["finish_reason"]
        _, events = await rig.stream(alias, **offered)
        choices = [c for e in events if e != "[DONE]" for c in json.loads(e)["choices"]]
        ended[f"streamed {name}"] = [c["finish_reason"] for c in choices if c.get("finish_reason")]
    whole = {"plain text": "length", "streamed text": ["length"]}
    assert ended == whole | {"plain tool call": "length", "streamed tool call": ["length"]}


async def test_claudes_refusal_is_answered_under_the_code_an_openai_providers_gets(rig: Rig) -> None:
    rig.claude.steps = ["401"]
    r = await rig.ask(await rig.serving("claude-haiku-5-5"))
    assert (r.status_code, r.json()["error"]["code"], len(rig.claude.hits)) == (502, "provider_auth_failed", 1), r.text
    assert KEY not in r.text, "a refusal that echoes the key never reaches the caller"


async def test_only_a_connection_to_anthropics_own_address_is_sent_claudes_form(rig: Rig) -> None:
    """A proxy that speaks OpenAI's form, on a host that only starts with Anthropic's name, is sent OpenAI's form with
    the key in OpenAI's header."""
    r = await rig.ask(await rig.serving("claude-haiku-5-5", "anthropic", "https://api.anthropic.com.proxy.example/v1"))
    assert said_by(r)["message"]["content"] == "The case is open."
    (hit,) = rig.claude.hits
    sent = (hit.path, hit.headers.get("authorization"), hit.headers.get("x-api-key"))
    assert sent == ("/v1/chat/completions", f"Bearer {KEY}", None)


# A cache write is priced above the input (1.25), as Anthropic bills one.
CACHE_PRICES = {"cachedInputPerMillion": "0.125", "cacheWritePerMillion": "1.5625"}


@pytest.mark.parametrize(
    ("said", "price", "kept", "cost"),
    [
        # 1,000 at 1.25, 3,000 read at 0.125, 800 written at 1.5625 and 200 out at 10 per million.
        ((3000, 800), CACHE_PRICES, (4800, 3000, 800), Decimal("0.004875")),
        # A version that names no cache price bills reads and writes as input: 4,800 at 1.25 and 200 out.
        ((3000, 800), None, (4800, 3000, 800), Decimal("0.008000")),
        # A count below zero takes the summed input below zero with it: no input is kept, and the 200 out are billed.
        ((-5000, 0), CACHE_PRICES, (0, 0, 0), Decimal("0.002000")),
    ],
    ids=["read and written", "no cache price", "a negative read count"],
)
async def test_claudes_cache_reads_and_writes_are_counted_into_the_input_and_priced_apart(
    rig: Rig, said: tuple[int, int], price: dict[str, str] | None, kept: tuple[int, int, int], cost: Decimal
) -> None:
    """Claude's `input_tokens` leaves out what it read from and wrote to its cache, where OpenAI's count holds them:
    both are added to the input, reported apart, and priced at their own prices. No count is kept below zero."""
    rig.claude.usage = {
        "input_tokens": 1000,
        "cache_read_input_tokens": said[0],
        "cache_creation_input_tokens": said[1],
        "output_tokens": 200,
    }
    r = await rig.ask(await rig.serving("claude-haiku-5-5", price=price))
    assert r.status_code == 200, r.text
    usage = r.json()["usage"]
    assert usage["prompt_tokens"] == kept[0], usage
    assert usage["prompt_tokens_details"] == {"cached_tokens": kept[1], "cache_write_tokens": kept[2]}, usage
    (call,) = await rig.models.calls(rig.key_id)
    counted = (call["inputTokens"], call["cachedInputTokens"], call["cacheWriteTokens"], call["outputTokens"])
    assert counted == (*kept, 200), call
    assert Decimal(call["cost"]) == cost == await rig.models.spent(rig.key_id)


async def test_a_claude_streams_cache_counts_are_kept_and_priced(rig: Rig) -> None:
    """Claude says what the prompt read from and wrote to its cache at the start of a stream: one its caller closes
    keeps those counts, priced as a plain call's, with the output as far as it was written."""
    rig.claude.usage = {
        "input_tokens": 1000,
        "cache_read_input_tokens": 3000,
        "cache_creation_input_tokens": 800,
        "output_tokens": 200,
    }
    rig.claude.steps = ["unfinished"]
    body = {
        "model": await rig.serving("claude-haiku-5-5", price=CACHE_PRICES),
        "stream": True,
        "messages": ASKED,
    }
    await hangs_up(rig.models, body, {"Authorization": f"Bearer {rig.secret}", **LOCAL}, after=1)
    row = await one_row(rig.models, rig.key_id)
    counted = (row["reason"], row["inputTokens"], row["cachedInputTokens"], row["cacheWriteTokens"])
    assert counted == ("client_closed", 4800, 3000, 800) and row["outputTokens"] > 0, row
    # 1,000 at 1.25, 3,000 read at 0.125 and 800 written at 1.5625 per million, and the output at 10.
    cost = Decimal("0.002875") + row["outputTokens"] * Decimal("0.00001")
    assert Decimal(row["cost"]) == cost == await rig.models.spent(rig.key_id)
