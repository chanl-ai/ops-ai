"""Whether the provider may have a call's request: a call whose caller leaves costs something only then."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Protocol, TypedDict

import httpx

# The steps httpcore tells of while a connection is being made, before any of the request is written.
_CONNECTING = frozenset(
    {"connect_tcp.started", "connect_unix_socket.started", "start_tls.started", "setup_socks5_connection.started"}
)


class _Outgoing(Protocol):
    """The request httpcore is writing."""

    method: bytes


class _Step(TypedDict, total=False):
    """What httpcore says of a step, by the names read here: only the ones that write a request carry it."""

    request: _Outgoing


class Sending:
    """One call's request on its way. `reached` is False until an attempt begins, while its connection is being made,
    and from an attempt's failure until the next begins. An attempt that tells of no connection counts as sent:
    a call by OpenAI's Responses API is one."""

    def __init__(self) -> None:
        self.reached = False

    async def told(self, step: str, info: _Step) -> None:
        """httpx's `trace` extension: `step` is such as `connection.connect_tcp.started`."""
        name = step.partition(".")[2]
        if name in _CONNECTING:
            self.reached = False
        elif name == "send_request_headers.started":
            written = info.get("request")
            # A proxy's CONNECT goes out on the same connection and carries nothing of the request.
            if written is None or written.method != b"CONNECT":
                self.reached = True


# The call the code running now sends for. Set where the call is made, and read in every task made for it.
SENDING: ContextVar[Sending | None] = ContextVar("sending", default=None)


async def watch_sending(request: httpx.Request) -> None:
    """The provider client's request hook: the call the request is sent for is told how far it comes."""
    if (sending := SENDING.get()) is not None:
        sending.reached = True
        request.extensions = {**request.extensions, "trace": sending.told}
