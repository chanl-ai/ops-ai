"""Split a file into documents, and read one document by its pages, on an in-memory checkpointer and journal, by
failure mode: a packet's notices never reach the loop that starts one child each, or the step does not wait for the
split's end; a worker that dies after the wake asks or starts again, or waits on a split that already ended; a failed
split starts children anyway; a notice the split is unsure of is dropped from the list; a child reads the whole file
instead of its own pages."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from ops_engine import default_registry
from ops_engine.compiler import channel, compile_definition
from ops_engine.definition import parse, validate
from ops_engine.journal import MemoryJournal
from ops_engine.ports import EnginePorts, Faults

from .test_compiler import FakeReviews, FakeTools, KillAfter, Killed, config
from .test_extract_step import SCORED, Files
from .test_start_workflow import FakeRuns

PACKET = "fil_packet"
SPLIT_ID = "spl_1"


def notice(n: int, type_id: str | None, pages: list[int], confidence: str = "high") -> dict[str, Any]:
    """One document of a split as documents-service answers it (models.py SplitSegment)."""
    return {
        "id": f"seg_{n}",
        "typeId": type_id,
        "pages": pages,
        "confidence": confidence,
        "quote": "NOTICE OF LEVY",
        "readState": "not_read",
        "extractionId": None,
    }


THREE = [
    notice(1, "levy_notice", [1, 2]),
    notice(2, "levy_notice", [3]),
    notice(3, "garnishment_order", [4, 5, 6]),
]


class Packet:
    """documents-service's split API behind the engine's documents port: one split per file, so a second ask returns
    the first. The port's method names are the builder's choice, so any call is answered with the split's state; a call
    on the file's id is the ask, and its key is kept."""

    def __init__(self, segments: list[dict[str, Any]]) -> None:
        self.segments = segments
        self.asked: list[tuple[str, str]] = []
        self.state: dict[str, Any] = {
            "id": SPLIT_ID,
            "fileId": PACKET,
            "status": "queued",
            "revision": 0,
            "pageCount": 6,
            "segments": [],
            "error": None,
        }

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)

        async def call(run_id: str, ref: str, *rest: Any, key: str | None = None, **more: Any) -> dict[str, Any]:
            if ref == PACKET:
                self.asked.append((ref, key or ""))
            return self.state

        return call

    def finish(self) -> None:
        self.state |= {"status": "done", "segments": self.segments}

    def fail(self, code: str) -> None:
        self.state |= {"status": "failed", "error": {"code": code, "message": "The model could not be reached."}}


def parent() -> Any:
    """Split the packet, then start one `read_notice` run per document it lists. Every port is connected, as the
    definition check asks."""
    ends = ("done", "failed")
    return parse(
        {
            "schemaVersion": 2,
            "id": "packet",
            "name": "Packet",
            "nodes": [
                {
                    "id": "in",
                    "type": "ops.trigger.request",
                    "typeVersion": 1,
                    "name": "in",
                    "parameters": {
                        "inputSchema": {
                            "type": "object",
                            "properties": {"file": {"type": "string", "format": "file", "title": "Packet"}},
                        }
                    },
                },
                {
                    "id": "split",
                    "type": "ops.ai.split",
                    "typeVersion": 1,
                    "name": "split",
                    "parameters": {"file": "$.input.file"},
                },
                {
                    "id": "each",
                    "type": "ops.action.workflow",
                    "typeVersion": 1,
                    "name": "each",
                    "parameters": {
                        "workflow": "read_notice",
                        "forEach": "$.nodes.split.out.documents",
                        "input": {"file": "$.input.file", "type": "$.item.typeId", "pages": "$.item.pages"},
                    },
                },
                *({"id": e, "type": "ops.flow.end", "typeVersion": 1, "name": e, "parameters": {}} for e in ends),
            ],
            "connections": [
                {"from": {"node": "in", "port": "payload"}, "to": {"node": "split", "port": "in"}},
                {"from": {"node": "split", "port": "ok"}, "to": {"node": "each", "port": "in"}},
                {"from": {"node": "split", "port": "review"}, "to": {"node": "each", "port": "in"}},
                {"from": {"node": "split", "port": "error"}, "to": {"node": "failed", "port": "in"}},
                {"from": {"node": "each", "port": "started"}, "to": {"node": "done", "port": "in"}},
                {"from": {"node": "each", "port": "error"}, "to": {"node": "failed", "port": "in"}},
            ],
        }
    )


def build(
    d: Any,
    packet: Packet,
    runs: FakeRuns,
    journal: MemoryJournal,
    saver: InMemorySaver,
    *,
    kill: str | None = None,
    rerun: bool = False,
) -> Any:
    ports = EnginePorts(
        tools=FakeTools(),
        reviews=FakeReviews(),
        runs=runs,
        documents=packet,  # type: ignore[arg-type]
        faults=Faults(ignore_recorded=rerun),
    )
    if kill:
        ports.hooks = KillAfter(kill)
    return compile_definition(d, default_registry(), ports=ports, journal=journal, checkpointer=saver)


def start(packet: Packet, runs: FakeRuns) -> tuple[Any, MemoryJournal, InMemorySaver]:
    journal, saver = MemoryJournal(), InMemorySaver()
    return build(parent(), packet, runs, journal, saver), journal, saver


async def wake(g: Any, run: str) -> None:
    """The service event that ends the split, as agents-service delivers it to the parked step."""
    event = {"splitId": SPLIT_ID, "fileId": PACKET}
    await g.ainvoke(Command(resume={"event": event}), config(run), durability="sync")


async def split_out(g: Any, run: str) -> dict[str, Any]:
    return (await g.aget_state(config(run))).values[channel("split")]


async def test_a_packet_of_three_notices_starts_one_child_per_notice_each_with_its_own_pages() -> None:
    assert validate(parent(), default_registry()) == []
    packet, runs = Packet(THREE), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s1"), durability="sync")
    [paused] = (await g.aget_state(config("s1"))).interrupts
    wait = paused.value
    assert (wait["kind"], wait["event"], wait["key"]) == ("external", "split.finished", SPLIT_ID), wait
    assert runs.started == {}, "no child starts while the split is under way"
    packet.finish()
    await wake(g, "s1")
    env = await split_out(g, "s1")
    assert env["port"] == "ok" and (env["out"]["splitId"], env["out"]["fileId"], env["out"]["count"]) == (
        SPLIT_ID,
        PACKET,
        3,
    ), env
    assert [(d["id"], d["typeId"], d["pages"], d["confidence"]) for d in env["out"]["documents"]] == [
        ("seg_1", "levy_notice", [1, 2], "high"),
        ("seg_2", "levy_notice", [3], "high"),
        ("seg_3", "garnishment_order", [4, 5, 6], "high"),
    ]
    assert [c["input"] for c in runs.started.values()] == [
        {"file": PACKET, "type": "levy_notice", "pages": [1, 2]},
        {"file": PACKET, "type": "levy_notice", "pages": [3]},
        {"file": PACKET, "type": "garnishment_order", "pages": [4, 5, 6]},
    ]
    # The step's key without the attempt, as Extract from file asks, so a step run again asks for the same split.
    assert {key for _, key in packet.asked} == {"s1:split:1"}, packet.asked


async def test_a_worker_that_dies_after_the_wake_asks_for_no_second_split_and_waits_on_no_finished_one() -> None:
    packet, runs = Packet(THREE), FakeRuns()
    g, journal, saver = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s2"), durability="sync")
    packet.finish()
    with contextlib.suppress(Killed):
        await wake(build(parent(), packet, runs, journal, saver, kill="split"), "s2")
    # The re-run ignores the recorded output, so the step runs a third time, now with the split already finished.
    again = build(parent(), packet, runs, journal, saver, rerun=True)
    await again.ainvoke(None, config("s2"), durability="sync")
    assert not (await again.aget_state(config("s2"))).interrupts, "it read the finished split instead of waiting"
    assert len(runs.started) == 3 and {key for _, key in packet.asked} == {"s2:split:1"}, (runs.started, packet.asked)


async def test_a_split_that_fails_takes_the_error_port_with_its_code_and_starts_no_child() -> None:
    packet, runs = Packet(THREE), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s3"), durability="sync")
    packet.fail("model_unavailable")
    await wake(g, "s3")
    env = await split_out(g, "s3")
    assert env["port"] == "error" and env["out"]["code"] == "model_unavailable", env
    assert runs.calls == 0, "the loop never ran"


async def test_a_notice_the_split_is_unsure_of_stays_in_the_list_with_its_pages_and_its_confidence() -> None:
    """Decided: each notice is read anyway and its case flagged, so a low-confidence document is listed and started
    like the others; whether the step leaves by ok or review, the run goes on to the loop."""
    packet, runs = Packet([notice(1, "levy_notice", [1, 2]), notice(2, "levy_notice", [3, 4, 5], "low")]), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s4"), durability="sync")
    packet.finish()
    await wake(g, "s4")
    env = await split_out(g, "s4")
    assert env["port"] in ("ok", "review"), env
    assert [(d["pages"], d["confidence"]) for d in env["out"]["documents"]] == [([1, 2], "high"), ([3, 4, 5], "low")]
    assert [c["input"]["pages"] for c in runs.started.values()] == [[1, 2], [3, 4, 5]]


def child(read: dict[str, Any]) -> Any:
    """A `read_notice` run: Extract from file on the pages the parent hands it. `read` says what to read."""
    ends = ("ok", "review", "unreadable", "error")
    return parse(
        {
            "schemaVersion": 2,
            "id": "read_notice",
            "name": "Read notice",
            "nodes": [
                {
                    "id": "in",
                    "type": "ops.trigger.request",
                    "typeVersion": 1,
                    "name": "in",
                    "parameters": {
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "file": {"type": "string", "format": "file", "title": "Packet"},
                                "pages": {"type": "array", "items": {"type": "integer"}, "title": "Pages"},
                            },
                        }
                    },
                },
                {
                    "id": "read",
                    "type": "ops.ai.extract",
                    "typeVersion": 1,
                    "name": "read",
                    "parameters": {"file": "$.input.file", "pages": "$.input.pages"} | read,
                },
                *({"id": e, "type": "ops.flow.end", "typeVersion": 1, "name": e, "parameters": {}} for e in ends),
            ],
            "connections": [
                {"from": {"node": "in", "port": "payload"}, "to": {"node": "read", "port": "in"}},
                *({"from": {"node": "read", "port": e}, "to": {"node": e, "port": "in"}} for e in ends),
            ],
        }
    )


@pytest.mark.parametrize(
    "read",
    [
        {"fields": [{"key": "debtor", "type": "text"}]},
        # A document type rebuilds the request in its own branch, which a forwarded `pages` must survive.
        {"documentType": {"id": "levy_notice", "version": 2}},
    ],
)
async def test_a_child_reads_only_the_pages_it_was_given(read: dict[str, Any]) -> None:
    d = child(read)
    assert validate(d, default_registry()) == []
    files = Files({"id": "ext_1", "status": "done", "outcome": "ok", "corrections": [], **SCORED})
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), documents=files, file_data=files)  # type: ignore[arg-type]
    g = compile_definition(d, default_registry(), ports=ports, journal=MemoryJournal(), checkpointer=InMemorySaver())
    await g.ainvoke({"input": {"file": PACKET, "pages": [3, 4]}}, config("c1"), durability="sync")
    assert [(file_id, request.get("pages")) for file_id, request, _ in files.asked] == [(PACKET, [3, 4])], files.asked
