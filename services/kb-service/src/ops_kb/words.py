"""The words a text is searched by, split here and not in the database, so PostgreSQL and SQL Server hold and look for
the same ones. A unit's text and a question go through the same function."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Protocol, cast

import snowballstemmer  # pyright: ignore[reportMissingTypeStubs]

ENGLISH = "english"
# The bytes a stored word may take: it leads an index, whose key SQL Server limits.
LONGEST = 200
# The words PostgreSQL's english configuration leaves out, so the share of a question's words that a unit holds counts
# what it counted there.
_COMMON = frozenset(
    """
    i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she her hers
    herself it its itself they them their theirs themselves what which who whom this that these those am is are
    was were be been being have has had having do does did doing a an the and but if or because as until while
    of at by for with about against between into through during before after above below to from up down in out
    on off over under again further then once here there when where why how all any both each few more most
    other some such no nor not only own same so than too very s t can will just don should now
    """.split()  # noqa: SIM905
)

_LETTER, _SIGN = r"[^\W\d_]", r"[^\W_]"
_TOKEN = re.compile(
    rf"(?P<email>{_SIGN}[\w.+-]*@{_SIGN}[\w-]*(?:\.[\w-]*{_SIGN})+)"
    # Letters with a point after each, as u.s. and n.o.s.
    rf"|(?P<initials>(?<!\w)(?:{_LETTER}\.)+{_LETTER}(?!\w))"
    rf"|(?P<address>(?:https?://)?(?:{_SIGN}(?:[\w-]*{_SIGN})?\.)+{_LETTER}{{2,}}(?::\d+)?(?:/[^\s<>\"')\]]*)?)"
    rf"|(?P<number>\d+(?:\.\d+)+)"
    rf"|(?P<hyphened>{_SIGN}+(?:-{_SIGN}+)+)"
    rf"|(?P<word>{_SIGN}+)"
)


class _Stemmer(Protocol):
    def stemWord(self, word: str) -> str: ...  # noqa: N802


@lru_cache(maxsize=65536)
def _stem(word: str) -> str:
    # A stemmer holds the word it works on, so one is made for each: threads do not share it.
    stemmer = cast(_Stemmer, snowballstemmer.stemmer(ENGLISH))  # pyright: ignore[reportUnknownMemberType]
    return stemmer.stemWord(word)


def _key(word: str) -> str:
    """The word as stored. One over the limit is kept as its digest, never cut: two long addresses that begin alike stay
    two words. The `#` marks a digest: a word that begins with one is never split out of a text."""
    said = word.encode()
    return word if len(said) <= LONGEST else f"#{hashlib.sha256(said).hexdigest()}"


def words(text: str) -> Counter[str]:
    """Each word of `text`, cut to its stem, with the times it occurs. A hyphened word counts whole and in parts, an
    address with a path whole and by its host; a number, an email and an address are kept as written."""
    found: Counter[str] = Counter()

    def one(word: str) -> None:
        if any(sign.isdigit() for sign in word):
            found[word] += 1
        elif word not in _COMMON:
            found[_stem(word)] += 1

    for match in _TOKEN.finditer(unicodedata.normalize("NFKC", text).lower()):
        token = match.group()
        match match.lastgroup:
            case "word":
                one(token)
            case "hyphened":
                parts = token.split("-")
                if not all(part.isdigit() for part in parts):
                    found["-".join([*parts[:-1], _stem(parts[-1])])] += 1
                for part in parts:
                    one(part)
            case "address":
                address = token.removeprefix("https://").removeprefix("http://").rstrip(".,;:!?/")
                found[address] += 1
                host, path, _ = address.partition("/")
                if path:
                    found[host] += 1
            case _:
                found[token] += 1
    return Counter({_key(word): times for word, times in found.items()})
