"""The answer to a "which one?" question: the choice is checked against the question as it is stored, read again as
the person, and then stands as the message's open document and part."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

from ops_agent_kernel.ports import ToolExecutor
from ops_contracts.chat import ChatMessage, DocumentQuestion, QuestionChoice
from ops_service_kit.errors import Conflict, NotFound, ServiceUnavailable, Unprocessable
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_list, json_object

# The thread event of a choice found to be gone when it was taken: the question then shows it as such.
CHOICE_GONE = "question_choice_gone"
# The Files app's read tool, and the codes it refuses a read with when the person cannot have the document.
VIEW = "view_document"
GONE = ("not_found", "item_deleted", "forbidden", "role_required")


async def there(tools: ToolExecutor, choice: QuestionChoice) -> bool:
    """Whether what `choice` names is still there, read with the chat's own read tool for the person the call acts
    for. A refusal to read reads as gone, so it tells nothing about a document they may no longer see; a read that
    failed any other way is raised."""
    arguments: Json = {"id": choice.document_id, **({"pieces": [choice.piece_id]} if choice.piece_id else {})}
    got = await tools.execute(VIEW, arguments, key=f"answer:{uuid4().hex}", approval_token=None)
    output = json_object(got.output)
    if not got.ok:
        if output.get("code") in GONE:
            return False
        raise ServiceUnavailable("The document could not be read; send the answer again.")
    held = {str(json_object(p).get("id")) for p in json_list(output.get("pieces"))}
    return choice.piece_id is None or choice.piece_id in held


def asked(messages: Sequence[ChatMessage], question_id: str) -> DocumentQuestion:
    """The unanswered question `question_id` of the conversation."""
    found = next((m.question for m in messages if m.question and m.question.id == question_id), None)
    if found is None:
        raise NotFound("Question")
    if found.answer is not None:
        raise Conflict("This question was already answered.", code="already_answered")
    return found


def not_taken(question: DocumentQuestion, choice: QuestionChoice) -> list[str]:
    """The documents the question offered beside the one taken. Parts of the taken document that were not taken are
    held out by the limit to the part that was."""
    return sorted({c.document_id for c in question.choices} - {choice.document_id})


def taken(question: DocumentQuestion, choice_id: str) -> QuestionChoice:
    choice = next((c for c in question.choices if c.id == choice_id), None)
    if choice is None:
        raise Unprocessable("That is not one of the question's choices.")
    return choice
