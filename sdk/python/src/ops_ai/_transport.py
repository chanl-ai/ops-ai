"""The one place a call goes out: the base URL per service, the key and team headers, the `{success, data}` envelope,
typed errors and retries. The generated operations and the resource modules call through it; nothing else sends."""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from concurrent.futures import Future, wait
from contextlib import nullcontext
from typing import Any, TypedDict
from urllib.parse import quote

import httpx

from ._config import Config, Session, refuse_login_in
from ._saved_file import async_file_lock, file_lock
from .errors import ServerError, error_for

# Every service is reached through one origin under its own prefix (deploy/fly/Caddyfile); a local stack without the
# proxy is reached by port through Config.services.
PREFIX = {s: f"/api/{s}" for s in ("platform", "agents", "tools", "kb", "files", "documents", "models")}
RETRY_STATUS = (429, 500, 502, 503, 504)
IDEMPOTENCY = "Idempotency-Key"
# A saved session's refresh is sent while its file is locked, so the whole of it must end before the lock counts as
# stale (_saved_file.LOCK_STALE_S).
REFRESH_TIMEOUT_S = 20.0
# What a renewal answers. ADOPTED is a pair another caller renewed, which may itself have lapsed since, so a call
# refused with it may renew once more.
SIGNED_OUT, RENEWED, ADOPTED = 0, 2, 1


class Operation(TypedDict):
    method: str
    path: str
    pathParams: list[str]
    query: list[str]
    headers: list[str]
    body: str | None
    stream: bool


def _url(config: Config, service: str, op: Operation, path: Mapping[str, Any]) -> str:
    refuse_login_in(config.base_url, config.services.get(service))  # both can be changed after the client is made
    base = config.services.get(service) or f"{config.base_url.rstrip('/')}{PREFIX[service]}"
    route = op["path"]
    for name in op["pathParams"]:
        value = path.get(name)
        if value is None:
            raise ValueError(f"{name} is required")
        route = route.replace("{" + name + "}", quote(str(value), safe=""))
    return f"{base.rstrip('/')}{route}"


def _refresh_url(config: Config) -> str:
    refuse_login_in(config.base_url, config.services.get("platform"))
    base = config.services.get("platform") or f"{config.base_url.rstrip('/')}{PREFIX['platform']}"
    return f"{base.rstrip('/')}/v1/auth/refresh"


def _bearer(config: Config) -> str | None:
    token = config.session.access_token if config.session else config.access_token
    return f"Bearer {token}" if token else None


def _take_saved(s: Session) -> int | None:
    """Under the saved file's lock, before spending the refresh token: ADOPTED when another program has saved a new
    pair, which this session takes; SIGNED_OUT when the profile no longer holds this sign-in; None to refresh."""
    if s.saved is None:
        return None
    pair = s.saved.read()
    if pair is None:
        return SIGNED_OUT
    if pair == s.saved.seen:
        s.saved.check_can_keep()
        return None
    s.saved.seen = pair
    s.access_token, s.refresh_token = pair
    return ADOPTED


def _renewed(config: Config, response: httpx.Response) -> bool:
    """Stores the tokens a refresh answered; False when the session is over (the refresh was refused)."""
    if response.status_code != 200 or config.session is None:
        return False
    data = response.json()["data"]
    config.session.access_token, config.session.refresh_token = str(data["token"]), str(data["refreshToken"])
    if config.session.on_renew is not None:
        config.session.on_renew(config.session.access_token, config.session.refresh_token)
    return True


def _too_slow() -> httpx.ReadTimeout:
    return httpx.ReadTimeout(f"The sign-in was not renewed within {REFRESH_TIMEOUT_S:.0f} seconds.")


def _within(seconds: float, send: Callable[[], httpx.Response]) -> httpx.Response:
    """`send` with one limit on the whole of it: httpx limits each connect, write and read on its own, so an answer that
    trickles in would outlast the lock. A request given up on ends by those limits, and nothing reads its answer."""
    answer: Future[httpx.Response] = Future()

    def run() -> None:
        try:
            answer.set_result(send())
        except BaseException as exc:
            answer.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    if not wait([answer], timeout=seconds).done:
        raise _too_slow()
    return answer.result()


def _headers(config: Config, extra: Mapping[str, Any]) -> dict[str, str]:
    h = {"Accept": "application/json", "User-Agent": "ops-ai-python"}
    if bearer := _bearer(config):
        h["Authorization"] = bearer
    elif config.api_key:
        h["X-Api-Key"] = config.api_key
    if config.team:
        h["X-Team-Id"] = config.team
    h.update({k: str(v) for k, v in extra.items() if v is not None})
    return h


def _retryable(op: Operation, headers: Mapping[str, str]) -> bool:
    """Reads, and writes whose route takes an idempotency key and got one: a retried write without one could run
    twice."""
    return op["method"] == "GET" or (IDEMPOTENCY in op["headers"] and bool(headers.get(IDEMPOTENCY)))


def _result(response: httpx.Response, *, whole: bool = False) -> Any:
    """The answer's `data`, or the error it holds raised. `whole` keeps the envelope, for a reply with fields beside
    `data`."""
    request_id = response.headers.get("x-request-id")
    # A file (an audit export, a batch's CSV) comes back as its text, as sent: one JSON line would otherwise
    # parse into an object and a CSV into None. Only these types: other non-JSON answers keep their old reading.
    media = response.headers.get("content-type", "")
    if response.is_success and media.startswith(("text/csv", "application/x-ndjson")):
        return response.text
    # A PDF or an Office file comes back as its bytes; read as JSON it would be nothing.
    if response.is_success and media.startswith(("application/pdf", "application/vnd.openxmlformats-officedocument.")):
        return response.content
    try:
        payload = response.json() if response.content else None
    except json.JSONDecodeError:
        payload = None
    if response.is_error or (isinstance(payload, dict) and payload.get("success") is False):
        err = (payload or {}).get("error") if isinstance(payload, dict) else None
        raise error_for(response.status_code, err or {}, request_id, response.text[:500])
    if isinstance(payload, dict) and "success" in payload and "data" in payload:
        return payload if whole else payload["data"]
    return payload


def _backoff(attempt: int) -> float:
    return min(8.0, 0.5 * 2**attempt) * (0.5 + random.random() / 2)


def _request(  # noqa: PLR0917 - the generated operations pass these in order
    config: Config,
    service: str,
    op: Operation,
    path: Mapping[str, Any],
    query: Mapping[str, Any],
    headers: Mapping[str, Any],
    body: Any,
) -> dict[str, Any]:
    params = {k: v for k, v in query.items() if v is not None}
    req: dict[str, Any] = {
        "method": op["method"],
        "url": _url(config, service, op, path),
        "params": params,
        "headers": _headers(config, headers),
    }
    if body is not None:
        req["json"] = body
    return req


class _Events:
    """Server-sent events as `{event, id, data}`, fed one line at a time; `data` is parsed as JSON when it is JSON."""

    def __init__(self) -> None:
        self.event: dict[str, Any] = {}
        self.raw: list[str] = []

    def feed(self, line: str) -> dict[str, Any] | None:
        if line.startswith(":"):
            return None
        if line:
            key, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if key == "data":
                self.raw.append(value)
            elif key in ("event", "id"):
                self.event[key] = value
            return None
        return self.flush()

    def flush(self) -> dict[str, Any] | None:
        if not self.raw:
            self.event = {}
            return None
        text = "\n".join(self.raw)
        try:
            data: Any = json.loads(text)
        except json.JSONDecodeError:
            data = text
        out = {**self.event, "data": data}
        self.event, self.raw = {}, []
        return out


class Transport:
    def __init__(self, config: Config, client: httpx.Client | None = None) -> None:
        self.config = config
        # A client the caller passed stays theirs to close.
        self._owns = client is None
        self.http = client or httpx.Client(timeout=config.timeout)

    def _renew(self, sent: dict[str, str]) -> int:
        """After a 401 under a session: a new token from its refresh token. A call that went out before another renewed
        it, in this program or another sharing the saved sign-in, retries with the newer token instead of spending the
        refresh token again."""
        s = self.config.session
        if s is None:
            return SIGNED_OUT
        with s.lock:
            if sent.get("Authorization") != _bearer(self.config):
                how = ADOPTED if s.saved else RENEWED
            else:
                with file_lock(s.saved.path) if s.saved else nullcontext() as held:
                    if s.saved and held:
                        s.saved.holds = held
                    how = _take_saved(s)
                    if how is None:
                        how = RENEWED if _renewed(self.config, self._send_refresh(s)) else SIGNED_OUT
        if how:
            sent["Authorization"] = _bearer(self.config) or ""
        return how

    def _send_refresh(self, s: Session) -> httpx.Response:
        def send() -> httpx.Response:
            return self.http.post(
                _refresh_url(self.config),
                json={"refreshToken": s.refresh_token},
                headers={"Accept": "application/json"},
                timeout=REFRESH_TIMEOUT_S if s.saved else httpx.USE_CLIENT_DEFAULT,
            )

        return _within(REFRESH_TIMEOUT_S, send) if s.saved else send()

    def refresh_held(self) -> int:
        """Renews a saved session once, for a caller that already holds its file's lock (`opsai logout`): the status the
        refresh answered, the new pair kept when it is 200."""
        s = self.config.session
        if s is None or s.saved is None:
            raise ValueError("No saved sign-in to renew.")
        s.saved.check_can_keep()
        answer = self._send_refresh(s)
        _renewed(self.config, answer)
        return answer.status_code

    def call(  # noqa: PLR0917 - the generated operations pass these in order
        self,
        service: str,
        op: Operation,
        path: Mapping[str, Any],
        query: Mapping[str, Any],
        headers: Mapping[str, Any],
        body: Any,
        *,
        whole: bool = False,
    ) -> Any:
        if op["stream"]:
            return self.stream(service, op, path, query, headers, body)
        req = _request(self.config, service, op, path, query, headers, body)
        attempts = self.config.max_retries + 1 if _retryable(op, req["headers"]) else 1
        attempt, renewed = 0, 0
        while True:
            try:
                response = self.http.request(**req)
            except httpx.TransportError:
                attempt += 1
                if attempt == attempts:
                    raise
                time.sleep(_backoff(attempt - 1))
                continue
            if response.status_code == 401 and renewed < RENEWED and (how := self._renew(req["headers"])):
                renewed += how
                continue
            if response.status_code in RETRY_STATUS and attempt + 1 < attempts:
                time.sleep(_backoff(attempt))
                attempt += 1
                continue
            return _result(response, whole=whole)

    def stream(  # noqa: PLR0917 - matches call(); the generated stream routes pass these in order
        self,
        service: str,
        op: Operation,
        path: Mapping[str, Any],
        query: Mapping[str, Any],
        headers: Mapping[str, Any],
        body: Any = None,
    ) -> Iterator[dict[str, Any]]:
        req = _request(self.config, service, op, path, query, headers, body)
        req["headers"]["Accept"] = "text/event-stream"
        renewed = 0
        while True:
            with self.http.stream(**req, timeout=httpx.Timeout(self.config.timeout, read=None)) as response:
                if response.status_code == 401 and renewed < RENEWED and (how := self._renew(req["headers"])):
                    renewed += how
                    continue
                yield from self._events(response)
                return

    def _events(self, response: httpx.Response) -> Iterator[dict[str, Any]]:
        if response.is_error:
            response.read()
            _result(response)
        parser = _Events()
        for line in response.iter_lines():
            if (event := parser.feed(line)) is not None:
                yield event
        if (event := parser.flush()) is not None:
            yield event

    def close(self) -> None:
        if self._owns:
            self.http.close()


class AsyncTransport:
    def __init__(self, config: Config, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        # A client the caller passed stays theirs to close.
        self._owns = client is None
        self.http = client or httpx.AsyncClient(timeout=config.timeout)

    async def _renew(self, sent: dict[str, str]) -> int:
        """`Transport._renew`, awaited."""
        s = self.config.session
        if s is None:
            return SIGNED_OUT
        async with s.async_lock:
            if sent.get("Authorization") != _bearer(self.config):
                how = ADOPTED if s.saved else RENEWED
            else:
                async with async_file_lock(s.saved.path) if s.saved else nullcontext() as held:
                    if s.saved and held:
                        s.saved.holds = held
                    how = _take_saved(s)
                    if how is None:
                        how = RENEWED if _renewed(self.config, await self._send_refresh(s)) else SIGNED_OUT
        if how:
            sent["Authorization"] = _bearer(self.config) or ""
        return how

    async def _send_refresh(self, s: Session) -> httpx.Response:
        try:
            async with asyncio.timeout(REFRESH_TIMEOUT_S if s.saved else None):
                return await self.http.post(
                    _refresh_url(self.config),
                    json={"refreshToken": s.refresh_token},
                    headers={"Accept": "application/json"},
                    timeout=REFRESH_TIMEOUT_S if s.saved else httpx.USE_CLIENT_DEFAULT,
                )
        except TimeoutError:
            raise _too_slow() from None

    async def call(  # noqa: PLR0917 - the generated operations pass these in order
        self,
        service: str,
        op: Operation,
        path: Mapping[str, Any],
        query: Mapping[str, Any],
        headers: Mapping[str, Any],
        body: Any,
        *,
        whole: bool = False,
    ) -> Any:
        if op["stream"]:
            return self.stream(service, op, path, query, headers, body)
        req = _request(self.config, service, op, path, query, headers, body)
        attempts = self.config.max_retries + 1 if _retryable(op, req["headers"]) else 1
        attempt, renewed = 0, 0
        while True:
            try:
                response = await self.http.request(**req)
            except httpx.TransportError:
                attempt += 1
                if attempt == attempts:
                    raise
                await asyncio.sleep(_backoff(attempt - 1))
                continue
            if response.status_code == 401 and renewed < RENEWED and (how := await self._renew(req["headers"])):
                renewed += how
                continue
            if response.status_code in RETRY_STATUS and attempt + 1 < attempts:
                await asyncio.sleep(_backoff(attempt))
                attempt += 1
                continue
            return _result(response, whole=whole)

    async def stream(  # noqa: PLR0917 - matches call(); the generated stream routes pass these in order
        self,
        service: str,
        op: Operation,
        path: Mapping[str, Any],
        query: Mapping[str, Any],
        headers: Mapping[str, Any],
        body: Any = None,
    ) -> AsyncIterator[dict[str, Any]]:
        req = _request(self.config, service, op, path, query, headers, body)
        req["headers"]["Accept"] = "text/event-stream"
        async with self.http.stream(**req, timeout=httpx.Timeout(self.config.timeout, read=None)) as response:
            if response.is_error:
                await response.aread()
                _result(response)
            parser = _Events()
            async for line in response.aiter_lines():
                if (event := parser.feed(line)) is not None:
                    yield event
            if (event := parser.flush()) is not None:
                yield event

    async def close(self) -> None:
        if self._owns:
            await self.http.aclose()


def page_items(data: Any) -> tuple[list[Any], dict[str, Any] | None]:
    """A list response's items and how to ask for the next page, for both shapes the API uses: `pagination` with
    `hasNext` (page and pageSize), or `nextCursor` (cursor and limit). A bare list is one page."""
    if isinstance(data, list):
        return data, None
    if not isinstance(data, dict):
        return [], None
    items = data.get("items")
    if items is None:
        items = data.get("data") if isinstance(data.get("data"), list) else []
    pagination = data.get("pagination")
    if isinstance(pagination, dict) and pagination.get("hasNext"):
        return items, {"page": int(pagination.get("page", 1)) + 1}
    if data.get("nextCursor"):
        return items, {"cursor": data["nextCursor"]}
    return items, None


# The install's largest page size; a larger one is answered at this size.
PAGE_MAX = 50


def _asked(query: dict[str, Any]) -> dict[str, Any]:
    """The query with a page size: 50 when none, and never above the maximum (a larger one is answered at 50 anyway)."""
    return {**query, "page_size": min(int(query.get("page_size") or PAGE_MAX), PAGE_MAX)}


def _advance(asked: dict[str, Any], more: dict[str, Any], items: list[Any], nxt: dict[str, Any] | None) -> None:
    """Refuses a next page that would repeat the request just made, or that follows a page with no rows: a server that
    does either would otherwise keep the caller looping forever."""
    if nxt is not None and (nxt == more or not items):
        raise ServerError(502, "paging_loop", f"the server repeated or emptied a page while claiming more: {nxt}")


def iter_rows(call: Any, **asked: Any) -> Iterator[Any]:
    """The rows of a list operation page after page, with the query exactly as given plus each page's own cursor."""
    more: dict[str, Any] | None = {}
    while more is not None:
        items, nxt = page_items(call(**{**asked, **more}))
        _advance(asked, more, items, nxt)
        yield from items
        more = nxt


async def iter_rows_async(call: Any, **asked: Any) -> AsyncIterator[Any]:
    more: dict[str, Any] | None = {}
    while more is not None:
        items, nxt = page_items(await call(**{**asked, **more}))
        _advance(asked, more, items, nxt)
        for item in items:
            yield item
        more = nxt


def iter_pages(call: Any, **query: Any) -> Iterator[Any]:
    """The rows of a list operation one by one, asking for the next page only when the last one is used up."""
    return iter_rows(call, **_asked(query))


def iter_pages_async(call: Any, **query: Any) -> AsyncIterator[Any]:
    return iter_rows_async(call, **_asked(query))


def every_page(call: Any, **query: Any) -> list[Any]:
    """Every row of a list operation, following `pagination.hasNext` page after page (never the first page only)."""
    return list(iter_pages(call, **query))


async def every_page_async(call: Any, **query: Any) -> list[Any]:
    return [row async for row in iter_pages_async(call, **query)]
