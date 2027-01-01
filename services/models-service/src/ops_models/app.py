"""models-service routes.

Admin and admission routes are internal (the service token). `/v1/models/chat/completions` is OpenAI-compatible
and streams when asked. It is authenticated by the model key's own secret, so a worker holds a key and never a
provider credential. Every authenticated completion writes one `model_call_log` row of its own, a denial included,
with no prompt or completion text in it; a call sent through LiteLLM also writes one `retried` row per provider attempt
that failed and was retried, linked to the call's row by `attempt_of`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Generator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Annotated, Any, Literal, TypedDict, cast
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Header, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ops_access import Access
from ops_contracts.chat import StepUsage
from ops_identity import (
    Auth,
    CurrentPrincipal,
    CurrentService,
    CurrentTenantCaller,
    Principal,
    ServiceClient,
    current_service,
    install_auth,
)
from ops_identity.fastapi import Tx
from ops_metering import Price, Usage, cost
from ops_policy import CredentialStore
from ops_service_kit.background import BackgroundHealthOut
from ops_service_kit.credentials import credential_store
from ops_service_kit.errors import (
    ApiError,
    Conflict,
    Forbidden,
    NotFound,
    TooManyRequests,
    Unauthorized,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.http import (
    Envelope,
    In,
    Json,
    ListResult,
    Out,
    error_body,
    error_responses,
    install_error_handlers,
    ok,
    operation_id,
)
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListParams, ListQuery, page_sizes
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import an_object, json_object
from ops_service_kit.public_address import PublicFetch
from ops_service_kit.settings import PROVIDER_WAIT_S, Settings, shared_default_on
from ops_service_kit.settings import scope as shared_process
from ops_service_kit.tenancy import SHARED_SCOPE, is_reserved
from ops_store import isolation
from ops_store.audit import AUDIT_SCOPE
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import report as background_report
from ops_store.database import Database
from ops_store.outbox import run_relay

from .alias_users import AgentsAliasUsers, AliasUsers, NoAliasUsers
from .cache_prices import CachedPriceAboveInput, CachePrices, cache_prices
from .catalog import Catalog, CatalogModel
from .connection_settings import azure_openai_problem
from .key_check import EndpointRefused, KeyRefused, azure_host, listed_models
from .open_requests import CallerLeft, EndedReply, OpenRequests, side_by_side, unless_left
from .provider_keys import ProviderKeys
from .providers import (
    ADAPTERS,
    TEXT_PARTS,
    AzureOpenAIProvider,
    CacheCounts,
    Completion,
    LiteLLMProvider,
    ModelFacts,
    OpenAICompatibleProvider,
    ProviderError,
    StreamUsage,
    caller_retry_by,
    chat_usage,
    completion_chunks,
    hold_model_facts,
    litellm_module,
    provider_for,
    region_mismatch,
    used_tokens,
)
from .registry import BUILTIN, OPENAI_FORM, ProviderEntry, load_registry
from .replay import CallHeaders, StreamedAnswer, call_headers, prompt_tokens, recorded, replayed, request_hash
from .schemas import (
    Admission,
    AliasOut,
    AliasRef,
    BudgetIn,
    BudgetOut,
    BudgetQuery,
    CallOut,
    CallPage,
    CatalogModelOut,
    ChatChoice,
    ChatCompletion,
    ChatCompletionRequest,
    ChatMessage,
    EmbeddingRow,
    Embeddings,
    EmbeddingsRequest,
    EmbeddingsUsage,
    Health,
    KeyOut,
    KeyRotated,
    KeySecret,
    KeySpend,
    KnobsOut,
    ProviderCreated,
    ProviderKeyOut,
    ProviderOut,
    ProviderTypeOut,
    RunSpend,
    SharedAliasOut,
    SharedDefaultOut,
    ToolCall,
    ToolFunction,
)
from .sending import SENDING, Sending, watch_sending
from .shared_default import SHARED_CONNECTION, install_account
from .store import SENSITIVITY, Aliases, Budgets, CallLog, ModelKeys, ProviderKeyStore, Providers, Replays, cleared
from .store.aliases import AliasFields, AliasRow, ServingAlias
from .store.audit import RELAY_KEY, SharedAudit, outbox_relay
from .store.budgets import Ask, BudgetFields, BudgetRefusal, BudgetRow, Hold
from .store.calls import CallLogRow
from .store.keys import KeyRow, NewKey
from .store.provider_keys import ProviderKeyRow
from .store.providers import NewProvider, ProviderBinding, ProviderRow


class _Wire(In):
    """A request body: camelCase on the wire, snake_case accepted, an unknown field refused."""


# The wire name of each field connection_problem names.
_FIELD = {"endpoint": "baseUrl", "api_version": "apiVersion"}
log = get_logger("ops_models.app")
CALL_DEADLINE_HEADER = (
    "Seconds the caller will still wait for the answer. A provider that cannot be connected to is answered "
    "`provider_unreachable` inside it, and no retry or connect wait runs past it; a request the provider already has "
    "is not cut off by it. Only shortens a call: a value above the service's own deadline, zero, negative or not a "
    "number is ignored."
)


def connection_problem(
    entry: ProviderEntry | None, base_url: str | None, api_version: str | None, region: str | None
) -> str | None:
    """Why a connection of the registry type `entry` with these values cannot be called, naming the field; None when
    it can. The fields each type takes, and their form, are its registry entry's; Azure's endpoint and api-version
    rule is the install settings' own (`connection_settings.azure_openai_problem`)."""
    if entry is None:
        return "type is not a provider type this install serves (GET /v1/models/provider-types lists them)"
    if entry.adapter == "azure-openai":
        problem = azure_openai_problem(base_url, api_version)
        if problem:
            return f"{_FIELD[problem[0]]} {problem[1]}"
    return entry.problem({"baseUrl": base_url, "apiVersion": api_version, "region": region})


class ProviderIn(_Wire):
    name: str = Field(min_length=1, max_length=120)
    # A provider type's id from the registry (GET /v1/models/provider-types).
    type: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")
    base_url: str | None = Field(default=None, max_length=400)
    key_ref: str | None = Field(default=None, pattern="^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")
    api_version: str | None = Field(default=None, max_length=32)
    region: str | None = Field(default=None, max_length=64)
    # The type's secret fields (its x-secret ones), saved sealed as the account's provider key `keyRef` names and
    # never returned. Left out, the connection signs in with a key saved under that name before or after.
    secrets: dict[str, Annotated[str, Field(min_length=1, max_length=4000)]] | None = Field(default=None, max_length=8)

    @model_validator(mode="after")
    def _keyed(self) -> ProviderIn:
        if self.secrets and not self.key_ref:
            raise ValueError("keyRef is missing: the name the connection's secrets are saved under")
        return self


class ProviderRebind(_Wire):
    base_url: str = Field(min_length=1, max_length=400)
    key_ref: str | None = Field(default=None, max_length=120)
    api_version: str | None = Field(default=None, max_length=32)
    region: str | None = Field(default=None, max_length=64)


class ProviderKeyIn(_Wire):
    value: str = Field(min_length=1, max_length=4000)


class KeyCheckIn(_Wire):
    """Which provider the key is for, and for Azure OpenAI the resource's endpoint and API version."""

    # A provider type's id from the registry.
    provider: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")
    # The connection's base URL when it has its own (Azure OpenAI's resource, an OpenAI-compatible endpoint); a type
    # with a fixed address (OpenAI, Anthropic, Gemini) uses its own when this is left out.
    endpoint: str | None = Field(default=None, max_length=500)
    api_version: str | None = Field(default=None, max_length=40, pattern=r"^[0-9a-z-]+$")
    # Bedrock: the AWS region whose models are listed.
    region: str | None = Field(default=None, max_length=64)


class KeyCheckOut(Out):
    ok: bool
    reason: str | None = None
    models: int = 0


class ProviderModelOut(Out):
    id: str
    model: str | None = None


class ChatModelIn(_Wire):
    """The model chat answers with: a provider, the saved key it signs in with, and one of the models (or Azure
    deployments) that key lists."""

    provider: Literal["openai", "azure-openai", "anthropic"]
    key_name: str = Field(pattern="^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")
    model: str = Field(min_length=1, max_length=200)
    endpoint: str | None = Field(default=None, max_length=500)
    api_version: str | None = Field(default=None, max_length=40, pattern=r"^[0-9a-z-]+$")
    # Dollars per million tokens, for a model the catalog does not price (an Azure deployment); a catalogued model
    # takes the catalog's price when these are left out.
    input_per_million: Decimal | None = Field(default=None, ge=0)
    output_per_million: Decimal | None = Field(default=None, ge=0)
    # Per million input tokens the provider reads from its cache, or writes to it. Left out, a version on the model
    # the alias already serves keeps its own, and one on another model takes the price list's when it takes the
    # catalog's prices. A cached price above the input price is refused.
    cached_input_per_million: Decimal | None = Field(default=None, ge=0)
    cache_write_per_million: Decimal | None = Field(default=None, ge=0)


class ChatModelOut(Out):
    provider_id: str
    model: str
    aliases: list[str]


# Where each provider's chat calls go. A connection the chat-model route saves is an OpenAI-compatible one at this
# address; the form its calls are sent in is chosen by the address (`Registry.litellm_for`): Claude's own API for
# Anthropic's.
CHAT_BASES = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com/v1"}


# The name a provider connection's `key_ref` gives: `OPENAI`, or `openai` as the dev stack names it.
KEY_NAME = Path(pattern="^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


class AliasVersionIn(_Wire):
    provider_id: str
    model_id: str
    cleared_sensitivity: str = Field(pattern="^(public|internal|confidential|restricted)$")
    # Both or neither: with neither, the catalog's price for the model; a model it does not price is refused.
    input_per_million: Decimal | None = Field(default=None, ge=0)
    output_per_million: Decimal | None = Field(default=None, ge=0)
    # Per million input tokens the provider reads from its cache, or writes to it. Left out, a version on the model
    # the alias already serves keeps its own, and one on another model takes the price list's when it takes the
    # catalog's prices. A cached price above the input price is refused.
    cached_input_per_million: Decimal | None = Field(default=None, ge=0)
    cache_write_per_million: Decimal | None = Field(default=None, ge=0)
    # A reasoning model at its default effort thinks for seconds before its first word; chat aliases name a low one.
    reasoning_effort: str | None = Field(default=None, pattern="^(minimal|low|medium|high)$")
    # Cleared for page images: an image carries the whole page, so a version receives none unless set.
    images: bool = False


class AliasIn(AliasVersionIn):
    name: str = Field(pattern="^[a-z0-9][a-z0-9.-]{1,118}$")
    kind: str = Field(default="chat", pattern="^(chat|embedding)$")


class KeyIn(_Wire):
    id: str = Field(min_length=3, max_length=200)
    kind: str = Field(pattern="^(workflow|agent|user|purpose)$")
    budget: Decimal = Field(ge=0)
    rate_limit_per_minute: int = Field(default=600, ge=1)
    expires_at: datetime | None = None


class RotateIn(_Wire):
    overlap_seconds: int | None = Field(default=None, ge=0)


class AdmitIn(_Wire):
    key_id: str
    alias: str | None = None
    estimated_tokens: int | None = Field(default=None, ge=0)


ERRORS = error_responses()
# The most texts one embeddings request carries, as OpenAI's own limit: a sync embeds its pieces in batches of this.
MAX_EMBED_INPUTS = 2048


def secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret() -> str:
    return "mk_" + secrets.token_urlsafe(24)


INVALID_KEY = "The model key is unknown, or a rotated secret past its overlap."


async def model_key(authorization: Annotated[str | None, Header()] = None) -> str:
    """The model key a completion or an embedding authenticates with, from its `Authorization` header as OpenAI
    clients send it; 401 invalid_key when none is sent. The gate looks the key up in its one transaction and answers
    the same 401 for a key it does not know."""
    presented = (authorization or "").removeprefix("Bearer ").strip()
    if not presented:
        raise Unauthorized(INVALID_KEY, code="invalid_key")
    return presented


def refusal(status: int, code: str, message: str) -> ApiError:
    """A refusal a route raises, rendered by the kit's handler."""
    error = ApiError(message, code=code)
    error.status = status
    return error


def refused(status: int, code: str, message: str, details: Json | None = None) -> JSONResponse:
    """A refusal returned rather than raised, by a model call whose call-log row must commit with it: the kit's error
    body, as the handler would render it, with `details` when the refusal has some."""
    body = error_body(status, code, message)
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(body, status_code=status)


def budget_refused(why: BudgetRefusal) -> tuple[int, str, str, Json]:
    """A budget's refusal as the call is answered: the status, code, message and the details a caller acts on."""
    if why.code == "budget_not_found":
        return why.status, why.code, f"No budget {why.budget_id} in this tenant.", {"budgetId": why.budget_id}
    details: Json = {"budgetId": why.budget_id, "limit": why.limit, "spent": str(why.spent), "cap": str(why.cap)}
    if why.code == "check_cap_reached":
        message = f"This replay key used every check call budget {why.budget_id} allows past its {why.limit} cap."
    else:
        message = f"Budget {why.budget_id} cannot cover this call: its {why.limit} cap is {why.cap}."
    return why.status, why.code, message, details


def _budget_view(r: BudgetRow) -> BudgetOut:
    return BudgetOut(
        id=r.id,
        kind=cast(Any, r.kind),
        parent_id=r.parent_id,
        team_id=r.team_id,
        created_by=r.created_by,
        max_cost_usd=r.max_cost,
        max_calls=r.max_calls,
        max_tokens=r.max_tokens,
        spent_cost_usd=r.spent_cost,
        spent_calls=r.spent_calls,
        spent_tokens=r.spent_tokens,
        reserved_cost_usd=r.reserved_cost,
        reserved_tokens=r.reserved_tokens,
        exhausted=r.exhausted,
        updated_at=r.updated_at,
    )


async def budget_caller(p: CurrentService) -> Principal:
    """The service that owns a conversation or run, holding the models:budgets scope."""
    if "models:budgets" not in p.scopes:
        raise Forbidden(
            "Budgets take a service token with the models:budgets scope.",
            code="scope_required",
            details={"scope": "models:budgets"},
        )
    return p


BudgetService = Annotated[Principal, Depends(budget_caller)]


def _chat_completion(call_id: str, created: int, alias: str, done: Completion) -> ChatCompletion:
    """The reply for a finished completion, live or replayed."""
    # `tool_calls` is left unset, not None, when there are none: the route drops unset fields, so the key is absent.
    message = ChatMessage(role="assistant", content=done.text)
    # Added only when present, so each counts as set and the route keeps it; absent, the key is dropped.
    if done.tool_calls:
        message = message.model_copy(update={"tool_calls": [_tool_call(c) for c in done.tool_calls]})
    if done.refusal:
        message = message.model_copy(update={"refusal": done.refusal})
    return ChatCompletion(
        id=call_id,
        object="chat.completion",
        created=created,
        model=alias,
        choices=[ChatChoice(index=0, message=message, finish_reason=done.finish_reason)],
        usage=chat_usage(done),
    )


def provider_refused(e: ProviderError) -> JSONResponse:
    """A provider's failure in the platform envelope, with the provider's Retry-After when it named one."""
    headers = {"Retry-After": e.retry_after} if e.retry_after else None
    return JSONResponse(error_body(e.status, e.code, e.message), status_code=e.status, headers=headers)


def typed(reply: Out | Sequence[Out], status: int = 200) -> JSONResponse:
    """A reply model in the success envelope, under its wire names."""
    # JSON mode: a Decimal or a datetime field is written as its string, as the schema says.
    if isinstance(reply, Out):
        return ok(reply.model_dump(mode="json", by_alias=True), status)
    return ok([r.model_dump(mode="json", by_alias=True) for r in reply], status)


class ServedVersion(TypedDict, total=False):
    """The alias version a call is served by, as its call-log columns; empty until the alias is resolved."""

    alias_version: int
    provider_model: str


def _tool_call(call: Json) -> ToolCall:
    """A provider's tool call in OpenAI's reply format; a key OpenAI's format does not name is not passed on."""
    found = call.get("function")
    function = an_object(found, "tool call function") if found else {}
    named = ToolFunction(name=str(function.get("name") or ""), arguments=str(function.get("arguments") or ""))
    return ToolCall(id=str(call.get("id") or ""), type="function", function=named)


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def _key_view(r: KeyRow) -> KeyOut:
    return KeyOut(
        id=r.id,
        kind=r.kind,
        budget=str(r.budget),
        spent=str(r.spent),
        rate_limit_per_minute=r.rate_limit_per_minute,
        expires_at=_iso(r.expires_at),
        status=r.status,
        rotated_at=_iso(r.rotated_at),
        previous_valid_until=_iso(r.previous_valid_until),
    )


# A shared call whose key is missing: no key name, endpoint or region of the install's is the account's to read.
SHARED_UNAVAILABLE = "The install's shared model is not set up; ask the person who runs this install."


def _alias_view(r: AliasRow) -> AliasOut:
    return AliasOut(
        name=r.name,
        version=r.version,
        kind=r.kind,
        provider_id=r.provider_id,
        model_id=r.model_id,
        cleared_sensitivity=r.cleared_sensitivity,
        input_per_million=str(r.input_per_million),
        output_per_million=str(r.output_per_million),
        cached_input_per_million=None if r.cached_input_per_million is None else str(r.cached_input_per_million),
        cache_write_per_million=None if r.cache_write_per_million is None else str(r.cache_write_per_million),
        status=r.status,
        reasoning_effort=r.reasoning_effort,
        images=r.images,
    )


def _provider_view(r: ProviderRow) -> ProviderOut:
    return ProviderOut(
        id=r.id,
        name=r.name,
        type=r.type,
        base_url=r.base_url,
        key_ref=r.key_ref,
        api_version=r.api_version,
        region=r.region,
        observed_region=r.observed_region,
        region_mismatch=region_mismatch(r.observed_region, r.region),
    )


def _type_view(e: ProviderEntry) -> ProviderTypeOut:
    return ProviderTypeOut(
        id=e.id,
        label=e.label,
        icon=e.icon,
        connection=e.schema_view,
        lists_models=e.test != "none" and e.model_list is not None,
        catalogued=e.catalog is not None,
    )


def _catalog_view(model_id: str, m: CatalogModel, knobs: list[str]) -> CatalogModelOut:
    return CatalogModelOut(
        id=model_id,
        name=m.name,
        context=m.context,
        output=m.output,
        reasoning=m.reasoning,
        images=m.images,
        input_per_million=m.input_per_million,
        output_per_million=m.output_per_million,
        knobs=knobs,
    )


def _provider_key_view(r: ProviderKeyRow) -> ProviderKeyOut:
    return ProviderKeyOut(
        name=r.name,
        version=r.version,
        created_by=r.created_by,
        created_at=r.created_at.isoformat(),
        rotated_at=_iso(r.rotated_at),
    )


# A model call's charge, as the settle writes it and `recovery` replays it from a log line. Each write that names a
# tenant is made in that tenant's scope here, the one place models-service enters one for a call's spend.


class LostChargeLine(TypedDict):
    """What a log line of a charge nothing recorded carries: every field a replay needs, and the call, key and tenant
    to find it by."""

    call_id: str
    key_id: str
    tenant_id: str | None
    cost: Decimal
    per_tenant: bool
    at: datetime
    row: CallLogRow


class Charge(BaseModel):
    """One call's charge: its call-log row (the id is the settle's one id), whether the key spends per tenant, and
    when the provider answered."""

    model_config = ConfigDict(frozen=True)

    row: CallLogRow
    per_tenant: bool
    at: datetime

    def logged(self) -> LostChargeLine:
        row = self.row
        return LostChargeLine(
            call_id=row["id"],
            key_id=row["key_id"],
            tenant_id=row["tenant_id"],
            cost=row["cost"],
            per_tenant=self.per_tenant,
            at=self.at,
            row=row,
        )


# How much of the time a stop leaves the app is spent waiting for calls to end; the rest is for the lines of those that
# did not, and for closing.
DRAIN_SHARE = 0.5


def drain_wait_s(settings: Settings) -> float:
    """How long a stop waits for the calls that are ending: never past the stop's own limit, nor longer than a request
    waits for a database connection, since one that has none by then fails anyway. In a process of several services
    the limit is one for the whole stop, and requests in flight, each waiting for its own settle, may use all of it
    but the last `stop_exit_wait_s` before this wait begins (ops_service_kit.serve). A service alone in its process
    has no limit but the platform's kill, which `stop_wait_s` stays under."""
    limit = settings.stop_exit_wait_s * DRAIN_SHARE if shared_process() is not None else settings.stop_wait_s
    return min(settings.db.wait_s, limit)


@contextmanager
def logging_charge(call: Charge) -> Generator[None]:
    """Around the line of a charge no ledger holds, which `recovery` replays. When that line cannot be built, one names
    the call, its key and its tenant by their ids, and its cost, so that the charge can still be found."""
    try:
        yield
    except Exception as e:
        row = call.row
        ids = {"call_id": row["id"], "key_id": row["key_id"], "tenant_id": row["tenant_id"]}
        log.error("model_call_charge_not_logged", **ids, cost=row["cost"], error=type(e).__name__)


async def charge(keys: ModelKeys, calls: CallLog, call: Charge, *, once: bool = False) -> bool:
    """The call's row, the period totals its caps read, the key's spent total and the tenant's share, in the open
    transaction: every ledger records the cost together or none does. With `once` (a replay), False and nothing
    written when the call's id already has its row."""
    if not once:
        # A settle takes the key's row first, then the period rows, as every instance of the service does.
        await _spend(keys, call)
        await _record(calls, call, once=False)
        return True
    # A replay writes the row first, so a call already charged adds no spend; replays are rare and one at a time.
    if not await _record(calls, call, once=True):
        return False
    await _spend(keys, call)
    return True


async def _spend(keys: ModelKeys, call: Charge) -> None:
    row, tenant = call.row, call.row["tenant_id"]
    if call.per_tenant and tenant:
        with isolation.scope(tenant, None):
            await keys.spend(row["key_id"], row["cost"], tenant_id=tenant)
    else:
        await keys.spend(row["key_id"], row["cost"])


async def _record(calls: CallLog, call: Charge, *, once: bool) -> bool:
    tenant = call.row["tenant_id"]
    if tenant:
        with isolation.scope(tenant, None):
            return await calls.record(call.row, at=call.at, once=once)
    return await calls.record(call.row, at=call.at, once=once)


# What a call that sends no budget headers reads as.
NO_BUDGET = CallHeaders([], None, "turn")
# The key kinds that run unattended loops: with OPS_MODELS_REQUIRE_BUDGET on they must name a budget.
BOUNDED_KINDS = frozenset({"agent", "workflow", "purpose"})


def _key_refusal(key: KeyRow, now: datetime) -> tuple[int, str, str] | None:
    """Why a key may not spend right now: revoked, expired or at its budget. None when it may."""
    if key.status != "active":
        return 403, "key_revoked", f"Model key {key.id} is revoked."
    if key.expires_at is not None and key.expires_at <= now:
        return 403, "key_expired", f"Model key {key.id} expired at {key.expires_at.isoformat()}."
    if key.spent >= key.budget:
        return 429, "key_budget_exhausted", f"Model key {key.id} has spent its budget of {key.budget}."
    return None


async def acting_scope(
    request: Request,
    p: CurrentTenantCaller,
    scope: Annotated[
        Literal["install"] | None,
        Query(description="install: act on the install's shared default model, for a holder of install.manage"),
    ] = None,
) -> str:
    """The tenant the route acts in, decided by the app's one rule (`install_scope` in create_models_app). The caller
    resolves as the route guards resolve it (`CurrentTenantCaller`), so a service token that names no team still
    reads its account's rows."""
    decide: Callable[[Principal, str | None], str] = request.app.state.install_scope
    return decide(p, scope)


ActingScope = Annotated[str, Depends(acting_scope)]


async def acting_key_scope(
    request: Request,
    p: CurrentPrincipal,
    scope: Annotated[
        Literal["install"] | None,
        Query(description="install: act on the install's shared default model, for a holder of install.manage"),
    ] = None,
) -> str:
    """`acting_scope` for the provider key routes, which resolve their caller as `CurrentPrincipal`: the scope is
    decided from the same principal the route checks."""
    decide: Callable[[Principal, str | None], str] = request.app.state.install_scope
    return decide(p, scope)


KeyScope = Annotated[str, Depends(acting_key_scope)]


def create_models_app(
    db: Database,
    *,
    auth: Auth | None = None,
    provider_secrets: Mapping[str, str] | None = None,
    overlap_seconds: int = 900,
    upstream: httpx.AsyncClient | None = None,
    credentials: CredentialStore | None = None,
    key_fetch: PublicFetch | None = None,
    chat_aliases: tuple[str, ...] = ("default", "assistant"),
    background: Sequence[Callable[[], Coroutine[Any, Any, None]]] | None = None,
    alias_users: AliasUsers | None = None,
) -> FastAPI:
    """Tests inject `upstream`, the client provider calls go out on; otherwise one is opened and closed with the app.
    `auth` resolves callers (ops_identity's shared dependency); by default it is built from Settings for "models".
    Provider keys are the accounts' own (`provider_keys`), kept in `credentials` (the store the settings choose by
    default); `provider_secrets` are the dev stack's keys from settings, behind them. `background` are the processes
    the lifespan runs beside the server, by default the sweep of idle key spend. `alias_users` says how many agents
    name each alias; by default agents-service on `OPS_AGENTS_URL`, and no counts when that is unset."""
    settings = Settings()
    # The one client every adapter but LiteLLM's sends on: a provider that does not take the connection within its
    # connect wait is unreachable, not slow (LiteLLM's attempts carry their own wait, `providers._Router.make_call`).
    http = upstream or httpx.AsyncClient(
        timeout=httpx.Timeout(PROVIDER_WAIT_S, connect=settings.models_provider_connect_s)
    )
    # A redirect is answered as the provider's failure and never followed: the request carries the connection's key,
    # and only the saved address is sent it.
    http.follow_redirects = False
    http.event_hooks = {**http.event_hooks, "request": [*http.event_hooks["request"], watch_sending]}

    stop = asyncio.Event()
    providers, aliases, key_store, call_log = Providers(db), Aliases(db), ModelKeys(db), CallLog(db)
    budgets, replays = Budgets(db), Replays(db)

    async def kept(start: Callable[[], Coroutine[Any, Any, None]]) -> None:
        # Each process reports its own failures on /health/background; one that still escapes is logged here, so it
        # never cancels the group, which would stop the server and the other processes with it.
        try:
            await start()
        except Exception as e:
            log.warning("models_background_stopped", error=f"{type(e).__name__}: {e}"[:500])

    # Calls that have ended and are still writing their row, each with the charge to log if the stop cannot wait for
    # it; None for a call that is not charged and only gives its holds back.
    ending: dict[asyncio.Task[None], Charge | None] = {}
    # One `log_at_cancel` for each of them, held here because the loop alone keeps no task alive.
    watching: set[asyncio.Task[None]] = set()
    still_open: set[asyncio.Future[None]] = set()

    def log_unfinished(task: asyncio.Task[None]) -> None:
        """Logs, once, a settle with its usage or a release that the process ends before; one that has ended by itself
        is only let go."""
        if task not in ending:
            return
        charged = ending.pop(task)
        if task.done() and not task.cancelled():
            return
        if charged is not None:
            with logging_charge(charged):
                log.error("model_call_settle_unfinished_at_stop", **charged.logged())
        else:
            log.warning("model_call_release_unfinished_at_stop")

    async def log_at_cancel(task: asyncio.Task[None]) -> None:
        """Waits beside `task` and logs it when the process cancels what is left. The cancel ends this wait at once;
        `task` itself ends only when its statement has, since SQL Server's driver runs one in a thread and closes no
        connection before it, and the process does not wait that long."""
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            log_unfinished(task)
            raise

    async def drain_settles() -> None:
        """Waits for the settles and releases in flight, `drain_wait_s` in all. The requests still open come first: a
        cancelled one starts its settle or release only once it has unwound. A settle still unfinished is logged with
        its usage; the holds of an unfinished release run out by themselves. When the process ends before this wait
        does, its loop cancels what is left, and each call it cuts off is logged at that cancel (`log_at_cancel`)."""
        wait_s = drain_wait_s(settings)
        until = time.monotonic() + wait_s
        try:
            if still_open:
                await asyncio.wait([*still_open], timeout=wait_s)
        finally:
            if still_open:
                log.warning("model_requests_open_at_stop", open=len(still_open))
        if not ending:
            return
        _, unfinished = await asyncio.wait([*ending], timeout=max(0.0, until - time.monotonic()))
        for task in unfinished:
            log_unfinished(task)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        # Loaded before serving: its import takes seconds and holds the event loop, which on the first call would
        # spend that caller's whole wait (a kb rerank has 4 s) and stall every request beside it.
        litellm_module()
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(kept(start)) for start in loops]
            try:
                yield
            finally:
                await drain_settles()
                stop.set()
                for task in tasks:
                    task.cancel()
        if upstream is None:
            await http.aclose()
        if agents_client is not None:
            await agents_client.aclose()
        if platform_client is not None:
            await platform_client.aclose()

    app = FastAPI(
        title="Ops AI models service",
        version="0.1.0",
        lifespan=lifespan,
        generate_unique_id_function=operation_id,
    )
    install_error_handlers(app)
    app.add_middleware(OpenRequests, still_open=still_open)
    # Testing a key sends it out: only to a public address, never following a redirect with it. In dev the fake OpenAI
    # the stack runs beside is the one address reached as it is (settings refuse the URL outside dev).
    fake = urlsplit(settings.models_fake_openai_url or "").netloc.lower()
    key_fetch = key_fetch or PublicFetch(max_redirects=0, timeout_s=20, local=(fake,) if fake else ())
    # Read and checked here, at start-up: an entry naming an adapter no code registers stops the service.
    registry = load_registry(ADAPTERS, BUILTIN, settings.models_provider_registry_extra)
    catalog = Catalog.load()
    for entry in registry.entries.values():
        if entry.litellm_provider != OPENAI_FORM:
            hold_model_facts(
                entry.litellm_provider,
                {
                    model_id: ModelFacts(m.forced_tool, m.answer_schema, m.output, m.temperature)
                    for model_id, m in catalog.listed(entry.catalog)
                },
            )
    agents_client: ServiceClient | None = None
    if alias_users is None:
        if settings.agents is not None:
            agents_client = ServiceClient.for_settings(
                settings, service="models", audience="agents", scopes=["agents:view"]
            )
        alias_users = AgentsAliasUsers(agents_client) if agents_client else NoAliasUsers()
    users: AliasUsers = alias_users
    platform_client: ServiceClient | None = None
    if background is None and settings.platform is not None:
        # platform-service's internal port keeps the install account's audit log (models_outbox's relay).
        platform_client = ServiceClient.for_settings(
            settings, service="models", audience="platform", scopes=[AUDIT_SCOPE], endpoint="platform_internal"
        )
    relayed = outbox_relay(db, platform_client)
    loops = (
        background
        if background is not None
        else [lambda: call_log.spend.keep_sweeping(stop), lambda: run_relay(relayed, key=RELAY_KEY, stop=stop)]
    )
    if settings.cors_origins:
        # The console calls the provider key and connection routes from the browser (Settings > Model providers).
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Content-Type", "Accept", "Authorization", "X-Team-Id"],
            max_age=600,
        )
    install_auth(app, auth or Auth.from_settings(settings, audience="models"))
    key_vault = ProviderKeyStore(db, credentials or credential_store(settings))
    keys = ProviderKeys(key_vault, provider_secrets)
    access = Access()

    # The /v1/models/* routes under `guard` take only a calling service's Ed25519 token: a person's token, an API key or
    # none is refused with 401 before the route runs, so no person's permission is decided here. A route a person
    # calls (provider connections, provider keys, the call log) takes the tenant caller and asks can(), as
    # `connections_caller`.
    guard = Depends(current_service)

    async def connections_caller(request: Request, p: CurrentTenantCaller) -> Principal:
        """Provider connections and aliases are an account's, set up by its admin (settings.manage, as for provider
        keys): the console, or the installer signed in as the first admin. A service token needs settings:view to read
        them (agents-service's model picker, documents-service's prices) and settings:manage to change one."""
        read = p.kind == "service" and request.method == "GET"
        access.can(p, "settings", "view" if read else "manage", what="model provider connections", code="admin_only")
        return p

    connections_guard = Depends(connections_caller)

    async def alias_writer(p: CurrentTenantCaller) -> Principal:
        """An alias is its account's, and every team's agents in that account run on it, so a person creates or
        re-points one with the cell the roles matrix gives for the account's model setup (`settings.manage`, as for
        provider connections and keys), and so does any service token, through its scopes."""
        access.can(p, "settings", "manage", what="model aliases", code="admin_only")
        return p

    alias_write_guard = Depends(alias_writer)

    async def calls_reader(p: CurrentTenantCaller) -> Principal:
        """An account's call log is its own model spend: its admin reads it with the cell for the account's model
        setup (settings.manage); a calling service reads the tenant it names, as before."""
        if p.kind != "service":
            access.can(p, "settings", "manage", what="the model call log", code="admin_only")
        return p

    calls_guard = Depends(calls_reader)
    offers_shared = shared_default_on(settings)
    shared_audit = SharedAudit(db)

    def install_scope(p: Principal, scope: Literal["install"] | None) -> str:
        """The tenant a provider, key or alias route acts in, the one place that decides it: the caller's account, or
        with ?scope=install the install's shared scope, for a holder of install.manage in the install's own account
        only. Every route that takes `scope` reaches it through `acting_scope`."""
        if scope is None:
            return p.tenant_id
        # Platform-service grants install.manage in the install's own account alone (roles page, E59), so the cell is
        # the whole rule.
        access.can(p, "install", "manage", what="the install's shared default model", code="install_only")
        if not offers_shared:
            raise refusal(404, "shared_default_off", "This install offers no shared default model.")
        return SHARED_SCOPE

    app.state.install_scope = install_scope

    async def shared_change(tenant: str, p: Principal, *, action: str, kind: str, target: str, summary: str) -> None:
        """A holder's change in the shared scope leaves an entry in the install account's audit log, in the change's
        transaction; a change in an account's own rows leaves none here."""
        if tenant != SHARED_SCOPE:
            return
        await shared_audit.record(
            account=p.tenant_id,
            team=p.team_id or settings.security_team_id,
            actor=p.email or p.sub,
            action=action,
            target_kind=kind,
            target_id=target,
            summary=summary,
        )

    @app.get("/health", name="get", tags=["health"], response_model=Health)
    async def health() -> Health:  # pyright: ignore[reportUnusedFunction]
        return Health(status="ok")

    @app.get("/health/background", name="background", tags=["health"], response_model=BackgroundHealthOut)
    async def health_background() -> BackgroundHealthOut:  # pyright: ignore[reportUnusedFunction]
        """This service's background processes and their state; counts and error types only, no record's data."""
        listed = background_report(await LOCAL_BEATS.read(), "models", time.time())
        return BackgroundHealthOut.model_validate({"processes": listed})

    connection_errors = error_responses({400: "A value the connection's type refuses", 403: "Not an account admin"})

    @app.get(
        "/v1/models/providers",
        name="list",
        dependencies=[connections_guard],
        tags=["providers"],
        response_model=Envelope[ListResult[ProviderOut]],
        responses=connection_errors,
    )
    async def list_providers(_: Tx, q: ListQuery, tenant: ActingScope) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The provider connections by name: where their calls go and the name of the key each signs in with, never
        a key. `search` matches the name or the type; `ids` names connections by id."""
        with isolation.scope(tenant, None):
            page = await providers.page(q)
        views = [_provider_view(r) for r in page.data]
        return typed(ListResult[ProviderOut](data=views, pagination=page.pagination, facets=page.facets))

    @app.get(
        "/v1/models/providers/shared",
        dependencies=[connections_guard],
        tags=["providers"],
        response_model=Envelope[SharedDefaultOut],
        responses=error_responses(
            {403: "Not an account admin", 404: "The install offers no shared default model, or none is stored"}
        ),
    )
    async def shared_default(p: CurrentTenantCaller, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The install's shared default model as this account sees it: its type and model, each shared alias with
        whether an alias of the account's own of that name serves instead and whether it is priced, and `replaced`
        once the account's own aliases serve every name. Its endpoint, api-version, region and key name only for a
        holder of install.manage in the install's own account. 404 `shared_default_off` while public sign-up is on,
        `shared_default_missing` when none is stored."""
        if not offers_shared:
            raise refusal(404, "shared_default_off", "This install offers no shared default model.")
        every = ListParams(page_size=page_sizes()[1])
        with isolation.scope(SHARED_SCOPE, None):
            connection = await providers.get(SHARED_CONNECTION)
            offered = [a for a in (await aliases.page(every)).data if a.provider_id == SHARED_CONNECTION]
        if connection is None or not offered:
            raise refusal(404, "shared_default_missing", "The install's shared default model is not set up.")
        own = {a.name for a in (await aliases.page(ListParams(ids=[a.name for a in offered]))).data}
        listed = [
            SharedAliasOut(
                name=a.name, own_serves=a.name in own, priced=bool(a.input_per_million or a.output_per_million)
            )
            for a in offered
        ]
        lead = next((a for a in offered if a.name == "default"), offered[0])
        holder = access.may(p, "install", "manage") and p.tenant_id == install_account(settings)
        detail = (
            {
                "id": connection.id,
                "base_url": connection.base_url,
                "api_version": connection.api_version,
                "region": connection.region,
                "key_ref": connection.key_ref,
            }
            if holder
            else {}
        )
        shared = SharedDefaultOut(
            type=connection.type,
            model_id=lead.model_id,
            aliases=listed,
            status="replaced" if all(a.own_serves for a in listed) else "in_use",
            **detail,
        )
        # Unset, not null: an account's read carries no endpoint, key name or region field at all.
        return ok(shared.model_dump(by_alias=True, exclude_unset=True))

    @app.post(
        "/v1/models/providers",
        name="create",
        dependencies=[connections_guard],
        tags=["providers"],
        status_code=201,
        response_model=Envelope[ProviderCreated],
        responses=connection_errors,
    )
    async def create_provider(body: ProviderIn, p: CurrentTenantCaller, _: Tx, tenant: ActingScope) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Adds a connection of a registry type; 400 naming the field its type refuses (an Azure OpenAI connection
        needs its endpoint and api-version; a Bedrock one its region). `secrets` are saved as the account's provider
        key `keyRef` names, one value for a type with one secret field, else a JSON object of them."""
        entry = registry.get(body.type)
        if (why := connection_problem(entry, body.base_url, body.api_version, body.region)) is not None:
            raise ValidationFailed(why)
        assert entry is not None
        with isolation.scope(tenant, None):
            return await made_provider(body, entry, p, tenant)

    async def made_provider(body: ProviderIn, entry: ProviderEntry, p: Principal, tenant: str) -> JSONResponse:
        if body.secrets is not None:
            # Saving a key value is an account admin's, whoever calls: the rule PUT /v1/provider-keys/{name} holds to.
            account_admin(p)
            # New secrets under a name another connection signs in with would change that connection's key unseen.
            using = await providers.using_key(str(body.key_ref))
            if using:
                raise Conflict(
                    f"Provider connection {', '.join(using)} signs in with key {body.key_ref}; name another key, or "
                    "leave secrets out to share it.",
                    code="key_ref_in_use",
                )
            wanted = entry.secret_fields
            if set(body.secrets) != set(wanted):
                raise ValidationFailed(f"secrets are {', '.join(wanted) or 'none'} for {entry.label} connections")
            value = body.secrets[wanted[0]] if len(wanted) == 1 else json.dumps(body.secrets, sort_keys=True)
            await key_vault.save(tenant, str(body.key_ref), value, by=p.email or p.sub)
            keys.forget(tenant, str(body.key_ref))
        pid = new_id("prov")
        row: NewProvider = {
            "id": pid,
            "name": body.name,
            "type": body.type,
            "base_url": body.base_url,
            "key_ref": body.key_ref,
            "api_version": body.api_version,
            "region": body.region,
            "created_at": now_iso(),
        }
        if not await providers.create(row):
            raise Conflict(f"A provider connection named {body.name} exists.", code="provider_exists")
        await shared_change(
            tenant,
            p,
            action="shared_default.connection_added",
            kind="model_connection",
            target=pid,
            summary=f"Added connection {body.name} to the install's shared default model",
        )
        return typed(ProviderCreated(id=pid, name=body.name, type=body.type), status=201)

    def provider_type(type_id: str) -> ProviderEntry:
        entry = registry.get(type_id)
        if entry is None:
            raise ValidationFailed(f"provider {type_id} is not a provider type this install serves")
        return entry

    @app.get(
        "/v1/models/provider-types",
        name="list_types",
        dependencies=[connections_guard],
        tags=["providers"],
        response_model=Envelope[list[ProviderTypeOut]],
        responses=connection_errors,
    )
    async def list_provider_types() -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The provider types a connection can be made of, by label: the fields each takes as a JSON Schema (an
        `x-secret` field is saved as a provider key and never returned), and whether its models can be listed and are
        in the model catalog."""
        return typed([_type_view(e) for e in registry.listed()])

    @app.get(
        "/v1/models/providers/{provider_id}/catalog",
        dependencies=[connections_guard],
        tags=["providers"],
        response_model=Envelope[list[CatalogModelOut]],
        responses=error_responses({403: "Not an account admin", 404: "No such connection"}),
    )
    async def list_catalog_models(provider_id: str, _: Tx, tenant: ActingScope) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The catalogued models of the connection's provider type, by id, each with its context, output limit, prices
        and the knobs it takes. An OpenAI-compatible connection lists the catalog of the provider its base URL calls,
        and nothing for any other URL."""
        with isolation.scope(tenant, None):
            row = await providers.get(provider_id)
        if row is None:
            raise refusal(404, "provider_not_found", f"No provider connection {provider_id}.")
        kind = registry.catalog_for(row.type, row.base_url)
        return typed([_catalog_view(i, m, sorted(catalog.ranges_for(kind, m))) for i, m in catalog.listed(kind)])

    @app.put(
        "/v1/models/providers/{provider_id}",
        name="rebind",
        dependencies=[connections_guard],
        tags=["providers"],
        response_model=Envelope[ProviderOut],
        responses=connection_errors,
    )
    async def rebind_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: str, body: ProviderRebind, p: CurrentTenantCaller, _: Tx, tenant: ActingScope
    ) -> JSONResponse:
        """Points a connection at another endpoint, credential name, api-version and region. Every alias version bound
        to it follows on its next call, which is how one alias moves between a fake and the real provider without a
        new version."""
        with isolation.scope(tenant, None):
            return await rebound(provider_id, body, p, tenant)

    async def rebound(provider_id: str, body: ProviderRebind, p: Principal, tenant: str) -> JSONResponse:
        row = await providers.get(provider_id)
        if row is None:
            raise refusal(404, "provider_not_found", f"No provider connection {provider_id}.")
        # A connection's type never changes after it is made, so the check holds without a lock.
        if row.type == "scripted":
            raise Conflict("A scripted connection has no endpoint to change.", code="provider_not_rebindable")
        # An api-version or region left out keeps the stored one: the install scripts move only the base URL and key.
        given = body.model_fields_set
        version = body.api_version if "api_version" in given else row.api_version
        region = body.region if "region" in given else row.region
        if (why := connection_problem(registry.get(row.type), body.base_url, version, region)) is not None:
            raise ValidationFailed(why)
        fields: ProviderBinding = {
            "base_url": body.base_url,
            "key_ref": body.key_ref,
            "api_version": version,
            "region": region,
        }
        await providers.rebind(provider_id, fields)
        await shared_change(
            tenant,
            p,
            action="shared_default.connection_changed",
            kind="model_connection",
            target=provider_id,
            summary=f"Changed where the install's shared connection {row.name} calls",
        )
        return typed(_provider_view(row.model_copy(update={**fields, "observed_region": None})))

    @app.delete(
        "/v1/models/providers/{provider_id}",
        name="delete",
        dependencies=[Depends(connections_caller)],
        tags=["providers"],
        status_code=204,
        response_class=Response,
        responses=error_responses(
            {
                403: "Not an account admin",
                404: "No such connection",
                409: "An alias is served from the connection",
            }
        ),
    )
    async def delete_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: str, p: CurrentTenantCaller, _: Tx, tenant: ActingScope
    ) -> Response:
        """Deletes a connection, the retired alias versions bound to it, and its saved key when no other
        connection signs in with that key. 409 `connection_in_use` naming the aliases served from it, and nothing
        is deleted."""
        with isolation.scope(tenant, None):
            gone = await providers.delete(provider_id)
            if gone is None:
                raise refusal(404, "provider_not_found", f"No provider connection {provider_id}.")
            if gone.serving:
                raise Conflict(
                    f"Connection {gone.name} serves {', '.join(gone.serving)}; point each at another connection "
                    "or delete it first.",
                    code="connection_in_use",
                )
            await shared_change(
                tenant,
                p,
                action="shared_default.connection_deleted",
                kind="model_connection",
                target=provider_id,
                summary=f"Deleted the install's shared connection {gone.name}",
            )
            # Last, so a delete that failed above leaves the key's value where it was.
            if gone.unused_key is not None:
                await key_vault.delete(tenant, gone.unused_key)
        if gone.unused_key is not None:
            keys.forget(tenant, gone.unused_key)
        return Response(status_code=204)

    def account_admin(p: CurrentPrincipal) -> str:
        """settings.manage, held in the Security team: an account admin. Returns the actor."""
        access.can(p, "settings", "manage", what="model provider keys", code="admin_only")
        return p.email or p.sub

    key_errors = error_responses({403: "Not an account admin", 409: "A provider connection still uses the key"})

    @app.get(
        "/v1/provider-keys",
        name="list",
        tags=["provider-keys"],
        response_model=Envelope[ListResult[ProviderKeyOut]],
        responses=key_errors,
    )
    async def list_provider_keys(p: CurrentPrincipal, _: Tx, q: ListQuery, tenant: KeyScope) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The account's model provider keys by name; a value is never returned. `search` and `ids` match the name."""
        account_admin(p)
        with isolation.scope(tenant, None):
            page = await key_vault.page(tenant, q)
        views = [_provider_key_view(r) for r in page.data]
        return typed(ListResult[ProviderKeyOut](data=views, pagination=page.pagination, facets=page.facets))

    @app.put(
        "/v1/provider-keys/{name}",
        name="save",
        tags=["provider-keys"],
        response_model=Envelope[ProviderKeyOut],
        responses=key_errors,
    )
    async def save_provider_key(  # pyright: ignore[reportUnusedFunction]
        name: Annotated[str, KEY_NAME], body: ProviderKeyIn, p: CurrentPrincipal, _: Tx, tenant: KeyScope
    ) -> JSONResponse:
        """Saves a key under the name a provider connection's keyRef gives, or replaces its value. The next call
        through a connection naming it uses the new value."""
        by = account_admin(p)
        with isolation.scope(tenant, None):
            saved, _new = await key_vault.save(tenant, name, body.value, by=by)
            await shared_change(
                tenant,
                p,
                action="shared_default.key_saved",
                kind="provider_key",
                target=name,
                summary=f"Saved provider key {name} for the install's shared default model",
            )
        keys.forget(tenant, name)
        return typed(_provider_key_view(saved))

    async def connection_base(provider: str, key_name: str) -> str | None:
        """The base URL of the connection that signs in with the key `key_name`, the one place a key check, a model
        list and the chat choice learn where a key goes: only a connection whose keyRef names the key receives it.
        None when no OpenAI-compatible connection does, so the provider's own address applies."""
        if provider not in CHAT_BASES:
            return None
        # A key name can serve two providers' connections; one pointing at another provider's own address is not this
        # provider's.
        others = {b for p, b in CHAT_BASES.items() if p != provider}
        named = (await providers.page(ListParams(), key_ref=key_name)).data
        return next(
            (r.base_url for r in named if r.type == "openai-compatible" and r.base_url and r.base_url not in others),
            None,
        )

    async def key_address(
        tenant: str, provider: str, name: str, given: tuple[str | None, str | None, str | None]
    ) -> tuple[str | None, str | None, str | None, str | None]:
        """Where a key check or model list sends the key: (endpoint, api-version, region, connection base). An
        account's request names its own; in the shared scope only the shared connection signing in with `name` is
        asked, at the address it saved, so a holder's request cannot send the install's key elsewhere."""
        async with isolation.request_transaction():
            with isolation.scope(tenant, None):
                if tenant != SHARED_SCOPE:
                    return (*given, await connection_base(provider, name))
                named = (await providers.page(ListParams(), key_ref=name)).data
        saved = next((r for r in named if r.type == provider), None)
        if saved is None:
            raise refusal(404, "provider_not_found", f"No shared connection of type {provider} signs in with {name}.")
        return (saved.base_url, saved.api_version, saved.region, saved.base_url)

    async def saved_key(p: Principal, name: str, tenant: str) -> str:
        """The key's value, read in a transaction of its own that is closed before the key goes to the provider; inside
        a route on `Tx` it is the request's."""
        account_admin(p)
        async with isolation.request_transaction():
            value = await keys.get(name, tenant)
        if value is None:
            raise NotFound(f"Model provider key {name}")
        return value

    @app.post(
        "/v1/provider-keys/{name}/check",
        name="check",
        tags=["provider-keys"],
        response_model=Envelope[KeyCheckOut],
        responses=error_responses({403: "Not an account admin", 404: "No key saved under that name"}),
    )
    async def check_provider_key(  # pyright: ignore[reportUnusedFunction]
        name: Annotated[str, KEY_NAME], body: KeyCheckIn, p: CurrentPrincipal, tenant: KeyScope
    ) -> JSONResponse:
        """Asks the provider for what the saved key reaches: ok with how many models or deployments, or not ok with
        the provider's reason. Nothing is called with the key otherwise. With ?scope=install only the address the
        shared connection saved is tested, whatever the body names."""
        entry = provider_type(body.provider)
        where = await key_address(tenant, body.provider, name, (body.endpoint, body.api_version, body.region))
        value = await saved_key(p, name, tenant)
        try:
            found = await listed_models(
                http,
                key_fetch,
                entry,
                value,
                endpoint=where[0],
                api_version=where[1],
                region=where[2],
                connection_base=where[3],
            )
        except KeyRefused as e:
            return typed(KeyCheckOut(ok=False, reason=str(e)))
        except EndpointRefused as e:
            raise Unprocessable(str(e), code="endpoint_refused") from e
        return typed(KeyCheckOut(ok=True, models=len(found)))

    @app.get(
        "/v1/provider-keys/{name}/models",
        name="list_models",
        tags=["provider-keys"],
        response_model=Envelope[list[ProviderModelOut]],
        responses=error_responses({403: "Not an account admin", 422: "The provider refused the key"}),
    )
    async def list_provider_models(  # pyright: ignore[reportUnusedFunction]
        *,
        name: Annotated[str, KEY_NAME],
        p: CurrentPrincipal,
        tenant: KeyScope,
        provider: Annotated[str, Query(pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")],
        endpoint: Annotated[str | None, Query(max_length=500)] = None,
        api_version: Annotated[str | None, Query(alias="apiVersion", max_length=40, pattern=r"^[0-9a-z-]+$")] = None,
        region: Annotated[str | None, Query(max_length=64)] = None,
    ) -> JSONResponse:
        """The models (OpenAI, Anthropic, Gemini, Bedrock) or deployments (Azure OpenAI) the saved key reaches, for
        choosing which one an alias uses; 422 key_refused with the provider's reason. With ?scope=install only the
        address the shared connection saved is asked."""
        entry = provider_type(provider)
        where = await key_address(tenant, provider, name, (endpoint, api_version, region))
        value = await saved_key(p, name, tenant)
        try:
            found = await listed_models(
                http,
                key_fetch,
                entry,
                value,
                endpoint=where[0],
                api_version=where[1],
                region=where[2],
                connection_base=where[3],
            )
        except KeyRefused as e:
            raise Unprocessable(str(e), code="key_refused") from e
        except EndpointRefused as e:
            raise Unprocessable(str(e), code="endpoint_refused") from e
        return ok(found)

    def known_price(
        catalog_id: str | None, model_id: str, given_in: Decimal | None, given_out: Decimal | None
    ) -> tuple[Decimal, Decimal]:
        """The price every alias version is written at, the one rule for it: both prices given, else the catalog's
        for the model. A version at zero lets every budget pass, so one price alone (422 `price_incomplete`), zero
        for a model the catalog does not list at zero, or no price at all (422 `price_required`) is refused."""
        if (given_in is None) != (given_out is None):
            raise Unprocessable(
                "Give both the input and the output price per million tokens, or neither for the catalog's.",
                code="price_incomplete",
            )
        found = catalog.model(catalog_id, model_id)
        listed = (
            None
            if found is None or found.input_per_million is None or found.output_per_million is None
            else (Decimal(str(found.input_per_million)), Decimal(str(found.output_per_million)))
        )
        if given_in is not None and given_out is not None:
            if given_in or given_out or listed == (0, 0):
                return given_in, given_out
            raise Unprocessable(
                f"A price of zero lets every budget pass, and the model catalog does not list {model_id} as free; give "
                "its input and output price per million tokens.",
                code="price_required",
            )
        if listed is not None:
            return listed
        raise Unprocessable(
            f"{model_id} has no price in the model catalog; give its input and output price per million tokens.",
            code="price_required",
        )

    def cache_price(
        model_id: str, price_in: Decimal, body: AliasVersionIn | ChatModelIn, serving: AliasRow | None
    ) -> CachePrices:
        """The cache prices every alias version is written with (`cache_prices`); 422 `cached_price_above_input`
        when the cached price the version would hold is above the input price it would hold."""
        held = serving and (
            serving.model_id,
            CachePrices(serving.cached_input_per_million, serving.cache_write_per_million),
        )
        given = CachePrices(body.cached_input_per_million, body.cache_write_per_million)
        try:
            return cache_prices(model_id, price_in, given, serving=held, listed=body.input_per_million is None)
        except CachedPriceAboveInput as e:
            raise Unprocessable(str(e), code="cached_price_above_input") from e

    async def version_price(body: AliasVersionIn, serving: AliasRow | None) -> tuple[Decimal, Decimal, CachePrices]:
        """A new version's prices; `serving` is the version it replaces, None for an alias's first."""
        connection = await providers.get(body.provider_id)
        catalog_id = registry.catalog_for(connection.type, connection.base_url) if connection else None
        price = known_price(catalog_id, body.model_id, body.input_per_million, body.output_per_million)
        return *price, cache_price(body.model_id, price[0], body, serving)

    @app.put(
        "/v1/models/chat-model",
        tags=["providers"],
        response_model=Envelope[ChatModelOut],
        responses=error_responses(
            {
                403: "Not an account admin",
                404: "No key saved under that name",
                422: "The endpoint is refused, or the chat model has no known price",
            }
        ),
    )
    async def set_chat_model(body: ChatModelIn, p: CurrentPrincipal, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Points chat (the runtime's `default` alias and the team assistant's) at `model` on the provider the saved key
        belongs to. One connection per provider is kept and moved on a later choice; each alias gets a new version, or
        version 1 on a fresh install, where no chat alias exists yet. The chat aliases are the account's, written
        as any alias is (`settings.manage`, 403 `admin_only`)."""
        # The account's own key and rows only: choosing a chat model never reads or writes the shared scope.
        await saved_key(p, body.key_name, p.tenant_id)
        await alias_writer(p)
        if body.provider == "azure-openai":
            try:
                base = azure_host(body.endpoint)
            except EndpointRefused as e:
                raise Unprocessable(str(e), code="endpoint_refused") from e
            kind, base_url, api_version = "azure-openai", base, body.api_version or "v1"
        else:
            kind, api_version = "openai-compatible", None
            base_url = await connection_base(body.provider, body.key_name) or CHAT_BASES[body.provider]
        # Every price is settled before anything is written. An alias kept on the same model keeps its nonzero prices,
        # which an admin may have set on the Models page; a body price, or a new model, sets them.
        # Priced by the provider's catalogue, whatever address its connection calls: a gateway in front of OpenAI
        # serves OpenAI's models.
        catalog_id = registry.catalog_for(kind, CHAT_BASES.get(body.provider, base_url))
        given = body.input_per_million is not None or body.output_per_million is not None
        prices: dict[str, tuple[Decimal, Decimal, CachePrices]] = {}
        fresh: set[str] = set()
        for alias in chat_aliases:
            serving = await aliases.current(alias)
            if serving is None:
                fresh.add(alias)
            kept = serving is not None and serving.model_id == body.model and not given
            if kept and serving is not None and (serving.input_per_million or serving.output_per_million):
                price = (serving.input_per_million, serving.output_per_million)
            else:
                price = known_price(catalog_id, body.model, body.input_per_million, body.output_per_million)
            prices[alias] = (*price, cache_price(body.model, price[0], body, serving))
        name = f"{chat_aliases[0]}-{body.provider}"
        held = next(iter((await providers.page(ListParams(), name=name)).data), None)
        pid = new_id("prov") if held is None else held.id
        if held is None and not await providers.create(
            {
                "id": pid,
                "name": name,
                "type": kind,
                "base_url": base_url,
                "key_ref": body.key_name,
                "api_version": api_version,
                "region": None,
                "created_at": now_iso(),
            }
        ):
            held = (await providers.page(ListParams(), name=name)).data[0]
        if held is not None:
            pid = held.id
            await providers.rebind(
                pid, {"base_url": base_url, "key_ref": body.key_name, "api_version": api_version, "region": None}
            )
        for alias in chat_aliases:
            fields: AliasFields = {
                "provider_id": pid,
                "model_id": body.model,
                "cleared_sensitivity": "confidential",
                "input_per_million": prices[alias][0],
                "output_per_million": prices[alias][1],
                "cached_input_per_million": prices[alias][2].cached_input,
                "cache_write_per_million": prices[alias][2].cache_write,
                "reasoning_effort": None,
                "images": False,
            }
            if (alias in fresh or await aliases.add_version(alias, fields) is None) and not await aliases.create(
                alias, "chat", fields
            ):
                # Another choice made the alias between the two statements; choosing again moves it.
                raise Conflict(f"Alias {alias} changed while it was set; choose the model again.", code="alias_exists")
        return typed(ChatModelOut(provider_id=pid, model=body.model, aliases=list(chat_aliases)))

    @app.delete(
        "/v1/provider-keys/{name}",
        name="delete",
        tags=["provider-keys"],
        status_code=204,
        response_class=Response,
        responses=key_errors,
    )
    async def delete_provider_key(  # pyright: ignore[reportUnusedFunction]
        name: Annotated[str, KEY_NAME], p: CurrentPrincipal, _: Tx, tenant: KeyScope
    ) -> Response:
        """Deletes a key no provider connection names; 409 naming the connection that still does."""
        account_admin(p)
        with isolation.scope(tenant, None):
            using = await providers.using_key(name)
            if using:
                raise Conflict(f"Provider connection {', '.join(using)} signs in with {name}.", code="key_in_use")
            if not await key_vault.delete(tenant, name):
                raise NotFound(f"Model provider key {name}")
            await shared_change(
                tenant,
                p,
                action="shared_default.key_deleted",
                kind="provider_key",
                target=name,
                summary=f"Deleted provider key {name} of the install's shared default model",
            )
        keys.forget(tenant, name)
        return Response(status_code=204)

    async def named(rows: Sequence[AliasRow], caller: Principal, *, shared: bool = False) -> list[AliasOut]:
        """Each alias version with its connection's name, read in one page of connections by id, and for a person how
        many agents name the alias (agents-service, one call per page). A service reads the list to resolve aliases
        and gets no count, so agents-service's own alias reads never call it back. A shared alias (`shared`, or a
        row flagged so) shows no connection name: the install's connection is not the account's to read."""
        flagged = {r.name for r in rows if shared or getattr(r, "shared", False)}
        ids = sorted({r.provider_id for r in rows if r.name not in flagged})
        held = (await providers.page(ListParams(ids=ids, page_size=len(ids)))).data if ids else []
        names = {c.id: c.name for c in held}
        wanted = sorted({r.name for r in rows}) if caller.kind == "person" else []
        used = await users.counts(caller.tenant_id, wanted) if wanted else {}
        return [
            _alias_view(r).model_copy(
                update={
                    "provider_name": None if r.name in flagged else names.get(r.provider_id),
                    "used_by": used.get(r.name),
                    "shared": r.name in flagged,
                }
            )
            for r in rows
        ]

    @app.get(
        "/v1/models/aliases",
        name="list",
        dependencies=[connections_guard],
        tags=["aliases"],
        response_model=Envelope[ListResult[AliasOut]],
        responses=ERRORS,
    )
    async def list_aliases(caller: CurrentTenantCaller, _: Tx, q: ListQuery) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Each alias's serving version, by name. `search` matches the name, the kind or the model; `ids` names
        aliases by name. `usedBy`: how many agents name the alias, for a person; null for a service or when
        agents-service did not answer. The install's shared aliases no own alias of the same name shadows are listed
        with `shared` true, while the install offers its shared default."""
        page = await aliases.page(q, shared=offers_shared)
        views = await named(page.data, caller)
        return typed(ListResult[AliasOut](data=views, pagination=page.pagination, facets=page.facets))

    @app.post(
        "/v1/models/aliases",
        dependencies=[alias_write_guard],
        tags=["aliases"],
        status_code=201,
        response_model=Envelope[AliasRef],
        responses=ERRORS,
    )
    async def create_alias(  # pyright: ignore[reportUnusedFunction]
        body: AliasIn, p: CurrentTenantCaller, _: Tx, tenant: ActingScope
    ) -> JSONResponse:
        """Version 1 of a new alias on one of the account's own connections (404 `provider_not_found` for any other,
        the install's shared connection included); with ?scope=install, of a shared alias."""
        with isolation.scope(tenant, None):
            made = await aliases.create(body.name, body.kind, _version_fields(body, await version_price(body, None)))
            if made is None:
                raise refusal(404, "provider_not_found", f"No provider connection {body.provider_id}.")
            if not made:
                raise Conflict(f"Alias {body.name} exists; add a version instead.", code="alias_exists")
            await shared_change(
                tenant,
                p,
                action="shared_default.alias_added",
                kind="model_alias",
                target=body.name,
                summary=f"Added alias {body.name} to the install's shared default model",
            )
        return typed(AliasRef(name=body.name, version=1), status=201)

    @app.delete(
        "/v1/models/aliases/{name}",
        dependencies=[alias_write_guard],
        tags=["aliases"],
        status_code=204,
        response_class=Response,
        responses=error_responses(
            {
                403: "Not an account admin",
                404: "The account has no alias of that name",
                409: "The account's agents name the alias and no shared alias of that name answers",
            }
        ),
    )
    async def delete_alias(name: str, caller: CurrentTenantCaller, _: Tx) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Deletes every version of the account's own alias, so its calls go back to the install's shared alias of
        that name when there is one. Never a shared alias. 409 `alias_in_use` when the account's agents name it and
        no shared alias would answer them; when agents-service gives no count, the delete is refused the same way."""
        if await aliases.current(name) is None:
            raise refusal(404, "alias_not_found", f"No alias {name}.")
        answered = False
        if offers_shared:
            with isolation.scope(SHARED_SCOPE, None):
                answered = await aliases.current(name) is not None
        if not answered:
            count = (await users.counts(caller.tenant_id, [name])).get(name)
            if count is None or count > 0:
                raise Conflict(
                    f"Agents of this account use alias {name}; point them at another alias first.", code="alias_in_use"
                )
        if not await aliases.delete(name):
            raise refusal(404, "alias_not_found", f"No alias {name}.")
        return Response(status_code=204)

    @app.get(
        "/v1/models/aliases/{name}/versions",
        dependencies=[connections_guard],
        tags=["aliases"],
        response_model=Envelope[ListResult[AliasOut]],
        responses=ERRORS,
    )
    async def list_versions(name: str, caller: CurrentTenantCaller, _: Tx, q: ListQuery) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The alias's versions, oldest first. `search` matches the model or the status; `ids` names versions by
        number; a shared alias's when the account has no alias of that name. 404 when there is no such alias."""
        page = await aliases.version_page(name, q)
        shared = False
        if page is None and offers_shared:
            with isolation.scope(SHARED_SCOPE, None):
                page = await aliases.version_page(name, q)
            shared = page is not None
        if page is None:
            raise refusal(404, "alias_not_found", f"No alias {name}.")
        views = await named(page.data, caller, shared=shared)
        return typed(ListResult[AliasOut](data=views, pagination=page.pagination, facets=page.facets))

    @app.get(
        "/v1/models/aliases/{name}/knobs",
        dependencies=[connections_guard],
        tags=["aliases"],
        response_model=Envelope[KnobsOut],
        responses=ERRORS,
    )
    async def alias_knobs(name: str, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The settings an agent on this alias may set, as a JSON Schema object: only the knobs its model takes, each
        with its range and catalog default. A model the catalog does not hold gets the common knobs with no range;
        404 when there is no such alias."""
        held = await aliases.resolve(name, shared=offers_shared)
        if held is None:
            raise refusal(404, "alias_not_found", f"No alias {name}.")
        # The joined connection's type: a shared alias's connection is not readable in the caller's account.
        schema = catalog.knob_schema(registry.catalog_for(held.type, held.base_url), held.model_id)
        return typed(
            KnobsOut(
                alias=name,
                version=held.version,
                model_id=held.model_id,
                catalogued=bool(schema["x-catalogued"]),
                knobs=schema,
            )
        )

    @app.post(
        "/v1/models/aliases/{name}/versions",
        dependencies=[alias_write_guard],
        tags=["aliases"],
        status_code=201,
        response_model=Envelope[AliasRef],
        responses=ERRORS,
    )
    async def add_version(  # pyright: ignore[reportUnusedFunction]
        name: str, body: AliasVersionIn, p: CurrentTenantCaller, _: Tx, tenant: ActingScope
    ) -> JSONResponse:
        # Versions are immutable: a change is a new version, which replaces the one serving. Only the account's own
        # alias (or, with ?scope=install, the shared one) gains one.
        with isolation.scope(tenant, None):
            serving = await aliases.current(name)
            if serving is None:
                if offers_shared and tenant != SHARED_SCOPE:
                    with isolation.scope(SHARED_SCOPE, None):
                        shared = await aliases.current(name) is not None
                    if shared:
                        raise Conflict(
                            f"Alias {name} is the install's shared model, and this account has none of its own. "
                            "Make an alias of the same name for this account to override it, then change that one.",
                            code="alias_shared",
                        )
                raise refusal(404, "alias_not_found", f"No alias {name}.")
            version = await aliases.add_version(name, _version_fields(body, await version_price(body, serving)))
            if version is None:
                raise refusal(404, "alias_not_found", f"No alias {name}.")
            await shared_change(
                tenant,
                p,
                action="shared_default.alias_changed",
                kind="model_alias",
                target=name,
                summary=f"Pointed the install's shared alias {name} at {body.model_id}",
            )
        return typed(AliasRef(name=name, version=version), status=201)

    @app.get(
        "/v1/models/keys",
        name="list",
        dependencies=[guard],
        tags=["keys"],
        response_model=Envelope[ListResult[KeyOut]],
        responses=ERRORS,
    )
    async def list_keys(_: Tx, q: ListQuery) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The model keys by id, never a secret or its hash. `search` matches the id, the kind or the status; `ids`
        names keys by id."""
        page = await key_store.page(q)
        views = [_key_view(r) for r in page.data]
        return typed(ListResult[KeyOut](data=views, pagination=page.pagination, facets=page.facets))

    @app.post(
        "/v1/models/keys",
        name="issue",
        dependencies=[guard],
        tags=["keys"],
        status_code=201,
        response_model=Envelope[KeySecret],
        responses=ERRORS,
    )
    async def issue_key(body: KeyIn, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        secret = new_secret()
        issued: NewKey = {
            "id": body.id,
            "kind": body.kind,
            "budget": body.budget,
            "spent": Decimal(0),
            "status": "active",
            "rate_limit_per_minute": body.rate_limit_per_minute,
            "expires_at": body.expires_at,
            "secret_hash": secret_hash(secret),
        }
        if not await key_store.issue(issued):
            raise Conflict(f"A key for {body.id} exists; rotate it instead.", code="key_exists")
        # The secret is returned once and stored only as a hash.
        return typed(KeySecret(id=body.id, secret=secret), status=201)

    @app.post(
        "/v1/models/keys/{key_id}/rotate",
        name="rotate",
        dependencies=[guard],
        tags=["keys"],
        response_model=Envelope[KeyRotated],
        responses=ERRORS,
    )
    async def rotate_key(key_id: str, body: RotateIn, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        secret = new_secret()
        overlap = body.overlap_seconds if body.overlap_seconds is not None else overlap_seconds
        now = datetime.now(UTC)
        if not await key_store.rotate(key_id, secret_hash(secret), now + timedelta(seconds=overlap), now):
            raise refusal(404, "key_not_found", f"No key {key_id}.")
        until = (now + timedelta(seconds=overlap)).isoformat()
        return typed(KeyRotated(id=key_id, secret=secret, previous_valid_until=until))

    @app.get(
        "/v1/models/calls",
        name="list",
        dependencies=[calls_guard],
        tags=["calls"],
        response_model=Envelope[CallPage],
        responses=ERRORS,
    )
    async def list_calls(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        key_id: Annotated[str | None, Query(alias="keyId")] = None,
        alias: str | None = None,
        outcome: str | None = None,
        thread_id: Annotated[str | None, Query(alias="threadId")] = None,
    ) -> JSONResponse:
        """The tenant's calls, newest first (`sortBy=createdAt` with `sortOrder`), and `byKey`: per key, how many
        calls match and what they cost, across every page. With `threadId`, `byRun` sums the matching calls per run
        in the same read; without it `byRun` is null."""
        page = await call_log.page(q, key_id=key_id, alias=alias, outcome=outcome, thread_id=thread_id)
        items = [
            CallOut(
                id=r.id,
                key_id=r.key_id,
                alias=r.alias,
                alias_version=r.alias_version,
                provider_model=r.provider_model,
                input_tokens=r.input_tokens,
                output_tokens=r.output_tokens,
                cost=str(r.cost),
                latency_ms=r.latency_ms,
                outcome=r.outcome,
                reason=r.reason,
                run_id=r.run_id,
                step_id=r.step_id,
                thread_id=r.thread_id,
                request_hash=r.request_hash,
                created_at=_iso(r.created_at),
                images=r.images,
                served_by_shared=r.served_by_shared,
                cached_input_tokens=r.cached_input_tokens,
                cache_write_tokens=r.cache_write_tokens,
            )
            for r in page.data
        ]
        by_key = [KeySpend(key_id=t.key_id, calls=t.calls, cost=str(t.cost)) for t in page.by_key]
        by_run = (
            [
                RunSpend(
                    run_id=t.run_id,
                    usage=StepUsage(
                        calls=t.calls,
                        input_tokens=t.input_tokens,
                        output_tokens=t.output_tokens,
                        cached_input_tokens=t.cached_input_tokens,
                        cost=str(t.cost),
                    ),
                )
                for t in page.by_run
            ]
            if page.by_run is not None
            else None
        )
        listed = CallPage(data=items, pagination=page.pagination, facets=page.facets, by_key=by_key, by_run=by_run)
        return typed(listed)

    @app.post(
        "/v1/models/admit",
        dependencies=[guard],
        tags=["admission"],
        response_model=Envelope[Admission],
        responses=ERRORS,
    )
    async def admit(body: AdmitIn, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """agents-service asks before it opens a thread. An unregistered identity is refused: every caller that
        spends on models needs a key with a budget."""
        key = await key_store.get(body.key_id)
        if key is None:
            raise Forbidden(f"No model key is registered for {body.key_id}.", code="key_not_registered")
        if (why := _key_refusal(key, datetime.now(UTC))) is not None:
            raise refusal(*why)
        remaining: Decimal = key.budget - key.spent
        # An alias is an account's: with no account in scope there is no alias to price the estimate by.
        if body.alias and body.estimated_tokens and isolation.log_ids()["tenant_id"]:
            alias_row = await aliases.resolve(body.alias, shared=offers_shared)
            if alias_row is not None:
                estimate = cost(Usage(input_tokens=body.estimated_tokens), Price(alias_row.input_per_million))
                if estimate > remaining:
                    raise TooManyRequests(
                        f"The estimate {estimate} exceeds {remaining} left.", code="key_budget_exhausted"
                    )
        return typed(Admission(admitted=True, remaining=str(remaining)))

    # A conversation's or run's budget is created and read by the service that owns it, with the models:budgets scope
    # (docs/design/agents-v2/model-gateway.md, "Routes"): the service's token names the tenant the budget is held to.
    budget_errors = error_responses({403: "The service token lacks models:budgets", 404: "No such budget"})

    @app.put(
        "/v1/models/budgets/{budget_id}",
        name="put",
        tags=["budgets"],
        response_model=Envelope[BudgetOut],
        responses=budget_errors,
    )
    async def put_budget(  # pyright: ignore[reportUnusedFunction]
        budget_id: Annotated[str, Path(min_length=1, max_length=200)],
        body: BudgetIn,
        p: BudgetService,
        _: Tx,
    ) -> JSONResponse:
        """Creates the budget, or moves its caps and expiry: a repeat with the same caps changes nothing, and spend
        never changes here."""
        fields = BudgetFields(
            kind=body.kind,
            parent_id=body.parent_id,
            team_id=body.team_id,
            created_by=body.created_by,
            max_cost=body.max_cost_usd,
            max_calls=body.max_calls,
            max_tokens=body.max_tokens,
            expires_at=body.expires_at,
        )
        return typed(_budget_view(await budgets.put(p.tenant_id, budget_id, fields)))

    @app.get(
        "/v1/models/budgets/{budget_id}",
        name="get",
        tags=["budgets"],
        response_model=Envelope[BudgetOut],
        responses=budget_errors,
    )
    async def get_budget(budget_id: str, p: BudgetService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        found = await budgets.get(p.tenant_id, budget_id)
        if found is None:
            raise refusal(404, "budget_not_found", f"No budget {budget_id} in this tenant.")
        return typed(_budget_view(found))

    @app.post(
        "/v1/models/budgets/query",
        name="query",
        tags=["budgets"],
        response_model=Envelope[list[BudgetOut]],
        responses=budget_errors,
    )
    async def query_budgets(body: BudgetQuery, p: BudgetService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The budgets of up to 200 ids in one read, by id; an id the tenant has no budget for is left out."""
        return typed([_budget_view(r) for r in await budgets.query(p.tenant_id, body.ids)])

    @app.delete("/v1/models/replays", tags=["budgets"], status_code=204, responses=budget_errors)
    async def delete_replays(  # pyright: ignore[reportUnusedFunction]
        prefix: Annotated[str, Query(min_length=1, max_length=240)], p: BudgetService, _: Tx
    ) -> Response:
        """Deletes the recorded answers of a finished run or turn, every replay key that starts with `prefix`."""
        await replays.delete_prefix(p.tenant_id, prefix)
        return Response(status_code=204)

    def caller_deadline(said: str | None) -> float | None:
        """The time on the event loop's clock the caller wants its answer by, from its `X-Call-Deadline-S` (the seconds
        it has left), counted from now. A value that is not a time left within the service's own deadline is logged and
        read as no header: the header only shortens a call."""
        by = caller_retry_by(said, now=asyncio.get_running_loop().time(), ceiling=settings.models_call_deadline_s)
        if said is not None and by is None:
            log.warning("models.call_deadline_ignored", value=said[:40])
        return by

    class Gate:
        """One authenticated call on its way to a provider: the key, the alias version it is served by, its price, and
        the one call-log row it writes, whether it is refused here, fails at the provider or settles."""

        def __init__(self, key: KeyRow, row: dict[str, str | int | None], tenant: str | None) -> None:
            self.key, self.row, self.tenant = key, row, tenant
            # The id of the call's own row, whether it settles or fails; a retried attempt's row names it.
            self.call_id = new_id("mc")
            self.started = time.perf_counter()
            self.version: ServedVersion = {}
            self.alias_row: ServingAlias | None = None
            self.price = Price(Decimal(0))
            self.provider: Any = None
            # The call's reservations on the budgets it names, and the replay key and request hash its answer is
            # recorded under; the answer itself is set once the provider has given all of it.
            self.holds: list[Hold] = []
            self.replay: tuple[str, str] | None = None
            # The call whose recorded answer this one's takes the place of.
            self.instead_of: str | None = None
            self.answer: Completion | None = None
            self.sending = Sending()
            # The call's hold on its key's caps while the provider works: (hold id, run id, tenant id) once taken.
            self.holding: tuple[str, str | None, str | None] | None = None
            self.run_limit: Decimal | None = None
            # Set with the task that writes how the call ended, a charge or a release: the first of them stands.
            self.ended = False

        def row_of(self, outcome: str, reason: str | None = None, **values: Any) -> CallLogRow:
            """The call's one row as it is written: a fresh id unless `values` names the settle's."""
            row = {
                "id": values.pop("id", None) or new_id("mc"),
                "input_tokens": values.pop("input_tokens", 0),
                "output_tokens": values.pop("output_tokens", 0),
                "cost": values.pop("cost", Decimal(0)),
                "latency_ms": int((time.perf_counter() - self.started) * 1000),
                "outcome": outcome,
                "reason": reason,
                **self.row,
                **values,
            }
            # The gate's row and the version name only call-log columns (`CallLogRow`).
            return cast(CallLogRow, row)

        async def log(self, outcome: str, reason: str | None = None, **values: Any) -> None:
            """The call's one row: the named tenant's, written as that tenant; a call that named none has no tenant's
            log to land in (`CallLog.record`)."""
            row = self.row_of(outcome, reason, **values)
            if self.tenant:
                with isolation.scope(self.tenant, None):
                    await call_log.record(row)
            else:
                await call_log.record(row)

        async def refuse(
            self, status: int, code: str, message: str, details: Json | None = None, *, versioned: bool = True
        ) -> JSONResponse:
            await self.log("error" if status >= 500 else "denied", code, **(self.version if versioned else {}))
            return refused(status, code, message, details)

        async def release(self) -> None:
            """Gives back the call's reservations, in the open transaction; a second release adds nothing back."""
            if self.holds and self.tenant:
                with isolation.scope(self.tenant, None):
                    await budgets.release(self.tenant, self.holds)

        async def spent(self, row: CallLogRow) -> None:
            """Moves each reservation to what the call cost, in the settle's transaction, before the key's row: every
            settle takes the budgets first."""
            if self.holds and self.tenant:
                tokens = int(row["input_tokens"]) + int(row["output_tokens"])
                with isolation.scope(self.tenant, None):
                    await budgets.settle(self.tenant, self.holds, cost=row["cost"], tokens=tokens)

        async def record(self, call_id: str) -> None:
            """The answer under the call's replay key, in the settle's transaction, so a re-run is answered from it."""
            if self.replay is None or self.answer is None or not self.tenant:
                return
            replay_key, hashed = self.replay
            until = datetime.now(UTC) + timedelta(hours=settings.models_replay_hours)
            with isolation.scope(self.tenant, None):
                await replays.record(
                    self.tenant,
                    replay_key,
                    hashed,
                    response=recorded(self.answer),
                    call_id=call_id,
                    expires_at=until,
                    instead_of=self.instead_of,
                )

        async def hold(self, ceiling: tuple[int, int]) -> JSONResponse | None:
            """Holds the most the call can cost, `ceiling` being (input tokens, output tokens), against every cap the
            key has until the call settles; the refusal when the call could pass one. Taken just before the provider
            is called, once the request is fitted to the model, so the ceiling is what the provider is sent."""
            most = cost(Usage(input_tokens=ceiling[0], output_tokens=ceiling[1]), self.price.ceiling())
            if most <= 0:
                return None
            key, tenant = self.key, self.tenant
            hold_id = new_id("hold")
            per_tenant = tenant if key.tenant_budget is not None else None
            run_id = str(r) if (r := self.row.get("run_id")) else None
            refusal = await call_log.spend.hold(
                key.id, hold_id, most, datetime.now(UTC), run_id=run_id, tenant_id=per_tenant, run_cap=self.run_limit
            )
            if refusal is not None:
                return await self.refuse(429, *refusal)
            self.holding = (hold_id, run_id, per_tenant)
            if per_tenant:
                # The tenant's share is read as that tenant, apart from the key's locked row: the hold is already
                # in, so a concurrent call sees it, and both are refused rather than both passed when one fits.
                with isolation.scope(per_tenant, None):
                    share = await key_store.tenant_share(key.id, per_tenant, key.tenant_budget or Decimal(0))
                if share.spent + await call_log.spend.held_for_tenant(key.id, per_tenant) > share.budget:
                    await self.release_hold()
                    self.holding = None
                    return await self.refuse(
                        429,
                        "tenant_budget_exhausted",
                        f"Tenant {per_tenant} could pass its budget of {share.budget} on key {key.id} with this call.",
                    )
            return None

        async def release_hold(self) -> None:
            """Frees the call's hold on its key's caps: with the spend when the call settles, alone when it broke."""
            if self.holding is not None:
                hold_id, run_id, tenant_id = self.holding
                await call_log.spend.release(self.key.id, hold_id, run_id=run_id, tenant_id=tenant_id)

        # After the provider answers, everything the call writes (the region it answered from, the spend, its row) is
        # one transaction of its own: none is open while the provider works, and the gate's committed before it.

        async def _end(self, work: Coroutine[Any, Any, None], charged: Charge | None) -> None:
            """Ends the call: `work` runs in a task of its own, so a client gone or a cancel does not roll it back. The
            task is made before this first waits, so a caller cancelled here has still started it."""
            task = asyncio.ensure_future(work)
            self.ended = True
            # Held until it ends, so the server's stop waits for it (`drain_settles`). Only the end of the process
            # cancels it.
            ending[task] = charged
            task.add_done_callback(log_unfinished)
            watch = asyncio.ensure_future(log_at_cancel(task))
            watching.add(watch)
            watch.add_done_callback(watching.discard)
            await asyncio.shield(task)

        async def settle(
            self, input_tokens: int, output_tokens: int, cache: CacheCounts | None = None, *, reason: str | None = None
        ) -> None:
            """Records what the provider charged. A call that has ended is not charged again. `reason` goes on the
            call's `ok` row: how a stream ended when it was not by its last chunk. When neither the write nor its
            fallback lands, the whole charge is logged at error level, for `ops_models.recovery` to replay."""
            if self.ended:
                return
            # The row holds a number for each count, 0 when the provider reported none.
            read, written = (cache.read or 0, cache.written or 0) if cache else (0, 0)
            used = Usage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=read,
                cache_write_tokens=written,
            )
            charged = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": read,
                "cache_write_tokens": written,
                "cost": cost(used, self.price),
            }
            # One id for the call's row whichever attempt or replay writes it, so one after a write that committed
            # fails on the row and adds no spend again.
            row = self.row_of("error", "settle_failed", id=self.call_id, **charged, **self.version)
            failed = Charge(row=row, per_tenant=self.key.tenant_budget is not None, at=datetime.now(UTC))
            await self._end(self._settle(failed, reason), failed)

        async def _settle(self, failed: Charge, reason: str | None = None) -> None:
            # An Azure answer from another region than its connection names is recorded on the row, not refused.
            provider = self.provider
            mismatch = provider.region_mismatch if isinstance(provider, AzureOpenAIProvider) else None
            answered = failed.row.copy()
            # Not on a shared call's row: the install's region is not the account's to read.
            noted = mismatch[:64] if mismatch and not self.serving.shared else None
            answered["outcome"], answered["reason"] = "ok", reason or noted
            done = failed.model_copy(update={"row": answered})
            try:
                async with isolation.request_transaction():
                    await self.spent(done.row)
                    await self.observed()
                    await charge(key_store, call_log, done)
                    await self.retried()
                    await self.record(done.row["id"])
                    await self.release_hold()
            except Exception:
                row = failed.row
                log.exception(
                    "model_call_settle_failed",
                    call_id=row["id"],
                    key_id=self.key.id,
                    tenant_id=self.tenant,
                    alias=row["alias"],
                    provider_model=self.version.get("provider_model"),
                    input_tokens=row["input_tokens"],
                    output_tokens=row["output_tokens"],
                    cost=str(row["cost"]),
                )
                # The call keeps its one row, an error with what the provider charged, and every ledger its cost, in a
                # transaction of its own. Its retried rows are left out: their write may be what failed.
                try:
                    async with isolation.request_transaction():
                        await self.spent(failed.row)
                        await charge(key_store, call_log, failed)
                        await self.release_hold()
                except Exception:
                    with logging_charge(failed):
                        log.exception("model_call_row_lost", **failed.logged())
                raise

        async def broke(self, reason: str) -> None:
            """A call the provider failed, or a stream it broke before reporting any usage: nothing is charged. A
            call that has ended is left as it ended."""
            if not self.ended:
                await self._end(self._broke(reason), None)

        async def _broke(self, reason: str) -> None:
            async with isolation.request_transaction():
                await self.release()
                await self.observed()
                await self.log("error", reason, id=self.call_id, **self.version)
                await self.retried()
                await self.release_hold()

        async def left(self, count: Callable[[], tuple[int, int, CacheCounts]]) -> None:
            """A call whose caller left. When the provider was asked, it is charged for what `count` says it used,
            however that compares with what was reserved, on an `ok` row with `client_closed`; when it has no request
            of this call, nothing is charged, on an `error` row of that reason. No answer is recorded, so the same
            request again reaches the provider. A call that has ended is left as it ended, and one that cannot be
            counted gives back what it held."""
            if self.ended:
                return
            if not self.sending.reached:
                await self.broke("client_closed")
                return
            try:
                await self.settle(*count(), reason="client_closed")
            finally:
                await self.broke("provider_error")

        async def observed(self) -> None:
            """Records the region an Azure resource answered from on its connection, when it changed."""
            provider = self.provider
            seen = provider.observed_region if isinstance(provider, AzureOpenAIProvider) else None
            alias = self.alias_row
            if seen and alias is not None and self.tenant and seen != alias.observed_region:
                # Written as the connection's owner: the calling account, or the shared scope for a shared alias.
                with isolation.scope(SHARED_SCOPE if alias.shared else self.tenant, None):
                    await providers.observe(alias.provider_id, seen)

        async def failed(self, e: Exception) -> JSONResponse:
            """The provider's failure as the caller gets it, its code also the call-log row's reason."""
            failure = e if isinstance(e, ProviderError) else ProviderError(why="the provider answered an empty stream")
            # The caller gets only the code; the reason (never a 401 or 403 body) is for whoever reads the log.
            log.warning("models.provider_refused", code=failure.code, why=str(failure)[:400])
            await self.broke(failure.code)
            return provider_refused(failure)

        async def retried(self) -> None:
            """One `retried` row per provider attempt that failed and was retried, linked to the call's own row, at no
            cost and outside the key's rate limit: the call is counted once however many attempts it took. Written in
            the transaction that writes the call's own row, so neither lands without the other."""
            attempts = self.provider.attempts if isinstance(self.provider, LiteLLMProvider) else []
            for a in attempts:
                await self.log("retried", a.code, attempt_of=self.call_id, latency_ms=a.latency_ms, **self.version)

        @property
        def serving(self) -> ServingAlias:
            """The alias version a gate that opened is served by."""
            if self.alias_row is None:
                raise RuntimeError("the gate has no alias version until open_gate sets it")
            return self.alias_row

    async def open_gate(
        presented: str,
        alias_name: str,
        kind: str,
        *,
        sensitivity: str,
        tenant: str | None,
        images: int = 0,
        run_cap: str | None = None,
        call: CallHeaders | tuple[int, str, str] = NO_BUDGET,
        hashed: str | None = None,
        ceiling: tuple[int, int] = (0, 0),
        tools: bool = False,
        retry_by: float | None = None,
        **row: str | None,
    ) -> Gate | JSONResponse | Completion:
        """Every check a model call passes before it reaches a provider, in one order for chat and embeddings: the
        key, the replay record, its budget and the tenant's share, the rate limit, the alias and its kind, the data's
        sensitivity, images, the account's provider key, and last the reservation on each budget the call names
        (`ceiling` is the prompt's and the output's tokens it holds). A recorded answer under the call's replay key
        and `hashed` skips the spend checks and is returned as it is, with its call-log row written, once the rate
        limit, the alias's kind and the data's sensitivity and images admit the call. `retry_by` is the time the caller
        wants its answer by (`caller_deadline`), which the provider's retries and connect wait keep within."""
        now = datetime.now(UTC)
        run_limit: Decimal | None = None
        key = await key_store.by_secret(secret_hash(presented), now)
        if key is None:
            return refused(401, "invalid_key", INVALID_KEY)
        row_values = {"key_id": key.id, "alias": alias_name, "sensitivity": sensitivity, "tenant_id": tenant}
        if tenant and is_reserved(tenant):
            # A reserved id (the install's shared scope) names no account: the call is refused, its row untenanted.
            untenanted = Gate(key, {**row_values, "tenant_id": None, **row, "images": images}, None)
            return await untenanted.refuse(
                400, "tenant_required", "X-Tenant-Id names no account; send the calling account's id.", versioned=False
            )
        gate = Gate(key, {**row_values, **row, "images": images}, tenant)
        if not isinstance(call, CallHeaders):
            return await gate.refuse(*call)
        if (call.bounded or call.replay_key) and not tenant:
            # Budgets and replay rows are a tenant's, held to it by the database.
            return await gate.refuse(
                400, "tenant_required", "A call that sends X-Budget-Id or X-Replay-Key sends X-Tenant-Id too."
            )
        if (why := _key_refusal(key, now)) is not None:
            return await gate.refuse(*why)
        found: Completion | None = None
        if call.replay_key and hashed and tenant:
            gate.replay = (call.replay_key, hashed)
            with isolation.scope(tenant, None):
                if (kept := await replays.find(tenant, call.replay_key, hashed, now)) is not None:
                    response, gave = kept
                    found = replayed(response)
                    if found.empty and await replays.is_last(tenant, call.replay_key, gave):
                        # The reply ended on this empty answer, so a re-run asks for another. One the reply went on
                        # from is given again: another answer there could make a change it made since once more.
                        found, gate.instead_of = None, gave
        # A recorded answer was admitted and paid for when it was made, so it skips the spend checks; the rate limit,
        # the alias's kind and the data's clearance still hold, since this call's headers may differ from that one's.
        if found is None and key.tenant_budget is not None:
            # A key one service spends for many tenants: the tenant names its own budget row.
            if not tenant:
                return await gate.refuse(
                    400, "tenant_required", f"Model key {key.id} spends per tenant; send X-Tenant-Id."
                )
            # The share is the named tenant's: read as that tenant, which the database holds the row to.
            with isolation.scope(tenant, None):
                share = await key_store.tenant_share(key.id, tenant, key.tenant_budget)
            if share.spent >= share.budget:
                return await gate.refuse(
                    429,
                    "tenant_budget_exhausted",
                    f"Tenant {tenant} has spent its budget of {share.budget} on model key {key.id}.",
                )
        # The key's caps are the key's, summed over every tenant it spends for, in one read.
        totals = await call_log.totals(key.id, now, run_id=row.get("run_id") if run_cap is not None else None)
        if found is None and key.daily_cap is not None and totals.today >= key.daily_cap:
            return await gate.refuse(
                429, "daily_spend_cap", f"Model key {key.id} has spent its {key.daily_cap} for today."
            )
        if found is None and run_cap is not None and row.get("run_id"):
            try:
                cap = Decimal(run_cap)
            except InvalidOperation:
                return await gate.refuse(400, "invalid_spend_cap", "X-Run-Spend-Cap is an amount, such as 5.00.")
            run_limit = cap
            if totals.run >= cap:
                return await gate.refuse(
                    429, "run_spend_cap", f"Run {row['run_id']} has spent its {cap} on model key {key.id}."
                )
        recent = totals.recent
        if recent >= key.rate_limit_per_minute:
            return await gate.refuse(
                429, "rate_limited", f"Model key {key.id} is over {key.rate_limit_per_minute} calls a minute."
            )
        if not tenant:
            # Every alias and connection is an account's: a call that names no account has none to be served from.
            return await gate.refuse(400, "tenant_required", f"Alias {alias_name} is an account's; send X-Tenant-Id.")
        # Read as the calling account, so another account's alias is not found; then the install's shared alias of
        # that name, while the install offers one.
        with isolation.scope(tenant, None):
            alias_row = await aliases.resolve(alias_name, shared=offers_shared)
        if alias_row is None:
            return await gate.refuse(404, "alias_not_found", f"No current version of alias {alias_name}.")
        gate.alias_row = alias_row
        gate.version = {"alias_version": alias_row.version, "provider_model": alias_row.model_id}
        gate.row["served_by_shared"] = alias_row.shared
        if alias_row.kind != kind:
            return await gate.refuse(
                400, "alias_kind_mismatch", f"Alias {alias_name} is a {alias_row.kind} alias, not {kind}."
            )
        if sensitivity not in SENSITIVITY or not cleared(alias_row.cleared_sensitivity, sensitivity):
            return await gate.refuse(
                403,
                "sensitivity_not_cleared",
                f"Alias {alias_name} is cleared for {alias_row.cleared_sensitivity} data, not {sensitivity}.",
            )
        if images and not alias_row.images:
            return await gate.refuse(
                403, "images_not_cleared", f"Alias {alias_name} is not cleared for images or files."
            )
        if found is not None:
            # Answered as it was the first time, at no cost. A revoked or expired key was refused above.
            await gate.log("replayed")
            return found
        gate.price = Price(
            alias_row.input_per_million,
            alias_row.output_per_million,
            alias_row.cached_input_per_million,
            alias_row.cache_write_per_million,
        )
        capped = key.daily_cap is not None or key.tenant_budget is not None or run_cap is not None
        if alias_row.shared and capped and not (alias_row.input_per_million or alias_row.output_per_million):
            # A shared call is charged to the calling account; at no price every cap on it would pass.
            return await gate.refuse(
                422,
                "no_price",
                f"Alias {alias_name} has no price on this install, and this call has a spend limit; ask the person "
                "who runs this install to price it.",
            )
        ref = alias_row.key_ref
        held_by = SHARED_SCOPE if alias_row.shared else tenant
        provider_key = await keys.get(str(ref), held_by) if ref else None

        async def no_key() -> JSONResponse:
            # A call with no key to sign it: the provider would only answer its own 401 after a network round trip.
            if alias_row.shared:
                return await gate.refuse(503, "shared_model_unavailable", SHARED_UNAVAILABLE)
            named = f"model provider key {ref}, which the account has not saved" if ref else "a model provider key"
            return await gate.refuse(
                503,
                "provider_key_missing",
                f"Alias {alias_name} signs in with {named}. An account admin adds it on Settings > Model providers.",
            )

        if ref and provider_key is None:
            return await no_key()
        try:
            secrets_by_ref = {str(ref): provider_key} if ref and provider_key else {}
            gate.provider = provider_for(alias_row, secrets_by_ref, http, registry)
            listed = catalog.model(registry.catalog_for(alias_row.type, alias_row.base_url), alias_row.model_id)
            # Every openai-compatible chat, stream and embedding call goes through LiteLLM.
            if type(gate.provider) is OpenAICompatibleProvider:
                gate.provider = LiteLLMProvider(
                    gate.provider.base_url,
                    gate.provider.api_key,
                    http,
                    call=gate.call_id,
                    retries=settings.models_litellm_retries,
                    timeout=settings.models_provider_wait_s,
                    deadline=settings.models_call_deadline_s,
                    connect_wait=settings.models_provider_connect_s,
                    retry_by=retry_by,
                    retry_floor=settings.models_retry_floor_s,
                    route=registry.litellm_for(gate.provider.base_url),
                    knob_fields=catalog.request_fields(),
                    output_limit=listed.output if listed else None,
                )
                if gate.provider.route != OPENAI_FORM and not gate.provider.api_key:
                    # A provider's own route takes no call without a key, and LiteLLM would look for one in the
                    # service's environment.
                    return await no_key()
            elif isinstance(gate.provider, OpenAICompatibleProvider):
                # Azure OpenAI and Bedrock post directly; their connect is bounded by the caller's time the same way.
                gate.provider.retry_by = retry_by
        except ProviderError as e:
            await gate.log("error", e.code)
            return provider_refused(e)
        gate.run_limit = run_limit
        if settings.models_require_budget and not call.bounded and key.kind in BOUNDED_KINDS:
            return await gate.refuse(
                422, "budget_required", f"Model key {key.id} is a {key.kind} key; send X-Budget-Id and X-Replay-Key."
            )
        if not call.bounded or not tenant:
            return gate
        if call.purpose == "closing" and tools:
            # The closing call ends the reply with what it has; with tools it could keep working past the budget.
            return await gate.refuse(429, "budget_reached", "A closing call carries no tools.")
        prompt, output = ceiling
        ask = Ask(
            cost=cost(Usage(input_tokens=prompt, output_tokens=output), gate.price.ceiling()),
            tokens=prompt + output,
            purpose=call.purpose,
            replay_key=call.replay_key,
            check_calls=settings.models_check_calls_per_key,
        )
        until = now + timedelta(seconds=settings.models_reservation_seconds)
        with isolation.scope(tenant, None):
            taken = await budgets.reserve(tenant, call.budget_ids, ask, expires_at=until)
        if taken.refusal is not None:
            return await gate.refuse(*budget_refused(taken.refusal))
        gate.holds = taken.holds
        return gate

    async def completions(
        request: ChatCompletionRequest,
        caller: Request,
        *,
        presented: Annotated[str, Depends(model_key)],
        x_data_sensitivity: Annotated[str, Header()] = "internal",
        x_run_id: Annotated[str | None, Header()] = None,
        x_step_id: Annotated[str | None, Header()] = None,
        x_thread_id: Annotated[str | None, Header()] = None,
        x_request_hash: Annotated[str | None, Header()] = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
        x_run_spend_cap: Annotated[str | None, Header()] = None,
        x_budget_id: Annotated[str | None, Header()] = None,
        x_replay_key: Annotated[str | None, Header()] = None,
        x_call_purpose: Annotated[str | None, Header()] = None,
        x_call_deadline_s: Annotated[str | None, Header(description=CALL_DEADLINE_HEADER)] = None,
    ) -> ChatCompletion | Response:
        # Read on arrival, before the gate's transaction takes its time, so the seconds the caller has left are counted
        # from the moment it sent them.
        retry_by = caller_deadline(x_call_deadline_s)
        body = request.model_dump(exclude_unset=True)
        alias_name = request.model
        call = call_headers(x_budget_id, x_replay_key, x_call_purpose)
        # Hashed as the caller sent it, before the alias's defaults and the catalog change it.
        hashed = request_hash(body, settings.models_replay_strip_fields) if x_replay_key else None
        if isinstance(call, CallHeaders) and call.bounded and call.purpose == "closing":
            body["max_tokens"] = settings.models_closing_max_tokens
            body.pop("max_completion_tokens", None)
        asked = body.get("max_completion_tokens") or body.get("max_tokens")
        output = int(asked) if isinstance(asked, int) and asked > 0 else settings.models_reserve_output_tokens
        # The gate is one transaction, committed (a refusal's row with it) before the provider is called.
        async with isolation.request_transaction():
            gate = await open_gate(
                presented,
                alias_name,
                "chat",
                sensitivity=x_data_sensitivity,
                tenant=x_tenant_id,
                images=images_in(request.messages),
                run_cap=x_run_spend_cap,
                call=call,
                hashed=hashed,
                ceiling=(prompt_tokens(request.messages), output),
                tools=bool(request.tools),
                retry_by=retry_by,
                run_id=x_run_id,
                step_id=x_step_id,
                thread_id=x_thread_id,
                request_hash=x_request_hash,
            )
            if isinstance(gate, JSONResponse):
                return gate
            if isinstance(gate, Completion):
                return replay_reply(gate, new_id("chatcmpl"), int(time.time()), alias_name, stream=bool(request.stream))
            alias_row = gate.serving
            if alias_row.reasoning_effort and "reasoning_effort" not in body:
                body["reasoning_effort"] = alias_row.reasoning_effort
            catalog_id = registry.catalog_for(alias_row.type, alias_row.base_url)
            body = catalog.fit(body, catalog_id, alias_row.model_id)
            if isinstance(gate.provider, LiteLLMProvider) and gate.provider.route != OPENAI_FORM:
                body = gate.provider.with_the_answer_form_forced(body, alias_row.model_id)
                # Checked on the request as the route sends it.
                unsent = unsendable(
                    gate.provider.request(body),
                    alias_row.model_id,
                    no_forced_tool=gate.provider.takes_no_forced_tool(alias_row.model_id),
                    no_answer_form=gate.provider.takes_no_answer_form(alias_row.model_id),
                )
                if unsent is not None:
                    await gate.release()
                    return await gate.refuse(*unsent)
            # The hold is part of the gate's transaction, taken once the request is fitted: the ceiling is what the
            # provider is sent.
            asked = body.get("max_completion_tokens") or body.get("max_tokens")
            reply = asked if isinstance(asked, int) else REPLY_CEILING_TOKENS
            if (held := await gate.hold((len(json.dumps(request.messages)) // CHARS_PER_TOKEN + 1, reply))) is not None:
                # In the reservation's transaction: the call reserves nothing it is refused.
                await gate.release()
                return held
        provider = gate.provider
        settle, broke, failed = gate.settle, gate.broke, gate.failed
        SENDING.set(gate.sending)
        call_id = new_id("chatcmpl")
        created = int(time.time())

        if request.stream:
            usage = StreamUsage()
            chunks = provider.stream(alias_row.model_id, body, usage)
            answer = StreamedAnswer()
            began = False

            def used() -> tuple[int, int, CacheCounts]:
                """What the stream used, as far as it is known: the provider's totals, or a count of what was sent and
                of what it wrote."""
                if usage.reported:
                    return usage.input_tokens, usage.output_tokens, usage.cache
                return used_tokens(body, usage.unshown + answer.written(), CHARS_PER_TOKEN, usage.at_start)

            async def over(stopped: bool) -> None:
                """Lets the provider go, then ends a call its stream did not, however the sending ended: a caller who
                left is charged (`Gate.left`), and a stop before the reply's head has left is not. The provider's
                close starts first, so it is not held open while the charge is written, and the charge does not wait
                for it: a close that hangs or fails still charges."""
                await side_by_side(chunks.aclose(), broke("cancelled") if stopped and not began else gate.left(used))

            # The first chunk is read before answering, so a provider that refuses the request is a 502, not a 200
            # stream that ends early.
            try:
                first = await unless_left(caller, anext(chunks), partial(gate.left, used))
            except (ProviderError, StopAsyncIteration) as e:
                return await failed(e)
            except CallerLeft:
                return Response(status_code=CLIENT_CLOSED)
            except asyncio.CancelledError:
                # The service stops while the provider works. It may bill the call, but no count is known here.
                await over(stopped=True)
                raise
            answer.add(first)

            async def events() -> AsyncGenerator[str]:
                nonlocal began
                began = True
                try:
                    pending: Json | None = first
                    while pending is not None:
                        out = {**pending, "id": call_id, "created": created, "model": alias_name}
                        yield f"data: {json.dumps(out)}\n\n"
                        if (pending := await anext(chunks, None)) is not None:
                            answer.add(pending)
                    gate.answer = answer.completion(usage.input_tokens, usage.output_tokens, usage.cache)
                    # Spend and the log row are written before the client sees the end: once it has [DONE] it
                    # disconnects, and Starlette cancels whatever this generator is still awaiting. The settle is
                    # shielded, so it runs to its end even then, and writes the call's row whether it succeeds or
                    # fails; it marks the call ended as it starts, so a cancel or its failure adds no second row.
                    await settle(usage.input_tokens, usage.output_tokens, usage.cache)
                    yield "data: [DONE]\n\n"
                except ProviderError as e:
                    if usage.reported:
                        # The provider counted the call before it broke: that is charged, the row naming the break.
                        await settle(usage.input_tokens, usage.output_tokens, usage.cache, reason=e.code)
                    else:
                        await broke(e.code)
                except Exception:
                    await broke("provider_error")
                    raise

            return EndedReply(events(), over)
        work = provider.complete(alias_row.model_id, body)
        cut = partial(gate.left, lambda: used_tokens(body, "", CHARS_PER_TOKEN))
        try:
            # With a replay key it runs to its end whoever has left, and is recorded: a caller cut off by its own time
            # limit or its process's end asks again under that key, and finds the record once this has ended. Who only
            # stopped waiting looks the same from here.
            done = await (work if gate.replay is not None else unless_left(caller, work, cut))
        except ProviderError as e:
            return await failed(e)
        except CallerLeft:
            return Response(status_code=CLIENT_CLOSED)
        except asyncio.CancelledError:
            await broke("cancelled")
            raise
        gate.answer = done
        await settle(done.input_tokens, done.output_tokens, done.cache)
        return _chat_completion(call_id, created, alias_name, done)

    def replay_reply(done: Completion, call_id: str, created: int, alias: str, *, stream: bool) -> Response:
        """A recorded answer, marked `X-Replayed: true`: as a reply, or as the chunks an OpenAI client reads back into
        the same message."""
        marked = {"X-Replayed": "true"}
        if not stream:
            reply = _chat_completion(call_id, created, alias, done)
            return JSONResponse(reply.model_dump(exclude_unset=True), headers=marked)

        async def events() -> AsyncIterator[str]:
            for chunk in completion_chunks(done):
                yield f"data: {json.dumps({**chunk, 'id': call_id, 'created': created, 'model': alias})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream", headers=marked)

    # OpenAI's path shape: clients built on the OpenAI SDK append `/chat/completions` to their base URL.
    provider_errors: dict[int, str] = {
        429: "Over the model key's rate limit or a spend cap (`rate_limited`, ...), or the provider limits the "
        "account's key (`provider_rate_limited`, with the provider's Retry-After)",
        502: "The provider could not be reached (`provider_unreachable`), refused the account's key "
        "(`provider_auth_failed`), does not have the model (`model_not_found`), refused the request as sent "
        "(`provider_bad_request`) or failed (`provider_error`)",
        503: "The provider key the connection names is not saved (`provider_key_missing`)",
        504: "The provider did not answer in time (`provider_timeout`)",
    }
    chat_errors = {
        **provider_errors,
        400: "The request is not valid, or an image or file part is at an address the provider does not fetch itself "
        "(`content_address_not_fetched`)",
        422: "The request cannot be served as asked: for example, the alias's model takes no forced tool, or the "
        "tool is forced in the older `function_call` form on a Claude model (`forced_tool_not_supported`), or the "
        "model takes no answer in a set form (`answer_schema_not_supported`)",
    }
    app.post(
        "/v1/models/chat/completions",
        name="create",
        tags=["completions"],
        response_model=ChatCompletion,
        response_model_exclude_unset=True,
        responses={200: {"content": {"text/event-stream": {}}}, **error_responses(chat_errors)},
    )(completions)

    async def embeddings(
        request: EmbeddingsRequest,
        *,
        presented: Annotated[str, Depends(model_key)],
        x_data_sensitivity: Annotated[str, Header()] = "internal",
        x_run_id: Annotated[str | None, Header()] = None,
        x_step_id: Annotated[str | None, Header()] = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
        x_run_spend_cap: Annotated[str | None, Header()] = None,
        x_budget_id: Annotated[str | None, Header()] = None,
        x_call_deadline_s: Annotated[str | None, Header(description=CALL_DEADLINE_HEADER)] = None,
    ) -> Embeddings | Response:
        """Vectors for one text or a batch, from an alias of kind embedding, through the same key, budget and clearance
        checks as a completion, and one call-log row per request. An embedding is never replayed, so a budget needs no
        replay key here."""
        retry_by = caller_deadline(x_call_deadline_s)
        inputs = [request.input] if isinstance(request.input, str) else list(request.input)
        call = call_headers(x_budget_id, None, None, replayable=False)
        # The gate is one transaction, committed (a refusal's row with it) before the provider is called.
        async with isolation.request_transaction():
            gate = await open_gate(
                presented,
                request.model,
                "embedding",
                sensitivity=x_data_sensitivity,
                tenant=x_tenant_id,
                run_cap=x_run_spend_cap,
                call=call,
                ceiling=(sum(len(text) for text in inputs) // 4 + 1, 0),
                retry_by=retry_by,
                run_id=x_run_id,
                step_id=x_step_id,
            )
            if isinstance(gate, Gate) and (not inputs or len(inputs) > MAX_EMBED_INPUTS):
                # In the reservation's transaction: the call reserves nothing it is refused.
                await gate.release()
                gate = await gate.refuse(
                    400, "invalid_input", f"Send 1 to {MAX_EMBED_INPUTS} texts to embed, not {len(inputs)}."
                )
            elif isinstance(gate, Gate):
                held = await gate.hold((sum(len(text) for text in inputs) // CHARS_PER_TOKEN + 1, 0))
                if held is not None:
                    await gate.release()
                gate = held if held is not None else gate
        if isinstance(gate, JSONResponse):
            return gate
        if isinstance(gate, Completion):
            raise RuntimeError("an embedding call sends no replay key, so it has no recorded answer")
        try:
            done = await gate.provider.embed(gate.serving.model_id, inputs, request.dimensions)
        except ProviderError as e:
            return await gate.failed(e)
        except asyncio.CancelledError:
            await gate.broke("cancelled")
            raise
        await gate.settle(done.input_tokens, 0)
        return Embeddings(
            object="list",
            # The model that served, not the alias asked for: a caller keeping vectors keys them by it, so pointing
            # the alias at another model is seen as a new vector space.
            model=f"{gate.serving.type}/{gate.serving.model_id}",
            data=[EmbeddingRow(object="embedding", index=i, embedding=v) for i, v in enumerate(done.vectors)],
            usage=EmbeddingsUsage(prompt_tokens=done.input_tokens, total_tokens=done.input_tokens),
        )

    app.post(
        "/v1/models/embeddings",
        tags=["completions"],
        response_model=Embeddings,
        responses=error_responses(provider_errors),
    )(embeddings)

    return app


def _version_fields(body: AliasVersionIn, price: tuple[Decimal, Decimal, CachePrices]) -> AliasFields:
    return {
        "provider_id": body.provider_id,
        "model_id": body.model_id,
        "cleared_sensitivity": body.cleared_sensitivity,
        "input_per_million": price[0],
        "output_per_million": price[1],
        "cached_input_per_million": price[2].cached_input,
        "cache_write_per_million": price[2].cache_write,
        "reasoning_effort": body.reasoning_effort,
        "images": body.images,
    }


# What a call is held at before the provider answers: its prompt at this many characters to a token (a count that errs
# high, so a cap is not passed by a long prompt), and its reply at the caller's token limit, or this many when none is
# sent. A reply that runs longer than the ceiling is still charged in full; only the admission reads it.
CHARS_PER_TOKEN = 3
REPLY_CEILING_TOKENS = 4096
# The status of a reply nobody is left to read, as nginx logs one; it only reaches the request's log line.
CLIENT_CLOSED = 499


def forces_a_tool(asked: Json) -> bool:
    """Whether the request makes the model call a tool: one it names, in `tool_choice` or in the older
    `function_call`, or any of them (`required`)."""
    choice = asked.get("tool_choice")
    if isinstance(choice, dict):
        if choice.get("type") not in ("auto", "none"):
            return True
    elif choice == "required":
        return True
    return isinstance(asked.get("function_call"), dict)


def _field(value: object, key: str) -> object:
    """`value[key]` when `value` is an object."""
    return cast("dict[str, object]", value).get(key) if isinstance(value, dict) else None


def part_at_an_address(messages: object) -> str | None:
    """The kind of the first image or file part whose content LiteLLM would fetch to send it on as data: an image at
    an address that is not https (Claude fetches an https image itself), or a file's data given as an address. None
    when every part is inline or Claude's to fetch."""
    for message in cast("list[object]", messages) if isinstance(messages, list) else []:
        content = _field(message, "content")
        for part in cast("list[object]", content) if isinstance(content, list) else []:
            image, file = _field(part, "image_url"), _field(part, "file")
            url = image if isinstance(image, str) else _field(image, "url")
            data = _field(file, "file_data") or _field(part, "file_data")
            # LiteLLM sends on as an address only a value that starts with `https://` as written; any other
            # spelling of an address it fetches or fails on.
            if isinstance(url, str) and url.strip().lower().startswith("http") and not url.startswith("https://"):
                return "image"
            if isinstance(data, str) and data.strip().lower().startswith("http"):
                return "file"
    return None


def unsendable(
    asked: Json, model_id: str, *, no_forced_tool: bool, no_answer_form: bool
) -> tuple[int, str, str] | None:
    """Why a request on a provider's own route is refused before it is sent, as a status, code and message, or None.
    A model that takes no forced tool (`no_forced_tool`) is not offered the tool instead: its caller would read a
    reply with no tool call as an empty answer. The same holds for an answer form on a model that takes neither an
    answer schema nor a forced tool (`no_answer_form`), and for a tool forced in the older `function_call` form,
    which the route sends no model. A part at an address is not fetched by this service."""
    if isinstance(asked.get("function_call"), dict) and not no_forced_tool:
        return (
            422,
            "forced_tool_not_supported",
            f"Model {model_id} is not sent a tool forced with functions and function_call. Send the tool in tools and "
            "name it in tool_choice.",
        )
    form = asked.get("response_format")
    if no_answer_form and isinstance(form, dict) and form.get("type") != "text":
        return (
            422,
            "answer_schema_not_supported",
            f"Model {model_id} does not take an answer in a set form. Choose another model for the alias, or ask "
            "without response_format.",
        )
    if no_forced_tool and forces_a_tool(asked):
        return (
            422,
            "forced_tool_not_supported",
            f"Model {model_id} does not take a forced tool. Send the tool with tool_choice auto, or ask for the answer "
            "as a schema with response_format.",
        )
    if (kind := part_at_an_address(asked.get("messages"))) is not None:
        return (
            400,
            "content_address_not_fetched",
            f"The request has {'an image' if kind == 'image' else 'a file'} at an address this model's provider does "
            "not fetch. Send it inline as data; an image may also be at an https address.",
        )
    return None


def images_in(messages: list[Json]) -> int:
    """How many parts of the request's messages carry something other than text; a string content carries none. Every
    part that is not one of `TEXT_PARTS` (an image, a file, audio, or a kind no provider has named yet) counts as
    carrying the page, so a new part type is refused by an alias not cleared rather than let through."""
    count = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                kind = json_object(part).get("type") if isinstance(part, dict) else None
                count += kind not in TEXT_PARTS
    return count
