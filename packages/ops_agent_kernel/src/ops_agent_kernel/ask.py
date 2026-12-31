"""The built-in question tool: the agent asks the person in the conversation for what it cannot read anywhere, as a
short form. The turn ends at the question; the person's answer is their next message, so nothing waits on a run
(k-console.html, the question card). Offered only to a turn with a person in it (TurnRequest.asker)."""

from __future__ import annotations

from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_list, json_object

from .types import ToolGrant

NAME = "ask_person"
SERVER = "kernel"
MAX_FIELDS = 6
TYPES = ("text", "textarea", "number", "date", "select", "multi", "boolean")
# The types that are answered from a list the model sends.
CHOICES = ("select", "multi")

GRANT = ToolGrant(
    NAME,
    SERVER,
    "Ask the person in this conversation for something only they can tell you (a choice between options, a missing "
    "detail), as a short form. Use it only when no tool can find the answer. Your reply ends with the question; their "
    "answer comes back as their next message. Send the question and 1 to 6 fields, each {key, label, type, options?, "
    "required?}. type: text; textarea for more than a few words; boolean for yes or no; select to pick one and multi "
    "to pick several (both need options); number; date.",
    "read",
    {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "fields": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_FIELDS,
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_]{0,40}$"},
                        "label": {"type": "string"},
                        "type": {"type": "string", "enum": list(TYPES)},
                        "options": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
                        "required": {"type": "boolean"},
                    },
                    "required": ["key", "label", "type"],
                },
            },
        },
        "required": ["question", "fields"],
    },
)


def given(arguments: Json) -> tuple[Json | None, str | None]:
    """The question as the card draws it, or (None, what the model is told to fix)."""
    question = str(arguments.get("question") or "").strip()
    if not question:
        return None, "Send the question to ask."
    fields: list[JsonValue] = []
    for raw in json_list(arguments.get("fields"))[:MAX_FIELDS]:
        f = json_object(raw)
        key, label, kind = str(f.get("key") or ""), str(f.get("label") or ""), f.get("type")
        # A picked answer is kept one option to a line, so an option is one line.
        options: list[JsonValue] = [" ".join(str(o).split()) for o in json_list(f.get("options"))]
        if not key or not label or kind not in TYPES or (kind in CHOICES and not options):
            return None, f"Each field needs a key, a label and a type of {', '.join(TYPES)}; select and multi, options."
        field: Json = {
            "key": key,
            "label": label,
            "type": kind,
            **({"options": options} if options else {}),
            "required": bool(f.get("required")),
        }
        fields.append(field)
    if not fields:
        return None, "Send 1 to 6 fields for the person to fill."
    return {"question": question, "fields": fields}, None
