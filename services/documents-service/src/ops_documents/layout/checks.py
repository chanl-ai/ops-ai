# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Checks on what was read: column sums, real dates, units by row."""

from __future__ import annotations

from typing import Any

from ops_documents.layout.words import Page


def column_sums(page: Page) -> list[dict[str, str]]:
    raise NotImplementedError


def units(got: dict[str, dict[str, Any]], definitions: list[dict[str, Any]]) -> list[str]:
    raise NotImplementedError


def dates(got: dict[str, dict[str, Any]], definitions: list[dict[str, Any]]) -> list[str]:
    raise NotImplementedError
