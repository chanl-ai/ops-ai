# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Reading a source through its connection's tools, shared by every service that does: knowledge today, Files next.

The loop lists what changed since the saved place with every page read, compares markers with what the reading
service holds, and fetches the changed items a few at once and paced. The reading service keeps the place and its
items behind the state port (`SourceState`) and decides what a fetched item becomes. The roles a source answers are
in `ops_sources.contract`."""

from .contract import (
    AT_ONCE,
    FETCH_TRIES,
    INPUT_TYPES,
    PASSING,
    RECONNECT,
    TEAM_SIGN_IN,
    TOO_LARGE,
    Answer,
    Declared,
    FoundPlace,
    SourceError,
    SourceTools,
    access_list,
    listing_of,
    places_of,
    refusal_of,
    source_values,
)
from .fetching import GONE_TWICE, Fetched, Fetcher, OnItem, Pacer
from .listing import FULL_EVERY, MAX_PAGES, OVERLAP, STALE_CURSOR, Listing, read_changes, refuse_while_disconnected
from .places import find_places
from .reader import ToolReader
from .state import Held, Place, Reader, SourceState

__all__ = [
    "AT_ONCE",
    "FETCH_TRIES",
    "FULL_EVERY",
    "GONE_TWICE",
    "INPUT_TYPES",
    "MAX_PAGES",
    "OVERLAP",
    "PASSING",
    "RECONNECT",
    "STALE_CURSOR",
    "TEAM_SIGN_IN",
    "TOO_LARGE",
    "Answer",
    "Declared",
    "Fetched",
    "Fetcher",
    "FoundPlace",
    "Held",
    "Listing",
    "OnItem",
    "Pacer",
    "Place",
    "Reader",
    "SourceError",
    "SourceState",
    "SourceTools",
    "ToolReader",
    "access_list",
    "find_places",
    "listing_of",
    "places_of",
    "read_changes",
    "refusal_of",
    "refuse_while_disconnected",
    "source_values",
]
