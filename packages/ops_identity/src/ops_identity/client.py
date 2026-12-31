"""The one way a service calls another service's API. Every caller builds a `ServiceClient` for its callee and
asks it for `get`, `post`, `delete` or `pages`; no service writes its own token minting, envelope reading or retry.

  kb = ServiceClient.for_settings(settings, service="agents", audience="kb", scopes=["knowledge:view"],
                                  tenant=current_tenant, team=current_team)
  refs = await kb.get("/v1/knowledge-bases/refs")

The client owns its `httpx.AsyncClient`, built from the callee's `Settings` endpoint: its address, its timeout and how
many more times a read is tried. No other code builds one (scripts/check_config_literals.py). A callee whose endpoint
is unset is a ValueError naming the setting, raised when the client is built.

Each call mints a short service token naming the tenant (and team) the caller acts for, so a token never outlives
the request it was made for. An answer is the `{success, data, error}` envelope: `data` is returned, and an error
comes back as `ServiceCallError` carrying the callee's status and `error.code`, so the caller can pass a 404 or a
409 on to the person unchanged. A read that fails in transport (a refused or reset connection, a timeout) is tried
again, as many times as the endpoint's `retries`; a write never is, because the callee may have acted before the
connection broke.

`collector_client` builds the one other client: the one a process posts its spans to a telemetry collector with. A
collector is not one of our services, so it gets no token and no request id.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import quote

import httpx

from ops_policy import Ed25519Signer
from ops_service_kit.errors import ApiError, ServiceUnavailable
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object
from ops_service_kit.request_timing import current, current_request_id
from ops_service_kit.settings import Settings, StartRefused

from .resolve import mint_service_token
from .service_keys import service_signer

log = get_logger(__name__)


class ServiceCallError(ApiError):
    """The callee answered with an error: its status and code, kept so the caller can pass them on."""

    def __init__(self, status: int, message: str, *, code: str | None = None, details: Json | None = None) -> None:
        super().__init__(message, code=code, details=details)
        self.status = status


class ServiceUnreachable(ServiceUnavailable):
    """The callee did not answer: refused, reset or timed out."""


def segment(value: str) -> str:
    """`value` as one path segment of a callee's route, every reserved character percent-encoded so it cannot add a
    query. ValueError for a value that is no segment at all: empty, `.` or `..`, or holding a slash, which a server
    decodes before routing, so an id a person or a model supplied could reach another route."""
    if value in ("", ".", "..") or "/" in value or "\\" in value:
        raise ValueError(f"{value!r} is not one path segment")
    return quote(value, safe="")


class _Collector:
    """A telemetry collector as `ops_service_kit.telemetry.Collector` asks for it: synchronous, because the spans are
    posted from a thread of their own."""

    def __init__(self, address: str, timeout_s: float) -> None:
        self._address = address
        # trust_env=False: no proxy variable and no netrc file is read. For an https address the TLS context is the
        # library's default one, which reads SSL_CERT_FILE and SSL_CERT_DIR, so a company CA works as it does for
        # every other client here. A plain http address reads neither. The scheme is compared as the address check
        # reads it, in any case.
        tls: Any = True
        if address.lower().startswith("https:"):
            try:
                tls = httpx.create_ssl_context()
            except OSError:
                # `from None`: the error's text is the path.
                raise StartRefused(
                    "SSL_CERT_FILE or SSL_CERT_DIR: the CA file or folder it names cannot be read, and "
                    "OPS_TELEMETRY_ENDPOINT is an https address"
                ) from None
        self._http = httpx.Client(trust_env=False, verify=tls, follow_redirects=False, timeout=timeout_s)

    def post(self, path: str, body: bytes, content_type: str) -> int:
        # Streamed, and closed once the status is known: the collector's body is never read.
        with self._http.stream(
            "POST", self._address + path, content=body, headers={"content-type": content_type}
        ) as answer:
            return answer.status_code

    def close(self) -> None:
        self._http.close()


def collector_client(settings: Settings) -> _Collector:
    """The client for the collector at `settings.telemetry_endpoint`, each step of a post limited to
    `telemetry_post_timeout_s`; what a service passes as `Service.collector`. ValueError when no address is set, and
    StartRefused when a CA variable names what cannot be read."""
    if settings.telemetry_endpoint is None:
        raise ValueError("OPS_TELEMETRY_ENDPOINT is not set: there is no collector to post to")
    return _Collector(settings.telemetry_endpoint, settings.telemetry_post_timeout_s)


def _none() -> str | None:
    return None


class Arriving:
    """An answer still being sent, read once: ServiceUnreachable when it ends before the length it named."""

    def __init__(self, audience: str, response: httpx.Response) -> None:
        self._audience, self._response = audience, response

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._response.aiter_bytes():
                yield chunk
        except httpx.HTTPError as e:
            raise ServiceUnreachable(f"{self._audience} stopped answering: {type(e).__name__}") from e


@dataclass
class ServiceClient:
    http: httpx.AsyncClient
    signer: Ed25519Signer
    # Who calls (the token's `sub`, service:<name>) and whom (its `aud`).
    service: str
    audience: str
    # The `area:action` scopes the token claims on the callee's routes; the callee caps them (Settings.service_scopes).
    scopes: list[str] = field(default_factory=list[str])
    # The tenant and team the caller acts for, read when each token is minted (a request's or run's).
    tenant: Callable[[], str | None] = _none
    team: Callable[[], str | None] = _none
    timeout: float = 10.0
    # How many more times a read that failed in transport is tried.
    retries: int = 1

    @classmethod
    def for_settings(
        cls,
        settings: Settings,
        http: httpx.AsyncClient | None = None,
        *,
        service: str,
        audience: str,
        scopes: Sequence[str] | None = None,
        tenant: Callable[[], str | None] = _none,
        team: Callable[[], str | None] = _none,
        timeout: float | None = None,
        endpoint: str | None = None,
    ) -> ServiceClient:
        """The client for `audience`, on the Settings endpoint of that name (`endpoint` names another: platform-service
        is called on `platform_internal`). It owns its HTTP client, with the endpoint's timeout and retries.

        A caller that still passes its own `http` keeps that client and its own timeout; the endpoint is not read."""
        signer = service_signer(settings)
        if http is not None:
            return cls(http, signer, service, audience, list(scopes or []), tenant, team, timeout or cls.timeout)
        callee = settings.endpoint(endpoint or audience)
        owned = httpx.AsyncClient(base_url=callee.base, timeout=callee.timeout_s)
        return cls(owned, signer, service, audience, list(scopes or []), tenant, team, callee.timeout_s, callee.retries)

    async def aclose(self) -> None:
        await self.http.aclose()

    def headers(
        self, *, team: str | None = None, tenant: str | None = None, token_header: str = "Authorization"
    ) -> dict[str, str]:
        """The service token header for one call; `team` and `tenant` override the caller's current ones, for a caller
        that names them per call rather than in context. `token_header` carries it beside a person's own credentials
        when the call passes those through (a review opened for a person, vouched for by this service)."""
        token = mint_service_token(
            self.signer,
            service=self.service,
            audience=self.audience,
            tenant_id=tenant if tenant is not None else self.tenant(),
            scopes=self.scopes or None,
            team_id=team if team is not None else self.team(),
        )
        headers = {token_header: f"Bearer {token}"}
        # The request this call is made for, so the callee's log lines join the caller's.
        if (request_id := current_request_id()) is not None:
            headers["X-Request-Id"] = request_id
        return headers

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        team: str | None = None,
        tenant: str | None = None,
        token_header: str = "Authorization",
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> Any:
        """The callee's `data`, or ServiceCallError / ServiceUnreachable."""
        tries = 1 + self.retries if method.upper() == "GET" else 1
        # On the request's line, so a call made while its transaction is open is seen (the statement budget fails it).
        if (timing := current()) is not None:
            timing.add_service_call()
        for attempt in range(tries):
            try:
                r = await self.http.request(
                    method,
                    path,
                    json=json,
                    params=params,
                    headers={**self.headers(team=team, tenant=tenant, token_header=token_header), **(headers or {})},
                    timeout=timeout or self.timeout,
                )
            except httpx.TransportError as e:
                if attempt + 1 < tries:
                    continue
                raise ServiceUnreachable(f"{self.audience} did not answer: {type(e).__name__}") from e
            return _data(self.audience, r)
        raise AssertionError("unreachable")  # pragma: no cover

    async def post_bytes(
        self, path: str, content: bytes, *, params: Mapping[str, str] | None = None, signed: bool = True
    ) -> tuple[int, bytes, str | None]:
        """Bytes to a callee that answers bytes, not the envelope (the converter worker): its status, body and
        Retry-After header (None when absent), since a busy worker names its wait there. Never tried again, as a
        write. ServiceUnreachable when it does not answer. `signed=False` sends no token, for a worker that holds no
        keys and so has nothing to check one with."""
        headers = self.headers() if signed else {}
        try:
            r = await self.http.post(path, params=dict(params or {}), content=content, headers=headers)
        except httpx.TransportError as e:
            raise ServiceUnreachable(f"{self.audience} did not answer: {type(e).__name__}") from e
        return r.status_code, r.content, r.headers.get("Retry-After")

    @asynccontextmanager
    async def streamed(
        self, path: str, json: Any, *, media_type: str, team: str | None = None, tenant: str | None = None
    ) -> AsyncGenerator[Arriving | Any]:
        """A POST whose answer is read as it arrives: its bytes, for as long as this is open, when it is `media_type`,
        else the callee's `data` as `request` gives it. Never tried again. The endpoint's timeout is on each wait: for
        the answer to start, then between two parts of it, never on the whole."""
        sent = self.http.build_request(
            "POST", path, json=json, headers=self.headers(team=team, tenant=tenant), timeout=self.timeout
        )
        try:
            r = await self.http.send(sent, stream=True)
        except httpx.TransportError as e:
            raise ServiceUnreachable(f"{self.audience} did not answer: {type(e).__name__}") from e
        try:
            if r.headers.get("content-type", "").split(";")[0] == media_type:
                yield Arriving(self.audience, r)
                return
            try:
                await r.aread()
            except httpx.TransportError as e:
                raise ServiceUnreachable(f"{self.audience} did not answer: {type(e).__name__}") from e
            yield _data(self.audience, r)
        finally:
            await r.aclose()

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return await self.request("POST", path, json=json, **kw)

    async def delete(self, path: str, **kw: Any) -> Any:
        return await self.request("DELETE", path, **kw)

    async def pages(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, JsonValue] | None = None,
        cursor_field: str = "cursor",
        next_field: str = "nextLink",
        items_field: str = "items",
        **kw: Any,
    ) -> AsyncIterator[Json]:
        """Each page of a cursor list, the first without a cursor, then each `next_field` until a page has none."""
        cursor: str | None = None
        while True:
            payload = {**(body or {}), **({cursor_field: cursor} if cursor else {})}
            # Not narrowed: a page of another shape fails at `page.get` after it is yielded, as callers expect.
            page: Json = await self.request(method, path, json=payload, **kw)
            yield page
            following = page.get(next_field)
            if not following or not page.get(items_field, True):
                return
            cursor = str(following)


async def own_request_answer(platform: ServiceClient, *, tenant: str, team: str, email: str) -> Json | None:
    """platform-service's access check (POST /v1/access/check, the caller's `access:view` token for `tenant` and the
    deciding `team`) for the person with `email` deciding a request they asked for, read now rather than from a token
    minted earlier. The answer as sent (`allowed`, `refusedBy`), so each caller reads it its own way; None when the
    check could not be made, which every caller treats as not their own to decide."""
    body = {"email": email, "area": "reviews", "action": "decide", "requestedBy": email}
    try:
        return json_object(await platform.post("/v1/access/check", body, tenant=tenant, team=team))
    except (ServiceCallError, ServiceUnreachable):
        return None


async def may_now(
    platform: ServiceClient | None,
    *,
    tenant: str,
    team: str,
    email: str,
    area: str,
    action: str,
    timeout: float,  # noqa: ASYNC109
) -> bool | None:
    """Whether the person with `email` may take `area.action` in `team` of `tenant` at this moment, by
    platform-service's access check; None when that is not known: no `platform`, a token that cannot be made, no answer
    within `timeout` seconds in all, or any answer but a yes or a no. A 404 is not known either, since a person nobody
    knows and a route an older release lacks answer the same. Asked once: the caller decides whether to ask again.

    `platform` is a client for this question alone, whose only scope is `access:view`: platform-service refuses every
    call whose token claims a scope it does not allow, so a client with other uses must not claim it."""
    if platform is None:
        return None
    body = {"email": email, "area": area, "action": action}
    try:
        # The client's own limit holds for each step of a call, this one for the whole of it.
        async with asyncio.timeout(timeout):
            answer = json_object(
                await platform.post("/v1/access/check", body, tenant=tenant, team=team, timeout=timeout)
            )
    except Exception as e:  # whatever went wrong, nobody answered: reading it as a yes or a no would be a guess
        log.warning("right_not_known", area=area, action=action, error=type(e).__name__)
        return None
    allowed = answer.get("allowed")
    return allowed if isinstance(allowed, bool) else None


def _data(audience: str, r: httpx.Response) -> Any:
    try:
        body: Any = r.json() if r.content else None
    except ValueError:
        # A success whose body is not JSON (a proxy's page) is not an empty answer: a caller reading "no value" as
        # its default would act on a page it never got.
        if r.is_success:
            raise ServiceCallError(
                r.status_code, f"{audience} answered {r.status_code} with a body that is not JSON", code="bad_response"
            ) from None
        body = None
    envelope = json_object(body)
    if r.is_success:
        return envelope.get("data", body)
    # Not narrowed: an `error` of another shape fails here as an AttributeError, which callers that catch ValueError
    # around a call (an unknown tool's policy, a file not ready) must not take for an answer.
    error = cast(Json, envelope.get("error") or {})
    raise ServiceCallError(
        r.status_code,
        # An error that is not the envelope (a proxy's page) keeps the start of its body, so the reason survives.
        str(error.get("message") or f"{audience} answered {r.status_code}: {r.text[:200]}".rstrip(": ")),
        code=str(error["code"]) if error.get("code") else None,
        details=json_object(error.get("details")) if isinstance(error.get("details"), dict) else None,
    )
