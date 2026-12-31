# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The split: one function from a parsed document and ingest settings to chunks and index units.

Spec 5.18: the sync workflow and `sources.previewSplit` both call this, so the preview shows what a
re-index produces. It is pure apart from model calls, which go through the `ModelClient` it is given.

Order of steps:

1. `clean` on the parsed text, then `ai_clean` on what it leaves.
2. Tables to `row` chunks under `table_rows`; beside a splitter, a table too small to look up stays in its section's
   text. Without `table_rows`, every table stays in its section's text.
3. One splitter over the remaining text: `structure` (default), `fixed` or `topic`.
4. `parent_child` children for non-row chunks.
5. `faq` questions for non-row chunks.
6. `context_headers` last, so headers are added once to finished chunks and never split or overlapped.
"""

from __future__ import annotations

from typing import Literal

from ops_ingest.dedupe import content_digest
from ops_ingest.model_client import ModelClient
from ops_ingest.models import (
    AI_STEPS,
    SPLITTERS,
    Chunk,
    IngestSettings,
    IngestStrategy,
    ParsedDocument,
    SplitCounts,
    SplitResult,
)
from ops_ingest.strategies.ai_clean import leave_out_samples
from ops_ingest.strategies.base import SplitContext, set_furniture_apart
from ops_ingest.strategies.clean import clean_document
from ops_ingest.strategies.context_headers import add_context_headers
from ops_ingest.strategies.faq import add_faq
from ops_ingest.strategies.faq_pairs import draft_pairs
from ops_ingest.strategies.fixed import split_fixed
from ops_ingest.strategies.parent_child import add_parent_child
from ops_ingest.strategies.structure import split_structure
from ops_ingest.strategies.table_rows import keep_lookup_tables, split_table
from ops_ingest.strategies.topic import split_topic
from ops_ingest.text import TokenCounter, approx_tokens

MIN_SIZE, MAX_SIZE = 100, 2_000

# What a document source splits by: sections at their headings with the title and path on each piece, and one piece per
# row for each table that is a lookup table (`table_rows.qualifies`), so a fee or a rate is cited with its whole row.
DOCUMENTS_SPLIT: list[IngestStrategy] = ["structure", "context_headers", "table_rows"]
# `documents` before rows became pieces: the steps every source saved or indexed until then holds, which a caller
# compares against to find the sources whose tables are still in their text.
LEGACY_DOCUMENTS_SPLIT: list[IngestStrategy] = ["structure", "context_headers"]

# A source's preset is read back from its steps, so each preset here has steps no other has. The headings-only steps
# (`LEGACY_DOCUMENTS_SPLIT`) name none: they were `documents` before rows became pieces and are what a plain split at
# headings uses, so a preset holding them (`email_templates` once did) would name every such source after a guess.
PRESETS: dict[str, list[IngestStrategy]] = {
    "documents": list(DOCUMENTS_SPLIT),
    "policy_manual": ["structure", "context_headers", "parent_child"],
    "help_centre": ["clean", "structure", "context_headers"],
    "rate_table": ["table_rows"],
}

_STEP_NAMES = {
    "ai_clean": "AI cleaning",
    "topic": "Topic grouping",
    "faq": "Likely questions",
    "faq_pairs": "FAQ drafts",
    "card": "Document cards",
}


class InvalidIngestError(ValueError):
    """Settings the API refuses with `invalid_ingest` (spec 14.1 to 14.4). `message` is what the form shows."""

    code: Literal["invalid_ingest"] = "invalid_ingest"


def validate_settings(settings: IngestSettings) -> None:
    strategies = settings.strategies
    splitters = [s for s in strategies if s in SPLITTERS]
    if len(splitters) > 1:
        raise InvalidIngestError(f"Choose one way to split: {', '.join(splitters)} cannot be combined.")
    if "parent_child" in strategies and "fixed" in strategies:
        raise InvalidIngestError(
            "Parent and child chunks need sections, so they cannot be used with fixed-size splitting."
        )
    if not MIN_SIZE <= settings.size <= MAX_SIZE:
        raise InvalidIngestError(f"Chunk size must be between {MIN_SIZE} and {MAX_SIZE} tokens.")
    if not 0 <= settings.overlap < settings.size:
        raise InvalidIngestError("Overlap must be zero or more and smaller than the chunk size.")
    if "parent_child" in strategies and not 0 < settings.child_size < settings.size:
        raise InvalidIngestError("Child chunks must be smaller than the chunk size.")
    if "table_rows" in strategies and settings.columns:
        if not any(c.role == "searchable" for c in settings.columns):
            raise InvalidIngestError("At least one table column must be searchable.")
        keys = [c for c in settings.columns if c.key]
        if len(keys) > 1:
            raise InvalidIngestError("Only one column can be the key.")
        if keys and keys[0].role != "searchable":
            raise InvalidIngestError("The key column must be searchable.")
    if any(s in AI_STEPS for s in strategies) and not settings.model:
        raise InvalidIngestError("AI steps need a model alias.")


def preset_for(strategies: list[IngestStrategy]) -> str:
    """The preset id the API stores: a named preset when the strategies match one, else `custom`."""
    wanted = set(strategies) - {"card", "ai_clean"}
    return next((pid for pid, steps in PRESETS.items() if set(steps) == wanted), "custom")


def ai_step_allowed(settings: IngestSettings, step: IngestStrategy, *, preview: bool) -> bool:
    """Spec 14.9 and 14.12: the preview runs AI steps on its sample; syncs need the owner's approval."""
    if preview:
        return True
    approval = settings.approval
    # A step the owner approved keeps running while a step added since waits for the next approval: the settings save
    # that adds one sets the status to pending, and taking the approved ones away then would rebuild every piece
    # without them. A revoke empties approved_steps, so nothing runs after one.
    return approval.status in ("approved", "pending") and step in approval.approved_steps


class Pipeline:
    def __init__(
        self,
        settings: IngestSettings,
        *,
        model: ModelClient | None = None,
        count_tokens: TokenCounter = approx_tokens,
    ) -> None:
        validate_settings(settings)
        self.settings = settings
        self.model = model
        self.count_tokens = count_tokens

    def run(
        self,
        document: ParsedDocument,
        *,
        preview: bool = False,
        known_questions: dict[str, list[str]] | None = None,
        known_sections: set[str] | None = None,
    ) -> SplitResult:
        settings = self.settings
        ctx = SplitContext(
            settings=settings,
            title=document.title,
            count=self.count_tokens,
            model=self.model,
            known_questions=known_questions or {},
            known_sections=known_sections or set(),
        )
        strategies = settings.strategies

        def ai(step: IngestStrategy) -> bool:
            if step not in strategies:
                return False
            if not ai_step_allowed(settings, step, preview=preview):
                ctx.notes.append(f"{_STEP_NAMES[step]} skipped: waiting for the knowledge owner's approval.")
                return False
            if self.model is None:
                raise RuntimeError(f"{step} is approved but the pipeline has no model client")
            return True

        if "clean" in strategies:
            document, removed = clean_document(document)
            ctx.removed_chars += removed
        if ai("ai_clean"):
            document = leave_out_samples(document, ctx)

        chunks: list[Chunk] = []
        row_chunks: list[Chunk] = []
        rows = "table_rows" in strategies
        if rows:
            # What is left in `document.tables` is exactly what becomes rows, and the splitters below leave tables out
            # of the text, so a table that is not a lookup table must be text before them or it reaches neither. Only
            # beside a splitter: a source that splits by rows alone asked for every table as rows, and a small one as
            # pipe text would index the columns it marks ignored or metadata.
            if any(s in SPLITTERS for s in strategies):
                document = keep_lookup_tables(document)
            if document.tables:
                for section in document.sections:
                    for table in section.tables:
                        row_chunks.extend(split_table(table, section, ctx))
            elif not any(s in SPLITTERS for s in strategies):
                # Only a source that splits by rows alone expects them; a document source splits its text either way.
                ctx.notes.append("This document has no tables, so it was split as text.")

        include_tables = not rows
        document, furniture = set_furniture_apart(document)
        if "fixed" in strategies:
            chunks.extend(split_fixed(document, ctx, include_tables=include_tables))
        elif "topic" in strategies and ai("topic"):
            chunks.extend(split_topic(document, ctx, include_tables=include_tables))
        else:
            if not any(s in SPLITTERS for s in strategies) and not (rows and document.tables):
                ctx.notes.append("No splitter was chosen, so the document was split at its headings.")
            chunks.extend(split_structure(document, ctx, include_tables=include_tables))

        # Text first, then rows, in document order within each; numbered once all are known. A document card reads a
        # document's first pieces, so a long table numbered ahead of the text would make the card from the table.
        chunks.extend(row_chunks)
        for i, chunk in enumerate(chunks):
            chunk.index = i
            chunk.tokens = ctx.count(chunk.text)

        if "parent_child" in strategies:
            add_parent_child(chunks, ctx)
        if ai("faq"):
            add_faq(chunks, ctx)
        # Before context headers, so each quote is matched against the section's own text.
        pairs = draft_pairs(chunks, ctx) if ai("faq_pairs") else []
        # Footers join after the AI steps, so no model is asked about them, and last, so a document card, which reads
        # the first pieces, is not made from them.
        for footer in furniture:
            footer.index, footer.tokens = len(chunks), ctx.count(footer.text)
            chunks.append(footer)
        if "context_headers" in strategies:
            add_context_headers(chunks, ctx)

        result = SplitResult(
            title=document.title,
            strategies=list(strategies),
            chunks=chunks,
            counts=SplitCounts(),
            notes=ctx.notes,
            pairs=pairs,
            section_digests=ctx.section_digests,
            left_out=ctx.left_out,
        )
        result.counts = SplitCounts(
            chunks=len(chunks),
            indexed_units=len(result.index_units()),
            questions=sum(len(c.questions or []) for c in chunks),
            tokens=sum(c.tokens for c in chunks),
            model_calls=ctx.model_calls,
            removed_chars=document.removed_chars + ctx.removed_chars,
        )
        return result


def split(
    document: ParsedDocument,
    settings: IngestSettings,
    *,
    model: ModelClient | None = None,
    preview: bool = False,
    count_tokens: TokenCounter = approx_tokens,
    known_questions: dict[str, list[str]] | None = None,
    known_sections: set[str] | None = None,
) -> SplitResult:
    pipeline = Pipeline(settings, model=model, count_tokens=count_tokens)
    return pipeline.run(document, preview=preview, known_questions=known_questions, known_sections=known_sections)


def document_digest(document: ParsedDocument, settings: IngestSettings) -> str:
    """Spec 1.6: `contentDigest` is SHA-256 of the extracted text after `clean`."""
    if "clean" in settings.strategies:
        document, _ = clean_document(document)
    return content_digest(document.plain_text())
