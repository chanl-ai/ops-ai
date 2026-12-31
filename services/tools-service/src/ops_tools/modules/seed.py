"""Turns the console's tool-module seed (exported to `tests/fixtures/tool_modules.json`) into registry aggregates, so a
dev tools-service serves the same modules the console's mock shows. Times in the seed are relative (days ago, days
until expiry) and become timestamps against `now`.

The rules mirror the mock's `fromSeed` (apps/console/src/lib/api/mock/tool-modules/index.ts): an operation's access,
description and traffic come from the console's tool record when one exists, writes need approval unless the seed
says otherwise, and an operation two people approve always does. A version waiting for review names its request in
agents-service's Reviews.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal, NotRequired, TypedDict, cast

from ops_contracts.field_values import FIELD_TYPES
from ops_identity.fastapi import DEV_TEAM
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_store import isolation
from ops_store.documents import stored
from ops_store.team_scope import acting_as

from ..connections.records import auth_of, connection_base, seed_rows
from ..store.connections import ConnectionStore, NewAccount
from ..store.egress import EgressStore
from ..store.modules import (
    Aggregate,
    Approval,
    InputField,
    Module,
    ModuleColumns,
    ModuleStore,
    Operation,
    StaleModuleError,
    StoredOperation,
    TitleOf,
    Version,
    approval_defaults,
    operation_defaults,
    restored_operation,
    version_defaults,
)

log = get_logger("ops_tools.modules.seed")

# The dev seed writes every team's connections into one tenant, each in its own team.
SEED = "seed"


DOCUMENT_SERVICE = {
    "displayName": "Document service",
    "name": "document-service",
    "type": "http",
    "description": "Fetches signed loan documents for the lending inbox.",
    "ownerTeam": "Lending Ops",
}
REQUESTERS = ("Maya Okafor", "Priya Shah", "Anika Singh")
# Workflow tools the agents catalogue does not list but the Runtime runs locally; send_reply emails a customer.
WORKFLOW_TOOLS = ("send_reply", "open_case", "send_acknowledgement", "read_file", "read_document", "search_knowledge")
# The mail sends: a reply is declared to wait for a reviewer, a maker's ask that holds while the workspace keeps
# makers' asks on (appChanges makersAsk) and is dropped when it turns them off; an acknowledgement leaves at once.
SENDS = {
    "send_reply": ("Email a reply to a customer.", True),
    "send_acknowledgement": ("Email an automatic acknowledgement to the sender of a message; no approval.", False),
}


# Tools of the platform itself, run locally in every tenant's Runtime module, and the one declaration of their access
# and approval (registry.WORKFLOW_TOOLS reads it). open_case opens a case in the caller's team: a write, but
# one that changes only the team's own case list and closes nothing, so it runs without approval unless the team's
# toolWritesNeedApproval policy is on.
class ToolDeclaration(TypedDict):
    """A tool the platform runs itself: its access and approval, and the JSON Schema of its input."""

    name: str
    description: str
    access: Literal["read", "write"]
    requires_approval: bool
    input_schema: Json
    timeout_ms: NotRequired[int]
    system: NotRequired[bool]
    # The tool's own approval answer (none, person or reviewer), over its app's and team's.
    approval_mode: NotRequired[str]
    # How the chat draws its result (`x-ops-shape`); `none` draws no card beside the call's own row.
    output_shape: NotRequired[str]


class CatalogTool(TypedDict):
    """A tool of the agents catalogue (tools.json): a read may leave out whether it waits."""

    name: str
    description: str
    access: Literal["read", "write"]
    requires_approval: NotRequired[bool | None]
    input_schema: NotRequired[Json]
    timeout_ms: NotRequired[int]
    system: NotRequired[bool]


CATALOG_TOOL = stored(CatalogTool)
PLATFORM_TOOLS: list[ToolDeclaration] = [
    {
        "name": "open_case",
        "description": "Open a case for a customer issue in your team; returns its id. Calling again with the same "
        "call key returns the same case.",
        "access": "write",
        "requires_approval": False,
        "input_schema": {
            "type": "object",
            "required": ["subject"],
            "properties": {
                "subject": {"type": "string", "description": "What the issue is, in a line"},
                "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
                "customerId": {"type": "string", "description": "The customer's id in the bank's system"},
                "customerName": {"type": "string"},
            },
        },
    },
    # Applies a tool access request's decision. Only the tool_access_request system workflow calls it, after
    # its review: the gateway refuses it from any other workflow, and it is not an operation an agent can be granted.
    {
        "name": "apply_tool_access",
        "description": "Apply a tool access request's decision to the module's grant.",
        "access": "write",
        "requires_approval": True,
        "system": True,
        "input_schema": {
            "type": "object",
            "required": ["moduleId", "approvalId", "decision"],
            "properties": {
                "moduleId": {"type": "string"},
                "approvalId": {"type": "string"},
                "decision": {"type": "string", "enum": ["approved", "rejected"]},
                "reason": {"type": "string", "description": "Why it was rejected"},
            },
        },
    },
    # Hands an AI Risk review's decision back to platform-service. Only the risk_review system workflow calls it,
    # after its review, as for apply_tool_access. The limit covers its own retries of an AI Risk that did not answer.
    {
        "name": "apply_risk_review",
        "timeout_ms": 20_000,
        "description": "Hand an AI Risk review's decision back to AI Risk, under the person who decided it.",
        "access": "write",
        "requires_approval": True,
        "system": True,
        "input_schema": {
            "type": "object",
            "required": ["reviewId", "projectId", "assessmentId", "decision"],
            "properties": {
                "reviewId": {"type": "string"},
                "projectId": {"type": "string"},
                "assessmentId": {"type": "string"},
                "decision": {"type": "string", "enum": ["approved", "rejected"]},
                "reason": {"type": "string", "description": "Why it was rejected"},
            },
        },
    },
]
# The built-in Files and Document types tools, in the Platform tools module of every install. Reads: no
# approval, each call in the call log.
# One call's limit: the gateway's deadline is this and its 5 s margin, inside chat's 30 s gateway client.
FILE_TOOL_TIMEOUT_MS = 20_000
FILE_TOOLS: list[ToolDeclaration] = [
    {
        "name": "read_file",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Read a file the team uploaded: its name, type and full text. Name it by its id or its name.",
        "access": "read",
        "requires_approval": False,
        "input_schema": {
            "type": "object",
            "required": ["file"],
            "properties": {"file": {"type": "string", "description": "The file's id, or its name in the team's files"}},
        },
    },
    {
        "name": "read_document",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Read a document's fields with one of the team's document types: each field's value, how sure "
        "the read is, and whether a person should check it.",
        "access": "read",
        "requires_approval": False,
        "input_schema": {
            "type": "object",
            "required": ["file", "documentType"],
            "properties": {
                "file": {"type": "string", "description": "The file's id, or its name in the team's files"},
                "documentType": {"type": "string", "description": "The team's document type, by its id or name"},
            },
        },
    },
]
FILE_TOOL_NAMES = tuple(str(t["name"]) for t in FILE_TOOLS)
# What a model is told of a piece. The listing keeps only an argument's own description (registry.input_schema), so the
# shapes files-service checks (ops_contracts.pieces) are written out here.
PIECE_KINDS = (
    "In a document: {kind: cover, title, label?, subtitle?, pictureFileId?, logoFileId?}, a first page of its own, "
    "only as the first piece, the two ids being pictures in Files; its figures?: [[value, label]] and facts?: "
    "[[label, value]] take up to 4 each, a figure's value up to 12 characters, a label 30, a fact's value 80; the "
    "title up to 80 characters; {kind: heading, level: 1 to 6, text}, {kind: text, text}, {kind: list, ordered: true "
    "or false, items: [text]}, {kind: table, columns: [text], rows: [[text]], title?, sourceNote?} with a cell for "
    "every column, {kind: chart, type: bar, line or pie, categories: [text], series: [{name, values: [number]}], "
    "title?, unit?, sourceNote?, target?: {value: number, label}, attrs?: {labels: true or 'ends', height: percent "
    "of its width}} with a value for every category, {kind: image, fileId, alt} for a picture in Files, {kind: "
    "pageBreak}, {kind: figures, items: [{value, label, note}]} for 2 to 4 key figures side by side, {kind: facts, "
    "rows: [[label, value]]} for label and value pairs with no heading row, {kind: signature, parties: [{for, name, "
    "role}]} with 1 to 4 parties, where each signs and dates, {kind: columns, parts: [[...], [...]], "
    "attrs?: {widths: [percent]}} for 2 or 3 columns side by side, one list of parts for each, up to 10 heading, "
    "text, list, chart and image parts in a column; widths are at least 20 each and add to 100. A part in a column "
    "is read with parent, the columns piece, and column, from 0 at the left: insert or move it after a part to join "
    "that column, or with after: start, parent and column to put it first in one. "
    "In a deck: {kind: slide, layout: title or content, "
    "elements: [...]}, whose elements are heading, text, list, table, chart and image as above, and {kind: shape, "
    "shape: rectangle, ellipse, arrow or line, text}. In a sheet: {kind: sheet, name, cells: {A1: value}}, where a "
    "value is text, a number, true, false or a formula such as =SUM(B2:B4). Text may hold **bold**, *italic* and "
    "[links](https://...), and no HTML."
)
SOURCES = (
    "Where the facts came from, each {id, kind, label?, quote?, page?} with id a short name of your own and kind app, "
    "knowledge or file. A file source names its fileId, a knowledge source its itemId, an app source its app and "
    "recordId."
)
# The Files app's document tools: a document, a deck or a sheet, made, read and edited as the person asking
# (document_tools.py). A write runs at once, since it changes only an item in the team's files that the person reads
# beside the chat, and its older versions stay. They are no workflow step's tools: a write belongs to a chat turn, and
# a workflow's step has none.
DOCUMENT_TOOLS: list[ToolDeclaration] = [
    {
        "name": "create_document",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Make a document (a letter, a memo, a report), a deck of slides or a sheet, as the person "
        "asking. They see it beside the chat and can edit it too. Returns its id, its revision and the id of each "
        "piece. To change one that exists, use edit_document. When find_templates has one that fits, send template "
        "and title only: the answer holds its pieces and toFill, what is left to fill, so fill all you were told in "
        "one edit_document next.",
        "access": "write",
        "requires_approval": False,
        "approval_mode": "none",
        "input_schema": {
            "type": "object",
            "required": ["title"],
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["document", "deck", "sheet"],
                    "description": "document for text, deck for slides, sheet for a spreadsheet. Needed without a "
                    "template, which has its own",
                },
                "template": {
                    "type": "string",
                    "description": "The id of the team's template to start from, as find_templates gives it. Leave "
                    "pieces out with it",
                },
                "title": {"type": "string", "description": "Its title, as the person will find it in the Library"},
                "pieces": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": f"What it holds, in order, without ids. {PIECE_KINDS} Left out, it is empty",
                },
                "sources": {"type": "array", "items": {"type": "object"}, "description": SOURCES},
            },
        },
    },
    {
        "name": "view_document",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Read a document, deck or sheet as it is now, as the person asking: its revision and its "
        "pieces with their ids. A long one answers an outline, each piece's id, kind, length and first words: then "
        "read the pieces you need by naming them. A document's header and footer are under page. Read it before you "
        "edit it, since the person may have changed it.",
        "access": "read",
        "requires_approval": False,
        "input_schema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "description": "The item's id"},
                "pieces": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The ids of the pieces to read whole. An element on a slide has its own id",
                },
                "after": {
                    "type": "string",
                    "description": "The last piece id of an outline that stopped early, to list the pieces after it",
                },
            },
        },
    },
    {
        "name": "edit_document",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Fill a document's named facts with values, never by typing over {name} or its [Label]. "
        "Fill only what the person said or a source you read holds: leave every other place exactly as it is, brackets "
        "included, and never write 0, a dash, TBD or an estimate there. A table given in part keeps [amount] in the "
        "cells you do not know. Leave the note on page one as it is: only the person removes it, with "
        "Delete note on the page. "
        "Change one document, deck or sheet, as the person asking. Every piece named must be in that "
        "item: a change to another item is another call. Send only the changes asked for: "
        "every piece you do not name stays exactly as it is. A piece that cannot be saved is left out, the rest "
        "saved and the answer names it in notSaved with what to change; a refused call saves none. A replace "
        "that only puts blanks, zeros or stand-ins where figures are empty, or rewords the note, is left out and the "
        "rest saved: the answer names those in leftAsWas. Refused with "
        "stale_piece when someone changed one of the pieces after baseRevision: the answer holds those pieces as they "
        "are now, so take that change into account and edit again from the revision in it. Tell the person only "
        "what the answer confirms: its toFill says what is still empty, so name those tables and charts.",
        "access": "write",
        "requires_approval": False,
        "approval_mode": "none",
        "input_schema": {
            "type": "object",
            "required": ["id", "baseRevision"],
            "properties": {
                "id": {"type": "string", "description": "The item's id"},
                "baseRevision": {"type": "integer", "description": "The revision you last read or wrote"},
                "values": {
                    "type": "object",
                    "description": 'Named facts to set, such as {"client": "Acme Ltd", "amount": "480000"}, by the '
                    "names view_document lists under facts; another name is refused. They are saved with ops, first. "
                    "Send every value you have in one call.",
                },
                "ops": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "The changes in order, each one of: {op: replaceText, id, find, with} for a few "
                    "words, where find is the exact text and stands once in the piece; {op: replace, id, piece} for a "
                    "whole piece; {op: insert, after, piece}, where after is a piece's id, or start to put it first; "
                    "{op: delete, id}; {op: move, id, after}; to set parts side by side, insert columns with "
                    "empty parts "
                    "and ref: a name, then move each part there with that parent; "
                    "{op: setCells, id, cells: {B5: value}} for a sheet, "
                    "where null empties a cell and cells not named stay; {op: setPage, page: {header, footer}} for a "
                    "document's running head and foot, each {left, center, right} as lists of lines, a line a list of "
                    "{kind: text, text, bold, italic} and {kind: field, field: pageNumber, pageCount, date, title or "
                    "version}, or {kind: image, fileId, widthMm, alt}. A header or footer you send replaces the one "
                    "there: read it in view_document's page first and send back what must stay, its picture too. "
                    "{op: setField, name, value, label, type, required, hint, options, dateOrder} for a named fact "
                    "such as a client's name: write {name} in any text to print it, set it once here. Only keys sent "
                    "change, value null removes the fact, and one with no value prints as its [label] highlighted. A "
                    "name starts with a small letter and holds letters, digits and _; type is one of "
                    f"{', '.join(FIELD_TYPES)}, options go with enum and dateOrder (MDY or DMY) with date. replaceText "
                    "never changes a fact's value or cuts {name} apart. "
                    "{op: setTheme, theme: {headingFont, textFont, textSize, colors: {brand, accent, text}, chart}} "
                    "for the look: a font is Calibri, Cambria, Arial, Georgia or Times New Roman, textSize 9 to "
                    "12, a colour six hex digits without #, chart up to 6 colours. Only the keys sent change. "
                    "theme: null takes the look away. "
                    "An element on a slide is changed by its own "
                    f"id. A piece is given without an id. {PIECE_KINDS}",
                },
                "sources": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": f"{SOURCES} They become the sources of the pieces written here; left out, each "
                    "piece keeps its own",
                },
            },
        },
    },
]
# After the three above: document_tools.py reads the names in this order.
DOCUMENT_TOOLS.append(
    {
        "name": "find_templates",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Find the team's templates for documents, slides and sheets, as the person asking. Call it "
        "first when they ask for a new document of a kind a team writes often, such as an offer, a letter or a "
        "report, then start from the one that fits with create_document. When none fits, make the document without "
        "one; when two fit equally, ask which.",
        "access": "read",
        "requires_approval": False,
        # The document that opens is the answer to the person; the list is for the agent.
        "output_shape": "none",
        "input_schema": {
            "type": "object",
            "properties": {
                "search": {
                    "type": "string",
                    "description": "One or two words of its name, such as proposal. Left out, it lists them by name",
                },
            },
        },
    }
)
DOCUMENT_TOOLS.append(
    {
        "name": "save_as_template",
        "timeout_ms": FILE_TOOL_TIMEOUT_MS,
        "description": "Save a document, deck or sheet as a new template of this team, as the person asking, so the "
        "team can start new ones from it. Only when they ask for that. They confirm on a card first, which shows the "
        "name and the document's title; say in your message that it is saved for everyone in this team. Refused "
        "unless they may publish documents. Change or empty what only fits this one client or case before you save.",
        "access": "write",
        "requires_approval": True,
        "approval_mode": "person",
        "input_schema": {
            "type": "object",
            "required": ["name", "document"],
            "properties": {
                "name": {"type": "string", "description": "What the team will find the template by"},
                "description": {"type": "string", "description": "What it is for, in a sentence"},
                "document": {
                    "type": "string",
                    "description": "The title of the person's document to save, exactly as it reads now, never its id",
                },
            },
        },
    }
)
DOCUMENT_TOOL_NAMES = tuple(str(t["name"]) for t in DOCUMENT_TOOLS)
# The built-in Knowledge bases tool: a read with no approval, each call in the call log.
KNOWLEDGE_TOOLS: list[ToolDeclaration] = [
    {
        "name": "search_knowledge",
        "description": "Search the team's knowledge bases and answer with the passages found and where each came from. "
        "Name knowledge bases to search only those.",
        "access": "read",
        "requires_approval": False,
        # The reply names what was searched and found; a card would only count the passages.
        "output_shape": "none",
        "input_schema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "description": "What to look for, in a sentence"},
                "collections": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The team's knowledge bases to search, by id or name. Not a collection of "
                    "sources inside them: that is `collection`",
                },
                "allTeamKnowledgeBases": {
                    "type": "boolean",
                    "description": "Search every knowledge base of the team instead of naming them",
                },
                "collection": {
                    "type": "string",
                    "description": "Only passages from sources in this collection, a label a source carries inside "
                    "a knowledge base. Not a knowledge base: those are named in `collections`",
                },
                "filters": {
                    "type": "object",
                    "description": "Only passages whose metadata passes these conditions",
                    "properties": {
                        "match": {"type": "string", "enum": ["all", "any"]},
                        "conditions": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["key", "op"],
                                "properties": {
                                    "key": {"type": "string"},
                                    "op": {
                                        "type": "string",
                                        "enum": ["is", "is_not", "one_of", "before", "after", "exists"],
                                    },
                                    "value": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "At most this many passages; left out, the knowledge bases' own limit",
                },
                "verifiedOnly": {"type": "boolean", "description": "Only documents a person verified"},
            },
        },
    },
]
KNOWLEDGE_TOOL_NAMES = tuple(str(t["name"]) for t in KNOWLEDGE_TOOLS)
# The platform's own reads run in process: files, documents and knowledge.
READ_TOOLS = [*FILE_TOOLS, *KNOWLEDGE_TOOLS]
# The Workspace built-in app: jobs the team's assistant does in the workspace as the person asking, each calling the
# route the console calls (mcp_tools.py WORKSPACE holds where each goes and the cells it may use). A draft runs at
# once, since its publish review is its approval; a change that takes effect at once asks the person on a card.
WORKSPACE_TOOLS: list[ToolDeclaration] = [
    {
        "name": "draft_agent",
        "description": "Make a new agent in this team as a draft, as you: it is not live until its publish review. "
        "Refused unless you may create agents.",
        "access": "write",
        "requires_approval": False,
        "approval_mode": "none",
        "input_schema": {
            "type": "object",
            "required": ["name", "role"],
            "properties": {
                "name": {"type": "string", "description": "The agent's name"},
                "role": {"type": "string", "description": "What the agent does, in one sentence"},
                "instructions": {"type": "string", "description": "Short instructions for the agent"},
            },
        },
    },
    {
        "name": "invite_people",
        "description": "Invite people to this team by email with one built-in role, as you; the person you are "
        "talking with confirms on a card first. Refused unless you may invite people to the team.",
        "access": "write",
        "requires_approval": True,
        "approval_mode": "person",
        "input_schema": {
            "type": "object",
            "required": ["emails", "role"],
            "properties": {
                "emails": {"type": "array", "items": {"type": "string"}, "description": "The people's emails"},
                "role": {
                    "type": "string",
                    "enum": ["admin", "builder", "reviewer", "viewer"],
                    "description": "The role they get in the team",
                },
            },
        },
    },
]
WORKSPACE_TOOL_NAMES = tuple(str(t["name"]) for t in WORKSPACE_TOOLS)
# What the Runtime sends for send_reply (ops_agents.activities.gateway); the gateway validates against it.
SEND_REPLY_INPUT: list[InputField] = [
    {"name": "to", "type": "string", "required": True},
    {"name": "subject", "type": "string", "required": True},
    {"name": "body", "type": "string", "required": True},
    # The address of the team's mailbox the reply leaves from; without it the process-wide sender sends.
    {"name": "mailbox", "type": "string", "required": False},
]
RUNTIME_MODULE = "mod_runtime_demo"
# The platform's workflow tools in an install the dev seed did not write (ensure_platform_tools).
PLATFORM_MODULE = "mod_platform_tools"


# Who added the sample hosts, and why, as the egress page shows them.
SAMPLE_ACTOR = "Sample data"
SAMPLE_NOTE = "Called by the sample tool sets"


def fields_of(schema: Json) -> list[InputField]:
    """A JSON Schema object's top-level properties as the console's SchemaField list. A property's type, description
    and allowed values are kept as the schema gives them (a nullable type is a list, an enum may hold numbers): an
    MCP server's tool list must still be discovered, and saving a field validates it."""
    needed = set(cast("Iterable[str]", schema.get("required") or []))
    props = schema.get("properties") or {}
    if not isinstance(props, dict):
        raise AttributeError("the schema's properties are not an object")
    out: list[InputField] = []
    for name, value in props.items():
        if not isinstance(value, dict):
            raise AttributeError(f"the schema's property {name} is not an object")
        p = value
        field = {"name": name, "type": p.get("type", "string"), "required": name in needed}
        if p.get("description"):
            field["description"] = p["description"]
        if p.get("enum"):
            field["enum"] = p["enum"]
        out.append(cast(InputField, field))
    return out


def major_of(version: str) -> int:
    return int(version.split(".", maxsplit=1)[0])


def team_of(owner_group: str | None, teams: list[dict[str, Any]]) -> str:
    """The team whose owner groups include `owner_group`; an owner outside every team falls to the all-scope team."""
    for t in teams:
        if t["scope"] == "owned" and owner_group in t["ownerGroups"]:
            return t["id"]
    return next(t["id"] for t in teams if t["scope"] == "all")


def kind_of(module: Module) -> str:
    """What a module calls, read from its tools: `mcp` an MCP server, `code` functions on runner-service or the
    platform's own tools, `http` an app's address (also a module with no tools yet). Only http and mcp have an address,
    which lives on their connection."""
    executors = {str(o.get("executor")) for o in module.get("operations") or []}
    if "mcp" in executors:
        return "mcp"
    return "code" if executors & {"code", "local"} and "http" not in executors else "http"


# A connection the platform made to hold a custom tool's address: reached from its tool, not listed in Apps.
TOOL_ORIGIN = "tool"


def open_connection(
    *, tenant_id: str, team_id: str, connection_id: str, name: str, base: str, me: str, at: datetime
) -> NewAccount:
    """The account a custom module with none of its own keeps its address on: no sign-in, the address its
    calls go to, none until a first tool names one."""
    return {
        "tenant_id": tenant_id, "id": connection_id, "team_id": team_id, "name": name.strip(), "auth_kind": "none",
        "sign_in": "team", "status": "healthy", "status_detail": None, "origin": TOOL_ORIGIN, "app_id": connection_id,
        "settings": {"baseUrl": base} if base else {}, "secrets": {}, "revision": 1, "created_by": me,
        "created_at": at, "updated_by": me, "updated_at": at,
    }  # fmt: skip


def blank(
    *, module_id: str, tenant_id: str, team_id: str | None, owner: str, me: str, at: datetime, input: Mapping[str, str]
) -> Aggregate:
    """A draft with a name and nothing else; operations, connection and settings are added on its page."""
    display = input["displayName"].strip()
    return {
        "id": module_id,
        "tenant_id": tenant_id,
        "team_id": team_id,
        "name": input["name"],
        "display_name": display,
        "system": display,
        "description": (input.get("description") or "").strip(),
        "status": "draft",
        "owner_team": owner,
        "owner_contacts": [me],
        "auth": {"kind": "none"},
        "timeout_ms": 8000,
        # The column's default, which a module that never chose one reads as (`sign_in_of`).
        "sign_in": "person_or_team",
        "egress_hosts": [],
        "data_classification": "confidential",
        "catalog_id": None,
        "connection_id": None,
        "template_id": None,
        "protection": None,
        "reachable": True,
        "drift": False,
        "version": "0.1.0",
        "pending": [],
        "baseline": None,
        # `put` sets the revision it writes.
        "revision": 0,
        "created_at": at,
        "updated_at": at,
        "operations": [],
        "versions": [
            {
                "id": f"{module_id}_v0.1.0",
                "version": "0.1.0",
                "major": 0,
                "status": "draft",
                "published_at": None,
                "published_by": me,
                "note": "First version",
                "changes": [],
                "pinned_by": [],
                "reachability": [],
                **version_defaults(),
            }
        ],
        "approvals": [],
    }


def runtime_module(
    catalog: Sequence[ToolDeclaration | CatalogTool], *, tenant_id: str, team_id: str | None, me: str, at: datetime
) -> Aggregate:
    """The agents catalogue's demo tools that no console module holds, as one published module the gateway runs
    locally, so every tool a call can name is in the registry."""
    m = blank(
        module_id=RUNTIME_MODULE,
        tenant_id=tenant_id,
        team_id=team_id,
        owner="Platform",
        me=me,
        at=at,
        input={"displayName": "Runtime demo tools", "name": "runtime-demo-tools", "type": "code"},
    )
    ops: list[Operation] = [
        {
            **operation_defaults(),
            "id": f"{RUNTIME_MODULE}_op{i + 1}",
            "tool_id": f"tl_{t['name']}",
            "name": t["name"],
            "description": t["description"],
            "access": t["access"],
            "enabled": True,
            "executor": "local",
            "method": None,
            "path": None,
            "headers": [],
            "body": None,
            "input": fields_of(t.get("input_schema") or {}),
            "masked_output": [],
            "binding": None,
            "rate_limit_per_min": 60,
            # A declared wait answers a reviewer; otherwise the app and team decide.
            "requires_approval": t.get("requires_approval"),
            "approval_mode": waits_mode(t.get("requires_approval"), t["access"]),
            "approvers": 1,
            "amount_max": None,
            "stub": {"ok": True},
        }
        for i, t in enumerate(catalog)
    ]
    version: Version = {
        **m["versions"][0],
        "id": f"{RUNTIME_MODULE}_v1.0.0",
        "version": "1.0.0",
        "major": 1,
        "status": "published",
        "published_at": at,
        "note": "The Runtime's demo tools",
    }
    return {
        **m,
        "status": "published",
        "description": "Tools the Runtime runs in process for its demo agents and workflows.",
        "version": "1.0.0",
        "operations": ops,
        "versions": [version],
    }


# Ops AI's own tools shown as Built in apps, and the team defaults tools-service provisions for every team:
# each app is a module of the team's own holding `operations`, found again by its template id. `module` is the
# app's older module name, read where a team has no copy of its own yet.
class BuiltInApp(TypedDict):
    """An app of the platform's own tools: the module that holds them, which of its tools it shows, their titles."""

    id: str
    name: str
    module: str
    operations: list[str]
    titles: dict[str, str]
    description: str
    href: str


BUILT_IN: list[BuiltInApp] = [
    {
        "id": "knowledge",
        "name": "Knowledge bases",
        "module": "knowledge-search",
        "operations": ["search_knowledge"],
        "titles": {"search_knowledge": "Search knowledge"},
        "description": "Searches the team's knowledge bases and answers with citations.",
        "href": "/knowledge",
    },
    {
        "id": "mailboxes",
        "name": "Mailboxes",
        "module": "platform-tools",
        "operations": ["send_reply", "send_acknowledgement"],
        "titles": {"send_reply": "Send a reply", "send_acknowledgement": "Send an acknowledgement"},
        "description": "Sends replies and acknowledgements from the team's mailboxes.",
        "href": "/channels/email",
    },
    # The platform's own file reads and the document tools.
    {
        "id": "files",
        "name": "Files",
        "module": "platform-tools",
        "operations": ["read_file", *DOCUMENT_TOOL_NAMES],
        "titles": {
            "read_file": "Read a file",
            "create_document": "Make a document",
            "view_document": "View a document",
            "edit_document": "Edit a document",
            "find_templates": "Find a template",
            "save_as_template": "Save as a template for this team",
        },
        "description": "Reads the text of files the team uploaded, and makes and edits documents, slides and sheets "
        "as the person asking.",
        "href": "/files",
    },
    {
        "id": "document-types",
        "name": "Document types",
        "module": "platform-tools",
        "operations": ["read_document"],
        "titles": {"read_document": "Read a document"},
        "description": "Reads a document's fields with one of the team's document types.",
        "href": "/files/document-types",
    },
    {
        "id": "workspace",
        "name": "Workspace",
        "module": "workspace",
        "operations": list(WORKSPACE_TOOL_NAMES),
        "titles": {"draft_agent": "Draft an agent", "invite_people": "Invite people"},
        "description": "Builds and manages the team's workspace from chat, as the person asking: drafts wait for "
        "their publish review, and live changes for the person's yes.",
        "href": "/settings/members",
    },
]


_BUILT_IN_TITLES: dict[str, str] = {op: t for app in BUILT_IN for op, t in app["titles"].items()}
_BUILT_IN_MODULES = {str(app["module"]) for app in BUILT_IN}


def tool_title(module: ModuleColumns, operation: str, plugin_title: TitleOf | None) -> str | None:
    """What people see in place of a tool's name: a built-in app's title from BUILT_IN, a plugin tool's from its
    manifest (`plugin_title`, the plugin host's), and for a team's own tool its name in words (`open_case` is "Open
    case"), so no list shows a bare code name where the rest show titles."""
    built_in = str(module.get("template_id") or "").startswith("builtin:") or module.get("name") in _BUILT_IN_MODULES
    if built_in and (title := _BUILT_IN_TITLES.get(operation)):
        return title
    named = plugin_title(module, operation) if plugin_title is not None else None
    return named or name_in_words(operation)


def catalog_titles(plugin_title: TitleOf | None) -> TitleOf:
    """`tool_title` with the plugin host's manifest titles, for the store's catalogue events (`ModuleStore.titles`)."""
    return lambda module, operation: tool_title(module, operation, plugin_title)


def name_in_words(name: str) -> str:
    """A tool's code name as words: `open_case` and `openCase` are "Open case"."""
    words = " ".join(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").replace("-", " ").split()).lower()
    return words[:1].upper() + words[1:]


def template_of(app: BuiltInApp) -> str:
    """The template id a built-in app's module is provisioned under in each team."""
    return f"builtin:{app['id']}"


def declared_mode(declared: bool | None) -> str | None:
    """The operation's own approval answer for a seed that says whether the tool waits (true: a reviewer; false: runs
    at once); none for a seed that says neither, so its app and team decide."""
    return None if declared is None else "reviewer" if declared else "none"


def waits_mode(declared: bool | None, access: str) -> str | None:
    """A seeded write that declares a wait answers a reviewer, as migration 0074 gave a stored one; a write that
    declares it runs at once, or nothing, is not set, so its app and team decide. A read has no answer."""
    return "reviewer" if access == "write" and declared is True else None


def _local_fields(module_id: str, n: int, name: str) -> StoredOperation:
    """The fields the seed gives operation `name` of the platform's tools, run in process (`local`), at position n of
    a module, in the order a published copy of it holds them; `_local_op` fills the rest with the defaults."""
    declared = {str(t["name"]): t for t in [*PLATFORM_TOOLS, *READ_TOOLS, *DOCUMENT_TOOLS, *WORKSPACE_TOOLS]}
    if name in SENDS:
        (description, approval), access, fields = SENDS[name], "write", SEND_REPLY_INPUT
    else:
        t = declared[name]
        description, access = str(t["description"]), str(t["access"])
        approval, fields = bool(t["requires_approval"]), fields_of(t["input_schema"])
    out: StoredOperation = {
        "id": f"{module_id}_op{n}",
        "tool_id": f"tl_{name}",
        "name": name,
        "description": description,
        "access": access,
        "enabled": True,
        "executor": "local",
        "method": None,
        "path": None,
        "headers": [],
        "body": None,
        "input": fields,
        "masked_output": [],
        "binding": None,
        "rate_limit_per_min": 60,
        "requires_approval": approval,
    }
    if name in SENDS:
        # Spelled out so the tool's own answer holds whatever the team's default: the acknowledgement leaves at once,
        # and a reply waits for a reviewer unless the workspace turned makers' asks off.
        out["approval_mode"] = declared_mode(approval)
    elif shape := declared[name].get("output_shape"):
        out["output_shape"] = shape
    out["approvers"] = 1
    out["amount_max"] = None
    out["stub"] = {"ok": True}
    declaration = declared.get(name)
    if declaration is not None and (timeout := declaration.get("timeout_ms")):
        out["timeout_ms"] = timeout
    if declaration is not None and (mode := declaration.get("approval_mode")):
        out["approval_mode"] = mode
    return out


def _local_op(fields: StoredOperation) -> Operation:
    """An operation of the platform's tools from the fields the seed gives it, checked as a stored one is."""
    return restored_operation(fields)


def built_in_module(app: BuiltInApp, names: list[str], *, tenant_id: str, team_id: str, at: datetime) -> Aggregate:
    """A built-in app's module for one team: the team's own published copy of the app's tools `names`, marked
    as the platform's (`system`) so a person cannot change it and the next defaults version can."""
    module_id = f"mod_builtin_{app['id']}_{team_id}"[:64]
    m = blank(
        module_id=module_id,
        tenant_id=tenant_id,
        team_id=team_id,
        owner="Platform",
        me="tools-service",
        at=at,
        input={"displayName": app["name"], "name": f"builtin-{app['id']}", "type": "code"},
    )
    version: Version = {
        **m["versions"][0],
        "id": f"{module_id}_v1.0.0",
        "version": "1.0.0",
        "major": 1,
        "status": "published",
        "published_at": at,
        "note": "The platform's built-in tools",
    }
    return {
        **m,
        "status": "published",
        "system": "Built in",
        "description": app["description"],
        "version": "1.0.0",
        "template_id": template_of(app),
        "protection": "system",
        "operations": [_local_op(_local_fields(module_id, i + 1, n)) for i, n in enumerate(names)],
        "versions": [version],
    }


def platform_module(names: list[str], *, tenant_id: str, at: datetime) -> Aggregate:
    """The platform tools `names` (of WORKFLOW_TOOLS), as one published module the gateway runs locally. No team owns
    it: every team reads and calls it, and a held write is decided by the calling run's team."""
    m = blank(
        module_id=PLATFORM_MODULE,
        tenant_id=tenant_id,
        team_id=None,
        owner="Platform",
        me="tools-service",
        at=at,
        input={"displayName": "Platform tools", "name": "platform-tools", "type": "code"},
    )
    ops = [_local_op(_local_fields(PLATFORM_MODULE, i + 1, name)) for i, name in enumerate(names)]
    version: Version = {
        **m["versions"][0],
        "id": f"{PLATFORM_MODULE}_v1.0.0",
        "version": "1.0.0",
        "major": 1,
        "status": "published",
        "published_at": at,
        "note": "The platform's workflow tools",
    }
    return {
        **m,
        "status": "published",
        "description": "Workflow tools run in process: send_reply emails a reply, send_acknowledgement thanks a "
        "sender at once, open_case opens a case.",
        "version": "1.0.0",
        "operations": ops,
        "versions": [version],
    }


async def ensure_platform_tools(
    store: ModuleStore, *, tenant_id: str, at: datetime, team_id: str | None = None
) -> Literal["present", "written"]:
    """Writes the Platform tools module for the platform tools no module of the tenant holds, so a workflow's reply
    resolves in every install and not only where the dev seed wrote its mail module. A tool declared after the module
    was written is added to that copy, so send_acknowledgement reaches a team that already has one. It is a
    workspace-level record: no team owns it, and every team reads and calls it. `team_id` is the team the
    lookup is for (the acting team when None): a tool another team holds in its own module is still missing here."""
    taken = await store.names_taken(tenant_id, list(WORKFLOW_TOOLS), team_id)
    missing = [n for n in WORKFLOW_TOOLS if n not in taken]
    if not missing:
        return "present"
    existing = await store.get_any(tenant_id, PLATFORM_MODULE)
    if existing is None:
        module = platform_module(missing, tenant_id=tenant_id, at=at)
        return "written" if await store.insert_if_missing(module) else "present"
    fields: list[StoredOperation] = [
        {**_local_fields(PLATFORM_MODULE, i + 1, n), "id": f"{existing['id']}_{n}"} for i, n in enumerate(missing)
    ]
    added = [_local_op(f) for f in fields]
    baseline = existing.get("baseline")
    try:
        await store.put(
            {
                **existing,
                "operations": [*existing["operations"], *added],
                # The published copy holds the seed's fields, as JSON.
                "baseline": None if baseline is None else [*baseline, *json.loads(json.dumps(fields))],
            },
            expected_revision=existing["revision"],
            seeded=existing["revision"] == 0,
        )
    except StaleModuleError:
        return "present"
    except Exception as e:
        # Another first lookup inserted the same operation name (store.put raises sqlalchemy IntegrityError).
        if type(e).__name__ != "IntegrityError":
            raise
        return "present"
    return "written"


async def _seed_team(connections: ConnectionStore, row: NewAccount, now: datetime) -> None:
    """Moves a seeded connection nobody has changed (its first revision, written by the seed) to the team the seed now
    gives it; one a person changed is left where it is."""
    stored = await connections.get(str(row["tenant_id"]), str(row["id"]))
    if stored is None or stored.team_id == row["team_id"]:
        return
    if stored.revision == 1 and stored.created_by == row.get("created_by"):
        await connections.change(
            str(row["tenant_id"]), str(row["id"]), 1, {"team_id": row["team_id"]}, actor="dev seed", at=now
        )


def aggregates(
    seed: dict[str, Any], *, tenant_id: str, now: datetime, catalog: Sequence[Json] | None = None
) -> list[Aggregate]:
    """`catalog` is the agents catalogue's tools.json: those tools run locally, and the ones no console module holds
    join one Runtime module."""
    tools = {t["name"]: t for t in seed["tools"]}
    catalogued = [CATALOG_TOOL(t) for t in catalog or []]
    local = {t["name"] for t in catalogued} | set(WORKFLOW_TOOLS)
    # A tool the Runtime runs locally takes the Runtime's input, which can differ from the console seed's picture of
    # the same operation; the gateway validates calls against what will actually run.
    runtime_input = {
        t["name"]: fields_of(t.get("input_schema") or {}) for t in [*catalogued, *PLATFORM_TOOLS, *READ_TOOLS]
    } | dict.fromkeys(SENDS, SEND_REPLY_INPUT)
    # Workflows are agents-service's; the seed keeps each approval's workflow name, and a test fixture may list them.
    workflows = {w["id"]: w["name"] for w in seed.get("workflows", [])}
    teams: list[dict[str, Any]] = seed["teams"]

    def ago(days: float) -> datetime:
        return now - timedelta(days=days)

    out: list[Aggregate] = []
    for s in seed["modules"]:
        status = s.get("status") or "published"
        last = s["versions"][-1]
        ops: list[Operation] = []
        for i, o in enumerate(s["operations"]):
            base: dict[str, Any] = tools.get(o["name"]) or o.get("tool") or {"description": o["name"], "access": "read"}
            access = base["access"]
            ops.append(
                {
                    **operation_defaults(),
                    "id": f"{s['id']}_op{i + 1}",
                    "tool_id": f"tl_{o['name']}",
                    "name": o["name"],
                    "description": base["description"],
                    "access": access,
                    "enabled": base.get("enabled", True),
                    # Seeded systems have no reachable upstream, so their operations answer from the stub.
                    "executor": "local" if o["name"] in local else "stub",
                    "method": o.get("method"),
                    "path": o.get("path"),
                    "headers": [],
                    "body": None,
                    "input": runtime_input[o["name"]] if o["name"] in local else o["input"],
                    "masked_output": o.get("masked") or [],
                    "binding": o.get("binding"),
                    "rate_limit_per_min": o.get("rate") or 60,
                    # A declared wait answers a reviewer; otherwise the app and team decide.
                    "requires_approval": o.get("requiresApproval"),
                    "approval_mode": waits_mode(o.get("requiresApproval"), access),
                    "approvers": int(base.get("approvers") or 1),
                    # Who approves a write when not the module's own team (Fraud Operations decides a wire hold).
                    "approver_team": base.get("approverTeam") or None,
                    "amount_max": o.get("amountMax"),
                    "stub": o.get("stub") or {"ok": True},
                }
            )
        versions: list[Version] = []
        for i, v in enumerate(s["versions"]):
            is_last = i == len(s["versions"]) - 1
            in_review = is_last and status == "in_review"
            pinned: list[str] = v.get("pinnedBy") or []
            versions.append(
                {
                    **version_defaults(),
                    "id": f"{s['id']}_v{v['version']}",
                    "version": v["version"],
                    "major": major_of(v["version"]),
                    "status": ("in_review" if in_review else "published") if is_last else "deprecated",
                    "published_at": None if in_review else ago(v["daysAgo"]),
                    "published_by": v["by"],
                    "note": v["note"],
                    "changes": v["changes"],
                    "pinned_by": [{"id": w, "name": workflows.get(w, w)} for w in pinned],
                    "reachability": [
                        {
                            "environment": "production",
                            "ok": s.get("reachable") is not False,
                            "checkedAt": ago(0.01).isoformat(),
                        },
                        {"environment": "test", "ok": True, "checkedAt": ago(0.02).isoformat()},
                    ]
                    if is_last
                    else [{"environment": "production", "ok": True, "checkedAt": ago(v["daysAgo"]).isoformat()}],
                }
            )
        # A pending review is a publish request in agents-service's Reviews; the start-up hand-over opens it
        # there on the publisher's behalf and the version takes the id Reviews names.
        if versions[-1]["status"] == "in_review":
            mj = major_of(last["version"])
            versions[-1]["review_id"] = f"TMP-{s['id']}_rev{mj}"
            versions[-1]["requested_at"] = ago(last["daysAgo"] + 3)
        elif s.get("findings"):
            versions[-1]["reviewer"] = s.get("reviewer")
            versions[-1]["finding"] = "; ".join(s["findings"])
        approvals: list[Approval] = []
        for i, a in enumerate(s["approvals"]):
            requested = a.get("status") == "requested"
            age = a.get("ageDays") if a.get("ageDays") is not None else 30 + ((i * 37) % 120)
            approvals.append(
                {
                    **approval_defaults(),
                    "id": f"{s['id']}_apr{i + 1}",
                    "workflow_id": a["workflowId"],
                    "workflow_name": a.get("workflowName") or workflows.get(a["workflowId"], a["workflowId"]),
                    "workflow_team_id": a.get("workflowTeamId"),
                    "environment": a.get("environment") or "production",
                    "major": major_of(last["version"]),
                    "operations": a["operations"],
                    "constraints": a.get("constraints"),
                    "requested_by": a.get("requestedBy") or REQUESTERS[i % 3],
                    "justification": a["justification"],
                    "requested_at": ago(age + 1),
                    "decided_by": None if requested else a.get("decidedBy"),
                    "decided_at": None if requested else ago(age),
                    "status": a.get("status") or "approved",
                    "expires_at": now + timedelta(days=a["expiresIn"]) if a.get("expiresIn") is not None else None,
                    "reason": None,
                }
            )
        out.append(
            {
                "id": s["id"],
                "tenant_id": tenant_id,
                "team_id": team_of(s["ownerTeam"], teams),
                "name": s["name"],
                "display_name": s["displayName"],
                "system": s["system"],
                "description": s["description"],
                "status": status,
                "owner_team": s["ownerTeam"],
                "owner_contacts": s["ownerContacts"],
                # Not a column: load() puts it on the module's connection, the only home an address has.
                "endpoint": s["endpoint"],
                "auth": auth_of({"kind": s["auth"], "header": s.get("authHeader")}),
                "timeout_ms": s["timeoutMs"],
                "egress_hosts": s["egressHosts"],
                "data_classification": s["dataClassification"],
                "catalog_id": s.get("catalogId"),
                "connection_id": seed["moduleConnection"].get(s["id"]),
                "sign_in": "person_or_team",
                "template_id": None,
                "protection": None,
                "reachable": s.get("reachable") is not False,
                "drift": bool(s.get("drift")),
                "version": last["version"],
                "pending": [],
                "baseline": None,
                "revision": 0,
                "created_at": ago(s["versions"][0]["daysAgo"]),
                "updated_at": ago(last["daysAgo"]),
                "operations": ops,
                "versions": versions,
                "approvals": approvals,
            }
        )
    owner = DOCUMENT_SERVICE["ownerTeam"]
    out.append(
        blank(
            module_id="mod_document_service",
            tenant_id=tenant_id,
            team_id=team_of(owner, teams),
            owner=owner,
            me=seed["currentUser"],
            at=ago(1),
            input=DOCUMENT_SERVICE,
        )
    )
    held = {o["name"] for m in out for o in m["operations"]}
    rest = [t for t in [*catalogued, *PLATFORM_TOOLS] if t["name"] not in held and not t.get("system")]
    if rest:
        # The catalogue's runtime tools are the platform's, like the platform tools module: no team owns them.
        out.append(runtime_module(rest, tenant_id=tenant_id, team_id=None, me=seed["currentUser"], at=ago(30)))
    return out


async def load(
    store: ModuleStore,
    seed: dict[str, Any],
    *,
    tenant_id: str,
    now: datetime,
    catalog: Sequence[Json] | None = None,
) -> int:
    """Writes the seeded modules: missing ones are added, ones nobody has edited since the seed wrote them (revision
    0) are replaced so a changed seed reaches an existing dev database, and edited ones are left alone; an unedited
    Runtime module the seed no longer writes is removed. Returns how many it added."""
    added = 0
    mods = aggregates(seed, tenant_id=tenant_id, now=now, catalog=catalog)
    # The seed's integrations are connection records, made only in the teams whose seeded modules use them: a
    # connection serves its own team's modules only, and one no module uses is an empty card. A
    # module in the dev caller's team uses the record's own id; each other team gets its copy, `{id}_{team}`. One
    # already there is left as it is, but an unedited seeded one in another team moves to the team the seed gives it.
    connections = ConnectionStore(store.engine)
    rows = {str(r["id"]): r for r in seed_rows(seed, tenant_id, DEV_TEAM, now)}
    with isolation.tenant_wide(SEED, tenant_id=tenant_id):
        for agg in mods:
            row = rows.get(str(agg.get("connection_id") or ""))
            if row is None:
                continue
            made: NewAccount = row
            if agg["team_id"] != row["team_id"]:
                made = {**row, "id": f"{row['id']}_{agg['team_id']}", "team_id": cast(str, agg["team_id"])}
            if not await connections.create(made, actor="dev seed", at=now):
                await _seed_team(connections, made, now)
            agg["connection_id"] = made["id"]
            held = await connections.get(tenant_id, str(made["id"]))
            if agg.get("endpoint") and held is not None and not connection_base(held):
                # The demo's integrations hold no keys; the account holds the module's address.
                await connections.set_base(
                    tenant_id, str(made["id"]), str(agg.get("endpoint")), actor="dev seed", at=now
                )
        built_in = {str(app["module"]) for app in BUILT_IN}
        for agg in mods:
            if agg.get("connection_id") or agg["team_id"] is None or not agg.get("endpoint"):
                continue
            if agg["name"] in built_in:
                # A built-in app's module under its older name is the platform's, shown as the built-in app.
                continue
            # Its id is the one tools_0056 gives an existing module's, so a dev database it already ran on keeps one.
            made = open_connection(
                tenant_id=tenant_id, team_id=agg["team_id"], connection_id=f"con_{agg['id']}",
                name=agg["display_name"], base=str(agg.get("endpoint")), me="dev seed", at=now,
            )  # fmt: skip
            await connections.create(made, actor="dev seed", at=now)
            agg["connection_id"] = made["id"]
    # Every statement from here names the seeded tenant, whichever tenant the caller acts for.
    with isolation.tenant_wide(SEED, tenant_id=tenant_id):
        # A module may only name listed hosts, so the seed lists the hosts its modules call first.
        egress = EgressStore(store.engine)
        # The allow-list's Added by and Note columns are read by people, so the seed's rows say what they are in words
        # a person uses; a database seeded with the older wording is reworded in place.
        for host in dict.fromkeys(h for m in mods for h in m["egress_hosts"]):
            await egress.add(tenant_id, "host", host, actor=SAMPLE_ACTOR, note=SAMPLE_NOTE, at=now)
        await egress.reword(tenant_id, was=("dev seed", "called by a seeded module"), now=(SAMPLE_ACTOR, SAMPLE_NOTE))
        for agg in mods:
            # Each module is written in its own team so a leftover acting team cannot hide it or raise NoTenantError.
            with acting_as(agg["team_id"]):
                stored = await store.get(tenant_id, agg["id"])
                if stored is None:
                    await store.put(agg, expected_revision=None, seeded=True)
                    added += 1
                elif stored["revision"] == 0:
                    # The seed names no sign-in, template or protection: a refresh keeps the stored ones.
                    agg["sign_in"], agg["template_id"] = stored["sign_in"], stored["template_id"]
                    agg["protection"] = stored["protection"]
                    await store.put(agg, expected_revision=0, seeded=True)
                elif missing := sorted(
                    {str(a["id"]) for a in agg["approvals"]} - {str(a["id"]) for a in stored["approvals"]}
                ):
                    # A person edited it, so the seed never writes over it; the run names what it did not add.
                    log.info("seed_left_edited_module", module_id=agg["id"], missing_approvals=missing)
        # A seed without the agents catalogue holds no Runtime module; one an earlier seed wrote and nobody edited goes.
        if RUNTIME_MODULE not in {m["id"] for m in mods}:
            with acting_as(None):
                stale = await store.get(tenant_id, RUNTIME_MODULE)
                if stale is not None and stale["revision"] == 0:
                    await store.delete(tenant_id, RUNTIME_MODULE)
    return added
