"""What this command has already done, for the person whom an error leaves in the middle of it. Every change a service
took is kept from its own answer (`watch`), and whatever ends the command badly, an answer, a broken connection or
Ctrl-C, prints one line for each on standard error (`tell`): what was done, its id, and how to follow it. A change
still waiting for its answer is kept too (`waiting`), because the service may have taken it."""

from __future__ import annotations

import json
import re
import sys
from typing import Any, NamedTuple, cast

import httpx

from ops_ai import OpsAI
from ops_ai._transport import REFRESH_PATH

CHECK_FIRST = "Check it in the console or with an opsai list or get command first."
MAY_HAVE = f"The change may have gone through. {CHECK_FIRST}"
# What a POST only asks: it checks, compares or looks up what it is sent, or confirms who is asking.
ONLY_ASK = re.compile(
    r"/(validate|diff|plan|preview|query|search|discover|scopes|download-url|evaluate|render|suggest"
    r"|spec/draft|knowledge-bases/answers|access/check|provider-keys/[^/]+/check|auth/sign-in|auth/step-up(/sso(/\w+)?)?)$"
    rf"|{re.escape(REFRESH_PATH)}$"
)
# More changes of one kind than this are told in one line.
SHOWN = 3


class Kind(NamedTuple):
    """One kind of change: how it is told, how one is followed, and how all of them are listed."""

    one: str
    follow: str
    many: str
    listed: str


RUN = Kind("Run {} was started.", "opsai runs show {}", "runs were started", "opsai runs list")
BATCH = Kind("Batch {} was started.", "opsai batches get {}", "batches were started", "")
CHAT = Kind("Conversation {} was started.", "opsai chat show {}", "conversations were started", "opsai chat threads")
SAID = Kind("Conversation {} was changed.", "opsai chat show {}", "conversations were changed", "opsai chat threads")
OTHER = Kind("{} went through.", "", "changes went through", "")
# The route a change was sent to, and the field of its answer that holds the id; without a field the route holds it.
ROUTES: tuple[tuple[re.Pattern[str], Kind, str | None], ...] = (
    (re.compile(r"/runs(/start)?$"), RUN, "runId"),
    (re.compile(r"/workflows/[^/]+/batches$"), BATCH, "id"),
    (re.compile(r"/threads$"), CHAT, "id"),
    (re.compile(r"/threads/(?!bulk-)([^/]+)(/.*)?$"), SAID, None),
)
_done: dict[str, Kind] = {}
_told: set[str] = set()
_sent: list[httpx.Request] = []


def clear() -> None:
    """Once, where a command begins: a command may sign in as several people, and forgets nothing between them."""
    _done.clear()
    _told.clear()
    _sent.clear()


def watch(ops: OpsAI) -> OpsAI:
    """`ops`, with every change its services take kept for `tell`."""
    ops._t.http.event_hooks["request"].append(_send)
    ops._t.http.event_hooks["response"].append(_keep)
    return ops


def changes(request: httpx.Request) -> bool:
    """Whether a request changes something, by its method and route: a POST that only asks does not."""
    return request.method != "GET" and not (request.method == "POST" and ONLY_ASK.search(request.url.path))


def _send(request: httpx.Request) -> None:
    _sent[:] = [request] if changes(request) else []


def _keep(response: httpx.Response) -> None:
    # Ctrl-C while the answer is read leaves the change waiting: until it is recorded, nobody can say what was done.
    _record(response)
    _sent.clear()


def _record(response: httpx.Response) -> None:
    request = response.request
    path = request.url.path
    if not response.is_success or not changes(request):
        return
    for route, kind, field in ROUTES if request.method != "DELETE" else ():
        if (hit := route.search(path)) and (found := _answered(response, field) if field else hit[1]):
            # The start of a conversation says more than what followed in it.
            _done.setdefault(found, kind)
            return
    made = _answered(response, "id")
    route_said = f"{request.method} {path[max(path.find('/v1/'), 0) :]}"
    _done.setdefault(f"{route_said} ({made})" if made and made not in path else route_said, OTHER)


def _answered(response: httpx.Response, field: str) -> str | None:
    """`field` of a JSON answer. A streamed answer is left unread, for the command that prints it as it comes."""
    if not response.headers.get("content-type", "").startswith("application/json"):
        return None
    response.read()
    try:
        body: Any = json.loads(response.content)
    except ValueError:
        return None
    data = cast(dict[str, Any], body).get("data", body) if isinstance(body, dict) else None
    value = cast(dict[str, Any], data).get(field) if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def anything() -> bool:
    """Whether a change went through, so that the advice is never to repeat the command."""
    return bool(_done)


def waiting() -> bool:
    """Whether a change was sent and its answer is not there yet."""
    return bool(_sent)


def tell(said: str = "") -> None:
    """The lines, on standard error, each change once in a command; `said` is what was printed before them, and what
    it names is not named again."""
    kinds: dict[Kind, list[str]] = {}
    for name, kind in _done.items():
        if name not in _told and not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", said):
            kinds.setdefault(kind, []).append(name)
    _told.update(_done)
    for kind, names in kinds.items():
        for line in _lines(kind, names):
            sys.stderr.write(f"{line}\n")


def _lines(kind: Kind, names: list[str]) -> list[str]:
    if len(names) <= SHOWN:
        return [
            f"{kind.one.format(n)} {f'Follow it with: {kind.follow.format(n)}' if kind.follow else CHECK_FIRST}"
            for n in names
        ]
    how = f"List them with: {kind.listed}" if kind.listed else CHECK_FIRST.replace("Check it", "Check them")
    return [
        f"{len(names)} {kind.many}: {', '.join(names[:SHOWN])} and {len(names) - SHOWN} more, "
        f"the last {names[-1]}. {how}"
    ]
