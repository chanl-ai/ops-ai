# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`ai_clean`: before the split, sample data shown in a picture of a screen is left out.

A page about a product often draws its screens with made-up people, messages, scores and answers, and no markup says
so. Two rules keep the step from taking content:

- Code finds what may be asked about: `MIN_RUN` or more short blocks in a row, which is what a drawn screen reads as.
  Prose, lists, tables and headings are shown to the model for their context and can never be left out. A document
  with no such run costs no call.
- The model only names numbers, so what stays is the document's own text, word for word. A line goes when `AGREE` of
  up to `ASKS` answers name it, and an amount of money never goes.

A reply that cannot be used, or that would take more than `MOST_LEFT_OUT` of the text it was shown, leaves that text
as it is, with a note. A model that is down, or the run's ceiling, ends the step.
"""

from __future__ import annotations

import math
import unicodedata
from collections import Counter
from typing import TypedDict, cast

from ops_ingest.model_client import ModelBudgetSpent, ModelReplyUnusable, ModelUnavailable
from ops_ingest.models import Block, Paragraph, ParsedDocument, SampleBlock
from ops_ingest.strategies.base import FENCE_RULE, SplitContext, json_list, json_object, unfenced
from ops_ingest.strategies.clean import unmarked

# Room for a model that reasons before it answers; the answer itself is a few hundred tokens.
MAX_TOKENS = 4_000
# The most words of a short block, and how many of them in a row may be a picture of a screen.
SHORT_WORDS = 15
MIN_RUN = 5
# The most lines one verdict covers. A page can hold several pictures in one unbroken run, and a single verdict over all
# of them is right or wrong for the whole run at once.
GROUP_LINES = 20
# How much of a block that stays is shown, for its context.
CONTEXT_CHARS = 160
# The most text shown in one call.
CALL_CHARS = 12_000
# The largest share of the shown words a reply may leave out. Past it the reply is taken for a misreading.
MOST_LEFT_OUT = 0.7
GROUP_MARK = "[group"
# How many answers must name a line, and how many may be asked for.
AGREE = 2
ASKS = 3

PROMPT = """The document below is searched for facts. Pages about a product often draw a picture of its screen,
filled with made-up sample data, and that data must not be found as a fact.
Groups of short lines are marked, and their lines numbered. Judge every group: is it, or does it hold, such a picture?

Sample data in a picture of a screen looks like: a chat or a call written out with times, invented people with notes
about them, a record with its status and score, a search box with a sample question, its sample answer and percentages,
file names being processed, a settings panel, a calculator at its starting values.

These are facts and are never sample data: prices and what a plan includes, limits, rules, definitions, steps, formulas
and worked examples, code, commands and settings a reader would copy, blank forms to fill in, opening hours, addresses,
contact details, staff and their roles, results, dates, a list of what the product does or works with, what a customer
said about it. When unsure, they are facts.
{rule}

Give one entry for each group, in order. Say in a few words what its lines are, then whether they are made up to fill a
picture of a screen, then the first and last number of that picture (null for both when they are not made up). Give a
group a second entry only when it holds a second picture.
Reply with JSON only:
{{"groups": [{{"group": 1, "lines": "prices of the plans", "made_up": false, "from": null, "to": null}},
{{"group": 2, "lines": "a chat with an invented customer", "made_up": true, "from": 14, "to": 22}}]}}

<document>
Document: {title}

{blocks}
</document>
"""


def _short(block: Block) -> bool:
    """Whether a block could be a fragment of a drawn screen: a few words, and no list, which says something."""
    if not isinstance(block, Paragraph) or block.furniture:
        return False
    listed = any(unmarked(line) != line for line in block.text.split("\n"))
    return not listed and len(block.text.split()) <= SHORT_WORDS


def _in_runs(sections: list[list[Block]]) -> dict[int, int]:
    """The positions of the short blocks that stand `MIN_RUN` or more in a row under one heading, each with the
    position its group starts at. A run ends at a heading, and a long one is cut into even groups of `GROUP_LINES` or
    fewer, so one verdict never takes in several parts of a page."""
    found: dict[int, int] = {}
    run: list[int] = []
    n = 0
    for block in (b for blocks in sections for b in (*blocks, None)):
        if block is not None:
            n += 1
            if _short(block):
                run.append(n - 1)
                continue
        if len(run) >= MIN_RUN:
            size = math.ceil(len(run) / math.ceil(len(run) / GROUP_LINES))
            found.update({at: run[i - i % size] for i, at in enumerate(run)})
        run = []
    return found


def _parts(document: ParsedDocument) -> list[tuple[list[str], dict[int, Paragraph], dict[int, list[int]]]]:
    """The document as the model sees it, in parts of `CALL_CHARS`: its lines, the blocks their numbers name, and
    the numbers in each group. A part with nothing to ask about is left out."""
    asked = _in_runs([s.blocks for s in document.sections])
    parts: list[tuple[list[str], dict[int, Paragraph], dict[int, list[int]]]] = [([], {}, {})]
    size = position = number = group = 0
    before: int | None = None
    for section in document.sections:
        lines: list[tuple[str, Paragraph | None, int | None]] = []
        if section.heading_path:
            lines.append((f"# {section.heading_path[-1]}", None, None))
        for block in section.blocks:
            if not isinstance(block, Paragraph):
                lines.append(("(a table)", None, None))
            elif position in asked:
                lines.append((block.text, block, asked[position]))
            else:
                lines.append((block.text[:CONTEXT_CHARS], None, None))
            position += 1
        for text, block, run in lines:
            line = " ".join(unfenced(text).split())
            if size + len(line) > CALL_CHARS and size:
                parts.append(([], {}, {}))
                size, before = 0, None
            size += len(line)
            if block is not None:
                if run != before:
                    group += 1
                    parts[-1][0].append(f"{GROUP_MARK} {group}]")
                    before = run
                number += 1
                parts[-1][1][number] = block
                parts[-1][2].setdefault(group, []).append(number)
                line = f"{number}. {line}"
            parts[-1][0].append(line)
    return [p for p in parts if p[1]]


# One group of a reply; the model may return any JSON, so each value is checked where it is read.
_Group = TypedDict("_Group", {"made_up": object, "group": object, "from": object, "to": object}, total=False)


def _runs(reply: str, groups: dict[int, list[int]]) -> tuple[list[tuple[int, int]], int] | None:
    """The runs a reply says are made up, and how many more it says are without saying where, which stay; or None when
    it is not the JSON asked for. A group called made up with no lines named is made up as a whole."""
    data = json_object(reply)
    raw = json_list(data.get("groups")) if data is not None else None
    if raw is None:
        return None
    runs: list[tuple[int, int]] = []
    unnamed = 0
    for entry in (cast(_Group, item) for item in raw if isinstance(item, dict)):
        if entry.get("made_up") is not True:
            continue
        group, first, last = entry.get("group"), entry.get("from"), entry.get("to")
        if type(first) is int and type(last) is int:
            runs.append((first, last))
        elif first is None and last is None and type(group) is int and group in groups:
            runs.append((groups[group][0], groups[group][-1]))
        else:
            unnamed += 1
    return runs, unnamed


def _amount(text: str) -> bool:
    """Whether a text states an amount of money, which always stays: a lost price is worse than a sample one kept."""
    return any(unicodedata.category(c) == "Sc" for c in text) and any(c.isdigit() for c in text)


def _note(ctx: SplitContext, said: str) -> None:
    if said not in ctx.notes:
        ctx.notes.append(said)


def _named(reply: str, blocks: dict[int, Paragraph], groups: dict[int, list[int]], ctx: SplitContext) -> set[int]:
    """The numbers a reply says are made up; none, with a note, when it is not the JSON asked for."""
    found = _runs(reply, groups)
    if found is None:
        _note(ctx, "An AI cleaning reply was not usable, so it left nothing out.")
        return set()
    runs, unnamed = found
    if unnamed:
        _note(ctx, "An AI cleaning reply found sample data without saying which lines, so those lines stayed.")
    return {n for n in blocks if any(first <= n <= last for first, last in runs)}


def _agreed(prompt: str, blocks: dict[int, Paragraph], groups: dict[int, list[int]], ctx: SplitContext) -> set[int]:
    """The numbers `AGREE` answers to one prompt name. A small model answers the same question differently from one
    time to the next, so one answer decides nothing; the last is asked for only when it can change the outcome."""
    votes: Counter[int] = Counter()
    for asked in range(1, ASKS + 1):
        try:
            votes.update(_named(ctx.call_model(prompt, max_tokens=MAX_TOKENS), blocks, groups, ctx))
        except ModelReplyUnusable as e:
            _note(ctx, f"An AI cleaning reply held no answer ({e}), so it left nothing out.")
        if not any(n < AGREE <= n + ASKS - asked for n in votes.values()) and asked >= AGREE:
            break
    return {n for n, said in votes.items() if said >= AGREE and not _amount(blocks[n].text)}


def leave_out_samples(document: ParsedDocument, ctx: SplitContext) -> ParsedDocument:
    """`document` without the blocks the model named. What was left out is on `ctx.left_out`."""
    gone: set[int] = set()
    for lines, blocks, groups in _parts(document):
        prompt = PROMPT.format(rule=FENCE_RULE, title=unfenced(ctx.title), blocks="\n".join(lines))
        try:
            out = [blocks[n] for n in _agreed(prompt, blocks, groups, ctx)]
        except ModelBudgetSpent as e:
            ctx.notes.append(f"AI cleaning stopped at a spend ceiling: {e}")
            break
        except ModelUnavailable as e:
            ctx.notes.append(f"AI cleaning stopped: the model did not answer ({e}).")
            break
        # The group marks and the numbers are ours, so they are no part of the text.
        shown = sum(len(x.split()) for x in lines if not x.startswith(GROUP_MARK)) - len(blocks)
        if sum(len(b.text.split()) for b in out) > MOST_LEFT_OUT * shown:
            _note(ctx, "AI cleaning would have left out most of the text, so that text was kept.")
            continue
        gone.update(id(b) for b in out)
        ctx.removed_chars += sum(len(b.text) for b in out)
    if not gone:
        return document
    seen: Counter[tuple[int | None, str]] = Counter()
    for block in (b for s in document.sections for b in s.paragraphs):
        if id(block) in gone:
            ctx.left_out.append(SampleBlock(text=block.text, page=block.page, nth=seen[block.page, block.text]))
        seen[block.page, block.text] += 1

    def kept(blocks: list[Block]) -> list[Block]:
        return [b for b in blocks if id(b) not in gone]

    return document.model_copy(
        update={"sections": [s.model_copy(update={"blocks": kept(s.blocks)}) for s in document.sections]}
    )
