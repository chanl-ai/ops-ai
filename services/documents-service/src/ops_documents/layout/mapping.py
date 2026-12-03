# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The language model maps word ids to fields; the value is built from those words, never from the model's text."""

from __future__ import annotations

from typing import Any, Protocol

from ops_documents.layout.words import Page


class Language(Protocol):
    def map(self, definitions: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[str, list[str]]: ...


def extract(
    pages: list[Page], definitions: list[dict[str, Any]], language: Language, *, floor: float
) -> dict[str, dict[str, Any]]:
    raise NotImplementedError
