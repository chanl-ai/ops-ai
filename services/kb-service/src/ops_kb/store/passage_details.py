"""The details a document's passages carry, from the columns of its source and the fields of the document. The store
writes them (`knowledge.py`) and the service reads them when it splits, so the rule is here, below both."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple, cast

from ops_ingest.metadata import MetadataMapping, Sensitivity, resolve_metadata
from ops_service_kit.http import JsonValue


class SourceAsSaved(NamedTuple):
    """What of a source decides the details its documents' passages take."""

    settings: dict[str, JsonValue] | None
    owner: str
    collection: str
    sensitivity: str


def mapped(source: SourceAsSaved) -> list[MetadataMapping]:
    """The source's mappings. No kind of source starts with any, so the saved settings hold all there are."""
    saved = (source.settings or {}).get("metadataMapping")
    return [MetadataMapping.model_validate(m) for m in cast(list[object], saved or [])]


def passage_details(source: SourceAsSaved, fields: Mapping[str, JsonValue] | None) -> dict[str, str]:
    """The source's mapping over the document's `fields`, with the source's collection as `department` and the higher
    of the source's and the mapped sensitivity."""
    return resolve_metadata(
        mapped(source),
        fields={k: str(v) for k, v in (fields or {}).items()},
        collection=source.collection,
        source_owner=source.owner,
        source_sensitivity=cast(Sensitivity, source.sensitivity),
    ).values
