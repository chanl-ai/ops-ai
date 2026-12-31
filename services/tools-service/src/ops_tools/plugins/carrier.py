"""One file passed through the gateway as it arrives: a source's fetch leaves the body of its download unread, and the
route that asked answers the item's fields and then those bytes, so no file is ever held here whole."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import cast

import httpx
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ops_plugin_sdk.knowledge import STREAM
from ops_service_kit.http import ITEM_STREAM, Json, JsonValue
from ops_service_kit.logging import get_logger

log = get_logger(__name__)


class BrokenStream(Exception):
    """The file ended before or ran past the size its fields name: the answer breaks off, so its reader never takes it
    for the whole file."""


class Carrier:
    """The one download a call left open. Whoever made it closes it, and once closed it holds nothing more: a download
    that starts after that is closed at once."""

    def __init__(self) -> None:
        self.held: httpx.Response | None = None
        self.closed = False

    async def hold(self, r: httpx.Response) -> None:
        if self.closed:
            await r.aclose()
            return
        before, self.held = self.held, r
        if before is not None:
            await before.aclose()

    async def close(self) -> None:
        self.closed = True
        held, self.held = self.held, None
        if held is not None:
            await held.aclose()

    def size_of(self, output: object) -> int | None:
        """The size of the file that follows `output`, the item a fetch answered; None when it is no streamed item, or
        one that names no size."""
        if self.held is None or not isinstance(output, dict):
            return None
        item = cast(Json, output)
        size = item.get("size")
        if item.get("encoding") != STREAM or not isinstance(size, int) or isinstance(size, bool) or size < 0:
            return None
        return size

    async def parts(self, line: bytes, size: int, *, call_id: JsonValue) -> AsyncIterator[bytes]:
        """`line`, then the file. One part is always held back and the last goes out only when the download has ended
        at `size` bytes: the answer's length is named before the file is read, so a reader that counts takes a file
        that runs over for a whole one the moment that length is filled."""
        assert self.held is not None
        waiting, passed = line, 0
        try:
            async for chunk in self.held.aiter_bytes():
                if not chunk:
                    continue
                passed += len(chunk)
                if passed > size:
                    raise BrokenStream(f"The file is larger than the {size:,} bytes it was said to hold.")
                yield waiting
                waiting = chunk
            if passed < size:
                raise BrokenStream(f"The file ended after {passed:,} of {size:,} bytes.")
        except (BrokenStream, httpx.HTTPError) as e:
            # The call itself is in the call log as answered: this says that its file did not follow.
            log.warning("source_file_broke_off", call_id=call_id, size=size, passed=passed, error=type(e).__name__)
            raise
        yield waiting


class ItemStream(StreamingResponse):
    """A call's answer as ITEM_STREAM; the download is closed however the answer ends."""

    def __init__(self, data: Json, carrier: Carrier, size: int) -> None:
        line = json.dumps(data, separators=(",", ":")).encode() + b"\n"
        headers = {"Content-Length": str(len(line) + size)}
        super().__init__(carrier.parts(line, size, call_id=data.get("callId")), media_type=ITEM_STREAM, headers=headers)
        self.carrier = carrier

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.carrier.close()
