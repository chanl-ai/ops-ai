"""The jitter of every retry wait, so many callers that failed together do not try again together: the outbox relay
draws each wait from [0, its span), and the engine's step and pass retries (ops_engine) from the upper half of it, so
their few tries still last through a restart. A retry-after the other side named is the floor."""

from __future__ import annotations

import random

# Draws the share of the span a wait takes. Tests replace it to pin each wait to its whole span.
jitter = random.random


def jittered(span: float, floor: float | None = None, *, fixed: float = 0.0) -> float:
    """A wait drawn over `span`, never shorter than `floor`. `fixed` is the share of the span every wait takes; only the
    rest is random."""
    return max(span * (fixed + (1.0 - fixed) * jitter()), floor or 0.0)
