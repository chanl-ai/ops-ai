"""POST /v1/chat/completions, streaming and not, POST /v1/embeddings, GET /v1/models, and Azure OpenAI's two chat
paths, answered from a rule set.

When the request offers tools and its last message is the user's, the first rule whose `when` pattern matches that
message and whose `tool` is offered becomes a tool call with the rule's arguments (with `tools`, several calls in
one answer); a rule with `text` instead answers that text (a cited answer, or the not-in-the-knowledge-base reply).
A rule with `after` applies once a tool result is back: when the assistant's last call was that tool and the result
matches `result`, the rule's `tool` call or `text` follows, so a turn can chain reads. A rule with `refuse`
({"status": 429, "times": 1}) answers its first `times` matches per question with that status and an OpenAI error, then
as written: a provider that is busy once, so a reply fails part-way and the same request answers when made again.
A rule with `ends` ("cut_off", "empty", "declined" or "filtered") answers with a reply that holds no answer, the four
ways a real model's reply can end early: cut off at its output limit (`finish_reason` length, with the rule's tool call
or text stopped part-way), nothing at all, the model's refusal (`message.refusal`, the rule's `text` or a default), or
the provider's content filter. `ends_times` limits it to the first n matches per question and the rule then answers as
written, so a caller's second ask can succeed; without it every match ends early. A refusal is written on a
non-streamed reply only: models-service's stream has no field for it. `ends` is for a single call or a text, not
`tools`.
A rule with `told` applies only when the system prompt matches that pattern, so a reply can turn on what the caller told
the model (an agent's instructions, the runs a conversation started) as a real model's does.
Named groups in `when` (which
sees the knowledge block ahead of the question), `told` and `result` fill `{name}` in the text and the arguments: a rule
fires only on its evidence and quotes it. With no rule matching, the scripted provider's `call <tool> {json}`
convention applies. Otherwise the reply is text naming the agent from the system prompt (`You are <name>,`) and the
gist of the last message, so a caller can tell which prompt and which turn produced it. Token counts are word counts,
the same as the scripted provider's.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ops_models.providers import Completion, ScriptedProvider, completion_chunks
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_list, json_object
from ops_service_kit.scripted_vectors import SCRIPTED_WIDTH, scripted_vector

GIST_WORDS = 12
# The output tool a structured call (a guardrail or memory check) offers for its answer: not a tool to act with.
ANSWER_TOOL = "final_result"
_THROTTLED = re.compile(r"throttled-(\d+)-")
_AGENT = re.compile(r"\bYou are ([^,.\n]+)")
# The line the agents kernel answers a change with when the turn has no plan yet (ops_agent_kernel/modes.py PLAN_FIRST),
# and its built-in plan tool. The fake does what a model does on reading it: writes a plan, then makes the call again.
PLAN_FIRST = "Write the plan first with the plan tool"
PLAN_TOOL = "plan"
# The ways a reply can end holding no answer, as a rule's `ends` names them.
ENDS = ("cut_off", "empty", "declined", "filtered")
# What a declining model says when the rule gives no words.
DECLINED_WORDS = "I can't help with that request."


@dataclass(frozen=True)
class Rule:
    when: str = ""
    tool: str | None = None
    arguments: dict[str, Any] = field(default_factory=lambda: {})
    text: str | None = None
    # The tool whose result the request's last message carries; the rule then applies in place of `when`.
    after: str | None = None
    # For an `after` rule: a pattern the tool result's content must match. Named groups in `when` and `result`
    # fill `{name}` in `text` and in string arguments, so an answer quotes its evidence rather than a constant.
    result: str | None = None
    # Calls `tool` even when the request does not offer it, as a model might: how a use case proves that a tool an
    # agent does not hold is refused rather than run. Only in a request that offers a tool to act with: a guardrail or
    # memory check offers none, or only its answer's `final_result`, and is answered by its own rules.
    force: bool = False
    # A pattern an earlier user message must match, its named groups filling `{name}` as `when`'s do: a follow-up such
    # as "I connected Salesforce. Please go ahead." acts on the case the person asked about before it.
    before: str | None = None
    # Several calls in one answer, each {"tool", "arguments"}, as a model makes independent reads in one step; the rule
    # applies when every one is offered.
    calls: list[dict[str, Any]] = field(default_factory=lambda: [])
    # The status the rule's first `refuse_times` matches per question are refused with, in place of its answer.
    refuse_status: int | None = None
    refuse_times: int = 1
    # How the rule's reply ends early (ENDS), in place of its answer. `ends_times` bounds it to that many matches per
    # question; None ends every match.
    ends: str | None = None
    ends_times: int | None = None
    # A pattern the system prompt must match, beside `when` or `after`, its named groups filling `{name}` as theirs do.
    told: str | None = None
    # A pattern the result of an earlier call must match, its named groups filling `{name}`: an answer that needs what
    # an earlier reply looked up is given only when the request still carries it.
    known: str | None = None


@dataclass(frozen=True)
class Script:
    rules: list[Rule]
    models: list[str]
    port: int | None = None


def load_script(folder: Path) -> Script:
    """`<folder>/script.json`: {"port"?, "models"?, "rules": [{"when", "tool", "arguments"?}]}; absent, no rules."""
    path = folder / "script.json"
    raw: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    listed: list[dict[str, Any]] = list(raw.get("rules") or [])
    if unknown := [str(r["ends"]) for r in listed if r.get("ends") and str(r["ends"]) not in ENDS]:
        raise ValueError(f"a rule's ends is one of {', '.join(ENDS)}, not {unknown[0]!r}")
    rules = [
        Rule(
            str(r.get("when") or ""),
            str(r["tool"]) if r.get("tool") else None,
            dict(r.get("arguments") or {}),
            str(r["text"]) if r.get("text") else None,
            str(r["after"]) if r.get("after") else None,
            str(r["result"]) if r.get("result") else None,
            bool(r.get("force")),
            str(r["before"]) if r.get("before") else None,
            [dict(c) for c in cast(list[dict[str, Any]], r.get("tools") or [])],
            int(_refuse(r)["status"]) if _refuse(r) else None,
            int(_refuse(r).get("times") or 1),
            ends=str(r["ends"]) if r.get("ends") else None,
            ends_times=int(r["ends_times"]) if r.get("ends_times") is not None else None,
            told=str(r["told"]) if r.get("told") else None,
            known=str(r["known"]) if r.get("known") else None,
        )
        for r in listed
    ]
    models = [str(m) for m in raw.get("models") or ["default"]]
    port = raw.get("port")
    return Script(rules, models, int(port) if port is not None else None)


def _refuse(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule's `refuse` ({"status", "times"?}), empty when it has none."""
    return dict(cast(dict[str, Any], rule.get("refuse") or {}))


def _text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, list):  # content parts
        parts: list[Any] = list(content)  # pyright: ignore[reportUnknownArgumentType]
        texts: list[dict[str, Any]] = [p for p in parts if isinstance(p, dict)]
        return " ".join(str(p.get("text", "")) for p in texts)
    return str(content or "")


def _gist(text: str) -> str:
    words = text.split()
    return " ".join(words[:GIST_WORDS]) + (" ..." if len(words) > GIST_WORDS else "")


def _agent(messages: list[dict[str, Any]]) -> str:
    for m in messages:
        if m.get("role") in ("system", "developer") and (found := _AGENT.search(_text(m))):
            return found.group(1).strip()
    return "assistant"


def _last_call(messages: list[dict[str, Any]]) -> str | None:
    """The tool whose result the last message carries: the name in the assistant's preceding `tool_calls`."""
    if not messages or messages[-1].get("role") != "tool":
        return None
    for m in reversed(messages[:-1]):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls: list[dict[str, Any]] = list(m["tool_calls"])
            wanted = messages[-1].get("tool_call_id")
            hit = next((c for c in calls if c.get("id") == wanted), calls[-1])
            function: dict[str, Any] = dict(hit.get("function") or {})
            return str(function.get("name") or "")
    return None


def _refused_for_plan(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The call the last tool message refused because the turn had no plan, when it was that refusal."""
    if not messages or messages[-1].get("role") != "tool" or PLAN_FIRST not in _text(messages[-1]):
        return None
    for m in reversed(messages[:-1]):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls: list[dict[str, Any]] = list(m["tool_calls"])
            wanted = messages[-1].get("tool_call_id")
            return dict(next((c for c in calls if c.get("id") == wanted), calls[-1]))
    return None


def _plan_then_retry(messages: list[dict[str, Any]], offered: set[str]) -> Completion | None:
    """A plan for a call refused for want of one, and once the plan is kept, the refused call again."""
    prompt_tokens = sum(len(_text(m).split()) for m in messages)
    refused = _refused_for_plan(messages)
    if refused is not None and PLAN_TOOL in offered:
        name = str(dict(refused.get("function") or {}).get("name") or "the change")
        plan = {
            "title": f"Run {name}",
            "steps": [{"title": f"Run {name}", "status": "doing"}],
            "why": "The request changes data.",
        }
        call: Json = {
            "id": f"call_fake_{len(messages)}",
            "type": "function",
            "function": {"name": PLAN_TOOL, "arguments": json.dumps(plan)},
        }
        return Completion(None, prompt_tokens, 1, [call])
    if _last_call(messages) != PLAN_TOOL:
        return None
    for i in range(len(messages) - 2, -1, -1):
        again = _refused_for_plan(messages[: i + 1])
        if again is not None:
            function: dict[str, Any] = dict(again.get("function") or {})
            retry: Json = {"id": f"call_fake_{len(messages)}", "type": "function", "function": function}
            return Completion(None, prompt_tokens, 1, [retry])
    return None


def _fit(arguments: dict[str, Any], declared: dict[str, Any]) -> dict[str, Any]:
    """The rule's arguments cut to the properties the answer's schema declares, so one rule written for what a customer
    said can answer a classify, a summary and a draft step alike: each step keeps only the fields it asks for."""
    return {k: v for k, v in arguments.items() if k in declared} if declared else arguments


def _declared(parameters: Any) -> dict[str, Any]:
    """`properties` of a JSON schema, empty when it names none."""
    if isinstance(parameters, dict):
        found = cast(dict[str, Any], parameters).get("properties")
        if isinstance(found, dict):
            return cast(dict[str, Any], found)
    return {}


def _fill(template: Any, captured: dict[str, str]) -> Any:
    """`{name}` in a string (or in the strings of a list or dict) replaced by what the rule's patterns captured."""
    if isinstance(template, str):
        return template.format_map(_Captured(captured))
    if isinstance(template, list):
        items: list[Any] = list(cast(list[Any], template))
        return [_fill(x, captured) for x in items]
    if isinstance(template, dict):
        pairs: dict[str, Any] = dict(cast(dict[str, Any], template))
        return {k: _fill(v, captured) for k, v in pairs.items()}
    return template


class _Captured(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _rule_for(script: Script, messages: list[dict[str, Any]], offered: set[str]) -> tuple[Rule, dict[str, str]] | None:
    """The first rule that applies, with what its patterns captured: an `after` rule to the tool just answered (its
    `result` pattern on the tool's content, its `when` on the question), else a `when` rule to the user's last
    message, which carries the knowledge block, so a cited answer can require its passage. A rule naming a tool
    applies only when that tool is offered."""
    last = messages[-1] if messages else {}
    finished = _last_call(messages)
    user_said = [_text(m) for m in messages if m.get("role") == "user"]
    system = "\n\n".join(_text(m) for m in messages if m.get("role") in ("system", "developer"))
    results = "\n".join(_text(m) for m in messages[:-1] if m.get("role") == "tool")
    for rule in script.rules:
        if rule.tool and rule.tool not in offered and not (rule.force and offered - {ANSWER_TOOL}):
            continue
        if rule.calls and not all(str(c.get("tool")) in offered for c in rule.calls):
            continue
        captured: dict[str, str] = {}
        if rule.before:
            hits = (re.search(rule.before, t, re.IGNORECASE | re.DOTALL) for t in reversed(user_said[:-1]))
            earlier = next((m for m in hits if m is not None), None)
            if earlier is None:
                continue
            captured.update({k: v for k, v in earlier.groupdict().items() if v is not None})
        if rule.told:
            on_system = re.search(rule.told, system, re.IGNORECASE | re.DOTALL)
            if on_system is None:
                continue
            captured.update({k: v for k, v in on_system.groupdict().items() if v is not None})
        if rule.known:
            on_known = re.search(rule.known, results, re.IGNORECASE | re.DOTALL)
            if on_known is None:
                continue
            captured.update({k: v for k, v in on_known.groupdict().items() if v is not None})
        if rule.after:
            if finished != rule.after:
                continue
            asked = user_said[-1] if user_said else ""
            on_question = re.search(rule.when, asked, re.IGNORECASE | re.DOTALL) if rule.when else None
            if rule.when and on_question is None:
                continue
            on_result = re.search(rule.result, _text(last), re.IGNORECASE | re.DOTALL) if rule.result else None
            if rule.result and on_result is None:
                continue
            for m in (on_question, on_result):
                if m is not None:
                    captured.update({k: v for k, v in m.groupdict().items() if v is not None})
            return rule, captured
        if last.get("role") == "user" and rule.when:
            found = re.search(rule.when, _text(last), re.IGNORECASE | re.DOTALL)
            if found is not None:
                captured.update({k: v for k, v in found.groupdict().items() if v is not None})
                return rule, captured
    return None


def refusal(script: Script, body: dict[str, Any], refused: dict[tuple[int, str], int]) -> int | None:
    """The status this request is refused with, when the rule that would answer it refuses and has not yet refused
    this question `refuse_times` times; `refused` counts by rule and question, so each conversation meets the busy
    provider once however many ran before it."""
    messages: list[dict[str, Any]] = list(body.get("messages") or [])
    tools: list[dict[str, Any]] = list(body.get("tools") or [])
    functions: list[dict[str, Any]] = [t.get("function") or {} for t in tools]
    offered = {str(f.get("name")) for f in functions}
    hit = _rule_for(script, messages, offered)
    if hit is None or hit[0].refuse_status is None:
        return None
    rule = hit[0]
    asked = next((_text(m) for m in reversed(messages) if m.get("role") == "user"), "")
    key = (script.rules.index(rule), asked)
    if refused.get(key, 0) >= rule.refuse_times:
        return None
    refused[key] = refused.get(key, 0) + 1
    return rule.refuse_status


def _ends_now(
    script: Script, rule: Rule, messages: list[dict[str, Any]], ended: dict[tuple[int, str], int] | None
) -> bool:
    """Whether this match ends early: always for a rule with no `ends_times` or when no `ended` count is kept (a caller
    asking one question at a time); else until it has ended that many times for this question, as `refusal` counts."""
    if rule.ends is None:
        return False
    if rule.ends_times is None or ended is None:
        return True
    said = [_text(m) for m in messages if m.get("role") == "user"]
    # A rule that looks at what was said before counts by all of it: what it answers may read the same in every chat.
    asked = "\n".join(said if rule.before else said[-1:])
    key = (script.rules.index(rule), asked)
    if ended.get(key, 0) >= rule.ends_times:
        return False
    ended[key] = ended.get(key, 0) + 1
    return True


def _early(
    rule: Rule, captured: dict[str, str], prompt_tokens: int, offered: set[str], body: dict[str, Any]
) -> Completion:
    """The reply `rule.ends` names. A cut-off reply is the rule's own answer stopped at half its length with the finish
    `length`, so a call's arguments end part-way as a real model's do at its output limit; the others carry nothing
    to use: the model's words alone, the provider's filter, or no content and no call."""
    if rule.ends == "declined":
        words = str(_fill(rule.text, captured)) if rule.text else DECLINED_WORDS
        return Completion(None, prompt_tokens, len(words.split()), refusal=words)
    if rule.ends == "filtered":
        return Completion(None, prompt_tokens, 0, ended="content_filter")
    if rule.ends == "empty":
        return Completion(None, prompt_tokens, 0)
    functions: list[dict[str, Any]] = [t.get("function") or {} for t in list(body.get("tools") or [])]
    schema: dict[str, Any] = dict(dict(body.get("response_format") or {}).get("json_schema") or {})
    wanted = next((f.get("parameters") for f in functions if f.get("name") == rule.tool), schema.get("schema"))
    if rule.tool:
        whole = json.dumps(_fit(_fill(rule.arguments, captured), _declared(wanted)))
    else:
        whole = str(_fill(rule.text, captured))
    cut = whole[: max(1, len(whole) // 2)]
    if rule.tool and rule.tool in offered:
        call: Json = {
            "id": f"call_fake_{len(list(body.get('messages') or []))}",
            "type": "function",
            "function": {"name": rule.tool, "arguments": cut},
        }
        return Completion(None, prompt_tokens, len(cut.split()), [call], ended="length")
    return Completion(cut, prompt_tokens, len(cut.split()), ended="length")


async def answer(
    script: Script, model: str, body: dict[str, Any], ended: dict[tuple[int, str], int] | None = None
) -> Completion:
    """The reply to a chat request. `ended` counts how often each `ends_times` rule has ended a question early (kept by
    the app across requests); without it every match of an `ends` rule ends early."""
    messages: list[dict[str, Any]] = list(body.get("messages") or [])
    prompt_tokens = sum(len(_text(m).split()) for m in messages)
    tools: list[dict[str, Any]] = list(body.get("tools") or [])
    functions: list[dict[str, Any]] = [t.get("function") or {} for t in tools]
    offered = {str(f.get("name")) for f in functions}
    # Native structured output (response_format json_schema, as a turn with an output schema sends): the answer is the
    # message's content, so a rule naming the schema's tool (final_result) answers with its arguments as that content.
    fmt: dict[str, Any] = dict(body.get("response_format") or {})
    schema: dict[str, Any] = dict(fmt.get("json_schema") or {})
    native = str(schema.get("name") or "") if fmt.get("type") == "json_schema" else ""
    last = messages[-1] if messages else {}
    # Ahead of the rules: an `after` rule for the refused tool would otherwise answer as if the change had run.
    if _refused_for_plan(messages) is not None and (planned := _plan_then_retry(messages, offered)) is not None:
        return planned
    if (hit := _rule_for(script, messages, offered | ({native} if native else set()))) is not None:
        matched, captured = hit
        if _ends_now(script, matched, messages, ended):
            return _early(matched, captured, prompt_tokens, offered, body)
        if matched.calls:
            several: list[dict[str, Any]] = []
            for i, c in enumerate(matched.calls):
                wanted = next((f.get("parameters") for f in functions if f.get("name") == c["tool"]), None)
                args = _fit(_fill(dict(c.get("arguments") or {}), captured), _declared(wanted))
                function = {"name": str(c["tool"]), "arguments": json.dumps(args)}
                several.append({"id": f"call_fake_{len(messages)}_{i}", "type": "function", "function": function})
            return Completion(None, prompt_tokens, len(several), several)
        if matched.tool and matched.tool == native and native not in offered:
            filled = _fit(_fill(matched.arguments, captured), _declared(schema.get("schema")))
            text = json.dumps(filled)
            return Completion(text, prompt_tokens, len(text.split()))
        if matched.tool:
            wanted = next((f.get("parameters") for f in functions if f.get("name") == matched.tool), None)
            filled = _fit(_fill(matched.arguments, captured), _declared(wanted))
            call: Json = {
                "id": f"call_fake_{len(messages)}",
                "type": "function",
                "function": {"name": matched.tool, "arguments": json.dumps(filled)},
            }
            return Completion(None, prompt_tokens, 1, [call])
        text = str(_fill(matched.text, captured))
        return Completion(text, prompt_tokens, len(text.split()))
    if (retried := _plan_then_retry(messages, offered)) is not None:
        return retried
    if last.get("role") == "user":
        asked = _text(last)
        specialists = sorted(n for n in offered if n.startswith("agent__"))
        if specialists and re.search(r"(?i)research|handbook|delegate|specialist", asked):
            call: Json = {
                "id": f"call_fake_{len(messages)}",
                "type": "function",
                "function": {"name": specialists[0], "arguments": json.dumps({"question": asked})},
            }
            return Completion(None, prompt_tokens, 1, [call])
        workflows = sorted(n for n in offered if n.startswith("workflow__"))
        if workflows and re.search(r"(?i)start a customer hold|start.*hold", asked):
            args: dict[str, Any] = {}
            if named := re.search(r"(?i)hold for (.+?) for ([\d.]+)", asked):
                args = {"customer": named.group(1).strip(), "amount": float(named.group(2))}
            call: Json = {
                "id": f"call_fake_{len(messages)}",
                "type": "function",
                "function": {"name": workflows[0], "arguments": json.dumps(args)},
            }
            return Completion(None, prompt_tokens, 1, [call])
    # Only a turn that scripts its own call or answer reaches the scripted model: its default for a forced call (the
    # smallest valid arguments) would make a request no rule matches succeed with empty values instead of failing.
    if offered and last.get("role") == "user" and re.search(r"\b(call \w+|answer \{)", _text(last)):
        scripted = await ScriptedProvider().complete(model, body)
        # A call, or its refusal of arguments that are not one JSON object ("call <tool>: ..."), is the answer.
        if scripted.tool_calls or (scripted.text or "").startswith("call "):
            return scripted
    agent = _agent(messages)
    if last.get("role") == "tool":
        text = f"{agent} read the tool result: {_gist(_text(last))}"
    else:
        text = f"{agent} on {model} heard: {_gist(_text(last))}"
    return Completion(text, prompt_tokens, len(text.split()))


# Azure OpenAI's annotations: a first stream frame with no choices carrying the prompt's filter results, filter results
# on each choice, and a choice with no delta once the answer is checked. Callers must ignore all three.
_FILTERED = {"hate": {"filtered": False, "severity": "safe"}, "violence": {"filtered": False, "severity": "safe"}}
_PROMPT_FRAME: dict[str, Any] = {
    "id": "",
    "object": "",
    "created": 0,
    "model": "",
    "choices": [],
    "prompt_filter_results": [{"prompt_index": 0, "content_filter_results": _FILTERED}],
}
# Azure answers a call on a deployment path with no api-version, or any path it does not serve, with this.
_NOT_FOUND = {"error": {"code": "404", "message": "Resource not found"}}
_DENIED = {
    "error": {
        "code": "401",
        "message": "Access denied due to invalid subscription key or wrong API endpoint. Make sure to provide a valid "
        "key for an active subscription and use a correct regional API endpoint for your resource.",
    }
}
# The first dated version whose streams carry usage under stream_options.include_usage.
_STREAM_USAGE_SINCE = "2024-09-01"


_SETTINGS = (
    "model",
    "temperature",
    "top_p",
    "top_k",
    "max_tokens",
    "max_completion_tokens",
    "reasoning_effort",
    "thinking",
)


def create_app(script: Script, api_key: str | None = None, azure_region: str = "Sweden Central") -> FastAPI:
    """With `api_key`, a request that sends a credential must send that one, or it is refused as OpenAI refuses a wrong
    key; a request with none is still answered, for the connections in the same stack that name no key.

    Azure OpenAI's two paths are served beside OpenAI's: `/openai/deployments/{deployment}/chat/completions` needs an
    `api-version` query and the key in the `api-key` header (a bearer token is refused there), and
    `/openai/v1/chat/completions` takes the deployment as `model` and the key as `api-key` or a bearer token. Both
    answer with Azure's `x-ms-region` header (`azure_region`) and its filter annotations."""
    app = FastAPI(title="Fake OpenAI", version="1.0.0")
    # The sampling and thinking settings of each chat request, newest last, never its messages: a use case reads them
    # to see that settings saved on an agent reached the provider as models-service fitted them.
    received: list[dict[str, Any]] = []
    # How often each refusing rule has refused each question (`refusal`).
    refused: dict[tuple[int, str], int] = {}
    # How often each `ends_times` rule has ended each question early (`_ends_now`).
    early: dict[tuple[int, str], int] = {}

    def wrong_key(request: Request) -> JSONResponse | None:
        # OpenAI's key comes as a bearer token, Anthropic's as `x-api-key`; every one the request sends must be right.
        bearer, x_api_key = request.headers.get("authorization"), request.headers.get("x-api-key")
        if api_key is None or (bearer in (None, f"Bearer {api_key}") and x_api_key in (None, api_key)):
            return None
        error = {"message": "Incorrect API key provided.", "type": "invalid_request_error", "code": "invalid_api_key"}
        return JSONResponse({"error": error}, status_code=401)

    def azure_denied(request: Request, *, bearer: bool) -> JSONResponse | None:
        """None when the request signs in as Azure takes it: `api-key`, or on the v1 path also a bearer token."""
        sent = request.headers.get("api-key")
        if sent is None and bearer:
            auth = request.headers.get("authorization") or ""
            sent = auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else None
        if sent is None or (api_key is not None and sent != api_key):
            return JSONResponse(_DENIED, status_code=401, headers={"x-ms-region": azure_region})
        return None

    async def reply(body: dict[str, Any], model: str, *, azure: bool, stream_usage: bool = True) -> Response:
        if (status := refusal(script, body, refused)) is not None:
            busy = {"message": "The model is busy. Try again shortly.", "type": "rate_limit_error", "code": "busy"}
            return JSONResponse({"error": busy}, status_code=status)
        done = await answer(script, model, body, early)
        messages: list[Any] = list(body.get("messages") or [])
        base = {"id": f"chatcmpl-fake-{len(messages)}", "created": 0, "model": model}
        headers = {"x-ms-region": azure_region} if azure else {}
        if body.get("stream"):
            options: dict[str, Any] = dict(body.get("stream_options") or {})
            with_usage = bool(options.get("include_usage")) and stream_usage

            async def events() -> AsyncIterator[str]:
                if azure:
                    yield f"data: {json.dumps(_PROMPT_FRAME)}\n\n"
                for chunk in completion_chunks(done):
                    out: dict[str, Any] = chunk
                    if chunk.get("usage"):
                        if not with_usage:
                            continue
                        if azure:
                            # The answer's own check, after its last delta: a choice with no delta.
                            checked = {"index": 0, "finish_reason": None, "content_filter_results": _FILTERED}
                            frame = {**base, "object": "chat.completion.chunk", "choices": [checked]}
                            yield f"data: {json.dumps(frame)}\n\n"
                    elif azure:
                        choices = [json_object(c) for c in json_list(chunk["choices"])]
                        out = {**chunk, "choices": [{**c, "content_filter_results": {}} for c in choices]}
                    yield f"data: {json.dumps({**base, **out})}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
        message: dict[str, Any] = {"role": "assistant", "content": done.text}
        if done.tool_calls:
            message["tool_calls"] = done.tool_calls
        if done.refusal:
            message["refusal"] = done.refusal
        usage = {
            "prompt_tokens": done.input_tokens,
            "completion_tokens": done.output_tokens,
            "total_tokens": done.input_tokens + done.output_tokens,
        }
        choice: dict[str, Any] = {"index": 0, "message": message, "finish_reason": done.finish_reason}
        out: dict[str, Any] = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
        if azure:
            choice["content_filter_results"] = _FILTERED
            out["prompt_filter_results"] = _PROMPT_FRAME["prompt_filter_results"]
        return JSONResponse(out, headers=headers)

    # A model named `throttled-<n>-...` is refused with OpenAI's 429 on its first n requests, then answered: how a test
    # proves a caller retries a rate limit, and with n past its retries, that the limit reaches the caller.
    throttled: dict[str, int] = {}

    def rate_limited(model: str) -> JSONResponse | None:
        found = _THROTTLED.match(model)
        if found is None:
            return None
        throttled[model] = throttled.get(model, 0) + 1
        if throttled[model] > int(found.group(1)):
            return None
        error = {"message": "Rate limit reached.", "type": "requests", "code": "rate_limit_exceeded"}
        return JSONResponse({"error": error}, status_code=429, headers={"retry-after": "0"})

    @app.get("/health")
    async def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/v1/models")
    async def list_models(request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
        if (refused := wrong_key(request)) is not None:
            return refused
        rows = [{"id": m, "object": "model", "created": 0, "owned_by": "fake-openai"} for m in script.models]
        return {"object": "list", "data": rows}

    @app.post("/v1/chat/completions")
    async def completions(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        if (refused := wrong_key(request)) is not None:
            return refused
        body: dict[str, Any] = await request.json()
        received.append({k: body[k] for k in _SETTINGS if k in body})
        if (limited := rate_limited(str(body.get("model") or ""))) is not None:
            return limited
        return await reply(body, str(body.get("model") or "unknown"), azure=False)

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        if (refused := wrong_key(request)) is not None:
            return refused
        body: dict[str, Any] = await request.json()
        if (limited := rate_limited(str(body.get("model") or ""))) is not None:
            return limited
        given = body.get("input")
        texts = [given] if isinstance(given, str) else [str(t) for t in json_list(given)]
        width = int(body.get("dimensions") or SCRIPTED_WIDTH)
        rows = [
            {"object": "embedding", "index": i, "embedding": scripted_vector(t, width)} for i, t in enumerate(texts)
        ]
        tokens = sum(len(t.split()) for t in texts)
        usage = {"prompt_tokens": tokens, "total_tokens": tokens}
        return JSONResponse({"object": "list", "data": rows, "model": body.get("model"), "usage": usage})

    @app.get("/received")
    async def settings_received() -> list[dict[str, Any]]:  # pyright: ignore[reportUnusedFunction]
        return received[-20:]

    @app.post("/openai/deployments/{deployment}/chat/completions")
    async def azure_deployment(request: Request, deployment: str) -> Response:  # pyright: ignore[reportUnusedFunction]
        version = request.query_params.get("api-version")
        if not version:
            return JSONResponse(_NOT_FOUND, status_code=404)
        if (refused := azure_denied(request, bearer=False)) is not None:
            return refused
        body: dict[str, Any] = await request.json()
        return await reply(body, deployment, azure=True, stream_usage=version >= _STREAM_USAGE_SINCE)

    @app.post("/openai/v1/chat/completions")
    async def azure_v1(request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        if (refused := azure_denied(request, bearer=True)) is not None:
            return refused
        body: dict[str, Any] = await request.json()
        return await reply(body, str(body.get("model") or "unknown"), azure=True)

    return app
