"""Runs a plugin's Python tool in this process, after the gateway has decided the call.

The function gets a Context: the team's merged settings, an HTTP client and a deadline. The client is the only way out:
it sends to the module's egress hosts (rendered from the team's settings) and nowhere else, through the tenant's egress
policy, with the credential the call's sign-in setting picks, and the function never sees the token. A knowledge
listing's next-page address is sealed to the tenant, the connection and the tool before it leaves, and a cursor comes
back only if it opens for the same three, so a caller cannot choose a host the token is sent to.

A data tool that pages, builds a query or has inputs to check runs here too: each value is checked against its
manifest input and written into the query by its format (ops_plugin_sdk.formats), so a model's value cannot change the
query; then the http executor sends it. An agent's call gets one page and a sealed `next_cursor` for the next; a page
address the system answered is followed only as a GET to one of the module's hosts, carrying the connection's sign-in
and nothing of the first call."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import httpx

from ops_agent_kernel.ports import ToolOutcome
from ops_identity import ActingForPerson
from ops_plugin_sdk import (
    BadInput,
    Context,
    NeedsReconnect,
    Plugin,
    PluginError,
    RateLimited,
    Refused,
    Response,
    TooLarge,
)
from ops_plugin_sdk import EgressDenied as PluginEgressDenied
from ops_plugin_sdk import paging as paged
from ops_plugin_sdk.answers import answer_error
from ops_plugin_sdk.errors import retry_after_s
from ops_plugin_sdk.formats import InputRefused
from ops_plugin_sdk.knowledge import STREAM, source_of
from ops_plugin_sdk.knowledge import source_hosts as knowledge_source_hosts
from ops_plugin_sdk.manifest import Tool
from ops_service_kit.http import Json

from ..auth import AuthFailed, Prepared
from ..egress import EgressDenied, for_tenant
from ..executor import Trial, scrubbed_values
from ..graph_mailbox import CursorRefused, CursorSeal
from ..secrets import scrub
from ..store.modules import Module, Operation
from .carrier import Carrier

if TYPE_CHECKING:
    from ..executor import HttpExecutor
    from .host import PluginHost

OURS, UPSTREAM = "ours", "upstream"
DEADLINE_S = 30.0
# The most one plugin request's answer may hold: read as it streams in and refused past this, so a huge or endless
# answer never fills the gateway's memory. 25 MB holds any page, document or listing a source fetches.
MAX_RESPONSE_BYTES = 25 * 1024 * 1024


def _failure(
    code: str, message: str, status: int | None = None, side: str | None = None, *, retry_after_s: float | None = None
) -> ToolOutcome:
    error: Json = {"code": code, "message": message}
    if retry_after_s is not None:
        # The wait the system named at its rate limit, so a reader waits that long and no longer.
        error["retryAfterS"] = retry_after_s
    if status is not None:
        error["status"] = status
    if side is not None:
        error["side"] = side
    return ToolOutcome(False, {"error": error})


def may_be_refusal(r: httpx.Response) -> bool:
    """Whether a download's 200 is small enough to be the system's refusal rather than the file, so it is read here and
    judged by the plugin's error_when before any of it is passed on. An answer that names no length of its own is
    one only when it says it is JSON, the one form the rule reads: a file is not held whole to find out."""
    named = r.headers.get("content-length", "")
    if named.isdigit() and "content-encoding" not in r.headers:
        return int(named) <= MAX_RESPONSE_BYTES
    kind = r.headers.get("content-type", "").partition(";")[0].strip().lower()
    return kind == "application/json" or kind.endswith("+json")


async def capped_body(r: httpx.Response, cap: int) -> bytes:
    """The answer's body, read as it streams in; TooLarge as soon as it passes `cap` bytes, whatever its
    Content-Length said."""
    declared = r.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > cap:
        raise TooLarge(f"{r.url.host} answered {int(declared):,} bytes; at most {cap:,} are read.")
    got = bytearray()
    async for chunk in r.aiter_bytes():
        got += chunk
        if len(got) > cap:
            raise TooLarge(f"{r.url.host} answered more than {cap:,} bytes; at most {cap:,} are read.")
    return bytes(got)


class PluginExecutor:
    def __init__(self, host: PluginHost, http: HttpExecutor, cursor_key: bytes) -> None:
        self.host = host
        self.http = http
        self.cursor_key = cursor_key

    def _seal(self, module: Module, tool: str) -> CursorSeal:
        return CursorSeal(self.cursor_key, str(module["tenant_id"]), str(module.get("connection_id") or ""), tool)

    async def run(
        self,
        module: Module,
        op: Operation,
        args: Json,
        *,
        actor: str,
        environment: str,
        acting_for: ActingForPerson | None,
        trial: Trial | None = None,
        source_hosts: bool = False,
        carrier: Carrier | None = None,
    ) -> ToolOutcome:
        """`trial` is a tool page's Real run: a data tool's request as sent is kept on it for the page to show. With
        `source_hosts` (a knowledge source's sync), a source tool's call may also ask for the hosts of the addresses its
        `source` input names under the source's `egress_from`, each still subject to the account's egress list and
        new-hosts policy. With `carrier` the call is a source's fetch whose file the caller passes on as it arrives: the
        file's download is left open on it, and the output holds the item's other fields."""
        plugin = self.host.by_module(module)
        if plugin is None:
            return _failure("PLUGIN_DISABLED", f"{module['display_name']} is not installed on this service.")
        name = str(op["name"]).removeprefix(f"{plugin.manifest.short}_")
        source = source_of(plugin.manifest, name) if source_hosts else None
        values = args.get("source")
        sites: list[str] = []
        if source is not None and isinstance(values, dict):
            sites = knowledge_source_hosts(source, cast(Json, values))
        # The team's version of the tool, so a query or paged tool runs as the team's version declared it.
        tool = self.host.tool_for(module, plugin, name)
        if carrier is not None and (tool is None or tool.knowledge != "get_item"):
            return _failure("NOT_A_SOURCE_FETCH", f"{op['name']} fetches no file of a source.", 422, OURS)
        if tool is not None and tool.request is not None:
            return await self._data(
                tool, module, op, args, actor=actor, environment=environment, acting_for=acting_for, trial=trial
            )
        if tool is None or tool.function is None:
            # Refused before anything is sent: a Redrive may send the write again.
            return _failure("PLUGIN_FAILED", f"{op['name']} has no Python function in {plugin.manifest.id}.", side=OURS)
        try:
            prepared = await self.http._signed_in(module, op, environment, actor, acting_for=acting_for)  # pyright: ignore[reportPrivateUsage]
        except AuthFailed as e:
            return ToolOutcome(False, {"error": {"code": e.code, "message": str(e), "side": OURS}})
        # A Python tool sees what the system answers, and a system may repeat the request's sign-in back; nothing it
        # returns or raises may carry the connection's credential, as the http executor's answers never do.
        used = scrubbed_values({f"connection:{n}": v for n, v in enumerate(prepared.values if prepared else [])})
        outcome = await self._python(
            plugin, tool, module=module, op=op, args=args, prepared=prepared, sites=sites, carrier=carrier
        )
        return replace(outcome, output=scrub(outcome.output, used))

    async def _python(
        self,
        plugin: Plugin,
        tool: Tool,
        *,
        module: Module,
        op: Operation,
        args: Json,
        prepared: Prepared | None,
        sites: Sequence[str] = (),
        carrier: Carrier | None = None,
    ) -> ToolOutcome:
        """One Python tool's call through the SDK's context, its requests sent signed in as `prepared`. `sites` (a
        source sync's own addresses) the tool may ask for beside the plugin's hosts, but unlike those they are not
        exempt from the account's list: each passes only once listed, or under the account's any_public policy."""
        name = tool.name
        allowed = list(module.get("egress_hosts") or [])
        reachable = {*allowed, *sites}
        plugin_headers = {h["key"]: h["value"] for h in cast(list[dict[str, str]], op.get("headers") or [])}
        rule = op.get("error_when")
        loop = asyncio.get_running_loop()
        policy = self.http.policy
        client = self.http.client
        tenant = str(module["tenant_id"])

        async def request(
            method: str,
            url: str,
            params: Mapping[str, Any] | None,
            body: Any,
            asked: Mapping[str, str] | None,
            *,
            keep: Carrier | None = None,
        ) -> Response:
            if policy is None:
                raise PluginEgressDenied("This gateway has no egress policy, so it calls no external system.")
            try:
                await policy.check_url(tenant, url, allowed)
            except EgressDenied as e:
                raise PluginEgressDenied(str(e)) from e
            # The request's own (conditional and accept headers only, the SDK's check), then the plugin's, then the
            # connection's, which win over a name they share.
            headers = {**dict(asked or {}), **plugin_headers, **(dict(prepared.headers) if prepared else {})}
            query = {**(dict(params or {})), **(dict(prepared.params) if prepared else {})}
            asked_for = client.build_request(
                method,
                url,
                params=query or None,
                json=body,
                headers=headers,
                timeout=DEADLINE_S,
                extensions=for_tenant(tenant, prepared.certificate if prepared else None, allowed),
            )
            if prepared is not None and prepared.signer is not None:
                # Signed last, over the request exactly as it leaves: a header or query added after would void it.
                asked_for.headers.update(
                    prepared.signer(asked_for.method, str(asked_for.url), dict(asked_for.headers), asked_for.content)
                )
            r = await client.send(asked_for, stream=True)
            try:
                if r.status_code == 401:
                    raise NeedsReconnect(f"{urlsplit(url).hostname} refused the connection's sign-in.")
                if r.status_code == 429:
                    raise RateLimited(
                        f"{urlsplit(url).hostname} answered 429: its rate limit was reached.", retry_after_s(r.headers)
                    )
                if keep is not None and r.status_code == 200 and not (rule and may_be_refusal(r)):
                    await keep.hold(r)
                    return Response(r.status_code, "", dict(r.headers), unread=True)
                # A HEAD names the length of a file it does not send.
                content = b"" if method == "HEAD" else await capped_body(r, MAX_RESPONSE_BYTES)
            finally:
                if keep is None or keep.held is not r:
                    await r.aclose()
            text = content.decode(r.encoding or "utf-8", errors="replace")
            if rule is not None and r.status_code < 400:
                # Parsed only for a plugin that declares error_when, so a page or file it fetches costs nothing more.
                try:
                    refused = answer_error(json.loads(text), rule)
                except ValueError:
                    refused = None
                if refused is not None:
                    raise refused
            return Response(r.status_code, text, dict(r.headers), content)

        def send(
            method: str,
            url: str,
            params: Mapping[str, Any] | None,
            body: Any,
            asked: Mapping[str, str] | None = None,
            *,
            keep: Carrier | None = None,
        ) -> Response:
            host = urlsplit(url).hostname
            # Checked here, before the request is built: the module's hosts are the plugin's, from the team's settings.
            if host not in reachable:
                raise PluginEgressDenied(f"{host} is not one of {plugin.manifest.title}'s hosts.")
            pending = request(method, url, params, body, asked, keep=keep)
            asked_for = asyncio.run_coroutine_threadsafe(pending, loop)
            try:
                return asked_for.result(DEADLINE_S)
            except TimeoutError:
                # Nobody waits for it any more, so what it would open is not left open.
                asked_for.cancel()
                raise

        given = dict(args)
        seal = self._seal(module, op["name"]) if tool.knowledge == "list_items" else None
        if seal is not None and given.get("cursor"):
            try:
                given["cursor"] = seal.open(str(given["cursor"]))
            except CursorRefused as e:
                return _failure("INVALID_INPUT", str(e), 422, OURS)
        fn = plugin.function(name)
        accepted = set(inspect.signature(fn).parameters) - {"ctx"}
        unknown = sorted(set(given) - accepted)
        if unknown:
            return _failure("INVALID_INPUT", f"{op['name']} takes no {', '.join(unknown)}.", 422, OURS)

        def open_(url: str) -> Response:
            return send("GET", url, None, None, keep=carrier)

        ctx = Context.of(
            dict(module.get("plugin_settings") or {}),
            send,
            timeout_s=DEADLINE_S,
            open_=open_ if carrier is not None else None,
        )
        try:
            output = await asyncio.to_thread(fn, ctx, **given)
        except PluginEgressDenied as e:
            return _failure("EGRESS_DENIED", str(e), side=OURS)
        except NeedsReconnect as e:
            return _failure("AUTH_EXPIRED", str(e), 401)
        except RateLimited as e:
            return _failure("RATE_LIMITED", str(e), 429, retry_after_s=e.retry_after_s)
        except BadInput as e:
            return _failure("INVALID_INPUT", str(e), 422, OURS)
        except Refused as e:
            # The system's own answer said the call failed (error_when), so the failure is on its side.
            return _failure(e.code, str(e), side=UPSTREAM)
        except PluginError as e:
            return _failure(e.code, str(e))
        except httpx.HTTPError as e:
            return _failure("UPSTREAM_UNREACHABLE", f"{type(e).__name__} reaching {plugin.manifest.title}.")
        except Exception as e:  # the plugin's own bug: reported as its failure, never as the gateway's
            return _failure("PLUGIN_FAILED", f"{plugin.manifest.id} {name} failed: {type(e).__name__}: {e}")
        if carrier is not None:
            item = cast(Json, output) if isinstance(output, dict) else {}
            if item.get("encoding") != STREAM:
                await carrier.close()
            elif carrier.size_of(item) is None:
                return _failure("PLUGIN_FAILED", f"{plugin.manifest.id} {name} sent a file without its size.")
        if seal is not None and isinstance(output, dict):
            page = cast(Json, output)
            if page.get("next_cursor"):
                output = {**page, "next_cursor": seal.close(str(page["next_cursor"]))}
        return ToolOutcome(True, output)

    async def _data(
        self,
        tool: Tool,
        module: Module,
        op: Operation,
        args: Json,
        *,
        actor: str,
        environment: str,
        acting_for: ActingForPerson | None,
        trial: Trial | None = None,
    ) -> ToolOutcome:
        req = tool.request
        assert req is not None
        paging = req.paging
        seal = self._seal(module, op["name"])
        given = dict(args)
        state: Json | None = None
        # A paged tool's cursor is the platform's, sealed here, even where the manifest declares it as an input.
        cursor = given.pop("cursor", None) if paging is not None else None
        if cursor:
            try:
                state = cast(Json, json.loads(seal.open(str(cursor))))
            except (CursorRefused, ValueError) as e:
                return _failure("INVALID_INPUT", str(e), 422, OURS)
            # Every page after the first reads the query the first page was asked with, whatever this call says.
            given = dict(cast(Json, state.get("args") or {}))
        # A first page needs the tool's required inputs; a next page reads them from its cursor.
        missing = [n for n, f in tool.input.items() if f.required and n != "cursor" and given.get(n) in (None, "")]
        if state is None and missing:
            return _failure("INVALID_INPUT", f"{op['name']} needs {', '.join(missing)}.", 422, OURS)
        try:
            sent = paged.arguments(tool, given, state)
        except InputRefused as e:
            return _failure("INVALID_INPUT", str(e), 422, OURS)
        target: Module = module
        call: Operation = op
        if state is not None and paging is not None and paging.rule in paged.FOLLOWS_LINK:
            followed = paged.follow(str(module.get("endpoint")), str(state.get("link") or ""))
            if followed is None:
                return _failure("INVALID_INPUT", "This cursor holds no page address this plugin can follow.", 422, OURS)
            target = {**module, "endpoint": followed[0]}
            call = {**op, "method": "GET", "path": followed[1], "body": None}
            sent = {}
        asked = dict(sent)
        found: Json = {}

        def on_answer(answer: Any, headers: Mapping[str, str]) -> Any:
            shown, nxt = paged.next_page(paging, answer, asked, headers)
            found.update(nxt)
            return shown

        out = await self.http.run(
            target,
            call,
            sent,
            actor=actor,
            environment=environment,
            acting_for=acting_for,
            on_answer=on_answer,
            trial=trial,
        )
        if not out.ok or not found:
            return out
        sealed = seal.close(json.dumps({**found, "args": given}))
        assert sealed is not None
        return ToolOutcome(True, paged.with_next(out.output, sealed))
