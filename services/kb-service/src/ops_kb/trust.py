"""How far a source's documents are trusted, and what a search does with it. A source has one level and may give some of
its documents another by their path or title. It is read when a question is asked, so a change needs no rebuild, and it
is applied last: among passages the reranker found to answer the question the more trusted come first, and the answer
model is told which they are. It never makes a passage match, and never puts one that does not answer ahead."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ops_ingest.rules import ItemFacts, Rule, matches, validate_rule

from .retrieval import RESCUE_SCORE, Passage, TrustLevel

PLACE: dict[TrustLevel, int] = {"high": 0, "normal": 1, "low": 2}


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class TrustRule(_Model):
    """The level of the documents whose path matches the pattern or whose title contains the words."""

    field: Literal["path", "title"]
    value: str
    level: TrustLevel

    def as_rule(self) -> Rule:
        """The source rule that matches the same documents, so both read a pattern the same way."""
        return Rule(id="trust", kind="include", field=self.field, value=self.value)

    def check(self) -> None:
        """Raises RuleError for a value that matches nothing."""
        validate_rule(self.as_rule())


class Trust(_Model):
    level: TrustLevel = "normal"
    # The first that matches a document decides its level.
    rules: list[TrustRule] = Field(default_factory=list[TrustRule], max_length=50)


class ItemPlace(NamedTuple):
    path: str
    title: str


def level_of(trust: Trust, item: ItemPlace) -> TrustLevel:
    """The document's level: its first matching rule's, else its source's. A web page's path is its address, so a
    pattern is tried on the part after the host too and `/help/**` reads the same for a site as for a folder."""
    paths = [item.path]
    if "://" in item.path:
        paths.append(urlsplit(item.path).path)
    for rule in trust.rules:
        for path in paths:
            facts = ItemFacts(path=path, title=item.title, mime="", modified=dt.datetime.min, size=0)
            if matches(rule.as_rule(), facts):
                return rule.level
    return trust.level


def by_trust(ranked: Sequence[Passage]) -> list[Passage]:
    """Reranked passages with the more trusted of those that answer the question (RESCUE_SCORE or more) first, each
    level in the order it had. The rest follow as they were."""
    if len({p.trust for p in ranked}) < 2:
        return list(ranked)
    answers = [p for p in ranked if p.reranked is not None and p.reranked >= RESCUE_SCORE]
    ids = {p.chunk_id for p in answers}
    return [*sorted(answers, key=lambda p: PLACE[p.trust]), *(p for p in ranked if p.chunk_id not in ids)]
