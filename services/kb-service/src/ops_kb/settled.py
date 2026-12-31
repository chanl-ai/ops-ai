"""What reading one file left on its item, as a sync counts and reports it."""

from __future__ import annotations

from dataclasses import dataclass

from .store.knowledge import ItemChanges, ItemRow, ItemWrite, RunError, parse_line

# The status of a file a rule of its source leaves out once its title is read (`error` names the rule). No document has
# it: nothing is stored for the file, and a document it had goes.
EXCLUDED = "excluded"


@dataclass(frozen=True)
class Settled:
    """What reading one file left on its item: what a sync counts and reports."""

    id: str
    title: str
    status: str
    digest: str
    error_class: str | None = None
    error: str | None = None
    content_digest: str | None = None
    unchanged: bool = False
    # What was read is not the version that answers (held for review, or no text), so nothing of it is kept on the item.
    set_aside: bool = False
    # A changed version this read put in Changes, where it waits for a person's decision.
    waiting: bool = False


def settled_row(row: ItemRow, over: ItemChanges, *, unchanged: bool = False) -> Settled:
    """The item `row` is once `over` is written to it."""
    return Settled(
        row.id,
        over.get("title", row.title),
        over.get("status", row.status),
        over.get("digest", row.digest),
        over.get("error_class", row.error_class),
        over.get("error", row.error),
        over.get("content_digest", row.content_digest),
        unchanged,
    )


def settled_new(item: ItemWrite) -> Settled:
    return Settled(
        item["id"],
        item["title"],
        item["status"],
        item["digest"],
        item.get("error_class"),
        item.get("error"),
        item.get("content_digest"),
    )


def parse_error(done: Settled) -> RunError:
    """The run's line for a document that could not be read or indexed."""
    return parse_line(done.id, done.title, done.error_class, done.error)
