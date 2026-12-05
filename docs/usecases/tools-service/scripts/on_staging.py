"""A helper the tools use cases that check an outcome on the staging app share. Sign-in and the target come from
usecase_harness (`client(service, role, run)`); nothing here reaches a host."""

from __future__ import annotations

from typing import Any

import httpx


def rows(res: httpx.Response) -> list[dict[str, Any]]:
    """The items of a list answer, whether the service pages them ({data: {data: [...]}}) or not."""
    body = res.json().get("data") if res.status_code == 200 else None
    if isinstance(body, dict):
        body = body.get("data")
    return body if isinstance(body, list) else []
