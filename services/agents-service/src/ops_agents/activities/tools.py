"""Python-local demo tools behind the kernel's ToolExecutor port, until calls go through the tool gateway.

`lookup` tools read a dataset from the catalogue and return a record view; `draft` tools are write tools that only
run once approved, and record each execution by idempotency key so a repeat returns the first result.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Protocol

from ops_agent_kernel.ports import ToolOutcome
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import new_id, now_iso

from .catalog import ApprovalTemplate, Catalog, ToolDefinition

# What a card's row says of an input that is sent with nothing in it.
EMPTY = "(empty)"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def input_name(name: str) -> str:
    """accountId, account_id and AccountID name one input, as templates and calls spell it differently."""
    return name.replace("_", "").lower()


def digits(number: float) -> str:
    """All the digits of a number as it is sent, with no exponent and no trailing .0."""
    text = format(Decimal(repr(number)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _value(name: str, values: Mapping[str, JsonValue]) -> str:
    """The value `name` stands for, its exact spelling first; nothing when the call left it out."""
    alike = (k for k in values if input_name(k) == input_name(name))
    found = values.get(name if name in values else next(alike, name))
    if found in (None, [], {}):
        return ""
    return digits(found) if isinstance(found, float) else str(found)


def fill(template: str, values: Mapping[str, JsonValue]) -> str:
    """`{field}` placeholders filled from `values`; one with no value (an input the model left out) reads as nothing,
    so a reviewer never sees the template's own braces."""
    return PLACEHOLDER.sub(lambda m: _value(m.group(1), values), template)


def _named(*templates: str) -> set[str]:
    return {input_name(n) for t in templates for n in PLACEHOLDER.findall(t)}


def card_words(approval: ApprovalTemplate | None, sent: Mapping[str, JsonValue]) -> ApprovalTemplate | None:
    """The template of a tool's card when it says the whole of this call, else None: the card then names the operation
    and lists every input. It must name each input the call sends, its title and action must have every value they
    name, and no input may be sent under two spellings."""
    if approval is None:
        return None
    given = [input_name(k) for k in sent]
    named = _named(approval.title, approval.action, approval.summary, *(value for _, value in approval.fields))
    if len(set(given)) < len(given) or not named.issuperset(given):
        return None
    says = _named(approval.title, approval.action)
    return approval if all(_value(name, sent).strip() for name in says) else None


def card_action(approval: ApprovalTemplate | None, sent: Mapping[str, JsonValue]) -> str | None:
    """What approving the call does, in its card's words; None when the card has none for it (`card_words`)."""
    words = card_words(approval, sent)
    return fill(words.action, sent) if words is not None else None


def card_rows(
    words: ApprovalTemplate, sent: Mapping[str, JsonValue], label_of: Callable[[str], str]
) -> list[tuple[str, str]]:
    """The rows of a card in its template's words. A row whose inputs the call left out is not drawn. An input sent
    empty is said so, by its name in a row of several, so it hides none of the others. An input that no row names is a
    row of its own, also when the title, the action or the summary names it: a screen may draw none of those."""
    given = {input_name(k) for k in sent}
    rows: list[tuple[str, str]] = []
    for label, template in words.fields:
        names = PLACEHOLDER.findall(template)
        there = [n for n in names if input_name(n) in given]
        if there or not names:
            empty = [n for n in there if not _value(n, sent).strip()]
            named = {n: EMPTY if len(names) == 1 else f"{label_of(n).lower()} {EMPTY}" for n in empty}
            rows.append((label, fill(template, {**sent, **named}).strip()))
    seen = _named(*(value for _, value in words.fields))
    return rows + [(label_of(k), _value(k, sent).strip() or EMPTY) for k in sent if input_name(k) not in seen]


class LocalToolExecutor:
    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._executed: dict[str, ToolOutcome] = {}

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        definition = self._catalog.tool(tool)
        if definition is None:
            return ToolOutcome(False, f"Tool {tool} is not granted to this agent.")
        if definition.kind == "lookup":
            return self._lookup(definition, arguments)
        if definition.access != "read" and not approval_token:
            # The kernel only runs a gated tool after a decision; a call without one is refused, never executed.
            return ToolOutcome(False, "This action needs an approval before it can run.")
        if key in self._executed:
            return self._executed[key]
        outcome = self._draft(definition, arguments)
        self._executed[key] = outcome
        return outcome

    def _lookup(self, d: ToolDefinition, arguments: Json) -> ToolOutcome:
        rows = self._catalog.datasets.get(d.dataset or "", [])
        needles = [str(v).strip().lower() for v in arguments.values() if str(v).strip()]
        match = next(
            (r for r in rows if any(n in str(r.get(f, "")).lower() for n in needles for f in d.match_fields)),
            None,
        )
        if match is None:
            return ToolOutcome(True, {"found": False, "message": "No record matches that search."})
        view: Json = {
            "kind": "record",
            "title": fill(d.view_title or d.name, match),
            "status": match.get("status"),
            "fields": [{"label": label, "value": fill(tpl, match)} for label, tpl in d.view_fields],
        }
        return ToolOutcome(True, {"found": True, **match}, view)

    def _draft(self, d: ToolDefinition, arguments: Json) -> ToolOutcome:
        reference = new_id("ref").upper().replace("REF_", "NB-")
        result = fill(d.approval.result, {**arguments, "reference": reference}) if d.approval else "Done."
        return ToolOutcome(
            True, {"status": "completed", "reference": reference, "completedAt": now_iso(), "result": result}
        )


class ReplySender(Protocol):
    async def send(self, *, key: str, to: str, subject: str, body: str, approval_token: str | None = None) -> str: ...


class LocalReplySender:
    """Stub for the mailbox's send-reply tool. Records each send by idempotency key, so a node that runs twice for
    the same case sends once; the real tool goes through the tool gateway with the same key."""

    def __init__(self) -> None:
        self.sent: dict[str, dict[str, str]] = {}

    async def send(self, *, key: str, to: str, subject: str, body: str, approval_token: str | None = None) -> str:
        if key not in self.sent:
            reference = new_id("mail").upper().replace("MAIL_", "OUT-")
            self.sent[key] = {"reference": reference, "to": to, "subject": subject, "body": body}
        return self.sent[key]["reference"]
