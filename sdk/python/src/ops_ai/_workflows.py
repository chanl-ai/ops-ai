"""Workflow authoring and runs over the generated agents operations. `ops.raw.agents.workflows_*` stays available."""

from __future__ import annotations

import csv
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from ._agents import based
from ._io import (
    COPY,
    Definition,
    as_folder,
    definition_body,
    definition_in,
    dump_definition,
    load_data,
    load_definition,
    read_definition,
)
from ._transport import iter_pages, iter_pages_async
from .errors import NotFound

PLANNED = "This command is planned; the public API for it is not shipped."


class WorkflowCheck(dict[str, Any]):
    """The validate response, with `raise_for_errors` so a script stops on the first failing check."""

    @property
    def ok(self) -> bool:
        return bool(self.get("ok"))

    @property
    def checks(self) -> list[dict[str, Any]]:
        return list(self.get("checks") or [])

    @property
    def errors(self) -> list[dict[str, Any]]:
        return [c for c in self.checks if c.get("level") != "warning"]

    @property
    def warnings(self) -> list[dict[str, Any]]:
        return [c for c in self.get("checks") or [] if c.get("level") == "warning"]

    def raise_for_errors(self) -> None:
        if self.ok:
            return
        first = self.errors[0] if self.errors else {"code": "invalid", "message": "the definition failed checks"}
        where = first.get("path") or first.get("node") or first.get("code")
        raise ValueError(f"{where}: {first.get('message')}")


def _diff(next_def: dict[str, Any], current: dict[str, Any] | None) -> list[str]:
    if current is None:
        return [f"create {next_def.get('id')}"]
    held = current.get("definition") or {}
    changes: list[str] = []
    if held.get("digest") and next_def.get("id") == held.get("id") and current.get("digest"):
        pass
    next_nodes = {n.get("id"): n for n in next_def.get("nodes") or []}
    held_nodes = {n.get("id"): n for n in held.get("nodes") or []}
    for nid, node in next_nodes.items():
        if nid not in held_nodes:
            changes.append(f"add node {nid}")
        elif node != held_nodes[nid]:
            changes.append(f"change node {nid}")
    for nid in held_nodes:
        if nid not in next_nodes:
            changes.append(f"remove node {nid}")
    if next_def.get("connections") != held.get("connections"):
        changes.append("change connections")
    if next_def.get("name") != held.get("name"):
        changes.append("rename")
    return changes or ["no changes"]


def _copy_base(held: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a working copy saved from a file is made on: the copy last saved from it, or the version it was read at."""
    return {"version": held["version"], "digest": held.get(COPY) or held["digest"]} if held else None


def _batch_body(file_id: str, mode: str | None, dry_run: bool | None) -> dict[str, Any]:
    body: dict[str, Any] = {"fileId": file_id}
    if mode is not None:
        body["mode"] = mode
    if dry_run is not None:
        body["dryRun"] = dry_run
    return body


def _rule(kind: str, fields: dict[str, Any]) -> dict[str, Any]:
    """The body of a save or preview: the kind's own fields inside `rule`, which the API reads by `kind`."""
    return {"rule": {"kind": kind, **fields}}


class Schedules:
    """A workflow trigger's saved schedule. It applies at once to the live version, with no publish. Rule kinds and
    their fields come from `kinds()`; pass a kind's own fields as keywords: `save(id, step, kind="every", every=15,
    unit="minutes", tz="Europe/London")`."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def kinds(self) -> list[dict[str, Any]]:
        return list(self._raw.agents.workflows_schedules_kinds())

    def show(self, id: str, step: str) -> Any:
        return self._raw.agents.workflows_schedules_get(id, step)

    def save(self, id: str, step: str, *, kind: str, **fields: Any) -> Any:
        return self._raw.agents.workflows_schedules_save(id, step, _rule(kind, fields))

    def clear(self, id: str, step: str) -> Any:
        return self._raw.agents.workflows_schedules_clear(id, step)

    def preview(self, *, kind: str, **fields: Any) -> Any:
        """The rule as it would be saved, in words, with its next runs. Writes nothing."""
        return self._raw.agents.workflows_schedules_preview(_rule(kind, fields))


class AsyncSchedules:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def kinds(self) -> list[dict[str, Any]]:
        return list(await self._raw.agents.workflows_schedules_kinds())

    async def show(self, id: str, step: str) -> Any:
        return await self._raw.agents.workflows_schedules_get(id, step)

    async def save(self, id: str, step: str, *, kind: str, **fields: Any) -> Any:
        return await self._raw.agents.workflows_schedules_save(id, step, _rule(kind, fields))

    async def clear(self, id: str, step: str) -> Any:
        return await self._raw.agents.workflows_schedules_clear(id, step)

    async def preview(self, *, kind: str, **fields: Any) -> Any:
        return await self._raw.agents.workflows_schedules_preview(_rule(kind, fields))


class Workflows:
    def __init__(self, raw: Any, runs: Any) -> None:
        self._raw = raw
        self._runs = runs
        self.schedules = Schedules(raw)

    def list(self, **query: Any) -> Iterator[Any]:
        return iter_pages(self._raw.agents.workflows_list_definitions, **query)

    def forms(self, workflow_id: str, **query: Any) -> Iterator[Any]:
        """The workflow's forms, every page (`search`, `ids`)."""
        return iter_pages(lambda **q: self._raw.agents.workflows_forms_get(workflow_id, **q), **query)

    def start_batch(
        self, workflow_id: str, file_id: str, *, mode: str | None = None, dry_run: bool | None = None
    ) -> Any:
        """Starts a batch over the rows of an uploaded file. The API refuses a field it does not name."""
        return self._raw.agents.batches_start_batch(workflow_id, _batch_body(file_id, mode, dry_run))

    def batches(self, workflow_id: str, **query: Any) -> Iterator[Any]:
        """The workflow's batches, uploads and checks of a watched folder, newest first, every page (`sort_order`)."""
        return iter_pages(lambda **q: self._raw.agents.batches_list(workflow_id, **q), **query)

    def waiting_groups(self, workflow_id: str) -> list[Any]:
        """The workflow's groups still waiting for their Ready when, oldest first: name, files held, since when."""
        return list(dict(self._raw.agents.batches_waiting_groups(workflow_id)).get("data") or [])

    def get_batch(self, batch_id: str) -> Any:
        """One batch with its counts and every row, failed first."""
        return self._raw.agents.batches_batch_page(batch_id)

    def retry_batch(self, batch_id: str) -> Any:
        """Starts each failed run again (workflows.edit); `notRetryable` counts the files that never ran."""
        return self._raw.agents.batches_retry_batch(batch_id)

    def batch_csv(self, batch_id: str) -> str:
        """The batch's results as CSV text, one line per row."""
        return str(self._raw.agents.batches_batch_results(batch_id))

    def get(self, id: str, version: int | None = None) -> Any:
        return self.get_definition(id, version=version)

    def types(self, group: str | None = None) -> list[dict[str, Any]]:
        found = list(self._raw.agents.workflows_node_types())
        return [t for t in found if group is None or t.get("group") == group]

    def type(self, id: str) -> dict[str, Any]:
        for item in self.types():
            if item.get("id") == id:
                return item
        raise NotFound(404, "not_found", f"node type {id}")

    def validate(self, definition: Definition) -> WorkflowCheck:
        return WorkflowCheck(
            self._raw.agents.workflows_validate_definition(definition_body(read_definition(definition)[0]))
        )

    def plan(self, definition: Definition) -> dict[str, Any]:
        """Validate and show node changes against the stored draft or live version. Writes nothing."""
        parsed = load_definition(read_definition(definition)[0])
        check = self.validate(definition)
        current = None
        with suppress(NotFound):
            current = self.get_definition(str(parsed["id"]))
        return {"check": check, "current": current, "changes": _diff(parsed, current)}

    def apply(self, definition: Definition, *, base: dict[str, Any] | None = None) -> Any:
        """Stores the next draft, or returns the existing digest when the definition is unchanged. `base` is the
        `version` and `digest` of the workflow as the definition was read, and is the one a file `export` wrote holds
        when left out; with it, a version saved since is refused with `stale_base`. The file is not changed: after an
        apply, pass the answer as the next call's `base`."""
        sent, held = read_definition(definition)
        body, base = definition_body(sent), base or held
        return self._raw.agents.workflows_create_definition(based(body, base) if base else body)

    def get_definition(self, id: str, version: int | None = None) -> Any:
        return self._raw.agents.workflows_get_definition(id, version=version)

    def export(self, id: str, *, format: str = "json", version: int | None = None) -> str:
        view = self.get_definition(id, version=version)
        return dump_definition(view["definition"], format)

    def save_working_copy(self, id: str, definition: Definition, *, base: dict[str, Any] | None = None) -> Any:
        """Saves `definition` as the workflow's working copy, failing checks and all, and returns it with its checks.
        It makes no version. `base` is the `saveBase` of the workflow as last read; left out, it is the one the file
        holds, and for a file with none the workflow is read first. A save made on an older copy is refused with
        `stale_base`."""
        sent, held = read_definition(definition)
        read = base or _copy_base(held) or self.get_definition(id)["saveBase"]
        body = based({"definition": load_definition(sent)}, read)
        return self._raw.agents.workflows_save_working_copy(id, body)

    def diff(self, id: str, *, from_: str | int = "live", to: str | int = "working-copy") -> Any:
        """The steps added, removed, changed (each setting, old and new) and moved between two versions, `live` or
        `working-copy`."""
        return self._raw.agents.workflows_diff_definitions(id, from_=str(from_), to=str(to))

    def publish_preview(self, id: str) -> Any:
        """What publishing the working copy would change, what stops it, and whether it waits for a review."""
        return self._raw.agents.workflows_publish_preview(id)

    def publish(self, id: str, *, note: str = "", working_copy: bool = False) -> Any:
        """Requests the publish of the newest draft or, with `working_copy`, makes the next version from the working
        copy and requests its publish in one call, refused before any version is made while the publish preview
        lists a blocker."""
        body: dict[str, Any] = {"note": note}
        if working_copy:
            body = based(body, self.get_definition(id)["saveBase"])
        return self._raw.agents.workflows_request_definition_publish(id, body)

    def pause(self, id: str) -> Any:
        return self._raw.agents.workflows_pause_definition(id)

    def resume(self, id: str) -> Any:
        return self._raw.agents.workflows_resume_definition(id)

    def archive(self, id: str) -> Any:
        return self._raw.agents.workflows_archive_definition(id)

    def run(
        self,
        id: str,
        *,
        input: Any = None,
        mode: str = "test",
        wait: bool = False,
        **fields: Any,
    ) -> Any:
        started = self._runs.start(id, input=load_data(input) or {}, mode=mode, **fields)
        return self._runs.wait(started["runId"]) if wait else started

    def schedule(self, id: str, *, input: Any = None, due_at: str | None = None, key: str | None = None) -> Any:
        """Start on the existing work-queue clock. A repeated key is one run."""
        delay = 0.0
        if due_at:
            from datetime import UTC, datetime  # noqa: PLC0415

            due = datetime.fromisoformat(str(due_at).replace("Z", "+00:00"))
            if due.tzinfo is None:
                due = due.replace(tzinfo=UTC)
            delay = max(0.0, (due - datetime.now(UTC)).total_seconds())
        fields: dict[str, Any] = {"mode": "live", "afterSeconds": delay}
        if key:
            fields["runKey"] = key
        return self._runs.start(id, input=load_data(input) or {}, **fields)

    def send_test_email(self, id: str, event: Any, *, mode: str = "test") -> Any:
        return self._raw.agents.runs_start_by_hand({"workflowId": id, "mode": mode, "values": load_data(event) or {}})

    def batch(self, id: str, rows: Any, *, mode: str = "test", dry_run: bool = False) -> list[Any]:
        records = _rows(rows)
        if dry_run:
            return records
        return [self.run(id, input=row, mode=mode) for row in records]

    def test(self, source: str | Path, *, case: str | None = None) -> list[dict[str, Any]]:
        """Runs the folder's fixture cases against the definition's id in test mode."""
        folder = as_folder(source) or Path(source).parent
        definition = load_definition(definition_in(folder if as_folder(source) else source))
        workflow_id = str(definition["id"])
        cases = _cases(folder, case)
        results: list[dict[str, Any]] = []
        for item in cases:
            run = self.run(workflow_id, input=item.get("input") or {}, mode="test", wait=True)
            expected = item.get("expected") or {}
            results.append(
                {
                    "name": item["name"],
                    "ok": _outcome_matches(run, expected),
                    "run": run,
                    "expected": expected,
                }
            )
        return results

    def trace(self, run_id: str) -> dict[str, Any]:
        run = self._raw.agents.runs_get_engine(run_id)
        return {
            "run": run,
            "steps": run.get("steps") or [],
            "failure": run.get("failure"),
            "story": run.get("story"),
        }

    def replay(self, run_id: str) -> Any:
        raise NotImplementedError(PLANNED)

    def fork(self, run_id: str, *, from_node: str) -> Any:
        raise NotImplementedError(PLANNED)


class AsyncWorkflows:
    def __init__(self, raw: Any, runs: Any) -> None:
        self._raw = raw
        self._runs = runs
        self.schedules = AsyncSchedules(raw)

    def list(self, **query: Any) -> AsyncIterator[Any]:
        return iter_pages_async(self._raw.agents.workflows_list_definitions, **query)

    def forms(self, workflow_id: str, **query: Any) -> AsyncIterator[Any]:
        return iter_pages_async(lambda **q: self._raw.agents.workflows_forms_get(workflow_id, **q), **query)

    async def start_batch(
        self, workflow_id: str, file_id: str, *, mode: str | None = None, dry_run: bool | None = None
    ) -> Any:
        return await self._raw.agents.batches_start_batch(workflow_id, _batch_body(file_id, mode, dry_run))

    def batches(self, workflow_id: str, **query: Any) -> AsyncIterator[Any]:
        return iter_pages_async(lambda **q: self._raw.agents.batches_list(workflow_id, **q), **query)

    async def waiting_groups(self, workflow_id: str) -> list[Any]:
        return list(dict(await self._raw.agents.batches_waiting_groups(workflow_id)).get("data") or [])

    async def get_batch(self, batch_id: str) -> Any:
        return await self._raw.agents.batches_batch_page(batch_id)

    async def retry_batch(self, batch_id: str) -> Any:
        return await self._raw.agents.batches_retry_batch(batch_id)

    async def batch_csv(self, batch_id: str) -> str:
        return str(await self._raw.agents.batches_batch_results(batch_id))

    async def get(self, id: str, version: int | None = None) -> Any:
        return await self.get_definition(id, version=version)

    async def types(self, group: str | None = None) -> list[dict[str, Any]]:
        found = list(await self._raw.agents.workflows_node_types())
        return [t for t in found if group is None or t.get("group") == group]

    async def type(self, id: str) -> dict[str, Any]:
        for item in await self.types():
            if item.get("id") == id:
                return item
        raise NotFound(404, "not_found", f"node type {id}")

    async def validate(self, definition: Definition) -> WorkflowCheck:
        return WorkflowCheck(
            await self._raw.agents.workflows_validate_definition(definition_body(read_definition(definition)[0]))
        )

    async def plan(self, definition: Definition) -> dict[str, Any]:
        parsed = load_definition(read_definition(definition)[0])
        check = await self.validate(definition)
        current = None
        with suppress(NotFound):
            current = await self.get_definition(str(parsed["id"]))
        return {"check": check, "current": current, "changes": _diff(parsed, current)}

    async def apply(self, definition: Definition, *, base: dict[str, Any] | None = None) -> Any:
        """As Workflows.apply."""
        sent, held = read_definition(definition)
        body, base = definition_body(sent), base or held
        return await self._raw.agents.workflows_create_definition(based(body, base) if base else body)

    async def get_definition(self, id: str, version: int | None = None) -> Any:
        return await self._raw.agents.workflows_get_definition(id, version=version)

    async def export(self, id: str, *, format: str = "json", version: int | None = None) -> str:
        view = await self.get_definition(id, version=version)
        return dump_definition(view["definition"], format)

    async def save_working_copy(self, id: str, definition: Definition, *, base: dict[str, Any] | None = None) -> Any:
        sent, held = read_definition(definition)
        read = base or _copy_base(held) or (await self.get_definition(id))["saveBase"]
        body = based({"definition": load_definition(sent)}, read)
        return await self._raw.agents.workflows_save_working_copy(id, body)

    async def diff(self, id: str, *, from_: str | int = "live", to: str | int = "working-copy") -> Any:
        return await self._raw.agents.workflows_diff_definitions(id, from_=str(from_), to=str(to))

    async def publish_preview(self, id: str) -> Any:
        return await self._raw.agents.workflows_publish_preview(id)

    async def publish(self, id: str, *, note: str = "", working_copy: bool = False) -> Any:
        body: dict[str, Any] = {"note": note}
        if working_copy:
            body = based(body, (await self.get_definition(id))["saveBase"])
        return await self._raw.agents.workflows_request_definition_publish(id, body)

    async def pause(self, id: str) -> Any:
        return await self._raw.agents.workflows_pause_definition(id)

    async def resume(self, id: str) -> Any:
        return await self._raw.agents.workflows_resume_definition(id)

    async def archive(self, id: str) -> Any:
        return await self._raw.agents.workflows_archive_definition(id)

    async def run(self, id: str, *, input: Any = None, mode: str = "test", wait: bool = False, **fields: Any) -> Any:
        started = await self._runs.start(id, input=load_data(input) or {}, mode=mode, **fields)
        return await self._runs.wait(started["runId"]) if wait else started

    async def send_test_email(self, id: str, event: Any, *, mode: str = "test") -> Any:
        return await self._raw.agents.runs_start_by_hand(
            {"workflowId": id, "mode": mode, "values": load_data(event) or {}}
        )

    async def batch(self, id: str, rows: Any, *, mode: str = "test", dry_run: bool = False) -> list[Any]:
        records = _rows(rows)
        if dry_run:
            return records
        out: list[Any] = []
        for row in records:
            out.append(await self.run(id, input=row, mode=mode))
        return out

    async def test(self, source: str | Path, *, case: str | None = None) -> list[dict[str, Any]]:
        folder = as_folder(source) or Path(source).parent
        definition = load_definition(definition_in(folder if as_folder(source) else source))
        workflow_id = str(definition["id"])
        results: list[dict[str, Any]] = []
        for item in _cases(folder, case):
            run = await self.run(workflow_id, input=item.get("input") or {}, mode="test", wait=True)
            expected = item.get("expected") or {}
            results.append(
                {"name": item["name"], "ok": _outcome_matches(run, expected), "run": run, "expected": expected}
            )
        return results

    async def trace(self, run_id: str) -> dict[str, Any]:
        run = await self._raw.agents.runs_get_engine(run_id)
        return {"run": run, "steps": run.get("steps") or [], "failure": run.get("failure"), "story": run.get("story")}

    async def replay(self, run_id: str) -> Any:
        raise NotImplementedError(PLANNED)

    async def fork(self, run_id: str, *, from_node: str) -> Any:
        raise NotImplementedError(PLANNED)


def _rows(rows: Any) -> list[dict[str, Any]]:
    data = load_data(rows) if not (isinstance(rows, str) and str(rows).endswith(".csv")) else None
    if isinstance(data, list):
        return [row if isinstance(row, dict) else {"value": row} for row in data]
    path = Path(rows)
    if path.suffix.lower() == ".csv":
        with path.open(newline="") as fh:
            return list(csv.DictReader(fh))
    loaded = load_data(rows)
    if isinstance(loaded, list):
        return [row if isinstance(row, dict) else {"value": row} for row in loaded]
    raise ValueError("batch rows are a CSV or a JSON/YAML list of objects")


def _cases(folder: Path, name: str | None) -> list[dict[str, Any]]:
    evaluation = folder / "evaluation.yaml"
    fixtures = folder / "fixtures"
    cases: list[dict[str, Any]] = []
    if evaluation.is_file():
        data = load_data(evaluation) or {}
        for item in data.get("cases") or []:
            cases.append(item)
    elif fixtures.is_dir():
        for path in sorted(fixtures.glob("*.json")):
            payload = load_data(path)
            expected_path = folder / "expected" / path.name
            cases.append(
                {
                    "name": path.stem,
                    "input": payload,
                    "expected": load_data(expected_path) if expected_path.is_file() else {},
                }
            )
    if name:
        cases = [c for c in cases if c.get("name") == name]
        if not cases:
            raise ValueError(f"no case named {name}")
    return cases


def _outcome_matches(run: dict[str, Any], expected: dict[str, Any]) -> bool:
    if not expected:
        return run.get("status") in {"succeeded", "waiting"}
    return all(run.get(key) == expected[key] for key in ("status", "outcome") if key in expected)


def iter_json(items: Iterator[Any]) -> list[Any]:
    return list(items)
