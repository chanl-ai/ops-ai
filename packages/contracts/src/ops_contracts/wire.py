"""The bases every shared shape builds on. They sit below ops_service_kit, so a reply shape here cannot subclass the
kit's `Out`; the kit's reply check counts a `ServiceShape` as one (ops_service_kit/contract.py, `_out`)."""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic.alias_generators import to_camel


class WireModel(BaseModel):
    """camelCase on the wire, snake_case in Python, unknown fields refused so a renamed console field fails loudly."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    def wire(self) -> dict[str, JsonValue]:
        """The JSON the console reads: aliases, and optional fields left out rather than sent as null."""
        return cast(dict[str, JsonValue], self.model_dump(mode="json", by_alias=True, exclude_none=True))


class ServiceShape(WireModel):
    """A shape one service sends and another reads. Every field is sent, defaulted ones too: dump it with
    `model_dump(by_alias=True)`, never `wire()`, which drops a None. Its schema therefore lists each field as required
    and a reader finds it present."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class ReplyShape(WireModel):
    """A shape a public route answers, whole or nested: frozen like the kit's `Out`, and every field sent, so the
    document lists each one as required and a reply never leaves one out. `wire()` therefore keeps a None as null."""

    # Frozen in its config, not as a class keyword: pyright would then refuse the thread read's unfrozen draft of a
    # message (agents-service api/chat_threads.py, MessageDraft), and pydantic refuses an assignment either way.
    # A WireModel, not a ServiceShape: a reply goes to a client, so the shared-shape scan between services skips it.
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)

    def wire(self) -> dict[str, JsonValue]:
        return cast(dict[str, JsonValue], self.model_dump(mode="json", by_alias=True))
