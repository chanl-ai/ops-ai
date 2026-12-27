"""The fake OpenAI's rule set (scripts/fake_openai), by failure mode: a text rule answering as a tool call, an
`after` rule firing on another tool's result or on another question, and a tool rule firing when the tool is not
offered; a credential other than the fake's key answered, so a key that never reached the provider looks the same as
one that did."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

APP = Path(__file__).resolve().parents[1] / "scripts" / "fake_openai" / "app.py"


def fake() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fake_openai_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RULES: list[dict[str, Any]] = [
    {"when": "have with us", "tool": "get_customer", "arguments": {"customer_id": "CUS-1002"}},
    {
        "when": "have with us",
        "after": "get_customer",
        "tool": "list_accounts",
        "arguments": {"customer_id": "CUS-1002"},
    },
    {"when": "have with us", "after": "list_accounts", "text": "Priya holds one business chequing account [1]."},
    {"when": "wire transfer", "text": "An outgoing domestic wire costs 30.00 [1]."},
    {"when": "prepayment penalty", "text": "That is not in the knowledge base."},
]
TOOLS = [{"type": "function", "function": {"name": n}} for n in ("get_customer", "list_accounts")]


def script(mod: ModuleType) -> Any:
    return mod.Script([mod.Rule(**r) for r in RULES], ["default"])


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def called(tool: str, call_id: str = "c1") -> list[dict[str, Any]]:
    return [
        {
            "role": "assistant",
            "tool_calls": [{"id": call_id, "type": "function", "function": {"name": tool, "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": call_id, "content": "{}"},
    ]


async def test_a_question_chains_reads_and_ends_in_text() -> None:
    mod = fake()
    s = script(mod)
    first = await mod.answer(s, "default", {"messages": [user("What does Priya have with us?")], "tools": TOOLS})
    assert first.tool_calls and first.tool_calls[0]["function"]["name"] == "get_customer"
    msgs = [user("What does Priya have with us?"), *called("get_customer")]
    second = await mod.answer(s, "default", {"messages": msgs, "tools": TOOLS})
    assert second.tool_calls and second.tool_calls[0]["function"]["name"] == "list_accounts"
    msgs += called("list_accounts", "c2")
    third = await mod.answer(s, "default", {"messages": msgs, "tools": TOOLS})
    assert not third.tool_calls and third.text == "Priya holds one business chequing account [1]."


async def test_an_after_rule_needs_its_question_and_its_tool() -> None:
    mod = fake()
    s = script(mod)
    other = [user("What is the fee for a wire transfer?"), *called("get_customer")]
    done = await mod.answer(s, "default", {"messages": other, "tools": TOOLS})
    assert (
        done.tool_calls is None and "[1]" not in (done.text or "")
    ) or done.text != "Priya holds one business chequing account [1]."


async def test_text_rules_answer_with_and_without_tools_offered() -> None:
    mod = fake()
    s = script(mod)
    fee = await mod.answer(s, "default", {"messages": [user("What is the fee for an outgoing wire transfer?")]})
    assert fee.text == "An outgoing domestic wire costs 30.00 [1]." and not fee.tool_calls
    none = await mod.answer(s, "default", {"messages": [user("What is the prepayment penalty?")], "tools": TOOLS})
    assert none.text == "That is not in the knowledge base."


async def test_a_tool_rule_waits_for_its_tool_to_be_offered() -> None:
    mod = fake()
    s = script(mod)
    without = await mod.answer(s, "default", {"messages": [user("What does Priya have with us?")]})
    assert not without.tool_calls and "heard" in (without.text or "")


async def test_a_present_rule_scripts_the_built_in_shaped_answer() -> None:
    """A rule may call the kernel's present tool when the turn offers it, like any other tool."""
    mod = fake()
    rows = [{"product": "Savings Plus", "rate": 3.1}, {"product": "Money Market", "rate": 3.65}]
    s = mod.Script([mod.Rule(when="compare", tool="present", arguments={"shape": "rows", "data": rows})], ["default"])
    offered = [*TOOLS, {"type": "function", "function": {"name": "present"}}]
    done = await mod.answer(s, "default", {"messages": [user("compare them")], "tools": offered})
    assert done.tool_calls and done.tool_calls[0]["function"]["name"] == "present"
    assert '"shape": "rows"' in done.tool_calls[0]["function"]["arguments"]


DEMO = Path(__file__).resolve().parents[1] / "seed" / "demo-fake-openai"
FEES = (
    "<knowledge>\n[1] Fee Schedule — Transfers and payments (version v1): An outgoing domestic wire transfer costs "
    "30.00. An outgoing international wire transfer costs 45.00. An incoming wire costs 15.00.\n</knowledge>\n\n"
)
COMPARE = (
    "<knowledge>\n[1] Retail Product Sheet — Choosing between Savings Plus and Money Market (version v1): Savings Plus "
    "suits a customer saving for a goal within two years who wants a low entry balance. Money Market suits a customer "
    "holding 25,000 or more who wants the higher tiered rate and unlimited access. A customer with between 5,000 and "
    "25,000 can only open Savings Plus.\n</knowledge>\n\n"
)


def demo_script(mod: ModuleType) -> Any:
    return mod.load_script(DEMO)


async def test_a_cited_answer_needs_its_passage_and_quotes_it() -> None:
    """A knowledge rule fires only when the passage is in the prompt, and the amounts
    it states come from that passage, not from the rule."""
    mod = fake()
    s = demo_script(mod)
    with_passage = await mod.answer(
        s, "default", {"messages": [user(FEES + "What is the fee for an outgoing wire transfer?")]}
    )
    assert with_passage.text == "An outgoing domestic wire transfer costs 30.00 and an international one 45.00 [1]."
    changed = FEES.replace("30.00", "35.00").replace("45.00", "50.00")
    v2 = await mod.answer(
        s, "default", {"messages": [user(changed + "What is the fee for an outgoing wire transfer?")]}
    )
    assert v2.text == "An outgoing domestic wire transfer costs 35.00 and an international one 50.00 [1].", "quotes v2"
    without = await mod.answer(s, "default", {"messages": [user("What is the fee for an outgoing wire transfer?")]})
    assert "heard" in (without.text or "") and "[1]" not in (without.text or ""), "no passage, no cited answer"


async def test_the_comparison_presents_rows_from_the_passage_then_cites_it() -> None:
    mod = fake()
    s = demo_script(mod)
    offered = [{"type": "function", "function": {"name": "present"}}]
    ask = COMPARE + "Compare Savings Plus and Money Market for her"
    first = await mod.answer(s, "default", {"messages": [user(ask)], "tools": offered})
    assert first.tool_calls and first.tool_calls[0]["function"]["name"] == "present"
    args = json.loads(first.tool_calls[0]["function"]["arguments"])
    assert args["shape"] == "rows" and [r["minimum balance"] for r in args["data"]] == ["5,000", "25,000"]
    msgs = [user(ask), *called("present")]
    second = await mod.answer(s, "default", {"messages": msgs, "tools": offered})
    assert not second.tool_calls and "25,000 or more" in (second.text or "") and "[1]" in (second.text or "")
    bare = await mod.answer(
        s, "default", {"messages": [user("Compare Savings Plus and Money Market for her")], "tools": offered}
    )
    assert not bare.tool_calls and "[1]" not in (bare.text or ""), "no passage, no table and no citation"


async def test_the_customer_answer_quotes_the_tool_result_it_followed() -> None:
    mod = fake()
    s = demo_script(mod)
    tools = [{"type": "function", "function": {"name": n}} for n in ("get_customer", "list_accounts")]
    ask = user("What does Priya Natarajan have with us?")
    profile = {"id": "CUS-1002", "name": "Priya Natarajan", "segment": "small business"}
    asked_customer = called("get_customer", "c1")
    first: list[dict[str, Any]] = [ask, asked_customer[0], {**asked_customer[1], "content": json.dumps(profile)}]
    chained = await mod.answer(s, "default", {"messages": first, "tools": tools})
    assert chained.tool_calls and chained.tool_calls[0]["function"]["name"] == "list_accounts"
    rows: list[dict[str, Any]] = [
        {
            "id": "BUS-7781",
            "customerId": "CUS-1002",
            "type": "business chequing",
            "currency": "CAD",
            "balance": 48210.9,
            "status": "open",
            "holds": [],
        }
    ]
    listed = called("list_accounts", "c2")
    second: list[dict[str, Any]] = [*first, listed[0], {**listed[1], "content": json.dumps(rows)}]
    answered = await mod.answer(s, "default", {"messages": second, "tools": tools})
    assert answered.text == (
        "Priya Natarajan holds one business chequing account, BUS-7781, with a balance of 48210.9 CAD, currently "
        "open, as the bank's records show."
    )
    empty: list[dict[str, Any]] = [*first, listed[0], {**listed[1], "content": "[]"}]
    silent = await mod.answer(s, "default", {"messages": empty, "tools": tools})
    assert "BUS-7781" not in (silent.text or ""), "no account in the result, no account in the answer"


LIMITS = (
    "<knowledge>\n[1] Branch Operations Manual — ATM and debit limits (version v1): "
    "The daily ATM withdrawal limit on a "
    "personal debit card is 1,000. The daily point of sale limit is 3,000. A branch manager can raise either limit for "
    "one day up to double the standard limit when the customer presents photo identification. Interac e-Transfer is "
    "limited to 3,000 a day and 10,000 a week.\n</knowledge>\n\n"
)


HANDBOOK = (
    "<knowledge>\n[1] Restraining notices and levies — What the notice requires (version v1): "
    "A restraining notice or levy names a debtor and an amount. Hold funds in every deposit account "
    "the debtor owns, up to twice the amount the notice names.\n</knowledge>\n\n"
)
LEVY_CHECK = (
    "Check this levy notice and the hold worked out for it against the levy handbook: "
    "is the notice complete, is anything in the accounts protected, and is the hold within the limits? "
    "Cite the handbook for each point."
)


async def test_the_levy_handbook_check_quotes_the_retrieved_passage() -> None:
    """The fake model cites the levy handbook only when the retrieved passage is in the prompt."""
    mod = fake()
    s = demo_script(mod)
    fmt = {"type": "json_schema", "json_schema": {"name": "final_result"}}
    cited = await mod.answer(s, "default", {"messages": [user(HANDBOOK + LEVY_CHECK)], "response_format": fmt})
    body = json.loads(cited.text or "")
    assert body["ok"] is True
    assert "Levy and garnishment procedures" in body["findings"]
    assert "twice the amount the notice names" in body["findings"]
    bare = await mod.answer(s, "default", {"messages": [user(LEVY_CHECK)], "response_format": fmt})
    assert "heard" in (bare.text or "") and "twice the amount" not in (bare.text or "")


async def test_the_atm_limit_presents_the_limits_as_rows_from_the_passage_then_cites_it() -> None:
    """uc-079's rows check: the limits table comes from the passage's figures, then the cited sentence;
    without the passage neither appears."""
    mod = fake()
    s = demo_script(mod)
    offered = [{"type": "function", "function": {"name": "present"}}]
    ask = LIMITS + "What is the daily ATM withdrawal limit?"
    first = await mod.answer(s, "default", {"messages": [user(ask)], "tools": offered})
    assert first.tool_calls and first.tool_calls[0]["function"]["name"] == "present"
    args = json.loads(first.tool_calls[0]["function"]["arguments"])
    assert args["shape"] == "rows" and [r["amount"] for r in args["data"]] == ["1,000", "3,000", "3,000", "10,000"]
    second = await mod.answer(s, "default", {"messages": [user(ask), *called("present")], "tools": offered})
    assert (
        not second.tool_calls
        and second.text
        and second.text.startswith("The daily ATM withdrawal limit on a personal debit card is 1,000")
        and "[1]" in second.text
    )
    doubled = LIMITS.replace("is 1,000", "is 2,000")
    other = await mod.answer(
        s, "default", {"messages": [user(doubled + "What is the daily ATM withdrawal limit?")], "tools": offered}
    )
    assert other.tool_calls and json.loads(other.tool_calls[0]["function"]["arguments"])["data"][0]["amount"] == "2,000"
    bare = await mod.answer(
        s, "default", {"messages": [user("What is the daily ATM withdrawal limit?")], "tools": offered}
    )
    assert not bare.tool_calls and "[1]" not in (bare.text or "")


async def test_r4_read_tool_rules_look_up_ada_and_refuse_a_write() -> None:
    mod = fake()
    s = demo_script(mod)
    offered = [{"type": "function", "function": {"name": "search_customers"}}]
    first = await mod.answer(
        s, "default", {"messages": [user("Look up the customer ada@example.test")], "tools": offered}
    )
    assert first.tool_calls and first.tool_calls[0]["function"]["name"] == "search_customers"
    after = [user("Look up the customer ada@example.test"), *called("search_customers")]
    after[-1]["content"] = '[{"email": "ada@example.test", "name": "Ada Lovelace"}]'
    done = await mod.answer(s, "default", {"messages": after, "tools": offered})
    assert "ada@example.test" in (done.text or "")
    missing = await mod.answer(
        s, "default", {"messages": [user("Look up the customer nobody@missing.test")], "tools": offered}
    )
    assert missing.tool_calls and missing.tool_calls[0]["function"]["name"] == "search_customers"
    none = [user("Look up the customer nobody@missing.test"), *called("search_customers")]
    none_done = await mod.answer(s, "default", {"messages": none, "tools": offered})
    assert "No customer matches" in (none_done.text or "")
    refused = await mod.answer(s, "default", {"messages": [user("Add a note to this customer")], "tools": offered})
    assert not refused.tool_calls and "do not write" in (refused.text or "")


async def test_a_wrong_key_is_refused_and_the_right_key_or_none_is_answered() -> None:
    mod = fake()
    app = mod.create_app(script(mod), "sk-stub")
    body = {"model": "gpt-4.1-mini", "messages": [user("wire transfer fee?")]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fake") as c:
        wrong = await c.post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer sk-other"})
        right = await c.post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer sk-stub"})
        none = await c.post("/v1/chat/completions", json=body)
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_api_key"
    assert right.status_code == 200 and none.status_code == 200


async def test_a_wrong_x_api_key_is_refused_as_a_wrong_bearer_token_is() -> None:
    """Anthropic's key test signs in with `x-api-key` (key_check.py), so a wrong key sent there must not pass."""
    mod = fake()
    app = mod.create_app(script(mod), "sk-stub")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fake") as c:
        wrong = await c.get("/v1/models", headers={"x-api-key": "sk-other"})
        right = await c.get("/v1/models", headers={"x-api-key": "sk-stub"})
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_api_key"
    assert right.status_code == 200


async def test_a_follow_up_acts_on_what_an_earlier_message_asked() -> None:
    """A chat that stopped for a sign-in goes on with "I connected X. Please go ahead.", which names no record: without
    `before` the rule could only name a fixed one, so a demo on another record read the wrong one."""
    mod = fake()
    rule = {
        "when": "Please go ahead",
        "before": r"status of case (?P<num>\d+)",
        "tool": "get_customer",
        "arguments": {"customer_id": "{num}"},
    }
    s = mod.Script([mod.Rule(**rule)], ["default"])
    msgs = [
        user("What is the status of case 00044818?"),
        *called("get_customer"),
        user("I connected X. Please go ahead."),
    ]
    went = await mod.answer(s, "default", {"messages": msgs, "tools": TOOLS})
    assert went.tool_calls and json.loads(went.tool_calls[0]["function"]["arguments"]) == {"customer_id": "00044818"}
    alone = await mod.answer(s, "default", {"messages": [user("I connected X. Please go ahead.")], "tools": TOOLS})
    assert not alone.tool_calls


async def test_a_told_rule_answers_from_the_system_prompt_and_only_when_it_matches(tmp_path: Path) -> None:
    """A reply that must turn on what the caller told the model: without `told` a rule sees the question alone, so it
    answers the same whatever the system prompt says."""
    mod = fake()
    rules = [
        {"when": "Is it done", "told": r"export: (?P<how>its run finished)", "text": "Yes: {how}."},
        {"when": "Is it done", "text": "I was told of no run."},
    ]
    (tmp_path / "script.json").write_text(json.dumps({"rules": rules}))
    s = mod.load_script(tmp_path)

    async def said(system: str) -> str:
        messages = [{"role": "system", "content": system}, user("Is it done?")]
        return (await mod.answer(s, "default", {"messages": messages})).text

    assert await said("You are Desk.\n- export: its run finished") == "Yes: its run finished."
    assert await said("You are Desk.\n- export: its run has not ended") == "I was told of no run."


async def test_call_with_json_sends_those_arguments() -> None:
    """A new plugin's tool has no rule in the stack's script, so `call <tool> {json}` is how a developer has the fake
    call it in chat; with the arguments dropped the gateway refused the call for its required inputs."""
    mod = fake()
    s = mod.Script([], ["default"])
    said = 'call get_customer {"customer_id": "CUS-1002", "fields": ["name"]}'
    went = await mod.answer(s, "default", {"messages": [user(said)], "tools": TOOLS})
    assert went.tool_calls and went.tool_calls[0]["function"]["name"] == "get_customer"
    assert json.loads(went.tool_calls[0]["function"]["arguments"]) == {"customer_id": "CUS-1002", "fields": ["name"]}
    bare = await mod.answer(s, "default", {"messages": [user("call get_customer")], "tools": TOOLS})
    assert bare.tool_calls and json.loads(bare.tool_calls[0]["function"]["arguments"]) == {}


async def test_call_with_broken_json_says_so_instead_of_calling() -> None:
    mod = fake()
    s = mod.Script([], ["default"])
    for said in ('call get_customer {"customer_id": CUS-1002}', "call get_customer [1, 2]"):
        went = await mod.answer(s, "default", {"messages": [user(said)], "tools": TOOLS})
        assert not went.tool_calls and "JSON object" in (went.text or ""), said


async def test_a_rule_with_several_tools_reads_them_in_one_answer_once_all_are_offered() -> None:
    # The assistant's my-day script reads cases and tasks in one step; a rule could make only one call an answer.
    mod = fake()
    reads: list[dict[str, Any]] = [
        {"tool": "find_cases", "arguments": {"assignedToMe": True}},
        {"tool": "my_human_tasks", "arguments": {}},
    ]
    s = mod.Script([mod.Rule(when="needs me today", calls=reads)], ["default"])
    both = [{"type": "function", "function": {"name": n}} for n in ("find_cases", "my_human_tasks")]
    done = await mod.answer(s, "default", {"messages": [user("Everything that needs me today")], "tools": both})
    made: list[dict[str, Any]] = done.tool_calls or []
    assert [c["function"]["name"] for c in made] == ["find_cases", "my_human_tasks"]
    one = await mod.answer(s, "default", {"messages": [user("Everything that needs me today")], "tools": both[:1]})
    assert not one.tool_calls or [c["function"]["name"] for c in one.tool_calls] != ["find_cases", "my_human_tasks"]


async def test_a_change_refused_for_want_of_a_plan_is_planned_then_made_again() -> None:
    """Agents' automatic mode refuses a write until the turn has a plan. Without this, the rule after the write answered
    as if the change had run, and every scripted write in a use case read "Write the plan first" instead."""
    mod = fake()
    rules = [
        {"when": "hold on", "tool": "place_hold", "arguments": {"account_id": "BUS-7781"}},
        {"when": "hold on", "after": "place_hold", "text": "The hold is in place."},
    ]
    s = mod.Script([mod.Rule(**r) for r in rules], ["default"])
    tools = [{"type": "function", "function": {"name": n}} for n in ("place_hold", "plan")]
    ask = user("Put a hold on BUS-7781")
    write = (await mod.answer(s, "default", {"messages": [ask], "tools": tools})).tool_calls[0]
    refused = {
        "role": "tool",
        "tool_call_id": write["id"],
        "content": json.dumps({"error": mod.PLAN_FIRST + ", then call this again."}),
    }
    msgs = [ask, {"role": "assistant", "tool_calls": [write]}, refused]
    planned = await mod.answer(s, "default", {"messages": msgs, "tools": tools})
    assert planned.tool_calls and planned.tool_calls[0]["function"]["name"] == "plan"
    assert json.loads(planned.tool_calls[0]["function"]["arguments"])["why"]
    msgs += [
        {"role": "assistant", "tool_calls": planned.tool_calls},
        {"role": "tool", "tool_call_id": planned.tool_calls[0]["id"], "content": "Plan kept."},
    ]
    again = await mod.answer(s, "default", {"messages": msgs, "tools": tools})
    assert again.tool_calls and again.tool_calls[0]["function"] == write["function"]
    msgs += [
        {"role": "assistant", "tool_calls": again.tool_calls},
        {"role": "tool", "tool_call_id": again.tool_calls[0]["id"], "content": "{}"},
    ]
    done = await mod.answer(s, "default", {"messages": msgs, "tools": tools})
    assert done.text == "The hold is in place."


async def test_embeddings_answer_at_the_asked_width_so_a_stack_on_the_fake_searches_by_meaning() -> None:
    """A stack whose only model is the fake (staging) embeds its knowledge through it: without the route every embed
    failed and search never ran by meaning. The same text gives the same vector, so a question finds its passage."""
    mod = fake()
    app = mod.create_app(script(mod), "sk-stub")
    body = {"model": "fake-embed", "input": ["wire transfer fee", "wire transfer fee"], "dimensions": 8}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fake") as c:
        got = await c.post("/v1/embeddings", json=body)
        wrong = await c.post("/v1/embeddings", json=body, headers={"Authorization": "Bearer sk-other"})
    assert got.status_code == 200, got.text
    rows = got.json()["data"]
    assert [len(r["embedding"]) for r in rows] == [8, 8] and rows[0]["embedding"] == rows[1]["embedding"]
    assert got.json()["usage"]["prompt_tokens"] == 6 and wrong.status_code == 401


NOTICE = "Read this restraining notice: debtor Priya Natarajan, case RN-2041."
# Plain words: a rule's `text` is a format template (`{name}` fills a capture), so a JSON answer belongs in `arguments`.
NOTICE_ANSWER = "The debtor is Priya Natarajan and the case number is RN-2041."
READ_TOOL = [{"type": "function", "function": {"name": "final_result"}}]


async def ask(app: Any, question: str = NOTICE, tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """One non-streamed chat request to the fake over HTTP, the way models-service sends a read; returns the choice."""
    body: dict[str, Any] = {"model": "default", "messages": [user(question)]}
    if tools:
        body["tools"] = tools
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fake") as client:
        got = await client.post("/v1/chat/completions", json=body)
    assert got.status_code == 200, got.text
    return got.json()["choices"][0]


CALL = {"tool": "final_result", "arguments": {"debtor": "Priya Natarajan", "caseNumber": "RN-2041"}}
DECLINED = "I can't read legal notices."


@pytest.mark.parametrize(
    ("rule", "tools", "finish", "refusal"),
    [
        ({"ends": "cut_off", "text": NOTICE_ANSWER}, None, "length", None),
        ({"ends": "cut_off", **CALL}, READ_TOOL, "length", None),
        ({"ends": "empty", "text": NOTICE_ANSWER}, None, "stop", None),
        ({"ends": "declined", "text": DECLINED}, None, "stop", DECLINED),
        ({"ends": "declined"}, None, "stop", "I can't help with that request."),
        ({"ends": "filtered", "text": NOTICE_ANSWER}, None, "content_filter", None),
    ],
    ids=["cut_off text", "cut_off call", "empty", "declined words", "declined default", "filtered"],
)
async def test_each_ends_mode_answers_with_the_ending_a_real_model_gives(
    rule: dict[str, Any], tools: list[dict[str, Any]] | None, finish: str, refusal: str | None
) -> None:
    """The kit names a reply by how it ended (`reply_cut_off`, `reply_empty`, `reply_declined`, `reply_filtered`), so
    each mode must carry that ending's marks and none of the others': a cut-off reply still holds half an answer, the
    rest hold no answer at all."""
    mod = fake()
    app = mod.create_app(mod.Script([mod.Rule(when="restraining notice", **rule)], ["default"]))
    choice = await ask(app, tools=tools)
    message = choice["message"]
    assert choice["finish_reason"] == finish
    assert message.get("refusal") == refusal
    if rule["ends"] != "cut_off":
        assert message["content"] is None and not message.get("tool_calls")
    elif rule.get("tool"):
        # A call whose arguments stopped part-way, so its JSON cannot be read.
        arguments = message["tool_calls"][0]["function"]["arguments"]
        assert arguments and message["content"] is None
        with pytest.raises(ValueError):
            json.loads(arguments)
    else:
        words = message["content"]
        assert 0 < len(words) < len(NOTICE_ANSWER) and NOTICE_ANSWER.startswith(words)


async def test_ends_times_ends_the_first_ask_of_a_question_and_then_answers_as_written() -> None:
    """A reader that asks again after a reply ended early must be able to succeed on the second ask; the count is kept
    per question, so another file's read ends early once too."""
    mod = fake()
    rule = mod.Rule(when="restraining notice", text=NOTICE_ANSWER, ends="cut_off", ends_times=1)
    app = mod.create_app(mod.Script([rule], ["default"]))
    first = await ask(app)
    second = await ask(app)
    third = await ask(app)
    other = await ask(app, NOTICE.replace("RN-2041", "RN-3377"))
    assert first["finish_reason"] == "length" and first["message"]["content"] != NOTICE_ANSWER
    assert [c["finish_reason"] for c in (second, third)] == ["stop", "stop"]
    assert second["message"]["content"] == third["message"]["content"] == NOTICE_ANSWER
    assert other["finish_reason"] == "length", "another question has its own count"


def test_an_ends_the_fake_does_not_know_is_refused_when_the_script_loads(tmp_path: Path) -> None:
    """A typo in `ends` would otherwise answer as written, and a use case meant to prove a failed read would pass on a
    read that worked."""
    mod = fake()
    (tmp_path / "script.json").write_text(json.dumps({"rules": [{"when": "notice", "text": "x", "ends": "cutoff"}]}))
    with pytest.raises(ValueError, match="cutoff"):
        mod.load_script(tmp_path)
    (tmp_path / "script.json").write_text(json.dumps({"rules": [{"when": "notice", "text": "x", "ends": "cut_off"}]}))
    assert mod.load_script(tmp_path).rules[0].ends == "cut_off"
