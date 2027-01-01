"""How a source's rules judge an uploaded file. People see a document's title, and rules were written on file names too,
so a title rule looks at both: an include rule keeps a file, and an exclude rule leaves it out, when either matches."""

from __future__ import annotations

from collections.abc import Sequence

from ops_ingest.rules import ItemFacts, Rule, evaluate_rules


def has_title_rule(rules: Sequence[Rule]) -> bool:
    return any(r.field == "title" and r.value.strip() for r in rules)


def ruled_out(rules: Sequence[Rule], file: ItemFacts, title: str | None) -> str | None:
    """Why the rules leave the file out, or None. `file.title` is its name and `title` the document's own, None while it
    is not read: a file no include rule matches by then is left out only when no title rule could still take it in."""
    names = file.title if title is None else f"{file.title}\n{title}"
    decision = evaluate_rules(list(rules), file.model_copy(update={"title": names}))
    unmatched = not decision.included and decision.rule_id is None
    if title is None and unmatched and has_title_rule([r for r in rules if r.kind == "include"]):
        return None
    return decision.excluded_by
