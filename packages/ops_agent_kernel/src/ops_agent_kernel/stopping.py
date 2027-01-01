"""Whether a person stopped the reply, read beside what the reply is doing (KernelPorts.stop), and the one place that
ends the model calls made outside the loop for it (`stoppable`). The loop asks for itself (strands_loop/driver.py)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from ops_service_kit.logging import get_logger
from ops_service_kit.settings import STOP_POLL_SECONDS

from .contract import ModelEndpoint, TurnStopped

log = get_logger(__name__)

# How often a wait for a model looks at the stop, whose reads keep their own pace (StopReads.every).
LOOK_S = 0.1

# The stop reads under way, held here because the event loop keeps only a weak reference to a task.
_STOP_READS: set[asyncio.Future[bool]] = set()


class StopReads:
    """The reads of the stop made while a model answers. Each runs as a task of its own, so nobody waits for it and it
    shares no database transaction with the reply. The next one starts `every` seconds after the last began, and never
    while one is out. One that failed counts as no."""

    def __init__(self, stopped: Callable[[], Awaitable[bool]] | None, every: float = STOP_POLL_SECONDS) -> None:
        self.stopped = stopped
        self.every = every
        # The read that is still out, when the last one began, whether one has failed, and whether one said yes.
        self.reading: asyncio.Future[bool] | None = None
        self.asked = 0.0
        self.read_failed = False
        self.yes = False

    def told(self) -> bool:
        """Whether a read has come back with a yes, which holds from then on."""
        if (read := self.reading) is not None and read.done():
            self.reading = None
            self.yes = self.yes or (not read.cancelled() and read.exception() is None and read.result())
        return self.yes

    def seen(self) -> bool:
        """Whether a read came back yes, looked at between two pieces of an answer; starts the next read when it is
        due."""
        if self.stopped is None:
            return False
        if self.told():
            return True
        if self.reading is None and time.monotonic() - self.asked >= self.every:
            self.asked = time.monotonic()
            self.reading = asyncio.ensure_future(self.stopped())
            _STOP_READS.add(self.reading)
            self.reading.add_done_callback(self._ended)
        return False

    async def came(self) -> bool:
        """Whether the reply is stopped, asked before a call. The read has `every` seconds to answer: one that hangs
        holds nobody, and a yes that comes later still ends the call."""
        self.asked = float("-inf")
        if self.seen():
            return True
        if self.reading is not None:
            await asyncio.wait({self.reading}, timeout=self.every)
        return self.told()

    async def beside[T](self, answer: Awaitable[T]) -> T:
        """What a model answers, or TurnStopped once a person stopped the reply, `answer` then cancelled, which closes
        its request. The one wait for a model, for a whole answer and for the next piece of one: a timer looks at the
        stop, however long the model says nothing. The timer costs an answer that is there already no task and no turn
        of the event loop."""
        if self.stopped is None:
            return await answer
        loop, cut = asyncio.get_running_loop(), asyncio.timeout(None)

        def look() -> None:
            nonlocal timer
            if self.seen():
                cut.reschedule(loop.time())
            else:
                timer = loop.call_later(LOOK_S, look)

        timer = loop.call_later(LOOK_S, look)
        try:
            async with cut:
                return await answer
        except Exception:
            if cut.expired():  # as cancelled, or as the request failed when it was closed
                raise TurnStopped from None
            raise
        finally:
            timer.cancel()

    def _ended(self, read: asyncio.Future[bool]) -> None:
        """Told of the first read that failed, in the log, with the kind of error alone: its text may name a row."""
        _STOP_READS.discard(read)
        if read.cancelled() or (error := read.exception()) is None or self.read_failed:
            return
        self.read_failed = True
        log.warning("agent.stop_read.failed", error=type(error).__name__)


class _Client:
    """A model client as structured.py calls it, each call of which a stop keeps from starting or ends."""

    def __init__(self, client: Any, stop: StopReads) -> None:
        self.client = client
        self.stop = stop
        self.chat = self.completions = self

    async def create(self, **request: Any) -> Any:
        if await self.stop.came():
            raise TurnStopped
        return await self.stop.beside(self.client.chat.completions.create(**request))


def stoppable(endpoint: ModelEndpoint, stop: StopReads) -> ModelEndpoint:
    """`endpoint`, whose calls raise TurnStopped once a person stopped the reply, on its fallback too: none starts, and
    one under way is closed."""
    if stop.stopped is None:
        return endpoint
    spare = stoppable(endpoint.fallback, stop) if endpoint.fallback is not None else None
    return replace(endpoint, client=_Client(endpoint.client, stop), fallback=spare)
