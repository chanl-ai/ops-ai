"""The fake apps as one https server: Microsoft's sign-in, Graph and the tenant's SharePoint host, a Confluence Cloud
site and Atlassian's media host, and a Zendesk account with its own sign-in pages and help centre, told apart by the
name each call asks for.

Graph and Zendesk answer only a token their sign-in issued and Confluence only the basic credential this run made, so
a call that gets an answer carried the team's sign-in; a refused one is kept in `refused` as host and path, never the
credential.
A sites search for FAILING_QUERY answers 503, as Graph does while SharePoint is unavailable.

`control` is what a person or a use case does to an app between two syncs: edit, delete or restrict a page, end the
sign-in, have the next call told to slow down, have one page's fetch fail, or put the sample back. `control_app`
serves it, with what the server is and what it was asked, for the loopback address only."""

from __future__ import annotations

import base64
import json
import secrets
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import sample
from .confluence import FakeConfluence
from .graph import FakeGraph
from .zendesk import FakeZendesk

LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
# The plugin keeps a lookup's address only on a host under .sharepoint.com, so the tenant is served under that name.
SHAREPOINT_HOST = "contoso.sharepoint.com"
SHAREPOINT = f"https://{SHAREPOINT_HOST}"
CONFLUENCE_HOST = "acme.atlassian.test"
MEDIA_HOST = "api.media.atlassian.com"
ZENDESK_HOST = "acme.zendesk.test"
HOSTS = [LOGIN_HOST, GRAPH_HOST, SHAREPOINT_HOST, CONFLUENCE_HOST, MEDIA_HOST, ZENDESK_HOST]
# The names that are a real company's: mapped to the fake only while the fakes are on.
MICROSOFT_HOSTS = [LOGIN_HOST, GRAPH_HOST]
FAILING_QUERY = "outage"
ADMIN = "it.admin@contoso.test"
CLIENT_ID = "ops-ai-contoso-knowledge"
CONFLUENCE_USER = "kb-sync@acme.test"
ZENDESK_ADMIN = "help.admin@acme.test"
ZENDESK_CLIENT_ID = "ops_ai_acme_knowledge"
# Zendesk's own sign-in pages, on the account's address: they take no token.
ZENDESK_SIGN_IN = ("/oauth/authorizations/new", "/oauth/tokens")
APPS = ("sharepoint", "confluence", "zendesk")
ACTIONS = ("edit", "delete", "restrict", "sign-out", "slow-down", "fail", "reset")
# The seconds a slowed-down app asks a caller to wait.
SLOW_DOWN_S = 2
DROPPED_HEADERS = ("content-length", "transfer-encoding", "content-encoding")


class SignIn(Protocol):
    """Microsoft's sign-in as the server needs it (docs/usecases/lib/fake_token_endpoint.py's TokenEndpoint)."""

    secret_apps: dict[str, str]
    token_requests: list[dict[str, Any]]

    def authorize(self, query: dict[str, str], who: str) -> str: ...

    def token(self, system: str, form: dict[str, str], authorization: str = "") -> tuple[int, dict[str, Any]]: ...

    def whose(self, authorization: str) -> str | None: ...

    def sign_out(self) -> None: ...


class Refused(Exception):
    """A control request that names no app, action or page the fakes have."""


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def app_of(host: str) -> str:
    if host == ZENDESK_HOST:
        return "zendesk"
    return "confluence" if host in (CONFLUENCE_HOST, MEDIA_HOST) else "sharepoint"


@dataclass
class Systems:
    """The running fakes and what a use case needs to reach and sign in to them."""

    address: str
    port: int
    ca_file: Path
    graph: FakeGraph
    confluence: FakeConfluence
    login: SignIn
    client_id: str
    client_secret: str
    confluence_user: str
    confluence_token: str
    zendesk: FakeZendesk
    # Zendesk's sign-in, apart from Microsoft's when the server is given one, so ending one leaves the other.
    help_login: SignIn
    zendesk_client_id: str
    zendesk_client_secret: str
    # Fills a new pair of fakes with what they start with; `reset` calls it again.
    load: Callable[[FakeGraph, FakeConfluence], None] = sample.load
    # The ids a use case's own content goes by, when `load` is not the sample.
    graph_ids: Any = None
    # Each request a fake refused for its credential, as host and path, never the credential.
    refused: list[str] = field(default_factory=list[str])
    # Page and file ids whose fetch answers 500, as a site whose renderer is down; listing still names them.
    failing: set[str] = field(default_factory=set[str])
    # By app, how many of its next calls answer 429 with Retry-After.
    slow: dict[str, int] = field(default_factory=dict[str, int])
    # Each call an app answered or refused, as (app, method, path), oldest first.
    asked: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])

    @property
    def settings(self) -> dict[str, str]:
        return {
            "OPS_EGRESS_CA_FILE": str(self.ca_file),
            "OPS_EGRESS_RESOLVE": json.dumps(dict.fromkeys(HOSTS, f"{self.address}:{self.port}")),
        }

    @property
    def range(self) -> str:
        return f"{self.address}/32"

    @property
    def site_url(self) -> str:
        return str(self.confluence.site_url)

    def sign_in(self, authorize_url: str) -> dict[str, str]:
        """Plays the admin's browser through the Microsoft sign-in: the code and state it is sent back with."""
        return browser_sign_in(self.address, self.port, authorize_url, str(self.ca_file))

    def reset(self) -> None:
        """The content as it started, with nothing failing or slowed; sign-ins stay as they are."""
        self.graph = FakeGraph(sharepoint=self.graph.sharepoint)
        self.confluence = FakeConfluence(host=self.confluence.host)
        self.load(self.graph, self.confluence)
        self.zendesk = FakeZendesk(host=self.zendesk.host)
        sample.load_zendesk(self.zendesk)
        self.failing.clear()
        self.slow.clear()
        self.refused.clear()
        self.asked.clear()

    def control(self, app: str, do: str, page: str | None = None) -> str:
        """Does one action to one app and says what it did."""
        if app not in APPS:
            raise Refused(f"APP is one of {', '.join(APPS)}.")
        if do not in ACTIONS:
            raise Refused(f"DO is one of {', '.join(ACTIONS)}.")
        if do == "reset":
            self.reset()
            return "The sample is back as it started, in every app."
        if do == "slow-down":
            self.slow[app] = self.slow.get(app, 0) + 1
            return f"The next call to {app} is told to slow down and wait {SLOW_DOWN_S} seconds."
        if do == "sign-out":
            if app == "confluence":
                self.confluence_token = secrets.token_urlsafe(24)
            elif app == "zendesk":
                self.help_login.sign_out()
            else:
                self.login.sign_out()
            return f"The sign-in to {app} ended; connect it again to carry on."
        named = page or (sample.KING_STREET if do == "delete" else sample.FEES)
        if app == "zendesk":
            return self._on_zendesk(do, named)
        return self._on_confluence(do, named) if app == "confluence" else self._on_sharepoint(do, named)

    def _on_zendesk(self, do: str, named: str) -> str:
        found = self.zendesk.find(named)
        if found is None or found.archived:
            raise Refused(f"Zendesk has no article {named!r}.")
        if do == "edit":
            self.zendesk.edit(found.id, f"<h1>{found.title}</h1><p>{sample.FEE_AFTER}</p>")
            return f"{found.title} now says: {sample.FEE_AFTER}"
        if do == "delete":
            self.zendesk.remove(found.id)
            return f"{found.title} is deleted."
        if do == "restrict":
            self.zendesk.restrict(found.id, sample.SEGMENT)
            return f"{found.title} may be read by one user segment only."
        self.failing.add(str(found.id))
        return f"A fetch of {found.title} fails until reset."

    def _on_confluence(self, do: str, named: str) -> str:
        found = self.confluence.find(named)
        if found is None or found.status != "current":
            raise Refused(f"Confluence has no page {named!r}.")
        if do == "edit":
            self.confluence.edit(found.id, f"<h1>{found.title}</h1><p>{sample.FEE_AFTER}</p>")
            return f"{found.title} now says: {sample.FEE_AFTER}"
        if do == "delete":
            self.confluence.trash(found.id)
            return f"{found.title} is deleted."
        if do == "restrict":
            self.confluence.restrict(found.id, sample.READERS)
            return f"{found.title} may be read by {sample.READERS} only."
        self.failing.add(found.id)
        return f"A fetch of {found.title} fails until reset."

    def _on_sharepoint(self, do: str, named: str) -> str:
        found = self.graph.find(named)
        if found is None or found[1].deleted:
            raise Refused(f"SharePoint has no file {named!r}.")
        drive, entry = found
        title = entry.name.rsplit(".", 1)[0]
        if do == "edit":
            self.graph.edit(drive, entry.id, f"# {title}\n\n{sample.FEE_AFTER}\n".encode())
            return f"{title} now says: {sample.FEE_AFTER}"
        if do == "delete":
            self.graph.remove(drive, entry.id)
            return f"{title} is deleted."
        if do == "restrict":
            self.graph.restrict(drive, entry.id, sample.READERS)
            return f"{title} may be read by {sample.READERS} only."
        self.failing.add(entry.id)
        return f"A fetch of {title} fails until reset."

    def app(self) -> Any:

        return Starlette(routes=[Route("/{path:path}", self._handle, methods=["GET", "POST"])])

    def _fails(self, host: str, path: str) -> bool:
        parts = path.split("/")
        if host == CONFLUENCE_HOST:
            return "/rest/api/content/" in path and parts[-1] in self.failing
        if host == ZENDESK_HOST:
            return len(parts) > 2 and parts[-2] == "articles" and parts[-1] in self.failing
        return host == GRAPH_HOST and parts[-1] == "content" and parts[-2] in self.failing

    async def _handle(self, request: Any) -> Any:

        host = (request.headers.get("host") or "").split(":")[0]
        body = await request.body()
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if host == LOGIN_HOST:
            return self._login(request, body)
        if host == ZENDESK_HOST and path in ZENDESK_SIGN_IN:
            return self._zendesk_sign_in(request, body)
        if host not in HOSTS:
            return JSONResponse({"error": f"no system at {host}"}, 404)
        self.asked.append((app_of(host), request.method, path))
        if host == GRAPH_HOST and self.login.whose(auth) is None:
            self.refused.append(f"{host}{path}")
            return JSONResponse({"error": {"code": "InvalidAuthenticationToken", "message": "No valid token."}}, 401)
        if host == CONFLUENCE_HOST and auth != basic(self.confluence_user, self.confluence_token):
            self.refused.append(f"{host}{path}")
            return JSONResponse({"message": "Basic authentication with passwords is deprecated."}, 401)
        if host == ZENDESK_HOST and self.help_login.whose(auth) is None:
            self.refused.append(f"{host}{path}")
            return JSONResponse({"error": "invalid_token", "error_description": "The access token is invalid."}, 401)
        if host in (GRAPH_HOST, CONFLUENCE_HOST, ZENDESK_HOST) and self.slow.get(app_of(host)):
            self.slow[app_of(host)] -= 1
            return JSONResponse({"message": "Too many requests."}, 429, headers={"Retry-After": str(SLOW_DOWN_S)})
        searched = str(request.query_params.get("search", "")).lower()
        if host == GRAPH_HOST and path.endswith("/sites") and FAILING_QUERY in searched:
            message = "SharePoint is unavailable. Try again later."
            return JSONResponse({"error": {"code": "serviceNotAvailable", "message": message}}, 503)
        if self._fails(host, path):
            return JSONResponse({"message": "Internal server error"}, 500)
        fake: Callable[[httpx.Request], httpx.Response]
        fake = self.confluence if host in (CONFLUENCE_HOST, MEDIA_HOST) else self.graph
        if host == ZENDESK_HOST:
            fake = self.zendesk
        raw = (request.scope.get("raw_path") or path.encode()).decode()
        query = request.scope.get("query_string", b"").decode()
        sent = httpx.Request(
            request.method,
            f"https://{host}{raw}" + (f"?{query}" if query else ""),
            headers=[(k, v) for k, v in request.headers.items() if k.lower() != "host"],
            content=body,
        )
        answer = fake(sent)
        headers = {k: v for k, v in answer.headers.items() if k.lower() not in DROPPED_HEADERS}
        return Response(answer.content, status_code=answer.status_code, headers=headers)

    def _login(self, request: Any, body: bytes) -> Any:

        path = request.url.path
        if request.method == "GET" and path.endswith("/oauth2/v2.0/authorize"):
            query = dict(request.query_params)
            return Response(status_code=302, headers={"Location": self.login.authorize(query, ADMIN)})
        if request.method == "POST" and path.endswith("/oauth2/v2.0/token"):
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            status, answer = self.login.token("entra", form, request.headers.get("authorization", ""))
            return JSONResponse(answer, status)
        return JSONResponse({"error": "invalid_request", "error_description": f"no endpoint {path}"}, 400)

    def _zendesk_sign_in(self, request: Any, body: bytes) -> Any:
        if request.method == "GET" and request.url.path == ZENDESK_SIGN_IN[0]:
            query = dict(request.query_params)
            return Response(status_code=302, headers={"Location": self.help_login.authorize(query, ZENDESK_ADMIN)})
        if request.method == "POST" and request.url.path == ZENDESK_SIGN_IN[1]:
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            status, answer = self.help_login.token("zendesk", form, request.headers.get("authorization", ""))
            return JSONResponse(answer, status)
        return JSONResponse({"error": "invalid_request"}, 400)

    def info(self) -> dict[str, Any]:
        """What reaches and signs in to the fakes. Every credential in it is made up for this run."""
        return {
            "address": self.address,
            "port": self.port,
            "settings": self.settings,
            "hosts": HOSTS,
            "range": self.range,
            "sharepoint": {"clientId": self.client_id, "clientSecret": self.client_secret},
            "confluence": {"siteUrl": self.site_url, "email": self.confluence_user, "token": self.confluence_token},
            "zendesk": {
                "siteUrl": self.zendesk.site_url,
                "clientId": self.zendesk_client_id,
                "clientSecret": self.zendesk_client_secret,
            },
        }

    def control_app(self) -> Any:
        """The control route. Serve it on the loopback address only: it hands out the fakes' credentials."""

        async def health(_: Any) -> Any:
            return JSONResponse({"status": "ok"})

        async def info(_: Any) -> Any:
            return JSONResponse(self.info())

        async def asked(request: Any) -> Any:
            app = request.query_params.get("app")
            rows = [{"app": a, "method": m, "path": p} for a, m, p in self.asked if app in (None, a)]
            return JSONResponse({"asked": rows, "refused": self.refused})

        async def control(request: Any) -> Any:
            wanted = await request.json()
            try:
                said = self.control(str(wanted.get("app") or ""), str(wanted.get("do") or ""), wanted.get("page"))
            except Refused as e:
                return JSONResponse({"error": str(e)}, 422)
            return JSONResponse({"said": said})

        return Starlette(
            routes=[
                Route("/health", health),
                Route("/info", info),
                Route("/asked", asked),
                Route("/control", control, methods=["POST"]),
            ]
        )


def browser_sign_in(address: str, port: int, authorize_url: str, ca_file: str) -> dict[str, str]:
    """Plays a person's browser through a fake sign-in page: the code and state it is sent back with. The address is an
    IP, so the TLS handshake names the page's host, and the certificate is checked for that name against `ca_file`."""
    url = urlsplit(authorize_url)
    target = f"https://{address}:{port}{url.path}?{url.query}"
    host = url.hostname or LOGIN_HOST
    trusted = ssl.create_default_context(cafile=ca_file)
    with httpx.Client(verify=trusted, headers={"Host": host}, timeout=30) as browser:
        back = browser.get(target, follow_redirects=False, extensions={"sni_hostname": host})
    sent_back = str(back.headers.get("location") or "")
    return {k: v[0] for k, v in parse_qs(urlsplit(sent_back).query).items()}


def systems(
    login: SignIn,
    *,
    address: str,
    ca_file: Path,
    load: Callable[[FakeGraph, FakeConfluence], None] = sample.load,
    client_secret: str | None = None,
    confluence_token: str | None = None,
    graph_ids: Any = None,
    help_login: SignIn | None = None,
    zendesk_client_secret: str | None = None,
) -> Systems:
    """Both fakes filled by `load`, with a Microsoft app registered at `login` and a Confluence API token; each secret
    is made here unless one is given. The port is set once the server listens."""
    secret = client_secret or secrets.token_urlsafe(24)
    login.secret_apps[CLIENT_ID] = secret
    graph, wiki = FakeGraph(sharepoint=SHAREPOINT), FakeConfluence(host=CONFLUENCE_HOST)
    load(graph, wiki)
    help_centre = FakeZendesk(host=ZENDESK_HOST)
    sample.load_zendesk(help_centre)
    help_secret = zendesk_client_secret or secrets.token_urlsafe(24)
    (help_login or login).secret_apps[ZENDESK_CLIENT_ID] = help_secret
    return Systems(
        address=address,
        port=0,
        ca_file=ca_file,
        graph=graph,
        confluence=wiki,
        login=login,
        client_id=CLIENT_ID,
        client_secret=secret,
        confluence_user=CONFLUENCE_USER,
        confluence_token=confluence_token or secrets.token_urlsafe(24),
        load=load,
        graph_ids=graph_ids,
        zendesk=help_centre,
        help_login=help_login or login,
        zendesk_client_id=ZENDESK_CLIENT_ID,
        zendesk_client_secret=help_secret,
    )
