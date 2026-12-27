"""One file passed through the gateway as it arrives: a source's fetch leaves the body of its download unread, and the
route that asked answers the item's fields and then those bytes, so no file is ever held here whole."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ops_plugin_sdk.knowledge import STREAM
from ops_service_kit.http import ITEM_STREAM, Json


class BrokenStream(Exception):
    """The file ended before or ran past the size its fields name: the answer breaks off, so its reader never takes it
    for the whole file."""


class Carrier:
    """The one download a call left open. Whoever made it closes it."""

    def __init__(self) -> None:
        self.held: httpx.Response | None = None

    async def hold(self, r: httpx.Response) -> None:
        await self.close()
        self.held = r

    async def close(self) -> None:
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

    async def body(self, size: int) -> AsyncIterator[bytes]:
        assert self.held is not None
        passed = 0
        async for chunk in self.held.aiter_bytes():
            passed += len(chunk)
            if passed > size:
                raise BrokenStream(f"The file is larger than the {size:,} bytes it was said to hold.")
            yield chunk
        if passed < size:
            raise BrokenStream(f"The file ended after {passed:,} of {size:,} bytes.")


class ItemStream(StreamingResponse):
    """A call's answer as ITEM_STREAM; the download is closed however the answer ends."""

    def __init__(self, data: Any, carrier: Carrier, size: int) -> None:
        line = json.dumps(data, separators=(",", ":")).encode() + b"\n"

        async def parts() -> AsyncIterator[bytes]:
            yield line
            async for chunk in carrier.body(size):
                yield chunk

        super().__init__(parts(), media_type=ITEM_STREAM, headers={"Content-Length": str(len(line) + size)})
        self.carrier = carrier

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.carrier.close()
