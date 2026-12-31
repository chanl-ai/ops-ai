"""The job that indexes the documents waiting on one file once documents-service has read it: its kind, and what its
key says. One row per file for a plain reading, opened again each time a document waits on the file. A reading a retry
described more of has a row of its own per event, so a second retry is not lost while the first one is indexed."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

READING_JOB = "reading"
_PART = "|"
# The parts of a settings key an item is matched on: OCR mode, language and picture level.
_MATCHED = 3


@dataclass(frozen=True)
class ReadingJob:
    file_id: str
    # The reader version and settings key of a reading a retry described more of.
    redescribed: tuple[str, str] | None = None
    # Which retry it was, from its event's key.
    event: str = ""

    @classmethod
    def after(cls, file_id: str, redescribed: tuple[str, str] | None, event_key: str) -> ReadingJob:
        """The job a reading's event asks for."""
        if redescribed is None:
            return cls(file_id)
        version, settings = redescribed
        matched = ":".join(settings.split(":")[:_MATCHED])
        return cls(file_id, (version, matched), hashlib.sha256(event_key.encode()).hexdigest()[:16])

    @classmethod
    def of(cls, key: str) -> ReadingJob:
        file_id, *rest = key.split(_PART)
        if not rest:
            return cls(file_id)
        version, settings, event = rest
        return cls(file_id, (version, settings), event)

    @property
    def key(self) -> str:
        return self.file_id if self.redescribed is None else _PART.join((self.file_id, *self.redescribed, self.event))
