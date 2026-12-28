"""What a caller may try again, and how long it waits first.

`try_again` is the one list of the database errors that pass by themselves: another save held the row, or was in the
way. The transaction it ended is rolled back, so nothing that transaction wrote was kept. An HTTP request that ends in
one is answered 503 `unavailable`, retryable (`refusal`, read by the kit's error envelope), and a chat run whose own
reads or saves end in one says so with that code; a run's pass, a queued document read and the mail listener take
their work again.

Full jitter for every retry wait: the engine's step and pass retries (ops_engine) and the outbox relay draw each
wait from [0, its span), so many callers that failed together do not try again together. A retry-after the other side
named is the floor."""

from __future__ import annotations

import random
import re

from sqlalchemy.exc import DBAPIError

from ops_service_kit.errors import ServiceUnavailable

# Draws the share of the span a wait takes. Tests replace it to pin each wait to its whole span.
jitter = random.random


def jittered(span: float, floor: float | None = None) -> float:
    """A wait drawn over `span`, never shorter than `floor`."""
    return max(span * jitter(), floor or 0.0)


# What `dialect.lock_key` raises on SQL Server when the key's holder did not finish in time.
KEY_LOCK_REFUSED = 51222
# SQL Server's own numbers: 1222 the wait for a lock ran out, 1205 this transaction was picked to end a deadlock.
_PASSING = frozenset({1222, 1205, KEY_LOCK_REFUSED})
# The ODBC driver ends a server error's text with the server's number and the call that met it.
_NUMBER = re.compile(r"\((\d+)\) \(SQL\w+\)")


def try_again(e: BaseException | None) -> bool:
    """Whether `e`, or the error it was raised from, is a database error that passes by itself."""
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, DBAPIError) and any(int(n) in _PASSING for n in _NUMBER.findall(str(e.orig))):
            return True
        e = e.__cause__
    return False


def refusal(e: BaseException) -> ServiceUnavailable | None:
    """What a request that ended in `e` is answered with, when it may be sent again."""
    if not try_again(e):
        return None
    return ServiceUnavailable("Someone else is saving this right now. Try again in a moment.")
