"""What both lanes of the knowledge search read (fulltext.py, vectors.py), written once for PostgreSQL and SQL Server:
which pieces a search may return (`in_scope`), which copy of a text answers (`last_copy`), and the columns of a passage
with the joins they come from (`passages`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Protocol, TypedDict

import sqlalchemy as sa
from sqlalchemy import RowMapping
from sqlalchemy.sql.selectable import NamedFromClause

from ops_store.dialect import (
    code_point_text,
    db_today,
    exact_text,
    hit_filter,
    json_intact,
    json_list_has_any,
    json_list_size,
    json_named_text,
    one_of_exact,
    one_of_texts,
)
from ops_store.team_scope import team_visible

from .knowledge import ANSWERS, kb_base_sources, kb_chunks, kb_item_versions, kb_items, kb_sources, kb_units

Condition = sa.ColumnElement[bool]


class NarrowedScope(Protocol):
    """What the lanes read of one base's scope (retrieval.Scope)."""

    @property
    def collections(self) -> Sequence[str]: ...

    @property
    def source_ids(self) -> Sequence[str]: ...

    @property
    def tags_include(self) -> Sequence[str]: ...

    @property
    def tags_exclude(self) -> Sequence[str]: ...

    @property
    def include_untagged(self) -> bool: ...

    @property
    def match(self) -> str: ...

    @property
    def conditions(self) -> Sequence[tuple[str, str, str]]: ...

    @property
    def use_outdated(self) -> bool: ...

    def narrows(self) -> bool: ...


class Narrowing(Protocol):
    """What the lanes read of a search (retrieval.Search): each base's scope and what the request narrows to. A
    protocol, so the store never imports the retrieval layer above it."""

    @property
    def scopes(self) -> Mapping[str, NarrowedScope]: ...

    @property
    def collection(self) -> str | None: ...

    @property
    def source_ids(self) -> Sequence[str]: ...

    @property
    def item_ids(self) -> Sequence[str]: ...

    @property
    def tags(self) -> Sequence[str]: ...

    @property
    def verified_only(self) -> bool: ...

    @property
    def match(self) -> str: ...

    @property
    def conditions(self) -> Sequence[tuple[str, str, str]]: ...


class Rows(NamedTuple):
    """The rows a scope is judged on: a base's link to a source, the source, the document and the piece."""

    link: NamedFromClause[Any]
    source: NamedFromClause[Any]
    item: NamedFromClause[Any]
    piece: NamedFromClause[Any]

    def joined(self) -> Condition:
        """The document's own link, source and live pieces, all of one team and that the acting one."""
        link, s, i, c = self
        return sa.and_(
            link.c.tenant_id == i.c.tenant_id,
            link.c.source_id == i.c.source_id,
            s.c.tenant_id == i.c.tenant_id,
            s.c.id == i.c.source_id,
            c.c.tenant_id == i.c.tenant_id,
            c.c.item_id == i.c.id,
            c.c.withdrawn_at.is_(None),
            one_team(*self),
            *(team_visible(t) for t in self),
        )


def one_team(first: NamedFromClause[Any], *others: NamedFromClause[Any]) -> Condition:
    """Joined rows of one team. `team_visible` alone lets a tenant-wide read join two teams' rows."""
    return sa.and_(*(t.c.team_id == first.c.team_id for t in others))


def _rows(n: str = "") -> Rows:
    return Rows(
        kb_base_sources.alias(f"l{n}"), kb_sources.alias(f"s{n}"), kb_items.alias(f"i{n}"), kb_chunks.alias(f"c{n}")
    )


FOUND = _rows()
# The same tables read again, for the copies of a document already found.
COPY = _rows("2")
UNITS = kb_units.alias("u")
_CURRENT = kb_item_versions.alias("cv")


def _answers(i: NamedFromClause[Any]) -> Condition:
    return sa.text(ANSWERS.format(i=i.name))  # pyright: ignore[reportReturnType]


def _currently_verified(i: NamedFromClause[Any]) -> Condition:
    """A verification that has not expired: a verified document past its review date no longer counts."""
    return sa.and_(i.c.verified, sa.or_(i.c.review_by.is_(None), i.c.review_by >= db_today()))


def in_scope(kb_ids: Sequence[str], how: Narrowing, rows: Rows = FOUND) -> Condition:
    """Keeps each base's pieces within its own scope (`Search.scopes`) and to what the request narrows to. Tags are the
    source's; metadata is the piece's, compared as text. `retrieval.Scope.reads` is the same rule for the pages. No
    base reads nothing, and a base with no scope given raises: it would otherwise be read past its own limits."""
    link, s, i, c = rows
    untagged = json_list_size(s.c.tags) == 0

    def held(match: str, asked: Sequence[tuple[str, str, str]]) -> Condition:
        each = [_condition(json_named_text(c.c.metadata, key), op, value) for key, op, value in asked]
        return sa.and_(json_intact(c.c.metadata), sa.or_(*each) if match == "any" else sa.and_(*each))

    bases: list[Condition] = []
    for kb_id in kb_ids:
        sc = how.scopes.get(kb_id)
        if sc is None:
            raise ValueError(f"no limits given for knowledge base {kb_id}")
        rule: list[Condition] = [link.c.kb_id == kb_id]
        if not sc.use_outdated:
            rule.append(i.c.outdated_at.is_(None))
        if sc.narrows():
            if sc.collections:
                rule.append(one_of_exact(s.c.collection, sc.collections))
            if sc.source_ids:
                rule.append(one_of_texts(i.c.source_id, sc.source_ids))
            if sc.tags_exclude:
                rule += [~json_list_has_any(s.c.tags, sc.tags_exclude), json_list_size(s.c.tags) >= 0]
            if sc.tags_include:
                given = json_list_has_any(s.c.tags, sc.tags_include)
                rule.append(sa.or_(given, untagged) if sc.include_untagged else given)
            elif not sc.include_untagged:
                rule.append(~untagged)
            if sc.conditions:
                rule.append(held(sc.match, sc.conditions))
        bases.append(sa.and_(*rule))
    asked: list[Condition] = [sa.or_(sa.false(), *bases)]
    if how.collection:
        asked.append(one_of_exact(s.c.collection, [how.collection]))
    if how.source_ids:
        asked.append(one_of_texts(i.c.source_id, how.source_ids))
    if how.item_ids:
        asked.append(one_of_texts(i.c.id, how.item_ids))
    if how.tags:
        asked.append(json_list_has_any(s.c.tags, how.tags))
    if how.conditions:
        asked.append(held(how.match, how.conditions))
    if how.verified_only:
        asked.append(_currently_verified(i))
    return sa.and_(sa.true(), *asked)


def _condition(field: sa.ColumnElement[str], op: str, value: str) -> Condition:
    """One metadata condition, exact and typed as text: a date compares as its ISO text. `retrieval._holds` is the same
    rule in Python."""
    if op == "exists":
        return field.is_not(None)
    if op == "is_not":
        return exact_text(sa.func.coalesce(field, "")) != exact_text(sa.literal(value, sa.String()))
    if op == "one_of":
        values = [v.strip() for v in value.split(",") if v.strip()]
        return one_of_exact(field, values) if values else sa.false()
    if op in ("before", "after"):
        mine, given = code_point_text(field), code_point_text(sa.literal(value, sa.String()))
        return mine < given if op == "before" else mine > given
    return one_of_exact(field, [value])


def last_copy(hit: sa.FromClause, tenant: str, kb_ids: Sequence[str], how: Narrowing) -> Condition:
    """Keeps a text to one answer per base: of the documents with one `content_digest` that a base reads within its
    scope, only the last one processed answers (`knowledge.copy_order`). Decided at each search, so a copy that stays
    answers as soon as the other is gone. It filters the hits a lane has ranked (`passages`): all of the keyword
    lane's, the meaning lane's nearest candidates."""
    link, _, i, _ = COPY
    settled = sa.func.coalesce(i.c.processed_at, i.c.created_at)
    later = (
        sa.select(sa.literal_column("1", sa.Integer()))
        .select_from(*COPY)
        .where(
            COPY.joined(),
            i.c.tenant_id == tenant,
            link.c.kb_id == hit.c.kb_id,
            i.c.content_digest == hit.c.content_digest,
            _answers(i),
            sa.or_(
                settled > hit.c.settled_at,
                sa.and_(settled == hit.c.settled_at, i.c.id > hit.c.item_id),
            ),
            in_scope(kb_ids, how, COPY),
        )
        .correlate(hit)
    )
    return hit_filter(~sa.exists(later))


def _documents_of(units: sa.FromClause) -> sa.Join:
    """`units` (which holds UNITS) with the live piece of each, its document that answers and the version answering."""
    _, _, i, c = FOUND
    u, cv = UNITS, _CURRENT
    return (
        units.join(c, sa.and_(c.c.tenant_id == u.c.tenant_id, c.c.id == u.c.chunk_id, c.c.withdrawn_at.is_(None)))
        .join(i, sa.and_(i.c.tenant_id == c.c.tenant_id, i.c.id == c.c.item_id, _answers(i)))
        .outerjoin(
            cv,
            sa.and_(
                cv.c.tenant_id == i.c.tenant_id,
                cv.c.item_id == i.c.id,
                cv.c.status == "current",
                one_team(i, cv),
                team_visible(cv),
            ),
        )
    )


def _shown() -> list[sa.ColumnElement[Any]]:
    """The columns of a passage that come from its unit, its piece and its document."""
    _, _, i, c = FOUND
    u, cv = UNITS, _CURRENT
    current_file = sa.case((cv.c.file_id == "", sa.null()), (i.c.status == "indexed", i.c.file_id), else_=cv.c.file_id)
    overdue = sa.and_(i.c.review_by.is_not(None), i.c.review_by < db_today())
    return [
        c.c.id.label("chunk_id"),
        c.c.item_id,
        c.c.version,
        c.c.title,
        c.c.section,
        c.c.page,
        c.c.page_end,
        c.c.position,
        c.c.text,
        u.c.kind.label("unit_kind"),
        u.c.text.label("unit_text"),
        i.c.url,
        i.c.verified,
        current_file.label("file_id"),
        sa.case((_currently_verified(i), sa.true()), else_=sa.false()).label("boosted"),
        sa.case((overdue, sa.true()), else_=sa.false()).label("review_overdue"),
        i.c.content_digest,
        _settled_at(i),
    ]


def _settled_at(i: NamedFromClause[Any]) -> sa.Label[Any]:
    return sa.func.coalesce(i.c.processed_at, i.c.created_at).label("settled_at")


def passages(
    tenant: str, kb_ids: Sequence[str], how: Narrowing, units: sa.FromClause = UNITS
) -> sa.Select[*tuple[Any, ...]]:
    """Every index unit of `units` (which holds UNITS) with the passage it stands for: the live piece of a document that
    answers (`knowledge.ANSWERS`), in a source one of the bases reads, within its scope. The file is that of the version
    that answers. A lane adds its own score, order and limit."""
    link, s, i, _ = FOUND
    u = UNITS
    read = (
        _documents_of(units)
        .join(link, sa.and_(link.c.tenant_id == i.c.tenant_id, link.c.source_id == i.c.source_id))
        .join(s, sa.and_(s.c.tenant_id == i.c.tenant_id, s.c.id == i.c.source_id))
    )
    return (
        sa.select(link.c.kb_id, *_shown())
        .select_from(read)
        .where(
            u.c.tenant_id == tenant,
            link.c.kb_id.in_(kb_ids),
            in_scope(kb_ids, how),
            one_team(u, *FOUND),
            *(team_visible(t) for t in (u, *FOUND)),
        )
    )


def places(
    tenant: str, kb_ids: Sequence[str], how: Narrowing, units: sa.FromClause = UNITS
) -> sa.Select[*tuple[Any, ...]]:
    """`passages` with the ids alone, and what `last_copy` compares: a lane ranks these and reads the texts of those it
    returns (`texts_of`)."""
    link, _, i, c = FOUND
    u = UNITS
    return passages(tenant, kb_ids, how, units).with_only_columns(
        link.c.kb_id,
        c.c.id.label("chunk_id"),
        c.c.item_id,
        u.c.id.label("unit_id"),
        u.c.kind.label("unit_kind"),
        i.c.content_digest,
        _settled_at(i),
    )


def texts_of(tenant: str, best: sa.FromClause) -> sa.Select[*tuple[Any, ...]]:
    """The passages of the units in `best`, a part of the same statement that `places` has already held to the bases'
    scope: `best` names each unit and its base."""
    _, _, i, c = FOUND
    u = UNITS
    units = best.join(u, sa.and_(u.c.tenant_id == tenant, u.c.id == best.c.unit_id))
    return (
        sa.select(best.c.kb_id, *_shown())
        .select_from(_documents_of(units))
        .where(one_team(u, i, c), *(team_visible(t) for t in (u, i, c)))
    )


class PieceHit(TypedDict):
    """The columns both lanes read for a matching unit: its base, its piece and the item and file it comes from."""

    content_digest: str | None

    kb_id: str
    chunk_id: str
    item_id: str
    version: int
    title: str
    section: str
    page: int | None
    page_end: int | None
    # The piece's place in the document's reading order, as its pieces tab numbers it.
    position: int
    text: str
    unit_kind: str
    unit_text: str
    file_id: str | None
    url: str | None
    verified: bool
    # Verified and not past its review date: what ranks it higher.
    boosted: bool
    review_overdue: bool


def piece_of(r: RowMapping) -> PieceHit:
    """The piece columns of a result row."""
    return PieceHit(
        content_digest=r["content_digest"],
        kb_id=r["kb_id"],
        chunk_id=r["chunk_id"],
        item_id=r["item_id"],
        version=r["version"],
        title=r["title"],
        section=r["section"],
        page=r["page"],
        page_end=r["page_end"],
        position=r["position"],
        text=r["text"],
        unit_kind=r["unit_kind"],
        unit_text=r["unit_text"],
        file_id=r["file_id"],
        url=r["url"],
        verified=bool(r["verified"]),
        boosted=bool(r["boosted"]),
        review_overdue=bool(r["review_overdue"]),
    )
