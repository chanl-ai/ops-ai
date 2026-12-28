"""The gateway's client for OPA's data API. OPA runs as the official container (`compose.yaml`, service `opa`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from ops_service_kit.errors import ServiceUnavailable
from ops_service_kit.http import JsonValue
from ops_service_kit.logging import get_logger

log = get_logger("ops_tools.opa")

DECISION = "/v1/data/ops/gateway/decision"
# The id OPA's file watch gives the mounted policy (compose: /policy/gateway.rego); writing under the same id replaces
# that module instead of adding a second one with the same rules.
POLICY_ID = "policy/gateway.rego"
POLICY_FILE = Path(__file__).resolve().parents[2] / "policy" / "gateway.rego"
# The service callers the policy lets in (data.ops.identities). The gateway writes them at start rather than trusting
# OPA's mount: the one OPA container serves every checkout, and a mount of a folder that is gone serves no identities,
# so every agent's tool call reads as "caller identity is not registered".
DATA_FILE = POLICY_FILE.parent / "data.json"


# Start-up writes to OPA are retried for this long after a timeout or a refused connection: OPA is one container every
# gateway and test suite on the machine shares, and one slow answer while another suite loads it failed start-up
# outright (QA at cacf5bd8). Past the bound the last error stands, so an OPA that never answers still fails start-up.
START_UP_BOUND_S = 20.0
_BACKOFF_S = (0.2, 0.5, 1.0, 2.0)


# The policy's reason when a token does not verify against data.ops.secrets.review_key (policy/gateway.rego).
UNSIGNED = "approval token is not signed by the review service"
# The policy's reason when run_context.sub is not in data.ops.identities.
UNREGISTERED = "caller identity is not registered"


def registered_identities() -> list[str]:
    return list(json.loads(DATA_FILE.read_text())["ops"]["identities"])


class PolicyMismatchError(RuntimeError):
    """OPA does not hold the policy this gateway was built with."""


def policy_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class _Result(BaseModel):
    """OPA's answer to the gateway's decision query."""

    model_config = ConfigDict(extra="ignore")

    allow: bool
    reasons: list[str]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # Absent while the policy is not loaded.
    result: _Result | None = None


@dataclass(frozen=True)
class Decision:
    allow: bool
    reasons: list[str]


class OpaClient:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self._review_key: str | None = None
        self._identities: list[str] | None = None

    async def _starting(self, call: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
        """`call` retried after a timeout or a refused connection, with a short backoff, until START_UP_BOUND_S."""
        deadline, attempt = time.monotonic() + START_UP_BOUND_S, 0
        while True:
            try:
                return await call()
            except (httpx.TimeoutException, httpx.ConnectError):
                wait = _BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)]
                if time.monotonic() + wait > deadline:
                    raise
                attempt += 1
                await asyncio.sleep(wait)

    async def load_review_key(self, key: str) -> None:
        """Writes the review key into OPA's data. Callers of the gateway never reach OPA, so they cannot replace it."""
        r = await self._starting(lambda: self.client.put("/v1/data/ops/secrets", json={"review_key": key}))
        r.raise_for_status()
        self._review_key = key

    async def load_identities(self, identities: list[str]) -> None:
        """Writes the service callers the policy lets in into OPA's data."""
        r = await self._starting(lambda: self.client.put("/v1/data/ops/identities", json=identities))
        r.raise_for_status()
        self._identities = identities

    async def _identities_loaded(self) -> bool:
        r = await self.client.get("/v1/data/ops/identities")
        r.raise_for_status()
        return r.json().get("result") is not None

    async def _review_key_loaded(self) -> bool:
        r = await self.client.get("/v1/data/ops/secrets/review_key")
        r.raise_for_status()
        return r.json().get("result") == self._review_key

    async def load_policy(self, text: str) -> None:
        """Writes the gateway's policy into OPA. OPA's own file watch can miss an edit on a bind mount and keep serving
        the old rules, so the gateway does not rely on it."""
        r = await self._starting(
            lambda: self.client.put(f"/v1/policies/{POLICY_ID}", content=text, headers={"Content-Type": "text/plain"})
        )
        r.raise_for_status()

    async def loaded_policy_hash(self) -> str | None:
        """The sha256 of the policy OPA is serving under POLICY_ID, or None when it holds none."""
        r = await self._starting(lambda: self.client.get(f"/v1/policies/{POLICY_ID}"))
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return policy_hash(str(r.json()["result"]["raw"]))

    async def decide(self, query: dict[str, JsonValue]) -> Decision:
        """OPA's decision. An OPA that does not answer, or answers 5xx, decides nothing: the call is refused as an
        outage (`ServiceUnavailable`), which may be tried again, and not as a decision against it."""
        try:
            return await self._decided(query)
        except httpx.HTTPError as e:
            if isinstance(e, httpx.HTTPStatusError) and not e.response.is_server_error:
                raise
            log.warning("policy_engine_unreachable", error=type(e).__name__)
            raise ServiceUnavailable(
                "The rules for tool calls could not be checked, so this call was not run. Please try again."
            ) from e

    async def _decided(self, query: dict[str, JsonValue]) -> Decision:
        decision = await self._decide(query)
        # OPA serves data.ops from the mounted policy folder too, and a file-watch reload of that folder replaces
        # data.ops, dropping the key written at start; every approved write would then read as unsigned. Only when the
        # key is gone is it written again and the call decided once more, so a token signed with another key stays
        # refused.
        if UNSIGNED in decision.reasons and self._review_key is not None and not await self._review_key_loaded():
            await self.load_review_key(self._review_key)
            decision = await self._decide(query)
        # The same reload drops the identities; a caller that is really unregistered stays refused, since they are
        # written again only when they are gone.
        if UNREGISTERED in decision.reasons and self._identities is not None and not await self._identities_loaded():
            await self.load_identities(self._identities)
            decision = await self._decide(query)
        return decision

    async def _decide(self, query: dict[str, JsonValue]) -> Decision:
        r = await self.client.post(DECISION, json={"input": query})
        r.raise_for_status()
        answer = _Answer.model_validate(r.json())
        result = answer.result
        if result is None:
            # An undefined decision means the policy is not loaded; refuse rather than guess.
            return Decision(False, ["gateway policy is not loaded"])
        return Decision(result.allow, result.reasons)
