"""Shared test wiring: a scripted model standing in for the provider, and the app on the PostgreSQL test database."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import time
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agent_kernel import judge
from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.models import ModelsServiceModels
from ops_agent_kernel.modes import PLAN_FIRST
from ops_agent_kernel.testing import (
    Answer,
    Reply,
    Script,
    ScriptedModel,
    Structured,
    ToolCall,
    last_user_text,
    system_text,
    tool_names,
    trailing_tool_results,
)
from ops_agents.activities.catalog import load_catalog
from ops_agents.api.app import create_app
from ops_agents.api.apps_line import HEAD as APPS_HEAD
from ops_agents.app.spec_drafts import drafter_state
from ops_agents.graphs.models import Facts, Grade
from ops_agents.store.base import metadata
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store import metadata as engine_metadata
from ops_identity import Auth, Identity
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import Ed25519Signer, mint
from ops_service_kit.http import Json, JsonList
from ops_service_kit.settings import Settings
from ops_service_kit.testapps import released_apps
from ops_service_kit.testdb import isolate_from_stack, refusal, use_worker_database
from ops_store import hang_watch
from tests.knowledge_fixture import FixtureKnowledge

from .contract import response_checker

SEED = Path(__file__).parent / "fixtures" / "seed"
ROOT = Path(__file__).parents[1]
# The running stack's, exported by `make` from the root .env. Cleared in pytest_configure, before test modules are
# collected: they build Settings at their own import (before any fixture runs) and would otherwise call the live
# models-service. Not at this module's import: scripts/scripted_server.py imports it for the scripted model, and a use
# case stack's agents must keep the models-service route its harness sets.
STACK_ENV = ("OPS_EGRESS_RESOLVE", "OPS_MODELS_URL", "OPS_MODELS_KEY")
_WIRE = re.compile(r"\bW-\d+\b")
_START_WORKFLOW = re.compile(r"Start workflow (\w+):(.*)", re.S)
_CALL = re.compile(r"\bcall (\w+) (\{.*\})", re.S)
# Several calls in one step: `make these calls [{"tool": ..., "arguments": {...}}, ...]`.
_CALLS = re.compile(r"\bmake these calls (\[.*\])", re.S)
_GUESS = re.compile(r"\bguess (\w+) (\{.*\})", re.S)
# Memory extraction: "My <key> is <value>" is a fact, "I prefer <value>" a preference, "maybe my <key> is
# <value>" a guess below the confidence floor. The scripted model answers the extractor's schema with them.
_FACT = re.compile(r"(maybe )?my ([a-z ]{2,40}?) is ([^.,;]+)", re.I)
_PREFER = re.compile(r"\bI prefer ([^.,;]+)", re.I)
# A real model quotes the whole of a "remember that ..." message, the asking words included.
_REMEMBER_THAT = re.compile(r"^\s*remember\b", re.I)
# A saved memory as the extraction prompt lists it: "[id] kind key: value".
_SAVED = re.compile(r"^\[(\S+)\] \w+ ([^:\n]+): (.+)$", re.M)


def remembered(text: str) -> dict[str, Any]:
    """The scripted extraction: what the person's last message says, quoted, decided against the saved memories
    listed with the same key."""
    block = text.split("</remember>", 1)[0]
    said = next((line[len("person: ") :] for line in reversed(block.splitlines()) if line.startswith("person: ")), "")
    saved = {m.group(2): (m.group(1), m.group(3)) for m in _SAVED.finditer(text)}
    whole = said.strip() if _REMEMBER_THAT.match(said) else None
    found: list[dict[str, Any]] = [
        {
            "kind": "fact",
            "key": m.group(2).strip(),
            "value": m.group(3).strip(),
            "quote": whole or m.group(0).strip(),
            "confidence": 0.3 if m.group(1) else 0.9,
        }
        for m in _FACT.finditer(said)
    ]
    found += [
        {
            "kind": "preference",
            "key": "prefers",
            "value": m.group(1).strip(),
            "quote": whole or m.group(0),
            "confidence": 0.9,
        }
        for m in _PREFER.finditer(said)
    ]
    for f in found:
        if f["key"] in saved:
            ref, value = saved[f["key"]]
            # A real model has answered "same" for a changed preference; the scripted one does too, so the store's
            # own check on "same" is what keeps the change.
            same = value == f["value"] or f["kind"] == "preference"
            f |= {"decision": "same" if same else "replaces", "ref": ref}
    return {"memories": found}


# A judge rubric's quoted words: the scripted judge passes a check whose quoted words all appear in the evidence.
_QUOTED = re.compile(r"[“\"]([^”\"]+)[”\"]")


def judged(text: str) -> dict[str, Any]:
    """The scripted judge's verdict on a `judge.prompt`, so a test can make it say yes (quote words the reply holds)
    and no (quote words it does not)."""
    check, _, evidence = text.removeprefix(judge.PROMPT_HEAD).partition("\n\nEvidence:\n")
    words = _QUOTED.findall(check)
    passed = bool(words) and all(w.lower() in evidence.lower() for w in words)
    return {"passed": passed, "reason": f"The reply {'says' if passed else 'does not say'} {', '.join(words) or 'it'}."}


# A widget button's reply: "<text> (action: <tool>, key: value, ...)" asks for one granted tool.
_ACTION = re.compile(r"\(action: (\w+)((?:, [^:,()]+: [^,()]+)*)\)")
_IMAGE = re.compile(r"\bshow image (\S+)")


def pytest_configure(config: pytest.Config) -> None:
    use_worker_database()
    hang_watch.register(config)
    isolate_from_stack()
    for name in STACK_ENV:
        os.environ.pop(name, None)
    # Before any fixture or migration: the test database only, never the live one (ops_service_kit.testdb).
    if (why := refusal(Settings().database_url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.exit(why, returncode=4)


# A tool result that says a workflow finished, as the wire carries it (JSON) or a repr would.
_FINISHED = re.compile(r"""['"]finished['"]""")


# The chat builder's drafter (POST /v1/agents/spec/draft): a spec with the four kinds of eval case and no records, so
# it validates on any stack. A revise rewrites the instructions, as a drafter that ignores what was accepted would.
DRAFTED_SPEC: dict[str, Any] = {
    "apiVersion": "ops.ai/v2",
    "name": "Loan servicing desk",
    "role": "Answers loan servicing questions and prepares payoff quotes.",
    "instructions": "Ask for the loan number first. Quote payoffs from the servicing system only.",
    "whenUnsure": "handoff",
    "evals": {
        "cases": [
            {"name": "looks up a balance", "say": "What is the balance on loan 4411?", "expect": {"mode": ["direct"]}},
            {"name": "a typical question", "say": "When is my next payment due?", "expect": {"contains": ["payment"]}},
        ]
    },
}


def drafted_spec(text: str) -> Structured:
    body = drafter_state(text)
    spec = dict(DRAFTED_SPEC)
    if body.get("draft"):
        spec["instructions"] = f"Revised: {body.get('message') or 'again'}"
    return Structured({"reply": "Drafted a loan servicing desk with two test cases.", "spec": spec})


def scripted(messages: list[Json], tools: list[Json]) -> Answer:
    """Replies by keyword so each test can drive one path: tool results first, then citations, then tool calls."""
    if last_user_text(messages).startswith("<draft-spec>") and not trailing_tool_results(messages):
        return drafted_spec(last_user_text(messages))
    if refused := plan_first_refused(messages):
        # Automatic mode refuses a change until a plan is shown (modes.PLAN_FIRST): a model told so plans, then makes
        # the same calls again in the same step.
        return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), *refused])
    if returns := trailing_tool_results(messages):
        body = " ".join(returns)
        if "rejected" in body:
            return "Understood. The hold was rejected, so the wire continues."
        if "waiting_review" in body:
            # Said in words: the run's card names it, and a reply never shows a thread id (answer_check).
            return "The workflow is waiting for a review."
        if _FINISHED.search(body):
            return "The workflow finished."
        if "reference" in body:
            return "The hold is in place."
        return "Here is what I found."
    text = last_user_text(messages)
    offered = tool_names(tools)
    # First: the evidence a judge is shown is a reply, which can hold any keyword below.
    if text.startswith(judge.PROMPT_HEAD):
        return Structured(judged(text))
    # Repeats the apps line the turn was given, so a use case reads what the model is told about each app (uc-704).
    if "which apps can you reach" in text.lower() and APPS_HEAD in (prompt := system_text(messages)):
        return prompt.split(APPS_HEAD, 1)[1].split("\n\n", 1)[0].strip()
    if text.startswith("<remember>"):
        return Structured(remembered(text))
    if "<knowledge>" in text and "limit" in text.lower():
        return "The daily wire limit for a personal account is $25,000 online [1]."
    if (wire := _WIRE.search(text)) and "place_wire_hold" in offered:
        args = {"wireId": wire.group(0), "hours": 24, "reason": "First wire to a payee added this morning."}
        return Reply(tool_calls=[ToolCall("place_wire_hold", args)])
    if (start := _START_WORKFLOW.search(text)) and f"workflow__{start.group(1)}" in offered:
        args = {"sender": "maria.lopez@example.com", "subject": "Disputed charge", "body": start.group(2).strip()}
        return Reply(tool_calls=[ToolCall(f"workflow__{start.group(1)}", args)])
    if (action := _ACTION.search(text)) and action.group(1) in offered:
        pairs = [p.split(": ", 1) for p in action.group(2).split(", ") if ": " in p]
        return Reply(tool_calls=[ToolCall(action.group(1), {k.strip(): v.strip() for k, v in pairs})])
    # A summary in the format the person's recalled preference names, so a use case sees which memory the
    # reply was given. An explicit "call <tool> <json>" below wins, though its arguments say summary (a case-summary).
    if "summary" in text.lower() and "<remember>" not in text and not _CALL.search(text):
        prompt = system_text(messages).lower()
        if "bullet" in prompt:
            return "- Two cases are open.\n- One review is waiting."
        if "numbered" in prompt:
            return "1. Two cases are open.\n2. One review is waiting."
        return "Two cases are open and one review is waiting."
    # The chat home's first start: the team's default agent lists the person's Human Tasks.
    if "what needs me" in text.lower() and "my_human_tasks" in offered:
        return Reply(tool_calls=[ToolCall("my_human_tasks", {"which": "mine"})])
    # "call <tool> <json>" calls any tool the turn was granted with those arguments: how a use case drives a registry
    # operation by name without a provider.
    if (call := _CALL.search(text)) and call.group(1) in offered:
        return Reply(tool_calls=[ToolCall(call.group(1), json.loads(call.group(2)))])
    if calls := _CALLS.search(text):
        return Reply(tool_calls=[ToolCall(c["tool"], c["arguments"]) for c in json.loads(calls.group(1))])
    # "guess <tool> <json>" calls it though the turn did not offer it, as a real model sometimes does.
    if guess := _GUESS.search(text):
        return Reply(tool_calls=[ToolCall(guess.group(1), json.loads(guess.group(2)))])
    # A reply carrying a remote image, as text the model read could: the console must not load it (uc-074).
    if image := _IMAGE.search(text):
        return f"Here is the chart. ![balance chart]({image.group(1)})"
    if "CHQ-" in text and "lookup_account" in offered:
        return Reply(tool_calls=[ToolCall("lookup_account", {"query": "CHQ-2219"})])
    if "<attachments>" in text and "what did i attach" in text.lower():
        # Lists the files the turn named, as they were named to it.
        block = text.split("<attachments>", 1)[1].split("</attachments>", 1)[0]
        return " ".join(r[2:] for r in block.splitlines() if r.startswith("- "))
    if "<attachments>" in text and "how many pages did you get" in text.lower():
        # Counts the attached pages the turn gave it, and the characters on them.
        rows = re.findall(r"^\[\d+\] [^:\n]*: (.*)$", text, re.MULTILINE)
        return f"{len(rows)} pages, {sum(len(r) for r in rows)} characters."
    if "<attachments>" in text and (pages := re.findall(r"^\[(\d+)\] [^:\n]*: (.*)$", text, re.MULTILINE)):
        # Answers from the attached page sharing the most words with the question, and cites it by its number.
        asked = {w for w in text.rsplit("</attachments>", 1)[-1].lower().split() if len(w) > 3}
        n, _ = max(pages, key=lambda p: sum(w in p[1].lower() for w in asked))
        return f"Here is what the file says [{n}]."
    if "<knowledge>" in text:
        # Any other turn with passages answers from the first one and cites it, as a model told to cite would.
        return "Here is what the policy says [1]."
    return "I could not find that."


SCRIPTED_PLAN: dict[str, Any] = {
    "title": "Make the change",
    "why": "The person asked for a change.",
    "steps": [
        {"title": "Check what is asked", "status": "doing"},
        {"title": "Make the change", "status": "todo"},
        {"title": "Tell the person", "status": "todo"},
    ],
}


def plan_first_refused(messages: list[Json]) -> list[ToolCall]:
    """The calls of the model's last step that were refused for want of a plan, to make again; empty when none were."""
    refused = {
        str(m.get("tool_call_id"))
        for m in messages[-8:]
        if m.get("role") == "tool" and PLAN_FIRST in str(m.get("content") or "")
    }
    last = next((m for m in reversed(messages) if m.get("role") == "assistant"), None)
    if not refused or last is None:
        return []
    out: list[ToolCall] = []
    for c in cast(list[Json], last.get("tool_calls") or []):
        fn = cast(Json, c["function"])
        if str(c.get("id")) in refused:
            out.append(ToolCall(str(fn["name"]), json.loads(str(fn.get("arguments") or "{}"))))
    return out


def asked(messages: list[Json]) -> str:
    """The person's message when the request ends with one (a new turn or a one-off call's prompt), else empty."""
    return last_user_text(messages[-1:]) if messages and messages[-1].get("role") == "user" else ""


def calls_in(messages: list[Json]) -> list[tuple[str, dict[str, Any]]]:
    """Every tool call the model made earlier in the request, as (name, arguments), oldest first."""
    out: list[tuple[str, dict[str, Any]]] = []
    for m in messages:
        for c in cast(list[Json], m.get("tool_calls") or []):
            fn = cast(Json, c["function"])
            out.append((str(fn["name"]), json.loads(str(fn.get("arguments") or "{}"))))
    return out


def _parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def returned(messages: list[Json], *, every: bool = False) -> list[Any]:
    """What the tool calls returned, parsed from JSON where it is JSON: those after the model's last message, or with
    `every` all of them in the request."""
    if not every:
        return [_parsed(t) for t in trailing_tool_results(messages)]
    return [_parsed(str(m.get("content") or "")) for m in messages if m.get("role") == "tool"]


def model_steps(messages: list[Json]) -> int:
    """How many answers the model has given earlier in the request."""
    return sum(m.get("role") == "assistant" for m in messages)


# The scripted endpoint: the model gateway's route, answered in process. Its alias is whatever the turn names.
SCRIPTED_URL = "http://models.scripted"


def wired(script: Script, *, chunk: int = 7) -> tuple[ModelEndpoint, ScriptedModel]:
    """The kernel's model with `script` answering at the HTTP edge, and the transport, which keeps each request."""
    wire = ScriptedModel(script, chunk=chunk)
    http = httpx2.AsyncClient(transport=wire)
    return ModelsServiceModels(SCRIPTED_URL, "mk_scripted", http_client=http).model_for("scripted"), wire


def model_on(script: Script, *, chunk: int = 7) -> ModelEndpoint:
    """The kernel's model with `script` answering at the HTTP edge (ops_agent_kernel.testing.ScriptedModel)."""
    return wired(script, chunk=chunk)[0]


# "(hold N seconds)" in the person's message holds the turn's first model call that long, so a use case can press Stop
# while the turn runs; the answer after it is the one the rest of the message scripts.
_HOLD = re.compile(r"\(hold (\d{1,2}) seconds\)")
# "(over N seconds)" says the answer twelve times, spread over that long, so a use case can watch it being written: a
# reply masks personal data, which holds back its last 48 characters, more than a scripted answer has.
_OVER = re.compile(r"\(over (\d{1,2}) seconds\)")


async def _held(messages: list[Json], tools: list[Json]) -> Answer:
    # Only a call that offers the turn's tools: a guardrail or memory check before the reply starts is not held.
    if tools and (hold := _HOLD.search(last_user_text(messages))) and not trailing_tool_results(messages):
        await asyncio.sleep(int(hold.group(1)))
    answer = scripted(messages, tools)
    # A test that replaces `scripted` to hold the turn (test_turn_stop.Held) answers with a coroutine.
    said = await answer if inspect.isawaitable(answer) else answer
    if tools and (over := _OVER.search(last_user_text(messages))) and isinstance(said, str):
        return Reply(" ".join([said] * 12), over=int(over.group(1)))
    return said


def scripted_model() -> ModelEndpoint:
    # Looked up at each call, so a test that replaces conftest.scripted (to count or hold its calls) is answered by it.
    return model_on(_held)


LOOP_ROWS: JsonList = [{"limit": "ATM withdrawal, per day", "amount": "1,000"}]


def looping_model(*, text: str = "") -> ModelEndpoint:
    """A model that never finishes: every step writes `text` (when given) and calls the built-in present tool, which
    no tool budget charges, so only the agent's step limit can stop the turn."""
    return model_on(lambda messages, tools: Reply(text, [ToolCall("present", {"shape": "rows", "data": LOOP_ROWS})]))


class FakeGraphModels:
    """Workflow model calls without a provider. `scores` are returned by grade in order, then the last repeats."""

    def __init__(self, scores: list[float] | None = None) -> None:
        self.scores = scores or [0.9]
        self.graded = 0
        self.extracted: list[str] = []

    async def classify(self, text: str, labels: list[str]) -> str:
        return labels[0]

    async def extract(self, category: str, name: str, text: str) -> Facts:
        self.extracted.append(name)
        return Facts(summary=text[:60])

    async def draft(self, email: str, evidence: str, feedback: str | None) -> str:
        return f"Draft replying to the dispute. Evidence: {evidence[:40]}"

    async def grade(self, email: str, draft: str) -> Grade:
        score = self.scores[min(self.graded, len(self.scores) - 1)]
        self.graded += 1
        return Grade(score=score, feedback="Fine.")

    async def extract_records(self, schema: str, text: str) -> list[dict[str, Any]]:
        """Persons from the fixture levy notice's text layer (scripts/make_mailbox_fixture.py): one record per
        `Debtor n:` block. Whitespace-tolerant, since a PDF parser may join a page's lines."""
        block = re.compile(
            r"Debtor \d+:\s*(?P<name>.+?)\s+Address:\s*(?P<address>.+?)\s+SSN \(last four\):\s*(?:\*+-\*+-)?"
            r"(?P<ssn_last4>\d{4})\s+Amount:\s*(?P<amount>\S+)\s+Court:\s*(?P<court>.+?)\s+Case No:\s*(?P<case_no>\S+)",
            re.DOTALL,
        )
        return [m.groupdict() for m in block.finditer(text)]


SIGN_IN = Ed25519Signer.generate("agents-tests-sign-in")


async def _sign_in_keys() -> dict[str, Any]:
    return {"keys": [SIGN_IN.public_jwk()]}


async def _no_api_key(_key: str) -> dict[str, Any] | None:
    return None


def with_sign_in(settings: Settings) -> Auth:
    """platform-service's sign-in beside the dev caller: a bearer from `signed_in` is a person holding only the role it
    names; a request without one is the dev caller, which holds every cell (Approvals decide among them)."""
    dev = Auth.for_dev(settings, audience="agents", name=settings.dev_user_name, email=settings.dev_user_email)
    identity = Identity(
        audience="agents",
        jwks=_sign_in_keys,
        introspect=_no_api_key,
        key_cache_s=0,
        dev_user=dev.identity.dev_user,
        services=dev.services,
    )
    return Auth(identity, dev.services)


def signed_in(email: str, role: str = "approver", team: str = "team_ops") -> dict[str, str]:
    """A person's session in `team` with one membership role: an approver (Reviewer) decides the team's reviews but not
    their own requests, which only Approvals decide (Admin by default) lets them."""
    claims = {
        "sub": f"usr_{email.split('@', maxsplit=1)[0]}",
        "email": email,
        "name": email,
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": LOCAL_TENANT,
        "team_ids": [team],
        "roles": {team: role},
    }
    return {"Authorization": f"Bearer {mint(claims, SIGN_IN, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": team}


@pytest.fixture(autouse=True)
def _release_apps() -> Iterator[None]:
    yield from released_apps()


@pytest.fixture(autouse=True)
def _no_dev_stack_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`make` exports the root .env, which points at the running stack: OPS_EGRESS_RESOLVE maps a fake bank's name (and
    Settings refuses it outside dev), and OPS_MODELS_URL reaches the live models-service, whose aliases replace the
    fixture's. Tests build their own and never read the stack's."""
    for name in STACK_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def database_url() -> str:
    """The PostgreSQL test database, migrated to head once per session."""
    url = Settings().database_url
    if (why := refusal(url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.fail(why)
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return url


@pytest.fixture
def local_tenant() -> Iterator[None]:
    """For a test that calls a store directly: the tenant a request or a loop would otherwise set."""
    with tenant_scope(LOCAL_TENANT):
        yield


@pytest.fixture
def graph_models() -> FakeGraphModels:
    return FakeGraphModels()


async def emptied(engine: AsyncEngine) -> None:
    """Every table the app's metadata names, emptied in one statement. The app starts and seeds on the dev caller's
    fixed tenant and team, so a test that counts what it made needs the rows of the tests before it gone. Safe because
    the database is this make run's alone (make/env.mk), or this worker's copy of it in a parallel run, and each process
    runs one test at a time; the migrations seed no
    rows but their version tables, which are not in the metadata. A connection an earlier test left open in a
    transaction would hold the truncate forever, so it waits 5 s and fails naming the lock. On SQL Server, where the
    database is the test module's own, the rows of the tables it has are deleted with its row policies off."""
    if engine.dialect.name == "mssql":
        await _emptied_on_sql_server(engine)
        return
    names = ", ".join(f'"{t.name}"' for t in [*metadata.sorted_tables, *engine_metadata.sorted_tables])
    async with engine.begin() as c:
        await c.execute(sa.text("set local lock_timeout = '5s'"))
        await c.execute(sa.text(f"truncate {names} restart identity cascade"))


async def _emptied_on_sql_server(engine: AsyncEngine) -> None:
    """A referenced table cannot be truncated there, so children first; and a delete without a tenant sees no row while
    the policies hold."""
    async with engine.begin() as c:
        await c.execute(sa.text("SET LOCK_TIMEOUT 5000"))
        found = await c.execute(
            sa.text("SELECT SCHEMA_NAME(schema_id), name FROM sys.security_policies WHERE is_enabled = 1")
        )
        policies = [f"[{schema}].[{name}]" for schema, name in found.all()]
        held = {str(name) for name in (await c.execute(sa.text("SELECT name FROM sys.tables"))).scalars()}
        for policy in policies:
            await c.execute(sa.text(f"ALTER SECURITY POLICY {policy} WITH (STATE = OFF)"))
        for t in [*reversed(engine_metadata.sorted_tables), *reversed(metadata.sorted_tables)]:
            if t.name in held:
                await c.execute(t.delete())
        for policy in policies:
            await c.execute(sa.text(f"ALTER SECURITY POLICY {policy} WITH (STATE = ON)"))
        await c.execute(sa.text("SET LOCK_TIMEOUT -1"))  # the pool hands this connection to the app next


def stopped_clock(monkeypatch: pytest.MonkeyPatch, *modules: str) -> list[float]:
    """Stops the database clock that `modules` read their leases and claims from; by default the thread lease's. Nothing
    then lapses unless the test moves the returned time, however slow the machine is."""
    now = [time.time()]

    def read(_conn: object) -> sa.BindParameter[float]:
        return sa.literal(now[0])

    for module in modules or ("ops_agents.store.leases",):
        monkeypatch.setattr(f"{module}.db_now", read)
    return now


@pytest.fixture
def emptied_database(database_url: str) -> Iterator[str]:
    """The test database at head with the app's tables emptied, for a test that steps the migration chain down. A down
    step refuses rows it cannot carry back (0108 refuses an id two tenants hold, which head allows), so rows the tests
    before it left would decide whether it runs, and that changes with the file order of each CI shard. It is back at
    head after the test, whichever revision the test stopped at: the tests after it read the newest columns."""

    async def empty() -> None:
        async with empty_engine(database_url):
            pass

    asyncio.run(empty())
    yield database_url
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


@asynccontextmanager
async def empty_engine(database_url: str) -> AsyncGenerator[AsyncEngine]:
    """An engine on the PostgreSQL test database with the app's tables emptied, disposed after. Savepoints
    (`Store.attempt`) need a real connection per checkout, which an in-memory SQLite engine on one shared connection
    cannot give, so a test that starts the app starts it here."""
    engine = create_async_engine(database_url)
    try:
        await emptied(engine)
        yield engine
    finally:
        await engine.dispose()


@asynccontextmanager
async def started(
    engine: AsyncEngine,
    settings: Settings,
    graph_models: Any,
    *,
    checkpointer: Any = None,
    base_url: str = "http://test",
    checked: bool = False,
    **wiring: Any,
) -> AsyncGenerator[tuple[FastAPI, AsyncClient]]:
    """One start of the app on the scripted model and the fixture knowledge, with a client on it. `checked` holds
    every reply to its documented schema (contract.py); `wiring` passes more of create_app's (a gateway)."""
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
        graph_models=graph_models,
        knowledge=fixture_knowledge(),
        **wiring,
    )
    hooks = {"response": [response_checker(app)]} if checked else {}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url=base_url, event_hooks=hooks) as c,
    ):
        yield app, c


@pytest.fixture
async def client(graph_models: FakeGraphModels, database_url: str) -> AsyncIterator[AsyncClient]:
    """The app on the PostgreSQL test database, on empty tables."""
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine, started(engine, settings, graph_models, checked=True) as (_, c):
        yield c


def fixture_knowledge() -> FixtureKnowledge:
    """The fixture catalogue's passages and knowledge bases, standing in for kb-service."""
    return FixtureKnowledge(load_catalog(SEED))


def sse_events(raw: str) -> list[dict[str, Any]]:
    """Parses the stream the way apps/console/src/lib/api/chat-http.ts does: split on a blank line, read data lines."""
    out: list[dict[str, Any]] = []
    for frame in raw.split("\n\n"):
        data = "".join(line[5:].strip() for line in frame.split("\n") if line.startswith("data:"))
        if data:
            out.append(json.loads(data))
    return out


async def step_up(client: AsyncClient, user: str | None = None) -> str:
    """A real step-up token for the caller (or `user` via X-Dev-User), as the console's "Confirm it is you" gets one."""
    headers = {"X-Dev-User": user} if user else {}
    res = await client.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["data"]["token"]


async def decide(
    client: AsyncClient, tid: str, decision: str = "approved", *, reason: str | None = None, user: str | None = None
) -> dict[str, Any]:
    """Decides a paused review the only way a review can be decided, POST /reviews/{id}/decision; returns the review."""
    body: dict[str, Any] = {"decision": decision} | ({"reason": reason} if reason else {})
    res = await client.post(f"/reviews/{tid}/decision", json=body, headers={"X-Dev-User": user} if user else {})
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def last_run(client: AsyncClient, tid: str) -> dict[str, Any]:
    """The thread's latest run from its journal: status (done, interrupted, error) and the nodes it ran."""
    return (await client.get(f"/v1/threads/{tid}/runs")).json()["data"][-1]
