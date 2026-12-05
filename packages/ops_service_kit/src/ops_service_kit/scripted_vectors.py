"""Vectors with no model, for tests and the scripted provider: deterministic, so a test can predict which text is
nearest, and scored like a soft keyword match, so a meaning search on staging, CI and the local stack finds the
passages that share a question's words. models-service's scripted provider answers with these, and a service's tests
embed with them directly."""

from __future__ import annotations

import hashlib
import math
import re

# The width a scripted vector has when the caller names none: OpenAI's small embedding model's.
SCRIPTED_WIDTH = 1536
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "my",
        "of",
        "on",
        "or",
        "our",
        "so",
        "that",
        "the",
        "their",
        "there",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    ]
)


# Similarity of two texts with no word in common. Every text carries the same share of one last dimension, so a score is
# BASELINE + (1 - BASELINE) x word overlap: a passage holding most of a question's words reaches 0.5 even inside a
# page-sized piece, while unrelated text stays at 0.25, under every base's meaning floor (0.3 at the lowest).
BASELINE = 0.25
_SHARED = math.sqrt(BASELINE / (1 - BASELINE))
_SUFFIXES = ("ings", "ing", "ies", "ied", "es", "ed", "ly", "s")


def _stem(word: str) -> str:
    """Light stemming so "claims", "claimed" and "claiming" are one word, then the first six letters."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)] + ("y" if suffix in ("ies", "ied") else "")
            break
    return word[:6]


def scripted_vector(text: str, width: int) -> list[float]:
    """A deterministic unit vector for `text`: each distinct content word, stemmed, hashed into one of `width - 1`
    signed buckets, plus the shared last dimension. Each word counts once, so text repeated on every page does not
    drown the sentence that answers; numbers and stopwords carry no meaning here and are left out."""
    stems = {_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP and not w.isdigit() and len(w) > 1}
    v = [0.0] * width
    if not stems or width < 2:
        return v
    for stem in stems:
        h = int.from_bytes(hashlib.blake2b(stem.encode(), digest_size=8).digest(), "big")
        v[h % (width - 1)] += 1.0 if h >> 63 else -1.0
    words = math.sqrt(sum(x * x for x in v))
    if not words:
        # Words whose buckets cancel carry nothing; the shared dimension alone would be 0.5 from every text.
        return v
    norm = math.sqrt(1 + BASELINE / (1 - BASELINE))
    v = [x / words / norm for x in v]
    v[-1] = _SHARED / norm
    return [round(x, 6) for x in v]
