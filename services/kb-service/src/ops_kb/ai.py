"""The model calls a split makes for a source's AI steps (likely questions), through models-service with kb-service's
own key (step `kb:questions`). The split is synchronous, so it runs in a worker thread on a blocking client.

One run (a sync or a rebuild) shares one client, named to models-service by the run's own id with the source's ceiling
in money (its `aiCeiling`, $5 by default): models-service refuses a call once what it recorded for the run reaches it,
and refuses every call of kb-service's key past the environment's daily cap. The run records what the calls spent
(calls, input and output tokens) and why the step stopped if it did."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from ops_ingest import ModelBudgetSpent, ModelReplyUnusable, ModelUnavailable
from ops_service_kit.ids import new_id
from ops_service_kit.model_calls import ENDINGS, IngestModel, ModelCallError
from ops_service_kit.settings import Endpoint

QUESTIONS_STEP = "kb:questions"
# A document card's call, billed apart from likely questions so its spend shows on its own line.
CARD_STEP = "kb:card"
# models-service's refusals that mean a spend ceiling, which stop the step as a ceiling rather than an outage.
CEILINGS = {
    "run_spend_cap": "this sync reached its source's ceiling",
    "daily_spend_cap": "today's ceiling for the environment",
}


class AiClient(Protocol):
    """ops_ingest's ModelClient that also counts what it spent."""

    @property
    def calls(self) -> int: ...

    @property
    def input_tokens(self) -> int: ...

    @property
    def output_tokens(self) -> int: ...

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str: ...


# A client for one tenant's run, by (tenant, run id, the run's ceiling in money); None in a stack with no
# models-service, where an approved AI step adds nothing and the run says why.
AiClients = Callable[[str, str, float], AiClient]


@dataclass
class ModelsIngest:
    """IngestModel on models-service, its refusals as ops_ingest's ModelUnavailable so the split stops asking."""

    inner: IngestModel
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Calls by step (`kb:card` as `card`), so the run says what each step cost apart from the others.
    by_step: dict[str, int] = field(default_factory=dict[str, int])

    def complete(self, prompt: str, *, alias: str, max_tokens: int, step: str | None = None) -> str:
        before = self.inner.calls
        try:
            return self.inner.complete(prompt, alias=alias, max_tokens=max_tokens, step=step)
        except ModelCallError as e:
            if e.code in CEILINGS:
                raise ModelBudgetSpent(CEILINGS[e.code]) from e
            if e.code in ENDINGS:
                # One piece's reply held nothing to use; the split skips that piece, not the rest of the document.
                raise ModelReplyUnusable(e.code) from e
            raise ModelUnavailable(e.code) from e
        finally:
            if made := self.inner.calls - before:
                name = (step or self.inner.step).removeprefix("kb:")
                self.by_step[name] = self.by_step.get(name, 0) + made
            self.calls, self.input_tokens, self.output_tokens = (
                self.inner.calls,
                self.inner.input_tokens,
                self.inner.output_tokens,
            )


@dataclass
class _OnStep:
    """A run's client whose calls are billed under another step; they still count in the run and its ceiling."""

    run: ModelsIngest
    step: str

    @property
    def calls(self) -> int:
        return self.run.calls

    @property
    def input_tokens(self) -> int:
        return self.run.input_tokens

    @property
    def output_tokens(self) -> int:
        return self.run.output_tokens

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        return self.run.complete(prompt, alias=alias, max_tokens=max_tokens, step=self.step)


@dataclass
class SharedReplies:
    """One split's client that repeats what `said` holds, so two splits of one document pay for, and agree on, what
    they share. A prompt a split asks again is a new question: its second answer is the other split's second too."""

    client: AiClient
    said: dict[tuple[str, str, int], str]
    asked: Counter[tuple[str, str]] = field(default_factory=Counter[tuple[str, str]])

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        key = (alias, prompt, self.asked[alias, prompt])
        self.asked[alias, prompt] += 1
        if key not in self.said:
            self.said[key] = self.client.complete(prompt, alias=alias, max_tokens=max_tokens)
        return self.said[key]


def on_step(client: AiClient, step: str) -> AiClient:
    """The run's client with its calls billed under `step`; a client not on models-service (a test's) is unchanged."""
    return _OnStep(client, step) if isinstance(client, ModelsIngest) else client


def models_clients(models: Endpoint, key: str) -> AiClients:
    def make(tenant: str, run_id: str, ceiling: float) -> AiClient:
        # Called with kb-service's model key, not a service token, so it is not a ServiceClient.
        http = httpx.Client(base_url=models.base, timeout=models.timeout_s)
        inner = IngestModel(http, key, tenant=tenant, step=QUESTIONS_STEP, run_id=run_id, run_cap=f"{ceiling:.2f}")
        return ModelsIngest(inner)

    return make


@dataclass
class AiRun:
    client: AiClient | None
    notes: set[str] = field(default_factory=set[str])
    # Kept cards that lost a claim to a new split, so the run's log says how many (a count in notes would be one line
    # per card).
    cards_cut: int = 0
    # Cards asked for and not written, by reason.
    cards_missed: dict[str, int] = field(default_factory=dict[str, int])

    def spend(self) -> dict[str, int]:
        c = self.client
        if c is None or not c.calls:
            return {}
        # A run's counts are whole numbers by name, so each step's calls is its own `modelCalls.<step>` count.
        steps = {f"modelCalls.{k}": n for k, n in c.by_step.items()} if isinstance(c, ModelsIngest) else {}
        return {"modelCalls": c.calls, "inputTokens": c.input_tokens, "outputTokens": c.output_tokens, **steps}

    def said(self) -> list[str]:
        """What the run's log says of its AI steps: why one stopped, and the cards cut or not written."""
        lines = sorted(self.notes)
        if self.cards_cut:
            lines.append(
                "Kept cards that dropped a claim whose quote no piece holds whole, as one across table cells does "
                f"under table rows: {self.cards_cut}."
            )
        return [*lines, *(f"Document cards not written, {why}: {n}." for why, n in sorted(self.cards_missed.items()))]


CURRENT: ContextVar[AiRun | None] = ContextVar("kb_ai_run", default=None)


@contextmanager
def ai_run(clients: AiClients | None, tenant: str, *, ceiling: float, fresh: bool = False) -> Generator[AiRun]:
    """One run's client and ceiling, for every split the run makes; a split inside a run shares it. `fresh` starts a
    run of its own (a rebuild, whose task may be made inside a sync)."""
    outer = None if fresh else CURRENT.get()
    if outer is not None:
        yield outer
        return
    run = AiRun(clients(tenant, new_id("airun"), ceiling) if clients is not None else None)
    token = CURRENT.set(run)
    try:
        yield run
    finally:
        CURRENT.reset(token)


def spent_on(counts: dict[str, int], log: list[str]) -> None:
    """The current run's model spend into its counts, and what its AI steps have to say into its log."""
    run = CURRENT.get()
    if run is None:
        return
    counts.update(run.spend())
    log.extend(run.said())


def card_lost_claims() -> None:
    """The current run kept a card that lost a claim to the split; a run with no current one has no log to say it in."""
    run = CURRENT.get()
    if run is not None:
        run.cards_cut += 1
