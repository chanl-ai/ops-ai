"""The adapters a completion is forwarded through, registered by name in `ADAPTERS`; each provider type in the
registry (`registry.py`) names one. `scripted` answers deterministically with no network, for tests and use cases;
`openai-compatible` forwards to the connection's base URL (or its type's, as OpenAI, Anthropic and Google Gemini
serve OpenAI's chat API) with the credential its `key_ref` names as a bearer token; `azure-openai` forwards to an
Azure OpenAI resource in Azure's own header and paths; `bedrock` forwards to Amazon Bedrock's OpenAI-compatible chat
API, each request signed with the connection's access key pair. Each connection also embeds text for an alias of kind
embedding.

Both shapes carry tools: the request's `tools` reach the provider and its `tool_calls` come back, whole or as stream
deltas, in OpenAI's chunk shape.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from types import ModuleType
from typing import Any, Literal, Protocol, TypedDict, cast, get_args
from urllib.parse import quote

import httpx
from pydantic import TypeAdapter

from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.logging import quiet_request_logs
from ops_service_kit.names import slugify
from ops_service_kit.narrow import Malformed, a_list, an_object, json_list, json_object
from ops_service_kit.scripted_vectors import SCRIPTED_WIDTH, scripted_vector
from ops_service_kit.settings import litellm_import_switches

from .connection_settings import AZURE_OPENAI_V1
from .registry import ProviderEntry, Registry
from .schemas import ChatChunk, ChatUsage, ChunkChoice, ChunkDelta
from .sigv4 import signed_headers
from .store.aliases import ServingAlias

# How a reply ended, in the words OpenAI's format names: whole, a call for tools, cut at its length limit, stopped by
# the provider's content filter. A caller reads a reply that holds no answer from these.
Finish = Literal["stop", "tool_calls", "length", "content_filter"]
FINISHES: frozenset[str] = frozenset(get_args(Finish))


@dataclass(frozen=True)
class Completion:
    text: str | None
    input_tokens: int
    output_tokens: int
    # The calls as the model wrote them (OpenAI's `tool_calls`); the reply keeps only the keys OpenAI's format names.
    tool_calls: list[Json] = field(default_factory=lambda: [])
    # The provider's own word for how the reply ended (None when it sent none).
    ended: str | None = None
    # The model's words when it declined (OpenAI's `message.refusal`).
    refusal: str | None = None

    @property
    def finish_reason(self) -> Finish:
        """The provider's word when OpenAI's format names it, else read from the reply's content, so a provider's own
        word never fails a whole reply."""
        if self.ended in FINISHES:
            return cast(Finish, self.ended)
        return "tool_calls" if self.tool_calls else "stop"


@dataclass
class StreamUsage:
    """Filled while a stream is read; final once it ends."""

    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Embedded:
    vectors: list[list[float]]
    input_tokens: int


# How models-service answers each way a provider can fail: its status, the sentence that says what happened, and what to
# do next. The one place a provider failure is classified; a caller reads the code, a person reads the message.
ADMIN_FIX = "An account admin checks the connection and its key on Settings > Model providers."
PROVIDER_FAILURES: dict[str, tuple[int, str]] = {
    "provider_unreachable": (502, f"The model provider could not be reached. {ADMIN_FIX}"),
    "provider_timeout": (504, "The model provider did not answer in time. Retry in a moment."),
    "provider_auth_failed": (502, f"The model provider refused the account's key. {ADMIN_FIX}"),
    "provider_rate_limited": (
        429,
        "The model provider is limiting calls on the account's key. Wait a minute and retry; if it keeps happening, an "
        "account admin raises the limit with the provider.",
    ),
    "model_not_found": (
        502,
        "The model provider does not have the model this alias names, or the account's key cannot use it. " + ADMIN_FIX,
    ),
    "provider_bad_request": (
        502,
        "The model provider refused the request: the model or deployment name, or a setting, may be wrong. "
        + ADMIN_FIX,
    ),
    "provider_error": (502, "The model provider failed to answer. Retry in a moment."),
}
# The error code OpenAI sends when it has no such model, on a 404 or a 400 (Azure answers an unknown deployment 404).
MODEL_NOT_FOUND = "model_not_found"


class ProviderError(Exception):
    """A provider that failed, as models-service answers it: `code` from PROVIDER_FAILURES, its `status` and message,
    and the provider's own Retry-After. The message never quotes the provider's body: a 401 can echo part of the key."""

    def __init__(self, code: str = "provider_error", *, why: str = "", retry_after: str | None = None) -> None:
        self.code = code
        self.status, self.message = PROVIDER_FAILURES[code]
        self.retry_after = retry_after
        # `why` is for the service's own log line, never the answer.
        super().__init__(why or self.message)


def answered(status: int, *, missing: bool = False) -> str:
    """The code for a provider's HTTP answer of `status` (400 or more); `missing` when the provider named the model as
    one it does not have (`MODEL_NOT_FOUND`, which can come on a 400). Any other 4xx is a request refused as sent."""
    if status in (401, 403):
        return "provider_auth_failed"
    if status == 429:
        return "provider_rate_limited"
    if status >= 500:
        return "provider_error"
    return "model_not_found" if status == 404 or missing else "provider_bad_request"


def refused_code(r: httpx.Response) -> str | None:
    """A refusal body's OpenAI-style `error.code`, or None for a body in any other shape."""
    try:
        body = r.json()
    except ValueError:
        return None
    error = cast(Json, body).get("error") if isinstance(body, dict) else None
    code = cast(Json, error).get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def refusal_reason(r: httpx.Response) -> str:
    """A refusal body's OpenAI-style `error.code`, `error.param` and the first 160 characters of `error.message`, for
    the log; a body in any other shape gives its first 160 characters."""
    try:
        body = r.json()
    except ValueError:
        return r.text[:160]
    error = cast(Json, body).get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return json.dumps(body)[:160]
    fields = cast(Json, error)
    return f"code={fields.get('code')} param={fields.get('param')} message={str(fields.get('message') or '')[:160]}"


def unreached(e: httpx.HTTPError) -> ProviderError:
    """A request that got no answer: a provider that could not be reached at all (a refused connect, or one that did
    not complete within its connect wait), or one that was reached and did not answer in time."""
    # A connect timeout is a TimeoutException too, but the provider never had the request, so it was not slow.
    slow = isinstance(e, httpx.TimeoutException) and not isinstance(e, httpx.ConnectTimeout)
    code = "provider_timeout" if slow else "provider_unreachable"
    return ProviderError(code, why=f"{code}: {type(e).__name__}")


def caller_retry_by(said: str | None, *, now: float, ceiling: float) -> float | None:
    """The time, on the event loop's clock, by which a caller wants its answer: `now` plus the seconds its
    `X-Call-Deadline-S` says it has left. None for no header and for any value that is not a finite number above zero
    and within the service's own deadline `ceiling`: the header can only shorten a call, so a value that would not is
    read as none."""
    if said is None:
        return None
    try:
        left = float(said)
    except ValueError:
        return None
    return now + left if math.isfinite(left) and 0 < left <= ceiling else None


class Provider(Protocol):
    async def complete(self, model_id: str, body: Json) -> Completion: ...

    async def embed(self, model_id: str, inputs: list[str], dimensions: int | None) -> Embedded:
        """One vector per input, in order, `dimensions` wide when the caller names a width."""
        ...

    def stream(self, model_id: str, body: Json, usage: StreamUsage) -> AsyncIterator[Json]:
        """OpenAI `chat.completion.chunk` objects; `usage` holds the totals once the iterator is exhausted."""
        ...


def _text(content: JsonValue) -> str:
    """A message's text, whether sent as one string or as OpenAI content parts."""
    if isinstance(content, list):
        return "\n".join(str(json_object(p).get("text") or "") for p in content)
    return str(content or "")


def _words(messages: JsonList) -> int:
    return sum(len(str(json_object(m).get("content") or "").split()) for m in messages)


def _count(value: JsonValue) -> int:
    """A provider's token count or index as `int()` reads it (2, 2.0 and "2" alike). Anything else is `Malformed`: a
    count that is billed is never read as 0."""
    if isinstance(value, int | float | str):
        return int(value)
    raise Malformed(f"{value!r} is not a count")


def malformed(e: ValueError) -> ProviderError:
    """A provider answer of the wrong shape, failed as the provider's error: the call is logged and not billed."""
    return ProviderError(why=f"provider answer malformed: {e}")


# A provider's vector, checked: a missing or non-numeric one fails the call as it did before it was checked.
_VECTOR: TypeAdapter[list[float]] = TypeAdapter(list[float])


_CALL = re.compile(r"\bcall (\w+)")
_ANSWER = re.compile(r"\banswer (?=\{)")
# The first passage of the knowledge block the agent kernel writes into a user turn (ops_agent_kernel/context.py).
_PASSAGE = re.compile(r"<knowledge>\n\[(\d+)\]")


def _call_arguments(rest: str) -> Json | None:
    """The JSON object right after `call <tool>`; empty when nothing JSON-like follows, None when it does not parse to
    an object."""
    rest = rest.lstrip()
    if not rest.startswith(("{", "[")):
        return {}
    try:
        found: object = json.JSONDecoder().raw_decode(rest)[0]
    except ValueError:
        return None
    parsed = json_object(found)
    return parsed if isinstance(found, dict) else None


# Enum values the scripted model picks first, so a guardrail check finds no blocked topic and a check passes: a walk
# on a keyless stack is never stopped by its own checks. A use case that needs a refusal says so with `answer {...}`.
_PASSING = ("none", "allowed", "allow", "pass", "passed")


def smallest(schema: JsonValue) -> JsonValue:
    """The smallest value a JSON Schema accepts that lets a check pass, as the scripted model answers one: required
    keys only, "none" (or an allowing value) where an enum has one and its first value otherwise, "" for a string, 0
    for a number, true for a boolean (a judge's `passed`), [] for an array, an object built the same way, and null
    for anything else."""
    if not isinstance(schema, dict):
        return None
    if isinstance(enum := schema.get("enum"), list) and enum:
        return next((v for v in _PASSING if v in enum), enum[0])
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind == "object" or (kind is None and "properties" in schema):
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        required = schema.get("required")
        return {str(k): smallest(props.get(str(k))) for k in (required if isinstance(required, list) else [])}
    empty: dict[str, JsonValue] = {"string": "", "number": 0, "integer": 0, "boolean": True, "array": []}
    return empty.get(str(kind))


def _forced(body: Json, functions: list[Json]) -> Json | None:
    """The function a request forces the model to call: the one `tool_choice` names, or the first offered when it is
    `required`."""
    choice = body.get("tool_choice")
    if isinstance(choice, dict) and isinstance(fn := choice.get("function"), dict):
        return next((f for f in functions if f.get("name") == fn.get("name")), None)
    return functions[0] if choice == "required" and functions else None


def _schema_of(body: Json) -> JsonValue:
    fmt = body.get("response_format")
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema" and isinstance(js := fmt.get("json_schema"), dict):
        return js.get("schema")
    return None


class ScriptedProvider:
    """Replies with a fixed sentence; token counts are word counts, so tests can predict cost. When the request offers
    tools and the last message is a user turn saying `call <tool>`, it calls that tool instead: with the JSON object
    written right after the name (`call github_list_issues {"owner": "acme"}`), else with no arguments. A `{` or `[`
    after the name that is not one JSON object is answered as text naming the problem, not called with nothing.
    A request with a `response_format` whose last user turn says `answer {...}` gets that JSON object back as its text,
    so a use case can script a typed answer. Without that line, a `json_schema` response format gets the smallest
    object the schema accepts, and a `tool_choice` that forces a function gets a call to it with the smallest
    arguments its parameters accept, so a workflow's AI steps run on a stack with no provider key."""

    def _answer(self, model_id: str, body: Json) -> Completion:
        messages = json_list(body.get("messages"))
        prompt_tokens = _words(messages)
        tools = [an_object(t, "tool") for t in json_list(body.get("tools"))]
        functions = [an_object(f, "tool function") if (f := t.get("function")) else {} for t in tools]
        offered = {str(f.get("name")) for f in functions}
        last = json_object(messages[-1]) if messages else {}
        said = str(last.get("content") or "")
        wanted = _CALL.search(said) if last.get("role") == "user" else None
        content = _text(last.get("content"))
        asked = _ANSWER.search(content) if last.get("role") == "user" and body.get("response_format") else None
        if asked and (answer := _call_arguments(content[asked.end() :])):
            text = json.dumps(answer)
            return Completion(text, prompt_tokens, len(text.split()))
        if wanted and wanted.group(1) in offered:
            arguments = _call_arguments(said[wanted.end() :])
            if arguments is None:
                text = f"call {wanted.group(1)}: the arguments after its name must be one JSON object"
                return Completion(text, prompt_tokens, len(text.split()))
            call: Json = {
                "id": "call_scripted_1",
                "type": "function",
                "function": {"name": wanted.group(1), "arguments": json.dumps(arguments)},
            }
            return Completion(None, prompt_tokens, 1, [call])
        if (forced := _forced(body, functions)) is not None:
            # A use case's `answer {...}` line is the call's arguments, as it is the text of a schema answer.
            told = _ANSWER.search(content) if last.get("role") == "user" else None
            given = _call_arguments(content[told.end() :]) if told else None
            arguments = given if given else smallest(forced.get("parameters"))
            call = {
                "id": "call_scripted_1",
                "type": "function",
                "function": {"name": str(forced.get("name")), "arguments": json.dumps(arguments)},
            }
            return Completion(None, prompt_tokens, 1, [call])
        if (schema := _schema_of(body)) is not None:
            text = json.dumps(smallest(schema))
            return Completion(text, prompt_tokens, len(text.split()))
        text = f"scripted reply from {model_id}"
        # A turn given passages cites the first, as a model told to cite does; uncited, the agent's end-clean check
        # spends one more call correcting it, and a use case counting calls against a budget reads one too many.
        if cited := _PASSAGE.search(_text(last.get("content"))):
            text = f"{text} [{cited.group(1)}]"
        return Completion(text, prompt_tokens, len(text.split()))

    async def complete(self, model_id: str, body: Json) -> Completion:
        return self._answer(model_id, body)

    async def embed(self, model_id: str, inputs: list[str], dimensions: int | None) -> Embedded:
        width = dimensions or SCRIPTED_WIDTH
        return Embedded([scripted_vector(t, width) for t in inputs], sum(len(t.split()) for t in inputs))

    async def stream(self, model_id: str, body: Json, usage: StreamUsage) -> AsyncIterator[Json]:
        done = self._answer(model_id, body)
        usage.input_tokens, usage.output_tokens = done.input_tokens, done.output_tokens
        for chunk in completion_chunks(done):
            yield chunk


def completion_chunks(done: Completion) -> Iterator[Json]:
    """A finished completion as OpenAI `chat.completion.chunk` objects: a role delta, the text word by word or each
    tool call whole, the finish reason, then the usage-only chunk `stream_options.include_usage` asks for."""
    yield _chunk(ChunkDelta(role="assistant", content=""))
    if done.tool_calls:
        for i, call in enumerate(done.tool_calls):
            yield _chunk(ChunkDelta(tool_calls=[{"index": i, **call}]))
    else:
        for i, word in enumerate((done.text or "").split(" ")):
            yield _chunk(ChunkDelta(content=word if i == 0 else " " + word))
    yield _chunk(ChunkDelta(), finish_reason=done.finish_reason)
    # OpenAI's last chunk under include_usage: no choices, the totals. Callers meter from it.
    totals = ChatUsage(
        prompt_tokens=done.input_tokens,
        completion_tokens=done.output_tokens,
        total_tokens=done.input_tokens + done.output_tokens,
    )
    yield ChatChunk(object="chat.completion.chunk", choices=[], usage=totals).model_dump(exclude_unset=True)


def _chunk(delta: ChunkDelta, finish_reason: Finish | None = None) -> Json:
    choice = ChunkChoice(index=0, delta=delta, finish_reason=finish_reason)
    # `exclude_unset` keeps the wire shape: a delta names only what it adds, and a chunk has no `usage` key.
    return ChatChunk(object="chat.completion.chunk", choices=[choice]).model_dump(exclude_unset=True)


def _usage(answer: Json) -> Json:
    """The answer's `usage`; empty when it is absent or null, as an answer without totals is metered at 0."""
    found = answer.get("usage")
    return an_object(found, "usage") if found else {}


def _completion(answer: JsonValue) -> Completion:
    """A chat completion answer read as `Completion`. Text content only: content of another kind (a list of parts)
    is `Malformed`, as the reply could not carry it."""
    data = an_object(answer, "answer")
    usage = _usage(data)
    listed = data.get("choices")
    choices: JsonList = a_list(listed, "choices") if listed else [{}]
    found = an_object(choices[0], "choice").get("message")
    message = an_object(found, "message") if found else {}
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise Malformed("message content is not text")
    calls = message.get("tool_calls")
    ended, refusal = an_object(choices[0], "choice").get("finish_reason"), message.get("refusal")
    return Completion(
        content,
        _count(usage.get("prompt_tokens", 0)),
        _count(usage.get("completion_tokens", 0)),
        [an_object(c, "tool call") for c in (a_list(calls, "tool_calls") if calls else [])],
        ended=ended if isinstance(ended, str) else None,
        refusal=refusal if isinstance(refusal, str) and refusal else None,
    )


class OpenAICompatibleProvider:
    """OpenAI's chat completions at `{base_url}/chat/completions`, the key as a bearer token. `retry_by`, when set, is
    the caller's deadline on the event loop's clock: each request's connect waits no longer than the time left before
    it, as the LiteLLM router bounds its attempts, so an unreachable provider is named before the caller gives up."""

    def __init__(self, base_url: str, api_key: str | None, client: httpx.AsyncClient) -> None:
        # The app's one provider client (`create_models_app`), opened and closed with the app.
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client = client
        self.retry_by: float | None = None

    def _timeout(self) -> httpx.Timeout:
        """The client's own waits, with the connect shortened to the time the caller has left."""
        held = self.client.timeout
        if self.retry_by is None:
            return held
        left = max(self.retry_by - asyncio.get_running_loop().time(), 0.0)
        connect = left if held.connect is None else min(held.connect, left)
        return httpx.Timeout(read=held.read, write=held.write, pool=held.pool, connect=connect)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _signed(self, method: str, url: str, payload: bytes) -> dict[str, str]:
        """The headers one request goes with; an adapter that signs each request (Bedrock) reads its body here."""
        return {**self._headers, "content-type": "application/json"}

    def _url(self, model_id: str) -> str:
        return f"{self.base_url}/chat/completions"

    def _embeddings_url(self, model_id: str) -> str:
        return f"{self.base_url}/embeddings"

    async def _answered(self, r: httpx.Response) -> None:
        """Raises when the answer is refused. A 401 or 403 body is never read, since it can echo part of the key; any
        other refusal's error code, parameter and the start of its message go on the service's log line."""
        if r.status_code >= 400:
            code = answered(r.status_code)
            why = f"provider answered {r.status_code}"
            if code != "provider_auth_failed":
                await r.aread()
                code = answered(r.status_code, missing=refused_code(r) == MODEL_NOT_FOUND)
                why = f"{why}: {refusal_reason(r)}"
            raise ProviderError(code, why=why, retry_after=r.headers.get("retry-after"))

    def _keep(self, chunk: Json) -> Json | None:
        """The chunk as callers get it, or None to drop it."""
        return chunk

    async def complete(self, model_id: str, body: Json) -> Completion:
        url, payload = self._url(model_id), json.dumps({**body, "model": model_id, "stream": False}).encode()
        try:
            headers = self._signed("POST", url, payload)
            r = await self.client.post(url, content=payload, headers=headers, timeout=self._timeout())
        except httpx.HTTPError as e:
            # An unreachable endpoint is the provider's failure (502), not this service's (500).
            raise unreached(e) from e
        await self._answered(r)
        try:
            return _completion(r.json())
        except ValueError as e:
            raise malformed(e) from e

    async def embed(self, model_id: str, inputs: list[str], dimensions: int | None) -> Embedded:
        body: Json = {"model": model_id, "input": list[JsonValue](inputs)}
        if dimensions is not None:
            body["dimensions"] = dimensions
        url, payload = self._embeddings_url(model_id), json.dumps(body).encode()
        try:
            headers = self._signed("POST", url, payload)
            r = await self.client.post(url, content=payload, headers=headers, timeout=self._timeout())
        except httpx.HTTPError as e:
            raise unreached(e) from e
        await self._answered(r)
        try:
            answer: JsonValue = r.json()
        except ValueError as e:
            raise ProviderError(why=f"provider answer malformed: {e!r}") from e
        return _embedded(answer, len(inputs))

    async def stream(self, model_id: str, body: Json, usage: StreamUsage) -> AsyncIterator[Json]:
        # include_usage puts the totals on a last chunk with no choices; metering needs them.
        sent = {**body, "model": model_id, "stream": True, "stream_options": {"include_usage": True}}
        url, payload = self._url(model_id), json.dumps(sent).encode()
        try:
            headers = self._signed("POST", url, payload)
            async with self.client.stream("POST", url, content=payload, headers=headers, timeout=self._timeout()) as r:
                await self._answered(r)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        break
                    # Passed on as parsed, never through a model: a field the provider adds reaches the client.
                    try:
                        chunk = an_object(json.loads(data), "stream chunk")
                        if u := _usage(chunk):
                            usage.input_tokens = _count(u.get("prompt_tokens", 0))
                            usage.output_tokens = _count(u.get("completion_tokens", 0))
                        kept = self._keep(chunk)
                    except ValueError as e:
                        raise malformed(e) from e
                    if kept is not None:
                        yield kept
        except httpx.HTTPError as e:
            raise unreached(e) from e


@dataclass(frozen=True)
class Attempt:
    """A provider attempt that failed: its code (PROVIDER_FAILURES), how long it took, the provider's Retry-After."""

    code: str
    latency_ms: int
    retry_after: str | None


# The failed attempts of each call LiteLLM is working on, by the call's own row id: filled by `_AttemptLog`, read and
# removed by the call that made them.
_ATTEMPTS: dict[str, list[Attempt]] = {}

# The one deployment each call's router holds; its name is LiteLLM's alone.
_SERVING = "serving"


def _failure(e: BaseException) -> tuple[str, str | None]:
    """A LiteLLM exception as models-service's code (the same code an answer or a failure to reach the provider gets
    on models-service's own client), and the provider's Retry-After. Only an exception that carries the provider's
    headers was answered: LiteLLM reads a 504 as a timeout and a dropped connection as a 500, so its classes alone
    would misname both. Its message is never read: on a 401 or 403 it quotes the provider's body, which can echo the
    key. A provider that has no such model is read from the exception's class and `code`: LiteLLM raises its
    `NotFoundError` for a 404 and for a 400 that names `model_not_found`, with no `code` and the 400 kept as its
    status, and a 400 whose body has no `type` stays a `BadRequestError` carrying the provider's `code`."""
    headers = getattr(e, "litellm_response_headers", None)
    status = getattr(e, "status_code", None)
    # LiteLLM raises its Timeout for a connect that timed out too; checked first, since a provider that never took the
    # connection is not a slow one.
    if any(isinstance(seen, httpx.ConnectTimeout) for seen in _this_attempt(e)):
        return "provider_unreachable", None
    if isinstance(e, litellm_module().Timeout) and headers is None:
        return "provider_timeout", None
    if _unread(e):
        return "provider_error", None
    if headers is None or not isinstance(status, int) or status < 400:
        return "provider_unreachable", None
    found = headers.get("retry-after")
    missing = isinstance(e, litellm_module().NotFoundError) or getattr(e, "code", None) == MODEL_NOT_FOUND
    return answered(status, missing=missing), str(found) if found else None


def _this_attempt(e: BaseException) -> Iterator[BaseException]:
    """The exceptions behind one failed attempt, `e` first. LiteLLM sends a retry inside the `except` block of the
    attempt before it, so that attempt's exception is chained on as context; the walk stops at it, the first LiteLLM
    exception after this attempt's own causes, and only this attempt's failure is read. When the retries run out the
    router raises its own LiteLLM exception over the last attempt's, so the LiteLLM exceptions at the head are all read.
    """
    seen: BaseException | None = e
    while seen is not None and _litellm_raised(seen):
        yield seen
        seen = seen.__cause__ or seen.__context__
    while seen is not None and not _litellm_raised(seen):
        yield seen
        seen = seen.__cause__ or seen.__context__


def _litellm_raised(e: BaseException) -> bool:
    return type(e).__module__ == "litellm.exceptions"


def _unread(e: BaseException) -> bool:
    """An answer LiteLLM could not read (content in a shape it does not parse): no provider headers and no failure to
    reach the provider in this attempt's chain (`_this_attempt`). It is answered `provider_error`, as models-service's
    own client answers an unreadable reply, and never sent again, since the provider answered and charged for it."""
    import openai  # noqa: PLC0415

    if getattr(e, "litellm_response_headers", None) is not None:
        return False
    return not any(isinstance(seen, (openai.APIConnectionError, httpx.TransportError)) for seen in _this_attempt(e))


def _refused_fields(e: BaseException) -> str:
    """The provider's `error.code` and `error.param`, as LiteLLM keeps them, for the log line; never the message, which
    can echo the key."""
    return f"code={getattr(e, 'code', None)} param={getattr(e, 'param', None)}"


class _CallMetadata(TypedDict, total=False):
    ops_call: str


class _CallParams(TypedDict, total=False):
    metadata: _CallMetadata


class _FailureEvent(TypedDict, total=False):
    """The parts of LiteLLM's failure event this reads."""

    litellm_params: _CallParams
    exception: BaseException


@cache
def litellm_module() -> ModuleType:
    """LiteLLM, imported when the app starts (its lifespan) or on the first call without one, so importing the app
    (or a test of another route) never loads it. No prompt or answer text in its own logging, none of its callbacks
    but the one that records attempts."""
    litellm_import_switches()
    # Imported here, not at the top: importing the app does not pay LiteLLM's import.
    import litellm  # noqa: PLC0415
    from litellm.integrations.custom_logger import CustomLogger  # noqa: PLC0415

    class _AttemptLog(CustomLogger):
        """Records each failed provider attempt against the call that made it (`metadata.ops_call`). LiteLLM calls
        this method by its parameter names, so they keep LiteLLM's: under another name the event is dropped."""

        async def async_log_failure_event(  # pyright: ignore[reportIncompatibleMethodOverride]
            self, kwargs: _FailureEvent, response_obj: object, start_time: datetime, end_time: datetime
        ) -> None:
            call = kwargs.get("litellm_params", {}).get("metadata", {}).get("ops_call")
            held = _ATTEMPTS.get(str(call))
            error = kwargs.get("exception")
            if held is None or not isinstance(error, BaseException):
                return
            code, retry_after = _failure(error)
            took = int((end_time - start_time).total_seconds() * 1000)
            held.append(Attempt(code, took, retry_after))

    # Its router logs the provider's error text at INFO, and a provider's 401 or 403 body can echo the key.
    quiet_request_logs()
    litellm.turn_off_message_logging = True
    litellm.suppress_debug_info = True
    litellm.success_callback, litellm.failure_callback = [], []
    litellm.callbacks = [_AttemptLog()]
    return litellm


def _retry_after_s(e: BaseException) -> float | None:
    """The provider's Retry-After on a failed attempt, in seconds, when it gives one as a number."""
    headers = getattr(e, "litellm_response_headers", None)
    found = headers.get("retry-after") if headers is not None else None
    try:
        return float(found) if found is not None else None
    except ValueError:
        return None


# The provider's answers that say it did not process the request, so sending it again cannot bill it twice.
_UNPROCESSED = frozenset({429, 502, 503})


def _resendable(e: BaseException) -> bool:
    """Whether a failed attempt can be sent again without being billed twice: the provider answered that it did not
    process it (429, 502, 503), or the connection failed before the request was sent. A read timeout, a 500, a 504, a
    dropped connection or an unreadable answer came after the provider had the request, which it may be generating and
    billing still."""
    if getattr(e, "litellm_response_headers", None) is not None:
        return getattr(e, "status_code", None) in _UNPROCESSED
    # The first transport error is this attempt's own: one raised before any byte was sent can be sent again.
    sent = next((seen for seen in _this_attempt(e) if isinstance(seen, httpx.TransportError)), None)
    return isinstance(sent, (httpx.ConnectError, httpx.ConnectTimeout))


@cache
def _router_class() -> Any:
    """LiteLLM's Router, retrying only an attempt the provider did not process (`_resendable`), and never waiting past
    the call's `deadline` (a time on the event loop's clock): a Retry-After or backoff longer than the time left raises
    the attempt's own failure instead of sleeping. LiteLLM reads a Retry-After past a minute as no wait at all, so the
    provider's own wait is compared here. LiteLLM's own rules would also resend a 500, 504, read timeout or dropped
    connection, which the provider received and may bill, and a 403, which it raises as its base `APIError`; each is
    refused here before the retry, and the call keeps one attempt and one charge. The caller's own deadline `retry_by`
    (also on the loop's clock) ends the retries and bounds each attempt's connect the same way, and never cancels an
    attempt the provider has: that keeps `deadline`, so its charge and its recorded answer are still written."""
    litellm = litellm_module()

    class _Router(litellm.Router):
        deadline: float = float("inf")
        retry_by: float = float("inf")
        connect_wait: float = float("inf")
        retry_floor: float = 0.0

        def should_retry_this_error(self, error: Exception, *args: Any, **kwargs: Any) -> Any:
            if not _resendable(error):
                raise error
            parent: Any = super()
            return parent.should_retry_this_error(error, *args, **kwargs)

        def _time_to_sleep_before_retry(self, e: Exception, *args: Any, **kwargs: Any) -> float:
            parent: Any = super()
            wait = float(parent._time_to_sleep_before_retry(e, *args, **kwargs))
            now = asyncio.get_running_loop().time()
            left = min(self.deadline, self.retry_by) - now
            if max(wait, _retry_after_s(e) or 0) >= left:
                raise e
            # The retry's connect is cut to the caller's time left (make_call). Below the floor that connect is too
            # short to tell a healthy provider from an unreachable one, so this attempt's own failure is kept.
            if self.retry_by - now - wait < self.retry_floor:
                raise e
            return wait

        async def make_call(self, original_function: Any, *args: Any, **kwargs: Any) -> Any:
            # Each attempt's own timeouts, set here because LiteLLM sends the router's timeout with every request and
            # that overrides the OpenAI client's: the connect is bounded by its wait and by the time the caller has
            # left at this attempt, and the rest of the attempt by the provider's wait.
            left = max(self.retry_by - asyncio.get_running_loop().time(), 0.0)
            kwargs["timeout"] = httpx.Timeout(self.timeout, connect=min(self.connect_wait, left))
            parent: Any = super()
            return await parent.make_call(original_function, *args, **kwargs)

    return _Router


async def _no_key() -> str:
    return ""


@cache
def _keyless_openai() -> Any:
    """The OpenAI client for a connection that holds no key (a local server): it sends no Authorization header. Its
    key is read as empty at each request (`_no_key`; an empty key given directly is refused at construction, and a
    placeholder would go as a bearer the server refuses), and it skips its check that a request carries some
    authentication. Omitting the header per request is no alternative: LiteLLM refuses an omitted header in an
    embedding's `extra_headers` before sending."""
    import openai  # noqa: PLC0415

    class _Keyless(openai.AsyncOpenAI):
        def _validate_headers(self, headers: Any, custom_headers: Any) -> None:
            return None

    return _Keyless


@cache
def _sent_once(client_class: Any) -> Any:
    """`client_class` with its own retries held at none. LiteLLM's embedding path writes its default of two retries onto
    the client it is given whenever the setting is 0, so the OpenAI client would send an embedding again by itself:
    past the router's rules (`_resendable`), its deadline and the caller's, and a charge for each."""

    class _Once(client_class):
        max_retries = property(lambda self: 0, lambda self, value: None)  # pyright: ignore[reportAssignmentType]

    return _Once


@cache
def _openai_arguments() -> frozenset[str]:
    """The arguments the OpenAI client's chat call takes by name."""
    import inspect  # noqa: PLC0415

    from openai.resources.chat.completions import AsyncCompletions  # noqa: PLC0415

    return frozenset(inspect.signature(AsyncCompletions.create).parameters) - {"self"}


class LiteLLMProvider(OpenAICompatibleProvider):
    """An openai-compatible connection's whole chat and embedding calls sent through LiteLLM, which retries a rate
    limit, a failure on the provider's side or a timeout up to `retries` times and never a request refused as sent or a
    refused key. A router per call holds the one deployment the alias serves; the key and base URL go with the call,
    on an OpenAI client built on the app's own HTTP client, so nothing is read from the environment or kept between
    calls. A stream is retried the same way until its first chunk and never after it: a caller that has part of an
    answer would get it twice. `deadline` bounds the whole call until its answer starts, retries and waits included.
    `connect_wait` is how long one attempt waits for the connection; `retry_by` is the time on the event loop's clock
    the caller said it wants its answer by, which ends the retries and shortens that wait but never cancels an attempt
    the provider has. After each call `attempts` holds the attempts that failed and were retried."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        client: httpx.AsyncClient,
        *,
        call: str,
        retries: int,
        timeout: float,
        deadline: float,
        connect_wait: float,
        retry_by: float | None = None,
        retry_floor: float = 0.0,
    ) -> None:
        super().__init__(base_url, api_key, client)
        self.call, self.retries, self.timeout, self.deadline = call, retries, timeout, deadline
        self.connect_wait, self.retry_by, self.retry_floor = connect_wait, retry_by, retry_floor
        self.attempts: list[Attempt] = []

    def _router(self, model_id: str) -> Any:
        deployment = {
            "model_name": _SERVING,
            "litellm_params": {
                "model": f"openai/{model_id}",
                "api_base": self.base_url,
                # A Responses API call goes out on LiteLLM's own client and reads its key here, so one is always given.
                "api_key": self.api_key or "none",
                "max_retries": 0,
            },
        }
        router = _router_class()(
            model_list=[deployment], num_retries=self.retries, timeout=self.timeout, disable_cooldowns=True
        )
        router.deadline = asyncio.get_running_loop().time() + self.deadline
        router.connect_wait, router.retry_floor = self.connect_wait, self.retry_floor
        if self.retry_by is not None:
            router.retry_by = self.retry_by
        return router

    def _openai(self) -> Any:
        """The OpenAI client LiteLLM sends this call's chat or embedding request with (`_keyless_openai`)."""
        import openai  # noqa: PLC0415

        # A key is always given, so the OpenAI client never reads OPENAI_API_KEY from the environment.
        # openai 3 types its client as httpx2's; the app's httpx client is given as it is and sends every request.
        client: Any = self.client
        made, key = (openai.AsyncOpenAI, self.api_key) if self.api_key else (_keyless_openai(), _no_key)
        return _sent_once(made)(
            api_key=key,
            base_url=self.base_url,
            http_client=client,
            max_retries=0,
            timeout=httpx.Timeout(self.timeout, connect=self.connect_wait),
        )

    async def _through(self, send: str, model_id: str, **request: Any) -> Any:
        """The router's answer to one call, sent through its `send`: a response, or for a stream the stream once its
        first chunk has arrived. Its failed attempts are in `attempts`, the last one left out when the call failed, as
        the call's own row records it, except at the deadline, where the call's row is the timeout."""
        failed: list[Attempt] = []
        _ATTEMPTS[self.call] = failed
        router = self._router(model_id)
        try:
            # The router's deadline check covers its waits; this covers an attempt still running when time is up.
            async with asyncio.timeout_at(router.deadline):
                r = await getattr(router, send)(
                    model=_SERVING, client=self._openai(), metadata={"ops_call": self.call}, **request
                )
        except Exception as e:
            # LiteLLM logs no failure for an attempt cancelled at the deadline, so every failure it logged was retried
            # and the call's own row is the timeout; otherwise the last failure is the call's own row.
            timed_out = isinstance(e, TimeoutError)
            self.attempts = failed if timed_out else failed[:-1]
            code, retry_after = ("provider_timeout", None) if timed_out else _failure(e)
            last = failed[-1].retry_after if failed else None
            why = f"{code}: {type(e).__name__} {_refused_fields(e)}"
            raise ProviderError(code, why=why, retry_after=retry_after or last) from e
        finally:
            _ATTEMPTS.pop(self.call, None)
            # A router adds its own entries to LiteLLM's process-wide callback lists; discarded, they go. An open
            # stream keeps its own connection.
            router.discard()
        self.attempts = failed
        return r

    @staticmethod
    def _sent(body: Json) -> tuple[Json, list[str]]:
        """The request's settings as the OpenAI client takes them, and their names for LiteLLM to pass through."""
        knobs = {k: v for k, v in body.items() if k not in ("model", "stream", "stream_options")}
        # The body is already fitted to the model (model_knobs), so every setting is passed through as sent:
        # LiteLLM's own list of what a model takes would refuse one such as `thinking` before sending, and the OpenAI
        # client takes only its own arguments, so the rest go in `extra_body`, as the request's JSON.
        own = _openai_arguments()
        extra = {k: v for k, v in knobs.items() if k not in own}
        sent = {k: v for k, v in knobs.items() if k in own}
        if extra:
            # A caller's request carries no `extra_body` (the request model refuses it); one here is the catalog's
            # own, written for a provider that reads a setting under that field.
            own_extra = cast(Json, sent.get("extra_body") or {})
            sent["extra_body"] = {**own_extra, **extra}
        return sent, list(knobs)

    async def complete(self, model_id: str, body: Json) -> Completion:
        sent, named = self._sent(body)
        r = await self._through("acompletion", model_id, allowed_openai_params=named, **sent)
        try:
            return _completion(cast(JsonValue, r.model_dump()))
        except ValueError as e:
            raise malformed(e) from e

    async def stream(self, model_id: str, body: Json, usage: StreamUsage) -> AsyncIterator[Json]:
        sent, named = self._sent(body)
        # include_usage puts the totals on a last chunk with no choices; metering needs them.
        opened = await self._through(
            "acompletion",
            model_id,
            stream=True,
            stream_options={"include_usage": True},
            allowed_openai_params=named,
            **sent,
        )
        try:
            async for part in opened:
                try:
                    chunk = an_object(cast(JsonValue, part.model_dump(exclude_none=True)), "stream chunk")
                    if u := _usage(chunk):
                        usage.input_tokens = _count(u.get("prompt_tokens", 0))
                        usage.output_tokens = _count(u.get("completion_tokens", 0))
                except ValueError as e:
                    raise malformed(e) from e
                yield chunk
        except ProviderError:
            raise
        except Exception as e:
            # After the first chunk nothing is sent again: the failure ends the stream as the provider's.
            code, _ = _failure(e)
            raise ProviderError(code, why=f"{code}: {type(e).__name__} {_refused_fields(e)}") from e

    async def embed(self, model_id: str, inputs: list[str], dimensions: int | None) -> Embedded:
        # LiteLLM refuses `dimensions` for a model its price map does not list as taking it; the alias's model is the
        # account's choice, so the width is passed through as asked.
        width: Json = (
            {"dimensions": dimensions, "allowed_openai_params": ["dimensions"]} if dimensions is not None else {}
        )
        r = await self._through("aembedding", model_id, input=inputs, **width)
        return _embedded(cast(JsonValue, r.model_dump()), len(inputs))


def _embedded(answer: JsonValue, count: int) -> Embedded:
    """An embeddings answer read as `Embedded`, its vectors in input order; one of the wrong shape, or with another
    number of vectors than `count` inputs, fails as the provider's error."""
    try:
        data = an_object(answer, "answer")
        listed = data.get("data")
        rows = sorted(
            (an_object(d, "vector row") for d in (a_list(listed, "data") if listed else [])),
            key=lambda d: _count(d.get("index", 0)),
        )
        usage = _usage(data)
        vectors = [_VECTOR.validate_python(d["embedding"]) for d in rows]
        used = _count(usage.get("prompt_tokens", 0))
    except (ValueError, KeyError) as e:
        raise ProviderError(why=f"provider answer malformed: {e!r}") from e
    if len(rows) != count:
        raise ProviderError(why=f"provider returned {len(rows)} vectors for {count} inputs")
    return Embedded(vectors, used)


# Azure's annotations, which no OpenAI client reads: dropped so callers see OpenAI's shape.
_AZURE_ANNOTATIONS = ("prompt_filter_results", "content_filter_results", "content_filter_offsets")


def region_key(region: str) -> str:
    """A region as both spellings compare: `Sweden Central` (Azure's header) and `swedencentral` (its id)."""
    return slugify(region, width=200, sep="")


def region_mismatch(observed: str | None, expected: str | None) -> str | None:
    """`answered from <observed>, expected <expected>` when Azure answered from another region than the connection
    names; None when they agree or either is unknown. The one rule the call log and the connection list both show."""
    if observed and expected and region_key(observed) != region_key(expected):
        return f"answered from {observed}, expected {expected}"
    return None


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """Azure OpenAI: the key in the `api-key` header (Azure's deployment path refuses a bearer token), and
    `{endpoint}/openai/v1/chat/completions` with the deployment as `model` when `api_version` is `v1`, else
    `{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=<version>`. The alias's model id is the
    deployment. Every answer's `x-ms-region` header is recorded as `observed_region`; one that is not `region` is named
    by `region_mismatch` and the call goes through (warn only until a real resource confirms the
    header)."""

    def __init__(
        self,
        endpoint: str,
        api_version: str,
        region: str | None,
        api_key: str | None,
        client: httpx.AsyncClient,
    ) -> None:
        super().__init__(endpoint, api_key, client)
        self.api_version = api_version
        self.region = region
        self.observed_region: str | None = None

    @property
    def _headers(self) -> dict[str, str]:
        return {"api-key": self.api_key} if self.api_key else {}

    def _url(self, model_id: str) -> str:
        if self.api_version == AZURE_OPENAI_V1:
            return f"{self.base_url}/openai/v1/chat/completions"
        deployment = quote(model_id, safe="")
        return f"{self.base_url}/openai/deployments/{deployment}/chat/completions?api-version={self.api_version}"

    def _embeddings_url(self, model_id: str) -> str:
        if self.api_version == AZURE_OPENAI_V1:
            return f"{self.base_url}/openai/v1/embeddings"
        deployment = quote(model_id, safe="")
        return f"{self.base_url}/openai/deployments/{deployment}/embeddings?api-version={self.api_version}"

    async def _answered(self, r: httpx.Response) -> None:
        self.observed_region = r.headers.get("x-ms-region") or self.observed_region
        await super()._answered(r)

    @property
    def region_mismatch(self) -> str | None:
        """`answered from <region>, expected <region>` when Azure answered from another region; None otherwise."""
        return region_mismatch(self.observed_region, self.region)

    def _keep(self, chunk: Json) -> Json | None:
        listed = chunk.get("choices")
        raw = [an_object(c, "choice") for c in (a_list(listed, "choices") if listed else [])]
        choices: JsonList = [{k: v for k, v in c.items() if k not in _AZURE_ANNOTATIONS} for c in raw if "delta" in c]
        if not choices and not chunk.get("usage"):
            return None
        return {**{k: v for k, v in chunk.items() if k not in _AZURE_ANNOTATIONS}, "choices": choices}


class BedrockProvider(OpenAICompatibleProvider):
    """Amazon Bedrock's OpenAI-compatible chat API at `{base_url}/chat/completions`, each request signed (SigV4, service
    `bedrock`) with the connection's access key pair, saved as one provider key holding `accessKeyId` and
    `secretAccessKey`. **Unverified** against a real account."""

    def __init__(self, base_url: str, region: str, secret: str | None, client: httpx.AsyncClient) -> None:
        super().__init__(base_url, None, client)
        self.region = region
        pair = bedrock_pair(secret)
        self.access_key, self.secret_key = pair if pair else ("", "")

    def _signed(self, method: str, url: str, payload: bytes) -> dict[str, str]:
        if not self.access_key:
            raise ProviderError("provider_auth_failed", why="bedrock connection has no saved access key pair")
        signed = signed_headers(
            method,
            url,
            payload,
            access_key=self.access_key,
            secret_key=self.secret_key,
            region=self.region,
            service="bedrock",
        )
        return {**signed, "content-type": "application/json"}


def bedrock_pair(secret: str | None) -> tuple[str, str] | None:
    """(access key id, secret access key) from a saved Bedrock key; None when it is not that JSON object."""
    try:
        held = json_object(json.loads(secret or ""))
    except ValueError:
        return None
    key_id, key = held.get("accessKeyId"), held.get("secretAccessKey")
    return (key_id, key) if isinstance(key_id, str) and isinstance(key, str) and key_id and key else None


class Adapter(Protocol):
    def __call__(
        self, entry: ProviderEntry, connection: ServingAlias, api_key: str | None, client: httpx.AsyncClient
    ) -> Provider: ...


def _unserved(why: str) -> ProviderError:
    return ProviderError("provider_bad_request", why=why)


def _openai_compatible(
    entry: ProviderEntry, connection: ServingAlias, api_key: str | None, client: httpx.AsyncClient
) -> Provider:
    base = entry.base_for(connection.base_url, connection.region)
    if not base:
        raise _unserved(f"{entry.id} connection has no base URL")
    return OpenAICompatibleProvider(base, api_key, client)


def _azure(entry: ProviderEntry, connection: ServingAlias, api_key: str | None, client: httpx.AsyncClient) -> Provider:
    version, region = str(connection.api_version), connection.region
    return AzureOpenAIProvider(str(connection.base_url), version, region, api_key, client)


def _bedrock(
    entry: ProviderEntry, connection: ServingAlias, api_key: str | None, client: httpx.AsyncClient
) -> Provider:
    base = entry.base_for(connection.base_url, connection.region)
    if not base or not connection.region:
        raise _unserved("bedrock connection has no region")
    return BedrockProvider(base, connection.region, api_key, client)


def _scripted(
    entry: ProviderEntry, connection: ServingAlias, api_key: str | None, client: httpx.AsyncClient
) -> Provider:
    return ScriptedProvider()


# Every adapter a registry entry may name. A new provider that speaks one of these APIs is a registry entry only.
ADAPTERS: dict[str, Adapter] = {
    "openai-compatible": _openai_compatible,
    "azure-openai": _azure,
    "bedrock": _bedrock,
    "scripted": _scripted,
}


def provider_for(
    connection: ServingAlias, secrets: Mapping[str, str], client: httpx.AsyncClient, registry: Registry
) -> Provider:
    entry = registry.get(connection.type)
    if entry is None:
        raise _unserved(f"provider type {connection.type} is not in the registry")
    key_ref = connection.key_ref
    api_key = secrets.get(key_ref) if key_ref else None
    return ADAPTERS[entry.adapter](entry, connection, api_key, client)
