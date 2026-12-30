"""`list_chat_files`: the files attached in the running chat, for an agent that may read a file (read_file), so it can
name each one and read a long one to its end. The files are the turn's own (`attached_files`), never an argument of the
model's, and each is checked again as it is listed, for the turn's person (`TURN_PERSON`), by the rule read_file asks
(`ops_files_client.may_read`): a file they may not read is left out, and the answer never says one was."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from langgraph.config import get_config

from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.types import ToolGrant
from ops_service_kit.errors import ApiError
from ops_service_kit.http import Json

from ..graphs.common import CHAT_FILES_TOOL
from ..store.tenancy import current_tenant
from .auth import caller_of
from .chat_attachments import ChatAttachmentReader
from .child_runs import TURN_PERSON
from .deps import Runtime
from .runs import graph_store

NOT_LISTED = "The files of this chat cannot be listed on this turn."


class ChatFiles:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def offers(self) -> list[ToolGrant]:
        if TURN_PERSON.get() is None or self.rt.chat_attachments is None:
            return []
        return [
            ToolGrant(
                CHAT_FILES_TOOL,
                "files",
                "List the files attached in this chat: each one's id, name, type and how many characters its text has. "
                "Read one with read_file by its id.",
                "read",
                {"type": "object", "properties": {}},
            )
        ]

    async def run(self, attached: Sequence[Json]) -> ToolOutcome:
        person = TURN_PERSON.get()
        thread = await graph_store(self.rt).thread_row(str((get_config().get("configurable") or {}).get("thread_id")))
        reader = cast(ChatAttachmentReader | None, self.rt.chat_attachments)
        if person is None or reader is None or thread is None:
            return ToolOutcome(False, {"error": NOT_LISTED})
        try:
            files = await reader.listed(
                current_tenant(),
                str(thread.team_id),
                [str(f["fileId"]) for f in attached],
                person=caller_of(person),
            )
        except ApiError as e:
            return ToolOutcome(False, {"error": str(e)})
        return ToolOutcome(True, {"files": [*files]})
