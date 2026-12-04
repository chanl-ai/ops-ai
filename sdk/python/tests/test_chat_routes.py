"""The chat layer calls only routes the API description documents, so the generated layer and the docs cover every
call it makes: no operation under /v1/chat, and each one is the generated operation of the same path."""

from __future__ import annotations

from ops_ai import _chat
from ops_ai._generated.agents.operations import OPERATIONS as GENERATED


def test_every_chat_call_is_a_documented_operation() -> None:
    documented = {(o["method"], o["path"]) for o in GENERATED.values()}
    private = sorted(n for n, o in _chat.OPERATIONS.items() if o["path"].startswith("/v1/chat/"))
    assert not private, f"chat calls an undocumented /v1/chat route: {private}"
    undocumented = sorted(n for n, o in _chat.OPERATIONS.items() if (o["method"], o["path"]) not in documented)
    assert not undocumented, f"chat calls a route the API description leaves out: {undocumented}"
