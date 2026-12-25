"""A source's settings for every stage it owns: how its files are read, how they are cleaned and split, which items
it takes in and what metadata each piece carries. They live in the source's `settings` column, are validated when
saved, and are applied by the stage that owns each part: reading by documents-service with the source's OCR mode,
cleaning and splitting by `ops_ingest`, rules at sync.

A source made before its settings were saved answers with its kind's defaults, so what the console shows is what a
sync applies. `index_key` is the digest an item records as `indexed_with`: an item whose digest differs was split
under older settings and is rebuilt from its stored reading."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Literal, NamedTuple, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from ops_ingest import IngestSettings, InvalidIngestError, validate_settings
from ops_ingest.metadata import MappingError, MetadataMapping, Sensitivity, resolve_metadata, validate_mapping
from ops_ingest.models import AI_STEPS, IngestStrategy
from ops_ingest.rules import Rule, RuleError, validate_rule
from ops_ingest.split import DOCUMENTS_SPLIT, LEGACY_DOCUMENTS_SPLIT, ai_step_allowed, preset_for
from ops_service_kit.http import JsonValue
from ops_store.schedule import InvalidSchedule, checked

OcrMode = Literal["off", "auto", "always"]


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class Parsing(_Model):
    """How documents-service reads the source's files. Vision (a model transcribing page images) is not offered."""

    ocr: OcrMode = "auto"
    tables: bool = True
    vision: Literal[False] = False


class Cleaning(_Model):
    """What is removed between reading and splitting. Furniture and main content act on the blocks the reading marked,
    so changing them splits the stored reading again and reads nothing."""

    furniture: bool = False
    main_content: bool = False
    site_repeats: bool = False
    duplicates: Literal["flag", "skip"] = "flag"


class SourceSettings(_Model):
    parsing: Parsing = Field(default_factory=Parsing)
    cleaning: Cleaning = Field(default_factory=Cleaning)
    ingest: IngestSettings
    rules: list[Rule] = Field(default_factory=list[Rule])
    metadata_mapping: list[MetadataMapping] = Field(default_factory=list[MetadataMapping])
    # When it syncs on its own (ops_store.schedule); None: the kind's default (a plugin's own schedule for its source).
    schedule: dict[str, JsonValue] | None = None
    # The most one sync or rebuild may spend on model calls for its AI steps, in the environment's currency;
    # models-service refuses past it from what it recorded, and the rest of the pieces are indexed without them.
    ai_ceiling: float = Field(default=5.0, ge=0.1, le=500.0)


class InvalidSettings(ValueError):
    """A settings change the API refuses with `invalid_settings`; the message names the setting."""


# What a file source splits by: sections at their headings with the title and section path on each piece, and one piece
# per row for each lookup table. `table_rows=False` (the environment's kb_table_rows_default) gives the steps every
# file source was indexed with before rows became pieces, which an item that recorded no settings was built with.
FILE_SPLIT: list[IngestStrategy] = list(DOCUMENTS_SPLIT)


def preset_of(strategies: list[IngestStrategy], *, table_rows: bool = True) -> str:
    """The preset label for a source's steps: the one preset whose steps they are, else `custom`. The headings-only
    steps belong to no preset. With rows off they are the default every file source starts on, so they read as
    Documents; with rows on they are a source's own split and read as `custom`, never as a preset guessed from them."""
    if not table_rows and set(strategies) - {"card"} == set(LEGACY_DOCUMENTS_SPLIT):
        return "documents"
    return preset_for(strategies)


# Kinds whose content is pages of a site or an app, where menus, footers and banners are noise.
WEB_KINDS = ("web",)
CONNECTOR_KINDS = ("tool",)
# Kinds a person adds files, pushed items or typed text to.
ADDED_KINDS = ("file", "push", "text")


def defaults(kind: str, *, ocr: str = "auto", model: str = "bank-standard", table_rows: bool = True) -> SourceSettings:
    """A new source's settings for its kind; `ocr` and `table_rows` are the environment's defaults (kb_ocr and
    kb_table_rows_default)."""
    web = kind in WEB_KINDS
    connector = kind in CONNECTOR_KINDS
    file_split = FILE_SPLIT if table_rows else LEGACY_DOCUMENTS_SPLIT
    strategies: list[IngestStrategy] = ["clean", "structure", "context_headers"] if web else list(file_split)
    ingest = IngestSettings.model_validate(
        {
            "preset": preset_of(strategies, table_rows=table_rows),
            "strategies": strategies,
            "size": 400,
            "overlap": 40,
            "childSize": 120,
            "questionsPerSection": 3,
            "model": model,
        }
    )
    cleaning = Cleaning(furniture=web or connector, main_content=web, site_repeats=web)
    return SourceSettings(parsing=Parsing(ocr=cast(OcrMode, ocr)), cleaning=cleaning, ingest=ingest)


def offered(kind: str, *, ocr: str = "auto", table_rows: bool = True) -> SourceSettings:
    """What Add source starts a new source of `kind` with: its defaults with the document card chosen and, for the
    kinds a person adds files or text to, page furniture removed and main content only. A source saved without
    settings reads `defaults`, so neither its steps nor its cleaning change under it."""
    base = defaults(kind, ocr=ocr, table_rows=table_rows)
    cleaning = base.cleaning
    if kind in ADDED_KINDS:
        # An HTML file someone uploads or pushes is a page of some site: it is cleaned as a website's page is. Only
        # HTML readings carry the marks these two act on. The split's clean step follows the furniture switch
        # (`split_settings`), so short boilerplate lines go from every file of the source, whatever its type.
        cleaning = cleaning.model_copy(update={"furniture": True, "main_content": True})
    return base.model_copy(
        update={
            "cleaning": cleaning,
            "ingest": base.ingest.model_copy(update={"strategies": [*base.ingest.strategies, "card"]}),
        }
    )


def legacy_key(kind: str, *, ocr: str = "auto") -> str:
    """The `index_key` of a source of `kind` with the defaults it had before table rows, which an item that recorded no
    `indexed_with` was built under. It stays this key whatever the defaults become, so the item reads as built under
    other settings once they change, and is rebuilt."""
    return index_key(defaults(kind, ocr=ocr, table_rows=False))


def stored(
    kind: str, raw: dict[str, JsonValue] | None, *, ocr: str = "auto", table_rows: bool = True
) -> SourceSettings:
    """The source's saved settings over its kind's defaults."""
    base = defaults(kind, ocr=ocr, table_rows=table_rows)
    if not raw:
        return base
    out = SourceSettings.model_validate({**wire(base), **raw})
    # The preset is only a label for the steps, so it is read from them: a source saved under an older label shows
    # the one its steps match.
    ingest = out.ingest.model_copy(update={"preset": preset_of(out.ingest.strategies, table_rows=table_rows)})
    return out.model_copy(update={"ingest": ingest})


class SourceAsSaved(NamedTuple):
    """What of a source decides the details its documents' passages take."""

    type: str
    config: Mapping[str, JsonValue] | None
    settings: dict[str, JsonValue] | None
    owner: str
    collection: str
    sensitivity: str


def kind_of_source(source_type: str, config: Mapping[str, JsonValue] | None) -> str:
    """The kind a source's defaults are chosen by: a plugin source whose items are one website's pages is `web`."""
    return "web" if source_type == "tool" and (config or {}).get("site") else source_type


def passage_details(source: SourceAsSaved, fields: Mapping[str, JsonValue] | None) -> dict[str, str]:
    """The details a document's passages carry: the source's mapping over the document's `fields`, with the source's
    collection as `department` and the higher of the source's and the mapped sensitivity."""
    saved = stored(kind_of_source(source.type, source.config), source.settings)
    return resolve_metadata(
        saved.metadata_mapping,
        fields={k: str(v) for k, v in (fields or {}).items()},
        collection=source.collection,
        source_owner=source.owner,
        source_sensitivity=cast(Sensitivity, source.sensitivity),
    ).values


def wire(s: SourceSettings) -> dict[str, JsonValue]:
    return s.model_dump(by_alias=True, mode="json")


# A website is checked once a day by default; files sync when someone asks.
WEB_SCHEDULE: dict[str, JsonValue] = {"kind": "daily", "time": "02:00", "tz": "UTC"}


def merged(current: SourceSettings, patch: dict[str, JsonValue], *, table_rows: bool = True) -> SourceSettings:
    """`current` with the parts `patch` names replaced (a nested part merged key by key), validated as a whole.
    The AI-step approval is the knowledge owner's decision on its own route, so a settings save never changes it;
    an AI step added since the approval waits for it again."""
    data = wire(current)
    for key, value in patch.items():
        if key == "schedule":
            # A schedule is replaced whole: a daily one's time means nothing to an hourly one.
            data[key] = value
        elif isinstance(value, dict) and isinstance(part := data.get(key), dict):
            data[key] = {**part, **value}
        else:
            data[key] = value
    if isinstance(ingest := data.get("ingest"), dict):
        ingest["approval"] = current.ingest.approval.model_dump(by_alias=True, mode="json")
        ingest.pop("preset", None)
    try:
        out = SourceSettings.model_validate(data)
        # The preset is read from the steps, as `stored` does.
        label = preset_of(out.ingest.strategies, table_rows=table_rows)
        out = out.model_copy(update={"ingest": out.ingest.model_copy(update={"preset": label})})
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise InvalidSettings(f"{where}: {first['msg']}") from e
    # Checked when a save sends rules: one saved earlier is not read again, so its source's other settings still save.
    for n, rule in enumerate(out.rules if "rules" in patch else []):
        try:
            validate_rule(rule)
        except RuleError as e:
            raise InvalidSettings(f"rules.{n}.{to_camel(rule.field)}: {e}") from e
    try:
        validate_settings(out.ingest)
        for m in out.metadata_mapping:
            validate_mapping(m)
        if out.schedule is not None:
            out.schedule = checked(out.schedule)
    except (InvalidIngestError, MappingError, InvalidSchedule) as e:
        raise InvalidSettings(str(e)) from e
    added = [s for s in out.ingest.strategies if s in AI_STEPS and s not in out.ingest.approval.approved_steps]
    if added and out.ingest.approval.status != "pending":
        out.ingest.approval.status = "pending"
    return out


def split_settings(s: SourceSettings) -> IngestSettings:
    """The split as it runs. The boilerplate lines (`clean`) follow the page furniture switch: cleaned with it, and
    kept when it is off, whatever the steps name, so the switch never says a page is indexed whole when it is not."""
    steps = s.ingest.strategies
    if s.cleaning.furniture and "clean" not in steps:
        return s.ingest.model_copy(update={"strategies": ["clean", *steps]})
    if not s.cleaning.furniture and "clean" in steps:
        return s.ingest.model_copy(update={"strategies": [x for x in steps if x != "clean"]})
    return s.ingest


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def index_key(s: SourceSettings, repeats: list[str] | None = None) -> str:
    """What an item's pieces depend on beyond its reading: cleaning, splitting, the AI steps approved (not the card,
    which changes no piece), metadata, and (with lines repeated across the site dropped) which lines those are. Rules
    decide which items are in, not how one is split, so they are not part of it."""
    ingest = s.ingest.model_dump(mode="json", exclude={"approval"})
    ingest["strategies"] = [x for x in s.ingest.strategies if x != "card"]
    on = [x for x in AI_STEPS if x in s.ingest.approval.approved_steps and ai_step_allowed(s.ingest, x, preview=False)]
    approved = sorted(x for x in on if x != "card")
    return _digest(
        {
            "cleaning": s.cleaning.model_dump(mode="json"),
            "ingest": ingest,
            "approved": approved,
            "metadata": [m.model_dump(mode="json", by_alias=True) for m in s.metadata_mapping],
            **({"repeats": repeats} if s.cleaning.site_repeats and repeats else {}),
        }
    )


Rebuild = Literal["none", "split", "read"]
Effect = Literal["read", "split", "sync", "kept", "label"]

# What each setting a source keeps does once saved, the one place that says so: `read` reads every file again, `split`
# splits the stored readings again (both a rebuild in the background, which rebuild_for starts), `sync` is read by the
# next sync, `kept` is stored with nothing reading it yet, so the console offers no control for it, and `label` is read
# from other settings, so a save of it alone changes nothing. Every field of SourceSettings is listed, and
# test_source_settings checks each effect against what the code does with a change.
EFFECTS: dict[str, Effect] = {
    "parsing.ocr": "read",
    "parsing.tables": "kept",
    "parsing.vision": "kept",
    "cleaning.furniture": "split",
    "cleaning.main_content": "split",
    "cleaning.site_repeats": "split",
    "cleaning.duplicates": "split",
    "ingest.preset": "label",
    "ingest.strategies": "split",
    "ingest.size": "split",
    "ingest.overlap": "split",
    "ingest.child_size": "split",
    "ingest.questions_per_section": "split",
    "ingest.columns": "split",
    "ingest.model": "split",
    "ingest.approval": "split",
    "rules": "sync",
    "metadata_mapping": "split",
    "schedule": "sync",
    "ai_ceiling": "sync",
}


def setting(s: SourceSettings, path: str) -> object:
    """The value at an EFFECTS path, as JSON."""
    value: object = s
    for name in path.split("."):
        value = getattr(value, name)
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else value


def rebuild_for(before: SourceSettings, after: SourceSettings) -> Rebuild:
    """What a settings change runs again: a reading again when a setting it changes is `read` in EFFECTS, a split
    again when what the pieces are built from changed (index_key, made of the `split` settings; an AI step not yet
    approved changes nothing), else nothing now."""
    changed = {EFFECTS[path] for path in EFFECTS if setting(before, path) != setting(after, path)}
    if "read" in changed:
        return "read"
    if index_key(before) != index_key(after):
        return "split"
    return "none"
