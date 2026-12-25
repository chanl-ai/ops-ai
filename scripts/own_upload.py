"""Where a script of the stack sends an upload's bytes (the seeds and the use case helpers)."""

from __future__ import annotations

import re

_CONTENT_ROUTE = re.compile(r"/v1/files/uploads/[^/?]+/content$")


def own_upload_url(url: str) -> str:
    """files-service's own content route as a path, so it goes to the address the client already calls: the ticket
    names the public address, which on a cloud box only a browser holding the box link may use. A signed storage
    address is not files-service's and is returned as it is."""
    found = _CONTENT_ROUTE.search(url)
    return found.group(0) if found else url
