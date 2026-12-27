"""Agent lifecycle, chat and test over the generated agents operations."""

from __future__ import annotations

import asyncio
import enum
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast

from ._io import Definition, load_definition
from ._transport import iter_pages, iter_pages_async, iter_rows, iter_rows_async
from .errors import AmbiguousName, NotFound

_BACKGROUND: set[asyncio.Task[None]] = set()

PLANNED = "This command is planned; the public API for it is not shipped."
SPEC_VERSION = "ops.ai/v2"


class _Unset(enum.Enum):
    """An argument left out, which is not None: None is sent, and clears."""

    UNSET = enum.auto()


_UNSET = _Unset.UNSET


def _governance_body(**fields: str | _Unset | None) -> dict[str, str | None]:
    return {key: value for key, value in fields.items() if not isinstance(value, _Unset)}


def _agent_graph(id: str) -> str:
    """A published agent's graph is `agent:<id>`; the public chat call takes the agent id."""
    return id if id.startswith("agent:") else f"agent:{id}"


CREATE_KEYS = ("name", "role", "instructions", "model", "channels", "protection", "templateId")
UPDATE_KEYS = (
    "name",
    "role",
    "instructions",
    "model",
    "channels",
    "toolIds",
    "collections",
    "limits",
    "guardrails",
    "memory",
    "brief",
    "promptMode",
    "patterns",
    "modelSettings",
)


def _agent_body(source: Definition) -> dict[str, Any]:
    data = load_definition(source)
    return {key: data[key] for key in CREATE_KEYS if key in data and data[key] is not None}


def _update_body(data: dict[str, Any]) -> dict[str, Any]:
    return {key: data[key] for key in UPDATE_KEYS if key in data}


def based(fields: dict[str, Any], read: dict[str, Any]) -> dict[str, Any]:
    """`fields` naming the copy they were made on: the `version` and `digest` of the agent or skill as `read`. The
    service refuses a save made from an older copy (`stale_base`), so it never writes over a change saved since."""
    return {**fields, "baseVersion": read["version"], "baseDigest": read["digest"]}


# What PATCH /v1/agents/{id} still saves. Every other field is part of the agent's spec, saved with PUT /spec; PATCH
# refuses one with 422 `use_spec`.
PATCH_KEYS = frozenset({"name", "note", "templateId", "protection"})
# Old agent fields the spec holds in another shape (patterns became `loop`), so they cannot be written over it as given.
RESHAPED_KEYS = frozenset({"patterns", "guardrails", "limits"})
# The brief's fixed headings in its order: (field of an agent's brief, section kind and heading in the spec).
BRIEF_SECTIONS = (
    ("purpose", "purpose", "Purpose"),
    ("goal", "goal", "Goal"),
    ("howToAnswer", "how_to_answer", "How to answer"),
    ("handOff", "hand_off", "Hand off when"),
    ("examples", "examples", "Examples"),
    ("never", "never", "Never"),
    ("success", "success", "Success checks"),
)


def _with_id(id: str, saved: Any) -> Any:
    # A save through the spec answers the spec view, which names no agent; the caller of apply needs its id.
    return {**saved, "id": id} if isinstance(saved, dict) and "id" not in saved else saved


def _brief_sections(brief: dict[str, Any], labels: dict[str, str] | None = None) -> dict[str, Any]:
    """An agent's brief (one field per heading, lists one item a line) as the spec's sections, as the service converts
    a stored brief (agent_spec.py `spec_brief`). A section with no name is headed by its label in the workspace's list
    (`labels`, id to label), as the brief editor heads it."""
    sections: list[dict[str, Any]] = []
    for field_name, kind, heading in BRIEF_SECTIONS:
        value = brief.get(field_name)
        text = "\n".join(str(v) for v in value) if isinstance(value, list) else str(value or "")
        if text.strip():
            sections.append({"kind": kind, "heading": heading, "text": text})
    for added in brief.get("sections") or []:
        kind = str(added.get("kind") or "custom")
        heading = added.get("name") or (labels or {}).get(kind) or kind
        sections.append({"kind": kind, "heading": str(heading), "text": str(added.get("text") or "")})
    return {"sections": sections}


def _unnamed_sections(fields: dict[str, Any]) -> bool:
    """Whether `fields` holds a brief with a section saved without a name, whose heading needs the workspace's list."""
    brief = fields.get("brief")
    if not isinstance(brief, dict):
        return False
    return any(not s.get("name") and s.get("kind") not in (None, "custom") for s in brief.get("sections") or [])


def _labels(listing: dict[str, Any]) -> dict[str, str]:
    return {str(s["id"]): str(s["label"]) for s in listing.get("sections") or [] if s.get("id") and s.get("label")}


def _spec_change(fields: dict[str, Any], labels: dict[str, str] | None = None) -> dict[str, Any] | None:
    """The spec keys `fields` sets, or None when PATCH can save them all. The old agent fields keep their names in the
    spec (role, instructions, model, collections...), so they are written over the spec as read; a brief is written
    as the spec's sections."""
    moved = {k: v for k, v in fields.items() if k not in PATCH_KEYS}
    if not moved:
        return None
    brief = moved.get("brief")
    if isinstance(brief, dict) and any(f in brief for f, _, _ in BRIEF_SECTIONS):
        moved["brief"] = _brief_sections(cast(dict[str, Any], brief), labels)
    if reshaped := sorted(k for k in RESHAPED_KEYS if k in moved):
        raise ValueError(
            f"{', '.join(reshaped)} take a different shape in the spec: export the agent, edit the file and apply it."
        )
    if mixed := sorted(k for k in ("templateId", "protection") if k in fields):
        raise ValueError(f"Save {', '.join(mixed)} on their own: they are not part of the spec.")
    return {**moved, **({"name": fields["name"]} if "name" in fields else {})}


def _read(base: dict[str, Any] | None) -> bool:
    # A list row carries no digest, so it cannot name a copy.
    return bool(base and base.get("digest"))


def _is_spec(data: dict[str, Any]) -> bool:
    """An agent spec document (docs/design/agents-v2/agent-spec-file.md) names its apiVersion."""
    return data.get("apiVersion") == SPEC_VERSION


def _applied(action: str, agent_id: str, version: int) -> dict[str, Any]:
    return {"action": action, "agentId": agent_id, "version": version}


def _eval_body(cases: Any, trigger: str | None) -> dict[str, Any]:
    """The eval-run body: no cases runs the saved ones, so `cases` is left out rather than sent empty."""
    body: dict[str, Any] = {}
    if cases is not None:
        body["cases"] = cases["cases"] if isinstance(cases, dict) and "cases" in cases else cases
    if trigger is not None:
        body["trigger"] = trigger
    return body


def _draft_body(
    description: str,
    *,
    draft: Definition | None,
    accepted: list[str] | None,
    skipped: list[str] | None,
    message: str | None,
    agent_id: str | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"description": description, "accepted": accepted or [], "skipped": skipped or []}
    if draft is not None:
        body["draft"] = load_definition(draft)
    if message is not None:
        body["message"] = message
    if agent_id is not None:
        body["agentId"] = agent_id
    return body


class Agents:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, **query: Any) -> Iterator[Any]:
        return iter_pages(self._raw.agents.agents_list, **query)

    def get(self, id: str) -> Any:
        return self._raw.agents.agents_get(id)

    def create(self, body: Any) -> Any:
        return self._raw.agents.agents_create(body)

    def validate(self, definition: Definition) -> dict[str, Any]:
        """Local required-field checks. The service validates again on apply."""
        data = load_definition(definition)
        missing = [key for key in ("name", "role") if not data.get(key)]
        checks = [
            {
                "code": "missing_field",
                "field": key,
                "message": f"{key} is required",
                "level": "error",
            }
            for key in missing
        ]
        return {"ok": not checks, "checks": checks}

    def find(self, name: str) -> list[Any]:
        """Every agent with exactly this name, as `list` shows it; an empty list when none. A name is not unique, so
        no one of them is picked: choose by id."""
        return [agent for agent in self.list(search=name, page_size=50) if agent.get("name") == name]

    def _only(self, name: str) -> Any:
        """The one agent with this name, None when there is none; two or more raise AmbiguousName. A failed lookup
        raises its error, so nothing is created on a guess."""
        matches = self.find(name)
        if len(matches) > 1:
            raise AmbiguousName(name, matches)
        return matches[0] if matches else None

    def delete(self, id: str) -> Any:
        """Deletes the agent. The route refuses while another resource still uses it."""
        return self._raw.agents.agents_delete(id)

    def update(self, id: str, fields: dict[str, Any], *, base: dict[str, Any] | None = None) -> Any:
        """Saves `fields` on the agent's draft. A rename alone is a PATCH; any field of what the agent does (role,
        instructions, model, collections...) is written over its spec and saved with PUT /spec, answering the spec
        view. `base` is the agent as last read, naming the copy the change was made on; left out, the agent is read
        first. A save from an older copy is refused with `stale_base`."""
        read = base if _read(base) else self.get(id)
        change = _spec_change(fields, _labels(self.instruction_sections()) if _unnamed_sections(fields) else None)
        if change is None:
            return self._raw.agents.agents_update(id, based(fields, read))
        spec = {**self.spec(id)["spec"], **change}
        if "brief" in change and "instructions" not in change:
            # A spec holds instructions or a brief; a brief given writes the instructions from it.
            spec.pop("instructions", None)
            spec.setdefault("promptMode", "brief")
        return self.save_spec(id, spec, base=read, note=str(fields.get("note") or ""))

    def spec(self, id: str, *, version: int | None = None) -> dict[str, Any]:
        """The agent as a spec document, with the `version` and `digest` a save names as its base."""
        return self._raw.agents.agents_read_spec(id, version=version)  # type: ignore[no-any-return]

    def validate_spec(self, spec: Definition) -> dict[str, Any]:
        """Every rule a save checks, with nothing saved: `ok` and each problem with its JSON pointer."""
        return self._raw.agents.agents_validate_spec({"spec": load_definition(spec)})  # type: ignore[no-any-return]

    def diff(self, id: str, spec: Definition, *, against: str = "draft") -> dict[str, Any]:
        """What saving `spec` would change on the draft (or the live version), one change per JSON pointer."""
        body = {"spec": load_definition(spec), "against": against}
        return self._raw.agents.agents_diff_spec(id, body)  # type: ignore[no-any-return]

    def draft(
        self,
        description: str,
        *,
        draft: Definition | None = None,
        accepted: list[str] | None = None,
        skipped: list[str] | None = None,
        message: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """A draft spec from a description, nothing saved: the `spec`, one section per part with why it was drafted,
        the drafter's `reply` and its `usage`. To revise, pass the current `draft`; parts in `accepted` come back as
        given and parts in `skipped` stay empty."""
        body = _draft_body(
            description, draft=draft, accepted=accepted, skipped=skipped, message=message, agent_id=agent_id
        )
        return self._raw.agents.agents_draft_spec(body)  # type: ignore[no-any-return]

    def try_spec(self, spec: Definition, say: str) -> dict[str, Any]:
        """One test turn of an unsaved spec, with no thread kept: a write is never sent (`wouldPause` says where a live
        turn would wait) and a hand-over is reported in `handoff` without running the target."""
        return self._raw.agents.agents_try_spec({"spec": load_definition(spec), "say": say})  # type: ignore[no-any-return]

    def loops(self) -> list[dict[str, Any]]:
        """The loop kinds a spec may name, with what each needs."""
        return self._raw.agents.agents_list_loops()  # type: ignore[no-any-return]

    def save_spec(self, id: str, spec: Definition, *, base: dict[str, Any], note: str = "") -> dict[str, Any]:
        """Saves `spec` as the draft. `base` is the spec view it was made on; a newer copy raises StaleBase."""
        body = {"spec": load_definition(spec), "baseVersion": base["version"], "baseDigest": base["digest"]}
        if note:
            body["note"] = note
        return self._raw.agents.agents_save_spec(id, body)  # type: ignore[no-any-return]

    def _spec_of(self, data: dict[str, Any], id: str | None = None) -> dict[str, Any] | None:
        wanted = id or data.get("id")
        if wanted:
            try:
                return self.spec(str(wanted))
            except NotFound:
                if id:
                    raise
        named = self._only(str(data.get("name") or "")) if data.get("name") else None
        return self.spec(str(named["id"])) if named else None

    def apply_spec(self, spec: Definition, *, id: str | None = None, note: str = "") -> dict[str, Any]:
        """Creates the agent from `spec` (a dict, a YAML or JSON file, or its text), or saves it on the agent with the
        `id` given, else the spec's own id, else the one agent with its name, based on the copy read here. Two agents
        with the name raise AmbiguousName. A spec that changes nothing saves nothing. Answers `action` (created, saved
        or unchanged), `agentId` and `version`."""
        data = load_definition(spec)
        current = self._spec_of(data, id)
        if current is None:
            made = self._raw.agents.agents_create({"spec": data})
            return _applied("created", str(made["id"]), int(made["version"]))
        aid = str(current["agentId"])
        if not self.diff(aid, data)["changes"]:
            return _applied("unchanged", aid, int(current["version"]))
        saved = self.save_spec(aid, data, base=current, note=note)
        return _applied("saved", aid, int(saved["version"]))

    def apply(self, definition: Definition) -> Any:
        data = load_definition(definition)
        if _is_spec(data):
            return self.apply_spec(data)
        current = None
        wanted = data.get("id") or data.get("slug")
        if wanted:
            try:
                current = self.get(str(wanted))
            except NotFound:
                current = None
        if current is None and data.get("name"):
            current = self._only(str(data["name"]))
        if current:
            return _with_id(str(current["id"]), self.update(str(current["id"]), _update_body(data), base=current))
        created = self._raw.agents.agents_create(_agent_body(definition))
        extra = _update_body(data)
        extra = {key: extra[key] for key in extra if key not in CREATE_KEYS}
        if extra and created.get("id"):
            return _with_id(str(created["id"]), self.update(str(created["id"]), extra, base=created))
        return created

    def publish(self, id: str, *, note: str = "", version: int | None = None) -> Any:
        agent = self.get(id)
        pin = version if version is not None else agent.get("version")
        return self._raw.agents.agents_request_publish(id, {"note": note, "version": pin})

    def tool_options(self, search: str | None = None) -> list[dict[str, Any]]:
        """The operations an agent may be granted: published ones, as the agent page's picker lists them."""
        return list(iter_rows(self._raw.agents.agents_tool_options, search=search, limit=50))

    def tool_apps(self, agent_id: str, **query: Any) -> Any:
        """One page of the apps whose tools the agent may be granted (`search`, `granted`, `cursor`, `limit`).

        `search` also matches tool text and names the matching tools in `matches`.
        """
        return self._raw.agents.agents_tool_apps(agent_id, **query)

    def tool_app_tools(self, agent_id: str, app_id: str, **query: Any) -> Any:
        """One page of one app's tools for the agent (`search`, `granted`, `cursor`, `limit`)."""
        return self._raw.agents.agents_app_tools(agent_id, app_id, **query)

    def grant_tools(self, id: str, tools: list[str]) -> Any:
        """Adds tools (their ids from `tool_options`) to the agent's draft, keeping the ones it holds. Publish it
        for the grant to take effect."""
        agent = self.get(id)
        held = list(agent.get("toolIds") or [])
        wanted = held + [t for t in tools if t not in held]
        return self.update(id, {"toolIds": wanted}, base=agent)

    def references(self, search: str = "", *, for_agent: str, **query: Any) -> Any:
        """What the agent's brief can mention with @, grouped by kind; each item says whether the agent holds it.
        `ids` (`kind:id` each) answers the labels of what a saved text names."""
        asked = {k: v for k, v in {"search": search or None, **query}.items() if v is not None}
        return self._raw.agents.agents_references_search(for_agent=for_agent, **asked)

    def add_reference(self, id: str, kind: str, ref_id: str) -> Any:
        """Grants the agent a tool, knowledge base, skill, agent or workflow its brief mentions, as a new draft. A
        skill brings the tools and knowledge bases it names. `added` is empty when the agent already held it."""
        return self._raw.agents.agents_add_reference(id, {"kind": kind, "id": ref_id})

    def publish_check(self, id: str, *, version: int | None = None) -> Any:
        """What stops the agent's newest draft from being published, each problem with the field it is in."""
        pin = version if version is not None else self.get(id).get("version")
        return self._raw.agents.agents_publish_check(id, version=pin)

    def instruction_sections(self) -> dict[str, Any]:
        """The workspace's instruction section list: the stored one, or the default. Any signed-in person reads it."""
        return self._raw.agents.agents_get_instruction_sections()  # type: ignore[no-any-return]

    def set_instruction_sections(self, listing: dict[str, Any]) -> dict[str, Any]:
        """Replaces the list (needs settings.manage). The server holds up to 8 presets per section and 40 sections."""
        return self._raw.agents.agents_put_instruction_sections(listing)  # type: ignore[no-any-return]

    def reset_instruction_sections(self) -> dict[str, Any]:
        """Brings the default list back and returns it (needs settings.manage)."""
        return self._raw.agents.agents_reset_instruction_sections()  # type: ignore[no-any-return]

    def set_governance(
        self,
        id: str,
        *,
        owner: str | _Unset | None = _UNSET,
        sponsor: str | _Unset | None = _UNSET,
        data_class: str | _Unset | None = _UNSET,
    ) -> Any:
        """Sets the agent's owner and sponsor (an email of an active member of its team) and declared data class
        (`public`, `internal`, `confidential` or `restricted`). An argument left out stays as it is and None clears it.
        No draft is saved and what is live does not change. Answers the agent with its `governance`."""
        body = _governance_body(owner=owner, sponsor=sponsor, dataClass=data_class)
        return self._raw.agents.agents_set_governance(id, body)

    def pause(self, id: str) -> Any:
        return self._raw.agents.agents_set_paused(id, {"paused": True})

    def resume(self, id: str) -> Any:
        return self._raw.agents.agents_set_paused(id, {"paused": False})

    def export(self, id: str) -> Any:
        """The agent as a spec document, the file `apply` takes back."""
        return self.spec(id)["spec"]

    def chat(self, id: str, message: str, *, thread_id: str | None = None) -> Any:
        """Starts or continues a chat thread on the published agent and returns the collected reply."""
        return self.run(id, message, mode="wait", thread_id=thread_id)

    def run(
        self,
        id: str,
        message: str,
        *,
        mode: str = "wait",
        thread_id: str | None = None,
        run_id: str | None = None,
    ) -> Any:
        """Starts the published agent on the existing thread routes. wait drains the stream, stream keeps events,
        background returns a run id and drains in another thread so the caller can re-attach."""
        if thread_id is None:
            created = self._raw.agents.threads_create({"graph": _agent_graph(id)})
            thread_id = created.get("threadId") or created.get("id")
        rid = run_id or f"run_{uuid.uuid4().hex[:16]}"
        body = {"input": {"message": message}, "runId": rid}
        if mode == "background":
            threading.Thread(
                target=lambda: list(self._raw.agents.threads_stream_run(str(thread_id), body)),
                daemon=True,
            ).start()
            return {"threadId": str(thread_id), "runId": rid, "mode": "background"}
        events = list(self._raw.agents.threads_stream_run(str(thread_id), body))
        collected = _collect_chat(events, str(thread_id))
        collected["runId"] = rid
        collected["mode"] = mode
        collected["chunks"] = events
        return collected

    def eval(self, id: str, cases: Any = None, *, trigger: str | None = None) -> Any:
        """With `cases=None` runs the agent's saved cases on its newest version and keeps the run; the reply carries
        `gate` (`blocked`, `steps`) and `costUsd`. With cases it scores them and keeps nothing. `trigger` (manual or
        cli) says what started a kept run."""
        return self._raw.agents.agents_create_eval_run(id, _eval_body(cases, trigger))

    def eval_cases(self, id: str) -> Any:
        """The agent's saved eval cases."""
        return self._raw.agents.agents_evals_cases(id)

    def add_eval_cases(self, id: str, cases: Any) -> Any:
        """Adds cases to the agent's saved ones; `cases` is a list or `{"cases": [...]}`."""
        return self._raw.agents.agents_evals_add_cases(id, _eval_body(cases, None))

    def eval_runs(self, id: str, *, page: int = 1, page_size: int = 25) -> Any:
        """The agent's kept runs, newest first, as rows without the case results."""
        return self._raw.agents.agents_evals_runs_list(id, page=page, page_size=page_size)

    def eval_run(self, run_id: str) -> Any:
        """One kept run with its case results."""
        return self._raw.agents.agents_evals_run(run_id)

    def schedule(self, id: str, message: str, *, due_at: str | None = None, key: str = "job") -> Any:
        """Arm one due tick on the existing timer clock. A repeated key is one run."""
        op = {
            "method": "POST",
            "path": "/v1/agents/{agent_id}/jobs",
            "pathParams": ["agent_id"],
            "query": [],
            "headers": [],
            "body": "json",
            "stream": False,
        }
        return self._raw.agents._t.call(
            "agents", op, {"agent_id": id}, {}, {}, {"message": message, "dueAt": due_at, "key": key}
        )

    def test(self, id: str, message: str) -> Any:
        return self._raw.agents.agents_test(id, {"message": message})

    def trace(self, id: str, *, limit: int = 20) -> Any:
        return self._raw.agents.agents_recent_runs(id, limit=limit)


class AsyncAgents:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, **query: Any) -> AsyncIterator[Any]:
        return iter_pages_async(self._raw.agents.agents_list, **query)

    async def get(self, id: str) -> Any:
        return await self._raw.agents.agents_get(id)

    async def create(self, body: Any) -> Any:
        return await self._raw.agents.agents_create(body)

    async def validate(self, definition: Definition) -> dict[str, Any]:
        data = load_definition(definition)
        missing = [key for key in ("name", "role") if not data.get(key)]
        checks = [
            {
                "code": "missing_field",
                "field": key,
                "message": f"{key} is required",
                "level": "error",
            }
            for key in missing
        ]
        return {"ok": not checks, "checks": checks}

    async def find(self, name: str) -> list[Any]:
        """As Agents.find."""
        return [agent async for agent in self.list(search=name, page_size=50) if agent.get("name") == name]

    async def _only(self, name: str) -> Any:
        matches = await self.find(name)
        if len(matches) > 1:
            raise AmbiguousName(name, matches)
        return matches[0] if matches else None

    async def delete(self, id: str) -> Any:
        """Deletes the agent. The route refuses while another resource still uses it."""
        return await self._raw.agents.agents_delete(id)

    async def update(self, id: str, fields: dict[str, Any], *, base: dict[str, Any] | None = None) -> Any:
        read = base if _read(base) else await self.get(id)
        labels = _labels(await self.instruction_sections()) if _unnamed_sections(fields) else None
        change = _spec_change(fields, labels)
        if change is None:
            return await self._raw.agents.agents_update(id, based(fields, read))
        spec = {**(await self.spec(id))["spec"], **change}
        return await self.save_spec(id, spec, base=read, note=str(fields.get("note") or ""))

    async def spec(self, id: str, *, version: int | None = None) -> dict[str, Any]:
        return await self._raw.agents.agents_read_spec(id, version=version)  # type: ignore[no-any-return]

    async def validate_spec(self, spec: Definition) -> dict[str, Any]:
        return await self._raw.agents.agents_validate_spec({"spec": load_definition(spec)})  # type: ignore[no-any-return]

    async def diff(self, id: str, spec: Definition, *, against: str = "draft") -> dict[str, Any]:
        body = {"spec": load_definition(spec), "against": against}
        return await self._raw.agents.agents_diff_spec(id, body)  # type: ignore[no-any-return]

    async def draft(
        self,
        description: str,
        *,
        draft: Definition | None = None,
        accepted: list[str] | None = None,
        skipped: list[str] | None = None,
        message: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        body = _draft_body(
            description, draft=draft, accepted=accepted, skipped=skipped, message=message, agent_id=agent_id
        )
        return await self._raw.agents.agents_draft_spec(body)  # type: ignore[no-any-return]

    async def try_spec(self, spec: Definition, say: str) -> dict[str, Any]:
        body = {"spec": load_definition(spec), "say": say}
        return await self._raw.agents.agents_try_spec(body)  # type: ignore[no-any-return]

    async def loops(self) -> list[dict[str, Any]]:
        return await self._raw.agents.agents_list_loops()  # type: ignore[no-any-return]

    async def save_spec(self, id: str, spec: Definition, *, base: dict[str, Any], note: str = "") -> dict[str, Any]:
        body = {"spec": load_definition(spec), "baseVersion": base["version"], "baseDigest": base["digest"]}
        if note:
            body["note"] = note
        return await self._raw.agents.agents_save_spec(id, body)  # type: ignore[no-any-return]

    async def _spec_of(self, data: dict[str, Any], id: str | None = None) -> dict[str, Any] | None:
        wanted = id or data.get("id")
        if wanted:
            try:
                return await self.spec(str(wanted))
            except NotFound:
                if id:
                    raise
        named = await self._only(str(data.get("name") or "")) if data.get("name") else None
        return await self.spec(str(named["id"])) if named else None

    async def apply_spec(self, spec: Definition, *, id: str | None = None, note: str = "") -> dict[str, Any]:
        """As Agents.apply_spec."""
        data = load_definition(spec)
        current = await self._spec_of(data, id)
        if current is None:
            made = await self._raw.agents.agents_create({"spec": data})
            return _applied("created", str(made["id"]), int(made["version"]))
        aid = str(current["agentId"])
        if not (await self.diff(aid, data))["changes"]:
            return _applied("unchanged", aid, int(current["version"]))
        saved = await self.save_spec(aid, data, base=current, note=note)
        return _applied("saved", aid, int(saved["version"]))

    async def apply(self, definition: Definition) -> Any:
        data = load_definition(definition)
        if _is_spec(data):
            return await self.apply_spec(data)
        current = None
        wanted = data.get("id") or data.get("slug")
        if wanted:
            try:
                current = await self.get(str(wanted))
            except NotFound:
                current = None
        if current is None and data.get("name"):
            current = await self._only(str(data["name"]))
        if current:
            return _with_id(str(current["id"]), await self.update(str(current["id"]), _update_body(data), base=current))
        created = await self._raw.agents.agents_create(_agent_body(definition))
        extra = _update_body(data)
        extra = {key: extra[key] for key in extra if key not in CREATE_KEYS}
        if extra and created.get("id"):
            return _with_id(str(created["id"]), await self.update(str(created["id"]), extra, base=created))
        return created

    async def publish(self, id: str, *, note: str = "", version: int | None = None) -> Any:
        agent = await self.get(id)
        pin = version if version is not None else agent.get("version")
        return await self._raw.agents.agents_request_publish(id, {"note": note, "version": pin})

    async def tool_options(self, search: str | None = None) -> list[dict[str, Any]]:
        """The operations an agent may be granted: published ones, as the agent page's picker lists them."""
        return [row async for row in iter_rows_async(self._raw.agents.agents_tool_options, search=search, limit=50)]

    async def tool_apps(self, agent_id: str, **query: Any) -> Any:
        """One page of the apps whose tools the agent may be granted (`search`, `granted`, `cursor`, `limit`).

        `search` also matches tool text and names the matching tools in `matches`.
        """
        return await self._raw.agents.agents_tool_apps(agent_id, **query)

    async def tool_app_tools(self, agent_id: str, app_id: str, **query: Any) -> Any:
        """One page of one app's tools for the agent (`search`, `granted`, `cursor`, `limit`)."""
        return await self._raw.agents.agents_app_tools(agent_id, app_id, **query)

    async def grant_tools(self, id: str, tools: list[str]) -> Any:
        """Adds tools (their ids from `tool_options`) to the agent's draft, keeping the ones it holds. Publish it
        for the grant to take effect."""
        agent = await self.get(id)
        held = list(agent.get("toolIds") or [])
        wanted = held + [t for t in tools if t not in held]
        return await self.update(id, {"toolIds": wanted}, base=agent)

    async def references(self, search: str = "", *, for_agent: str, **query: Any) -> Any:
        asked = {k: v for k, v in {"search": search or None, **query}.items() if v is not None}
        return await self._raw.agents.agents_references_search(for_agent=for_agent, **asked)

    async def add_reference(self, id: str, kind: str, ref_id: str) -> Any:
        return await self._raw.agents.agents_add_reference(id, {"kind": kind, "id": ref_id})

    async def publish_check(self, id: str, *, version: int | None = None) -> Any:
        pin = version if version is not None else (await self.get(id)).get("version")
        return await self._raw.agents.agents_publish_check(id, version=pin)

    async def instruction_sections(self) -> dict[str, Any]:
        """The workspace's instruction section list: the stored one, or the default. Any signed-in person reads it."""
        return await self._raw.agents.agents_get_instruction_sections()  # type: ignore[no-any-return]

    async def set_instruction_sections(self, listing: dict[str, Any]) -> dict[str, Any]:
        """Replaces the list (needs settings.manage). The server holds up to 8 presets per section and 40 sections."""
        return await self._raw.agents.agents_put_instruction_sections(listing)  # type: ignore[no-any-return]

    async def reset_instruction_sections(self) -> dict[str, Any]:
        """Brings the default list back and returns it (needs settings.manage)."""
        return await self._raw.agents.agents_reset_instruction_sections()  # type: ignore[no-any-return]

    async def set_governance(
        self,
        id: str,
        *,
        owner: str | _Unset | None = _UNSET,
        sponsor: str | _Unset | None = _UNSET,
        data_class: str | _Unset | None = _UNSET,
    ) -> Any:
        """As Agents.set_governance."""
        body = _governance_body(owner=owner, sponsor=sponsor, dataClass=data_class)
        return await self._raw.agents.agents_set_governance(id, body)

    async def pause(self, id: str) -> Any:
        return await self._raw.agents.agents_set_paused(id, {"paused": True})

    async def resume(self, id: str) -> Any:
        return await self._raw.agents.agents_set_paused(id, {"paused": False})

    async def export(self, id: str) -> Any:
        return (await self.spec(id))["spec"]

    async def chat(self, id: str, message: str, *, thread_id: str | None = None) -> Any:
        return await self.run(id, message, mode="wait", thread_id=thread_id)

    async def run(
        self,
        id: str,
        message: str,
        *,
        mode: str = "wait",
        thread_id: str | None = None,
        run_id: str | None = None,
    ) -> Any:
        if thread_id is None:
            created = await self._raw.agents.threads_create({"graph": _agent_graph(id)})
            thread_id = created.get("threadId") or created.get("id")
        rid = run_id or f"run_{uuid.uuid4().hex[:16]}"
        body = {"input": {"message": message}, "runId": rid}
        if mode == "background":
            events = await self._raw.agents.threads_stream_run(str(thread_id), body)
            if hasattr(events, "__aiter__"):

                async def _drain() -> None:
                    async for _ in events:
                        pass

                _BACKGROUND.add(task := asyncio.create_task(_drain()))
                task.add_done_callback(_BACKGROUND.discard)
            return {"threadId": str(thread_id), "runId": rid, "mode": "background"}
        events = await self._raw.agents.threads_stream_run(str(thread_id), body)
        items = [event async for event in events] if hasattr(events, "__aiter__") else list(events)
        collected = _collect_chat(items, str(thread_id))
        collected["runId"] = rid
        collected["mode"] = mode
        collected["chunks"] = items
        return collected

    async def eval(self, id: str, cases: Any = None, *, trigger: str | None = None) -> Any:
        return await self._raw.agents.agents_create_eval_run(id, _eval_body(cases, trigger))

    async def eval_cases(self, id: str) -> Any:
        return await self._raw.agents.agents_evals_cases(id)

    async def add_eval_cases(self, id: str, cases: Any) -> Any:
        return await self._raw.agents.agents_evals_add_cases(id, _eval_body(cases, None))

    async def eval_runs(self, id: str, *, page: int = 1, page_size: int = 25) -> Any:
        return await self._raw.agents.agents_evals_runs_list(id, page=page, page_size=page_size)

    async def eval_run(self, run_id: str) -> Any:
        return await self._raw.agents.agents_evals_run(run_id)

    async def schedule(self, id: str, message: str, *, due_at: str | None = None, key: str = "job") -> Any:
        op = {
            "method": "POST",
            "path": "/v1/agents/{agent_id}/jobs",
            "pathParams": ["agent_id"],
            "query": [],
            "headers": [],
            "body": "json",
            "stream": False,
        }
        return await self._raw.agents._t.call(
            "agents", op, {"agent_id": id}, {}, {}, {"message": message, "dueAt": due_at, "key": key}
        )

    async def test(self, id: str, message: str) -> Any:
        return await self._raw.agents.agents_test(id, {"message": message})

    async def trace(self, id: str, *, limit: int = 20) -> Any:
        return await self._raw.agents.agents_recent_runs(id, limit=limit)


class Reply(str):
    """What an agent answered. It is the reply text itself, with the rest of the turn beside it: `thread_id`,
    `tool_calls`, `citations` and every stream `events`."""

    thread_id: str
    tool_calls: list[Any]
    citations: list[Any]
    events: list[Any]

    def __new__(cls, turn: dict[str, Any]) -> Reply:
        reply = super().__new__(cls, str(turn.get("reply") or ""))
        reply.thread_id = str(turn.get("threadId") or "")
        reply.tool_calls = list(turn.get("toolCalls") or [])
        reply.citations = list(turn.get("citations") or [])
        reply.events = list(turn.get("events") or [])
        return reply


class Agent:
    """One agent as a handle, from `ops.agent(id)`. `agent("question")` asks it and keeps the conversation: every
    call after the first goes to the same thread, so it remembers what was said. `reset()` starts a new thread."""

    def __init__(self, agents: Agents, id: str, *, thread_id: str | None = None) -> None:
        self.id = id
        self.thread_id = thread_id
        self._agents = agents

    def __call__(self, message: str) -> Reply:
        return self.chat(message)

    def chat(self, message: str, *, thread_id: str | None = None) -> Reply:
        """Asks the published agent. `thread_id` continues another thread, which is then this handle's thread."""
        turn = self._agents.chat(self.id, message, thread_id=thread_id or self.thread_id)
        self.thread_id = str(turn["threadId"])
        return Reply(turn)

    def reset(self) -> None:
        """The next question starts a new thread."""
        self.thread_id = None

    def get(self) -> Any:
        return self._agents.get(self.id)

    def spec(self, *, version: int | None = None) -> dict[str, Any]:
        """The agent as a spec document, with the `version` and `digest` a save names as its base."""
        return self._agents.spec(self.id, version=version)

    def export(self) -> Any:
        return self._agents.export(self.id)

    def update(self, fields: dict[str, Any], *, base: dict[str, Any] | None = None) -> Any:
        return self._agents.update(self.id, fields, base=base)

    def apply_spec(self, spec: Definition, *, note: str = "") -> dict[str, Any]:
        """Saves `spec` on this agent, whatever name the spec gives (a rename)."""
        return self._agents.apply_spec(spec, id=self.id, note=note)

    def diff(self, spec: Definition, *, against: str = "draft") -> dict[str, Any]:
        return self._agents.diff(self.id, spec, against=against)

    def publish(self, *, note: str = "", version: int | None = None) -> Any:
        """Asks to publish the draft (or `version`). A team that reviews publishes holds the request for a reviewer."""
        return self._agents.publish(self.id, note=note, version=version)

    def delete(self) -> Any:
        return self._agents.delete(self.id)


class AsyncAgent:
    """As `Agent`, every call awaited."""

    def __init__(self, agents: AsyncAgents, id: str, *, thread_id: str | None = None) -> None:
        self.id = id
        self.thread_id = thread_id
        self._agents = agents

    async def __call__(self, message: str) -> Reply:
        return await self.chat(message)

    async def chat(self, message: str, *, thread_id: str | None = None) -> Reply:
        turn = await self._agents.chat(self.id, message, thread_id=thread_id or self.thread_id)
        self.thread_id = str(turn["threadId"])
        return Reply(turn)

    def reset(self) -> None:
        self.thread_id = None

    async def get(self) -> Any:
        return await self._agents.get(self.id)

    async def spec(self, *, version: int | None = None) -> dict[str, Any]:
        return await self._agents.spec(self.id, version=version)

    async def export(self) -> Any:
        return await self._agents.export(self.id)

    async def update(self, fields: dict[str, Any], *, base: dict[str, Any] | None = None) -> Any:
        return await self._agents.update(self.id, fields, base=base)

    async def apply_spec(self, spec: Definition, *, note: str = "") -> dict[str, Any]:
        return await self._agents.apply_spec(spec, id=self.id, note=note)

    async def diff(self, spec: Definition, *, against: str = "draft") -> dict[str, Any]:
        return await self._agents.diff(self.id, spec, against=against)

    async def publish(self, *, note: str = "", version: int | None = None) -> Any:
        return await self._agents.publish(self.id, note=note, version=version)

    async def delete(self) -> Any:
        return await self._agents.delete(self.id)


def _reply_text(data: Any) -> str:
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return ""
    for key in ("reply", "content", "text"):
        value = data.get(key)
        if isinstance(value, str):
            return value
    nested = data.get("data")
    return _reply_text(nested) if nested is not None and nested is not data else ""


def _unwrap_event(event: Any) -> tuple[str, Any]:
    """Chat and graph streams both become (kind, payload). Graph frames nest `{data: {event, data}}`."""
    if not isinstance(event, dict):
        return "", event
    inner = event.get("data")
    if isinstance(inner, dict) and inner.get("event") and "runId" in inner:
        return str(inner.get("event") or ""), inner.get("data")
    return str(event.get("event") or ""), inner if "data" in event else event


def _collect_chat(events: Any, thread_id: str) -> dict[str, Any]:
    items = list(events) if not isinstance(events, dict) else [events]
    parts: list[str] = []
    reply = ""
    citations: list[Any] = []
    tool_calls: list[Any] = []
    seen: set[str] = set()
    for event in items:
        kind, data = _unwrap_event(event)
        if kind == "text" and isinstance(data, str):
            parts.append(data)
            continue
        if kind == "citation" and isinstance(data, list):
            citations = list(data)
            continue
        text = _reply_text(data)
        if text:
            reply = text
        if isinstance(data, dict) and data.get("citations"):
            citations = list(data["citations"])
        payload = data.get("call") if isinstance(data, dict) else None
        call = payload if isinstance(payload, dict) else data if isinstance(data, dict) else {}
        name = str(call.get("name") or call.get("tool") or "")
        if (
            name
            and name not in seen
            and (kind in {"tool_call", "tool_start", "tool_end"} or call.get("name") or call.get("tool"))
        ):
            seen.add(name)
            tool_calls.append({**call, "name": name})
    if isinstance(events, dict) and not reply and not parts:
        reply = _reply_text(events)
    return {
        "threadId": thread_id,
        "reply": "".join(parts) or reply,
        "text": "".join(parts) or reply,
        "events": items,
        "citations": citations,
        "toolCalls": tool_calls,
    }


def agent_file(source: str | Path) -> Path:
    path = Path(source)
    if path.is_dir():
        for name in ("resources/agent.yaml", "agent.yaml"):
            candidate = path / name
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(f"{path} has no resources/agent.yaml or agent.yaml")
    return path
