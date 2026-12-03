# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Flagged regions: only these go to the vision model."""

from __future__ import annotations

from typing import Any, Protocol

from ops_documents.layout.words import Page, Region


class Vision(Protocol):
    def look(self, region: Region, page: Page) -> dict[str, Any]: ...


def read(page: Page, vision: Vision) -> list[dict[str, str]]:
    raise NotImplementedError
