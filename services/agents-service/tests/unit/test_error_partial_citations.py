"""A reply that ends in an error still shows what it cited: its partial message's citations say whether the reader may
open the document, as the citations frame and the thread read do, so a chat user is never offered a link the document
route refuses."""

from __future__ import annotations

from typing import Any, cast

from ops_agents.api.auth import Principal
from ops_agents.api.chat_frames import seen
from ops_agents.store.graphs import StoredThread
from ops_contracts.chat import ChatMessage, Citation, ErrorEvent

CITED = Citation(n=1, document_id="item_1", title="Wire policy", section="Limits", version="v1", snippet="limit")
ROW = StoredThread.model_validate(
    {
        "id": "th_1", "graph": "chat", "meta": {}, "team_id": "team_ops", "created_at": "", "updated_at": "",
        "status": "idle", "version": 1, "digest": None, "external_key": None, "deployment_id": None,
        "parent_thread_id": None, "overrides": None, "owner": "p", "tenant_id": "local",
    }
)  # fmt: skip


async def test_a_failed_replys_partial_says_whether_its_citations_open() -> None:
    for role, opens in (("viewer", True), ("chat_user", False)):
        me = Principal(name="P", email="p@harborpine.example", team_id="team_ops", tenant_id="local", role=role)
        partial = ChatMessage(id="msg_1", role="assistant", content="The limit", at="", citations=[CITED])
        shown = await seen(cast(Any, None), me, ROW, ErrorEvent(message="Something went wrong", partial=partial))
        assert isinstance(shown, ErrorEvent)
        assert [c.may_open_document for c in shown.partial.citations or []] == [opens], (role, shown.partial)
