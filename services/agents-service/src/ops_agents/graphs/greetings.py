# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A message made up only of greetings, thanks or goodbyes asks nothing, so the turn searches no knowledge base for it
and its reply needs no source. The whole message has to be such phrases: one word more, or a language not listed, and
it is searched like any other."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Final

from ops_service_kit.http import JsonValue

# Whole phrases, by language. Left out on purpose: a phrase that can answer a question ("yes", "ok", "no thanks",
# "morning"), and one that means something else in a language listed here (Danish "tak" is Polish for "yes").
PHRASES: Final[Mapping[str, Sequence[str]]] = {
    "en": (
        "hi", "hi there", "hello", "hello there", "hello again", "hey", "hey there", "good morning", "good afternoon",
        "good evening", "good day", "good night", "thanks", "thanks a lot", "thanks so much", "thanks again",
        "thanks for your help", "thanks for the help", "many thanks", "thank you", "thank you so much",
        "thank you very much", "thank you for your help", "thx", "cheers", "bye", "bye bye", "goodbye", "see you",
        "have a nice day", "have a good day", "have a great day", "have a good evening", "have a good weekend",
    ),
    "de": (
        "hallo", "guten tag", "guten morgen", "guten abend", "moin", "servus", "danke", "danke schön", "dankeschön",
        "danke sehr", "vielen dank", "tschüss", "auf wiedersehen", "schönen tag noch",
    ),
    "fr": ("bonjour", "bonsoir", "salut", "merci", "merci beaucoup", "merci bien", "au revoir", "bonne journée"),
    "es": (
        "hola", "buenos días", "buenas tardes", "buenas noches", "gracias", "muchas gracias", "adiós",
        "hasta luego",
    ),
    "pt": ("olá", "oi", "bom dia", "boa tarde", "boa noite", "obrigado", "obrigada", "muito obrigado",
           "muito obrigada", "tchau"),
    "it": ("ciao", "buongiorno", "buonasera", "grazie", "grazie mille", "arrivederci"),
    "nl": ("hoi", "goedemorgen", "goedemiddag", "goedenavond", "dank je", "dank je wel", "dank u wel", "bedankt",
           "tot ziens"),
    "sv": ("hej", "god morgon", "tack", "tack så mycket", "hej då"),
    "pl": ("dzień dobry", "cześć", "dziękuję", "dziękuję bardzo", "do widzenia"),
    "tr": ("merhaba", "günaydın", "teşekkürler", "teşekkür ederim"),  # noqa: RUF001
    "ru": ("привет", "здравствуйте", "добрый день", "спасибо", "большое спасибо", "до свидания"),
    "ar": ("مرحبا", "السلام عليكم", "شكرا", "شكرًا", "شكرا جزيلا"),
    "he": ("שלום", "תודה", "תודה רבה"),
    "hi": ("नमस्ते", "धन्यवाद"),
    "zh": ("你好", "您好", "谢谢", "謝謝", "再见"),
    "ja": ("こんにちは", "おはようございます", "こんばんは", "ありがとう", "ありがとうございます"),
    "ko": ("안녕하세요", "감사합니다"),
}  # fmt: skip

# The Latin, full-width and Arabic question marks.
_QUESTION = re.compile("[?\uff1f\u061f]")


def _words(text: str) -> tuple[str, ...]:
    """The words of `text` in one case. Letters, their marks and digits stay; punctuation and emoji part words."""
    plain = unicodedata.normalize("NFKC", text).casefold()
    # An emoji's variation selector counts as a mark, and would stand as a word of its own.
    kept = (c if unicodedata.category(c)[0] in "LMN" and not "\ufe00" <= c <= "\ufe0f" else " " for c in plain)
    return tuple("".join(kept).split())


# Longest first, so "thanks a lot" is taken whole.
_KNOWN = sorted({_words(p) for phrases in PHRASES.values() for p in phrases}, key=len, reverse=True)


def only_greets(message: str, agent: str) -> bool:
    """Whether `message` is nothing but greetings, thanks or goodbyes, said to `agent` by name or not."""
    left, name = _words(message), _words(agent)
    if name and left[-len(name) :] == name:
        left = left[: -len(name)]
    if not left or _QUESTION.search(message):
        return False
    while left:
        said = next((p for p in _KNOWN if left[: len(p)] == p), None)
        if said is None:
            return False
        left = left[len(said) :]
    return True


def was_asked(said: Sequence[Mapping[str, JsonValue]]) -> bool:
    """Whether the agent asked the person something since their last message, so that the next one may be the answer:
    a question mark in its reply, or a card of questions, which the history holds as a message before the reply."""
    since: list[str] = []
    for m in reversed(said):
        if m.get("role") != "assistant":
            break
        since.append(str(m.get("content") or ""))
    return len(since) > 1 or any(_QUESTION.search(text) for text in since)
