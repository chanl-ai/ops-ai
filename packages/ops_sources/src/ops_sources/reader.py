# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""tools-service, as a service that reads sources calls it: the sources a team can make, the hosts a source's values
would reach, and one gateway call. The caller holds no token and loads no plugin code: tools-service signs each call
with the team's sign-in and sends it through the egress policy, and every page and fetch is in its call log."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx

from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import ITEM_STREAM, Json, JsonValue
from ops_service_kit.ids import new_id
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object

from .contract import Answer, BrokeOff, broke_off

log = get_logger(__name__)


class ToolReader:
    """tools-service, as this service calls it: the sources a team can create, and one gateway call. `key_prefix`
    names the calling service in each call's idempotency key."""

    def __init__(self, tools: ServiceClient, *, key_prefix: str) -> None:
        self.tools = tools
        self.key_prefix = key_prefix

    async def declared(self, tenant_id: str, team_id: str) -> list[dict[str, JsonValue]]:
        return list(await self.tools.get("/v1/knowledge-sources", tenant=tenant_id, team=team_id) or [])

    async def declared_off(
        self, tenant_id: str, team_id: str, credentials: dict[str, str]
    ) -> list[dict[str, JsonValue]]:
        """The sources of the team's apps that are off, each with its appState: listed to be offered, never read.
        Asked as the person (`credentials`), since this service may not read app states; a person who may not
        either is shown none. They are an extra beside the sources a team can read, so a tools-service that refuses,
        fails or does not answer here costs these rows alone."""
        try:
            found = await self.tools.get(
                "/v1/knowledge-sources/off",
                tenant=tenant_id,
                team=team_id,
                headers=credentials,
                token_header="X-Service-Authorization",
            )
        except (ServiceCallError, ServiceUnreachable) as e:
            if getattr(e, "status", None) != 403:
                log.warning("source_kinds_off_unread", team_id=team_id, error=str(e))
            return []
        return list(found or [])

    async def source_hosts(
        self,
        tenant_id: str,
        team_id: str,
        cfg: dict[str, JsonValue],
        *,
        credentials: dict[str, str] | None = None,
    ) -> list[dict[str, JsonValue]]:
        """Each host the source's values would have its sync reach, decided by the account's egress rule as any new
        outside address is (tools-service `/v1/knowledge-sources/hosts`): asked as the person adding or changing the
        source (`credentials`), it lists the host where they may, asks the Security team, or is refused; asked as
        this service, it only reads whether each host passes now."""
        body: dict[str, JsonValue] = {
            "plugin": cfg.get("plugin"),
            "source": cfg.get("source"),
            "values": cfg.get("values") or {},
        }
        # The person's own credentials decide when given; this service's token rides beside them.
        answer = await self.tools.post(
            "/v1/knowledge-sources/hosts",
            json=body,
            tenant=tenant_id,
            team=team_id,
            headers=credentials or None,
            token_header="X-Service-Authorization" if credentials else "Authorization",
        )
        return list(answer or [])

    async def call(
        self, tenant_id: str, team_id: str, tool: str | None, args: dict[str, JsonValue], *, act: str
    ) -> Answer:
        try:
            data = await self.tools.post("/v1/calls", json=self._asked(tool, args, act), tenant=tenant_id, team=team_id)
        except (ServiceCallError, ServiceUnreachable) as e:
            return _refused(e)
        return _answer(data)

    @asynccontextmanager
    async def opened(
        self, tenant_id: str, team_id: str, tool: str | None, args: dict[str, JsonValue], *, act: str
    ) -> AsyncGenerator[Answer]:
        """One fetch whose file is read as it arrives, for as long as this is open: the answer's `body` holds the bytes
        its output's `size` names. An answer with no body carries the item as `call` does, or the failure."""
        call = self.tools.streamed(
            "/v1/calls/stream",
            self._asked(tool, args, act),
            media_type=ITEM_STREAM,
            tenant=tenant_id,
            team=team_id,
        )
        async with AsyncExitStack() as closing:
            try:
                got = await closing.enter_async_context(call)
            except (ServiceCallError, ServiceUnreachable) as e:
                answer = _refused(e)
            else:
                if isinstance(got, httpx.Response):
                    body = _parts(got)
                    try:
                        answer = _answer(json.loads(await anext(body)), body)
                    except BrokeOff as e:
                        answer = broke_off(e)
                else:
                    answer = _answer(got)
            yield answer

    def _asked(self, tool: str | None, args: dict[str, JsonValue], act: str) -> Json:
        return {
            "tool": tool,
            "input": args,
            "key": new_id(self.key_prefix),
            # A read acts on the source as it is: a live run (tools-service takes test or live).
            "runContext": {"act": act, "environment": "live"},
        }


def _refused(e: ServiceCallError | ServiceUnreachable) -> Answer:
    if isinstance(e, ServiceUnreachable):
        return Answer(False, code="UPSTREAM_UNREACHABLE", message=str(e))
    return Answer(False, code=str(e.code or "refused"), message=e.message)


def _answer(data: JsonValue, body: AsyncIterator[bytes] | None = None) -> Answer:
    """What a call answered, with the file that follows it as `body`. An item that says its file is streamed when none
    follows is a failed fetch, never an empty file."""
    answer = json_object(data)
    if answer.get("ok"):
        if body is None and json_object(answer.get("output")).get("encoding") == "stream":
            return broke_off(BrokeOff("The app's answer named a file and its bytes did not follow."))
        return Answer(True, answer.get("output"), body=body)
    error = json_object(json_object(answer.get("output")).get("error"))
    wait = error.get("retryAfterS")
    return Answer(
        False,
        code=str(error.get("code") or "TOOL_FAILED"),
        message=str(error.get("message") or ""),
        retry_after_s=float(wait) if isinstance(wait, int | float) and not isinstance(wait, bool) else None,
    )


async def _parts(r: httpx.Response) -> AsyncGenerator[bytes]:
    """An ITEM_STREAM answer: its line of JSON first, then the file's bytes. BrokeOff when it ends before its last byte,
    which its Content-Length names."""
    line, rest, begun = b"", b"", False
    try:
        async for chunk in r.aiter_bytes():
            if begun:
                yield chunk
                continue
            line += chunk
            if b"\n" in line:
                line, _, rest = line.partition(b"\n")
                begun = True
                yield line
                if rest:
                    yield rest
    except httpx.HTTPError as e:
        raise BrokeOff(f"The file stopped arriving before its last byte: {type(e).__name__}.") from e
    if not begun:
        raise BrokeOff("The answer ended before the file began.")
