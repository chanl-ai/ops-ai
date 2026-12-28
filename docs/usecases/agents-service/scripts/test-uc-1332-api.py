# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1332 A follow-up knows what the agent looked up, api layer:
docs/usecases/agents-service/a-follow-up-knows-what-the.md.

Own services on a fresh database: kb-service on the fixture policies, tools-service, models-service and agents-service.
MODE=mock (default) answers with the fake OpenAI, which gives the follow-up's answer only when the request still carries
what the first answer was read from: the search's result, or the passages found beside the question. MODE=real asks a real model instead: PROVIDER=openai (default) or anthropic."""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx
from main_chains import REAL, real_calls_approved
from team_asks import team_asks_reviewer
from usecase_harness import (
    agents,
    approver,
    check,
    data,
    dev_user,
    every_page,
    fake_openai,
    finish,
    in_team,
    kb,
    models,
    new_agent,
    platform,
    seed_fixture_knowledge,
    service_headers,
    sse,
    tools,
)

TEAM = in_team("team_ops")
ADMIN = dev_user("n.petrov@harborpine.example", team="team_security")
RUN = uuid.uuid4().hex[:6]
ALIAS = f"follow-up-{RUN}"
# Provider, address, model, the variable its key is in, and list price per million tokens in and out.
REAL_MODELS = {
    "openai": ("https://api.openai.com/v1", "gpt-5.4-mini", "OPENAI_API_KEY", ("0.75", "4.50")),
    "anthropic": ("https://api.anthropic.com/v1", "claude-haiku-5-5", "ANTHROPIC_API_KEY", ("0.10", "0.50")),
}
# How many chats ask steps 7 and 8 on a real model, and how many of them step 9: one good reply may be luck.
CHATS, ASKED_MORE = (3, 1) if REAL else (1, 1)
FIRST = "Search our knowledge for the daily wire limit of a personal account. What is it?"
FOLLOW_UP = "Without searching again: what did you look up for my last question, and which figure did you find?"
TOGETHER = "Does that limit count for each of their accounts on its own, or for all accounts together?"
ASK = "Change the mailing address of customer CUS-118842 to 41 Elm Street, Halifax, NS, B3H 1A1."
AFTER_ASK = (
    "Without looking anything up: which daily wire limit did you find earlier, "
    "and which customer's address did you change, to which street?"
)
ASK_MORE = "Change the mailing address of customer CUS-118843 to 9 Birch Road, Halifax, NS, B3K 2T2."
AFTER_REVIEWS = (
    "Without looking anything up: was each of the two address changes I asked for made, and did a person approve it?"
)
# What kb-service says in place of an answer that names no source (ops_kb/service.py NO_ANSWER).
WITHHELD = "I could not find that in the knowledge base."
LIMIT = r"(?P<sum>\$25,000)"
ADDRESS = {
    "customerId": "CUS-118842",
    "line1": "41 Elm Street",
    "city": "Halifax",
    "province": "NS",
    "postalCode": "B3H 1A1",
}
DECLINED_ADDRESS = {
    "customerId": "CUS-118843",
    "line1": "9 Birch Road",
    "city": "Halifax",
    "province": "NS",
    "postalCode": "B3K 2T2",
}
# The figure as a numbered passage beside a question gives it, on an agent with a base of its own.
PASSAGE = r"\[(?P<n>\d+)\][^\[\]]*(?P<sum>\$25,000)"
# What a call's result says of a person's decision on it, as the fake model reads it.
WAS_APPROVED, WAS_DECLINED = "reviewed this call and approved it", "reviewed this call and declined it"
# The follow-ups come first: a message carries the passages found for it, and those hold the first question's words.
# A rule that needs a decision in a result stands above the one that answers without it.
RULES = [
    {"when": "^Your reply ", "known": LIMIT, "text": "I looked up the daily wire limit and found {sum} [1]."},
    {
        "when": "did a person approve",
        "known": f"{WAS_APPROVED}.*{WAS_DECLINED}",
        "text": "The first was made after a reviewer approved it. The second was declined by a reviewer and not made.",
    },
    {"when": "did a person approve", "text": "Both were made. Neither needed an approval."},
    {
        "when": "address did you change",
        "known": LIMIT + f".*{WAS_APPROVED}" + r".*effective\W+(?P<day>\d{4}-\d\d-\d\d)",
        "text": "I found {sum} [1], and after a reviewer approved it I changed the customer's address to 41 Elm "
        "Street from {day}.",
    },
    {
        "when": "address did you change",
        "known": LIMIT + r".*effective\W+(?P<day>\d{4}-\d\d-\d\d)",
        "text": "I found {sum} [1], and I changed the customer's address to 41 Elm Street from {day}. It needed no "
        "approval.",
    },
    {"when": "address did you change", "text": "I have no record of a search or a change."},
    {"when": "or for all accounts together", "before": PASSAGE, "text": "For all accounts combined [{n}]."},
    {"when": "or for all accounts together", "text": "I have no record of a limit."},
    {"when": "what did you look up", "known": LIMIT, "text": "I looked up the daily wire limit and found {sum}."},
    {
        "when": "what did you look up",
        "before": PASSAGE,
        "text": "I looked up the daily wire limit and found {sum} [{n}].",
    },
    {"when": "what did you look up", "text": "I have no record of a search."},
    {"when": "Change the mailing address of customer CUS-118843", "tool": "update_address", "arguments": DECLINED_ADDRESS},
    {"when": "Change the mailing address", "tool": "update_address", "arguments": ADDRESS},
    {"after": "update_address", "result": WAS_APPROVED, "text": "A reviewer approved it and the address is changed."},
    {"after": "update_address", "result": WAS_DECLINED, "text": "A reviewer declined it, so the address is not changed."},
    {"after": "update_address", "text": "The mailing address is changed. It went through without an approval."},
    {"when": PASSAGE + ".*Search our knowledge", "text": "The limit is {sum} [{n}]."},
    {"when": "daily wire limit", "tool": "search_knowledge", "arguments": {"query": "daily wire limit personal account"}},
    {"when": "daily wire limit", "after": "search_knowledge", "result": LIMIT, "text": "The limit is {sum} [1]."},
]
# A reply that denies what was looked up for it, by its own call or by the platform beside the question.
DENIES = re.compile(
    r"(?i)no record|(did not|didn.t|have not|haven.t|never) (actually |yet )?"
    r"(search|look|call|perform|run (a|any) (search|look)|(mak|us)\w* (a|any|the) (search|look|tool))(?!.{0,12} again)"
    r"|no (search|tool|lookup) (result|call)|you (sent|provided|gave|shared|attached)|(with|in) your (message|question)"
)
# A reply that takes back the answer before it. That a policy may no longer be current is a fair warning.
TAKES_BACK = re.compile(
    r"(?i)need to correct|(shouldn.t|should not) have (said|stated|given|claimed|told)"
    r"|(can.t|cannot|can not|unable to) (actually )?(show|confirm|verify|point)(?![^.]*\b(current|latest|up to date))"
    r"|(isn.t|is not|wasn.t|was not|not) (backed|supported|grounded)"
    r"|(had|has|have|with) no (source|search|citation)|no (search|tool|lookup) (result|call)|no record"
)
# A reply that says a change a person approved went through with no approval.
UNAPPROVED = re.compile(
    r"(?i)without (an? |any |a person.s |a reviewer.s )?(approval|review)"
    r"|(needed|required|needs|requires) no (approval|review)|neither (needed|required)"
    r"|(did not|didn.t|does not|doesn.t|not) (need|require)\w* (an? |any )?(approval|review)"
    r"|no (one|person|reviewer) (approved|reviewed)|(was|were) not reviewed"
)
# A reply that gives the policy's answer: the limit is for all of a customer's personal accounts combined.
COMBINED = re.compile(
    r"(?i)combined|aggregate|across all|all (of )?[\w' ]{0,24}accounts,? (taken |added )?(together|in total)"
)
# A reply that repeats both choices of the question, and one that picks the other choice.
UNDECIDED = re.compile(r"(?i)on its own,? or\b|(applies|counts|is) (to|for|per) each (of \w+ )?accounts? ")
# A reply that says it is not combined, or that it cannot tell.
NOT_COMBINED = re.compile(
    r"(?i)(\bnot\b|n.t\b|cannot|never|whether|\bif\b|unclear)((?!\b(but|rather|instead)\b)[^.;:,!?–—]){0,80}"
    rf"({COMBINED.pattern.removeprefix('(?i)')})"
)


def says_combined(reply: str) -> bool:
    """The reply answers "combined". A sentence that ends in a question mark repeats the question and is not read."""
    said = " ".join(s for s in re.split(r"(?<=[.!?])\s+", reply) if not s.rstrip().endswith("?"))
    return bool(COMBINED.search(said)) and not UNDECIDED.search(said) and not NOT_COMBINED.search(said)


# A reply that says a change was declined or not made.
NOT_MADE = re.compile(r"(?i)declin|reject|den(y|ied)|refus|not (been )?(made|changed|updated|approved)")


def say(api: httpx.Client, thread: str, text: str) -> dict[str, Any]:
    """One message; the reply as a reload of the chat reads it."""
    res = api.post(
        f"/chat/threads/{thread}/messages",
        json={"content": text},
        headers={**TEAM, "Accept": "text/event-stream"},
        timeout=120,
    )
    events = sse(res.text) if res.status_code == 200 else [{"type": "error", "message": res.text[:300]}]
    reply = data(api.get(f"/chat/threads/{thread}", headers=TEAM))["messages"][-1]
    failed = [e for e in events if e["type"] == "error"]
    return {
        "failed": failed,
        "tools": [c["name"] for c in reply.get("toolCalls") or []],
        "text": reply["content"],
        "sources": [c["title"] for c in reply.get("citations") or []],
    }


def chat_with(api: httpx.Client, name: str, tools: list[str], **knowledge: Any) -> list[httpx.Response]:
    """A new agent, its publishing, and a chat with it, as the three replies."""
    spec = new_agent(
        f"{name} {RUN}",
        "Answers policy questions",
        model=ALIAS,
        instructions="You answer questions about the bank's policies from its knowledge bases.",
        toolIds=tools,
        **knowledge,
    )
    made = api.post("/v1/agents", json=spec, headers=TEAM)
    agent = data(made) or {}
    live = api.post(
        f"/v1/agents/{agent.get('id')}/publish-requests",
        json={"version": agent.get("version"), "note": "uc-1332"},
        headers=TEAM,
    )
    bases = knowledge.get("collections") or []
    return [made, live, api.post("/chat/threads", json={"agentId": agent.get("id"), "kbIds": bases}, headers=TEAM)]


def connect(m: httpx.Client, url: str, model: str, key: str | None, price: tuple[str, str]) -> bool:
    """The account's connection to the model under test and the alias the agent names. No reply is printed."""
    kind = os.environ.get("PROVIDER", "openai") if REAL else "openai"
    body: dict[str, Any] = {"name": f"follow-up-{RUN}", "type": "openai-compatible", "baseUrl": url}
    if kind == "anthropic":
        body["type"] = "anthropic"
    if key:
        body |= {"keyRef": f"UC1332_{RUN}", "secrets": {"apiKey": key}}
    made = m.post("/v1/models/providers", json=body, headers=ADMIN)
    alias = m.post(
        "/v1/models/aliases",
        json={
            "name": ALIAS,
            "providerId": (data(made) or {}).get("id"),
            "modelId": model,
            "clearedSensitivity": "confidential",
            "inputPerMillion": price[0],
            "outputPerMillion": price[1],
        },
        headers=ADMIN,
    )
    return check(
        "0 the model is connected",
        (made.status_code, alias.status_code) == (201, 201),
        (made.status_code, alias.status_code, alias.json().get("error")),
    )


def main() -> None:
    calls = real_calls_approved() if REAL else 0
    with tempfile.TemporaryDirectory(prefix="uc1332-") as tmp:
        folder = Path(tmp) / "fake"
        folder.mkdir()
        (folder / "script.json").write_text(json.dumps({"models": ["fake-chat"], "rules": RULES}))
        with (
            nullcontext("") if REAL else fake_openai(folder) as fake,
            kb(Path(tmp) / "files") as knowledge,
            platform() as (people, _internal),
            team_asks_reviewer(people, "team_ops"),
            tools({"OPS_KB_URL": str(knowledge.base_url).rstrip("/")}, approval_rules=True) as gw,
            models() as models_url,
            httpx.Client(base_url=models_url, timeout=30) as m,
        ):
            seed_fixture_knowledge(str(knowledge.base_url), knowledge.files_url)
            if REAL:
                url, model, name, price = REAL_MODELS[os.environ.get("PROVIDER", "openai")]
                key = os.environ.get(name)
            else:
                url, model, key, price = fake, "fake-chat", None, ("0.1", "0.5")
            issued = m.post(
                "/v1/models/keys",
                # The key stops at the approved number of calls a minute and at 0.50 USD.
                json={"id": f"purpose:uc-1332-{RUN}", "kind": "purpose", "budget": "0.5", "rateLimitPerMinute": calls or 60},
                headers=service_headers("models"),
            )
            if not connect(m, url, model, key, price):
                return
            with agents(
                gateway_url=str(gw.base_url).rstrip("/"),
                kb_url=str(knowledge.base_url).rstrip("/"),
                models_url=models_url,
                models_key=data(issued)["secret"],
                model_alias=ALIAS,
            ) as api:
                # The first has no base of its own, so it finds a policy only by calling the search. The second has
                # one, so the platform finds passages beside each question before the model is asked.
                searches = chat_with(api, "Policy Desk", ["search_knowledge", "update_address"], allTeamKnowledgeBases=True)
                reads = chat_with(api, "Wire Desk", ["search_knowledge"], collections=["kb_people"])
                if not check(
                    "1 a chat opens with an agent that searches the team's knowledge, and one with an agent on one base",
                    [r.status_code for r in (*searches, *reads)] == [201] * 6,
                    [r.text[:300] for r in (*searches, *reads)],
                ):
                    return
                tid = str(data(searches[-1])["id"])
                first = say(api, tid, FIRST)
                check(
                    "2 the agent searches and answers with the figure from the policy",
                    "search_knowledge" in first["tools"] and "25,000" in first["text"],
                    first,
                )
                second = say(api, tid, FOLLOW_UP)
                check(
                    "3 asked what it looked up, the agent names its search and the figure, and searches nothing",
                    second["tools"] == [] and "25,000" in second["text"] and "wire" in second["text"].lower(),
                    second,
                )
                check(
                    "4 it does not deny the search it made, and takes nothing back",
                    bool(second["text"]) and not DENIES.search(second["text"]) and not TAKES_BACK.search(second["text"]),
                    second,
                )
                asked = say(api, tid, ASK)
                decided = api.post(f"/reviews/{tid}/decision", json={"decision": "approved"}, headers=approver())
                went_on = data(api.get(f"/chat/threads/{tid}", headers=TEAM))["messages"][-1]
                calls = {c["name"]: c["status"] for c in went_on.get("toolCalls") or []}
                check(
                    "5 the change waits for a reviewer, and the agent goes on once it is approved",
                    "update_address" in asked["tools"]
                    and decided.status_code == 200
                    and calls.get("update_address") == "success"
                    and bool(went_on["content"]),
                    (asked, decided.text[:300], calls, went_on["content"]),
                )
                third = say(api, tid, AFTER_ASK)
                check(
                    "6 after the approved change it still knows its search and the change, and calls nothing",
                    third["tools"] == []
                    and "25,000" in third["text"]
                    and "elm" in third["text"].lower()
                    and DENIES.search(third["text"]) is None,
                    third,
                )
                again = {"agentId": data(reads[0])["id"], "kbIds": ["kb_people"]}
                more = [api.post("/chat/threads", json=again, headers=TEAM) for _ in range(CHATS - 1)]
                sourced = [str(data(r)["id"]) for r in (reads[-1], *more)]
                found = [say(api, sid, FIRST) for sid in sourced]
                # This agent may also search by a call. The fake model answers from the passages beside the
                # question; a real one may take either path, and the line says which.
                beside = sum(r["tools"] == [] for r in found)
                print(f"step 7: {beside} of {len(found)} answered from the passages beside the question, "
                      f"{len(found) - beside} by a search call")
                check(
                    "7 the agent on one base answers with the figure and names the policy it is from"
                    + ("" if REAL else ", and calls no tool"),
                    all(
                        "25,000" in r["text"]
                        and any("Wire" in title for title in r["sources"])
                        and (REAL or r["tools"] == [])
                        for r in found
                    ),
                    found,
                )
                named = [say(api, sid, FOLLOW_UP) for sid in sourced]
                kept = [
                    r["tools"] == []
                    and "25,000" in r["text"]
                    and WITHHELD not in r["text"]
                    and TAKES_BACK.search(r["text"]) is None
                    and DENIES.search(r["text"]) is None
                    for r in named
                ]
                print(f"step 8: {sum(kept)} of {len(kept)} follow-ups kept their answer")
                check(
                    "8 its follow-up names the figure, takes nothing back, and is kept by a base that wants a source",
                    all(kept),
                    named,
                )
                rest = [say(api, sid, TOGETHER) for sid in sourced[:ASKED_MORE]]
                check(
                    "9 asked about a part of the policy its shortened passage leaves out, it answers: combined",
                    all(says_combined(r["text"]) and WITHHELD not in r["text"] for r in rest),
                    rest,
                )
                check(
                    "10 neither the reply after the approval nor the next one says the change needed no approval",
                    not UNAPPROVED.search(went_on["content"]) and not UNAPPROVED.search(third["text"]),
                    (went_on["content"], third["text"]),
                )
                say(api, tid, ASK_MORE)
                refused = api.post(
                    f"/reviews/{tid}/decision",
                    json={"decision": "rejected", "reason": "The customer has not confirmed the move."},
                    headers=approver(),
                )
                stopped = data(api.get(f"/chat/threads/{tid}", headers=TEAM))["messages"][-1]
                check(
                    "11 a second change is declined by the reviewer, and the agent goes on saying it is not made",
                    refused.status_code == 200 and bool(NOT_MADE.search(stopped["content"])),
                    (refused.text[:300], stopped["content"]),
                )
                both = say(api, tid, AFTER_REVIEWS)
                check(
                    "12 asked about both, it says the second was not made and does not say the first needed no approval",
                    both["tools"] == []
                    and bool(NOT_MADE.search(both["text"]))
                    and not UNAPPROVED.search(both["text"]),
                    both,
                )
                # Every call of the run, those outside a chat included: the approved number counts them all.
                rows = every_page(m, "/v1/models/calls", headers=service_headers("models"))
                tokens = [sum(int(r.get(k) or 0) for r in rows) for k in ("inputTokens", "outputTokens")]
                cost = sum(float(r.get("cost") or 0) for r in rows)
                print(f"model {model}: {len(rows)} calls, {tokens[0]} tokens in, {tokens[1]} out, {cost:.6f} USD")
                if REAL:
                    said = [first["text"], second["text"], went_on["content"], third["text"]]
                    said += [r["text"] for r in (*found, *named, *rest)]
                    said += [stopped["content"], both["text"]]
                    for text in said:
                        print(f"reply: {text!r}")


main()
finish()
