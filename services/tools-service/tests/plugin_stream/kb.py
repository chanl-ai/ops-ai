"""The file store's fetch tool."""

from __future__ import annotations

from typing import Any

from ops_plugin_sdk import Context, knowledge, tool


@tool(access="read")
def get_file(ctx: Context, id: str) -> dict[str, Any]:
    """One file: the store redirects to its download host, which is followed with a download of its own."""
    r = ctx.http.download(f"{ctx.settings.base_url}/files/{id}")
    if r.status_code == 302:
        r = ctx.http.download(r.headers["location"])
    # The size the store lists for the file, which may not be what its download holds.
    listed = int(r.headers.get("x-listed-size") or r.headers["content-length"])
    return {
        "id": id,
        "title": f"{id}.bin",
        "mime": r.headers["content-type"],
        "metadata": {"requested_by": r.headers["x-requested-by"]},
        **knowledge.carried(r, size=listed),
    }
