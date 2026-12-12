"""Split a file into documents, and read one document by its pages, on an in-memory checkpointer and journal, by
failure mode: a packet's notices never reach the loop that starts one child each, or the step does not wait for the
split's end; a worker that dies after the wake asks or starts again, or waits on a split that already ended; a failed
split starts children anyway; a step woken by a failed split asks again, which requeues it, and waits for ever; a run
that starts after a split failed cannot retry it; a notice the split is unsure of, or cannot type, is dropped from the
list, or leaves by ok, or loses its flag on the way to its child; a split that lists nothing ends silently by ok; a
split that never ends waits for ever; a child reads the whole file instead of its own pages, or reads them with pages
the step resolved to nothing."""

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
    the first, and an ask for a split that failed requeues it (splits.py:261). The port's method names are the
    builder's choice, so any call is answered with the split's state; a call on the file's id is the ask, its key is
    kept, and a call by the split's id (or one that says `ask=False`) only reads."""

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
            if ref == PACKET and more.get("ask", True):
                self.asked.append((ref, key or ""))
                if self.state["status"] == "failed":
                    self.state |= {"status": "queued", "error": None}
            return dict(self.state)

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
                        # The flag the review app reads: the document's confidence and typeId, kept with its split.
                        "input": {
                            "file": "$.input.file",
                            "type": "$.item.typeId",
                            "pages": "$.item.pages",
                            "confidence": "$.item.confidence",
                            "documentId": "$.item.id",
                            "splitId": "$.nodes.split.out.splitId",
                        },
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
    assert [(c["input"]["type"], c["input"]["pages"]) for c in runs.started.values()] == [
        ("levy_notice", [1, 2]),
        ("levy_notice", [3]),
        ("garnishment_order", [4, 5, 6]),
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


async def test_a_step_woken_by_a_failed_split_reads_it_and_never_asks_again_which_would_requeue_it() -> None:
    """Asking for a split that failed requeues it, so a woken pass that asked parked again on a split that had just
    ended, and waited until the time limit. The fake requeues on an ask, as documents-service does."""
    packet, runs = Packet(THREE), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s5"), durability="sync")
    asked = len(packet.asked)
    packet.fail("partition_invalid")
    await wake(g, "s5")
    assert not (await g.aget_state(config("s5"))).interrupts, "woken by a failed split, the step parked again"
    env = await split_out(g, "s5")
    assert env["port"] == "error" and env["out"]["code"] == "partition_invalid", env
    assert (len(packet.asked), packet.state["status"], runs.calls) == (asked, "failed", 0), packet.asked


async def test_a_run_that_starts_after_a_split_failed_asks_again_and_the_same_split_is_requeued() -> None:
    """The other side of the woken pass: a pass that no event woke is how a failed split is tried again."""
    packet, runs = Packet(THREE), FakeRuns()
    packet.fail("model_unavailable")
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s6"), durability="sync")
    [paused] = (await g.aget_state(config("s6"))).interrupts
    assert (paused.value["event"], paused.value["key"], packet.state["status"]) == (
        "split.finished",
        SPLIT_ID,
        "queued",
    )


async def test_a_split_that_lists_no_document_leaves_by_review_with_a_count_of_zero() -> None:
    packet, runs = Packet([]), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s13"), durability="sync")
    packet.finish()
    await wake(g, "s13")
    env = await split_out(g, "s13")
    assert (env["port"], env["out"]["count"], env["out"]["documents"], runs.calls) == ("review", 0, [], 0), env


async def test_a_split_that_never_ends_waits_the_step_time_limit_then_takes_the_error_port_as_split_timeout() -> None:
    packet, runs = Packet(THREE), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s15"), durability="sync")
    [paused] = (await g.aget_state(config("s15"))).interrupts
    assert paused.value["timeoutSeconds"] == 1200.0, paused.value
    await g.ainvoke(Command(resume={"timeout": True}), config("s15"), durability="sync")
    env = await split_out(g, "s15")
    assert env["port"] == "error" and env["out"]["code"] == "split_timeout", env
    assert (packet.state["status"], runs.calls) == ("queued", 0), (
        "it asked again instead of leaving, or started a child"
    )


@pytest.mark.parametrize(
    "unsure",
    [
        notice(2, "levy_notice", [3, 4, 5], "low"),
        # A page the split could not type, such as a cover sheet, stays a case for a person (decided 2026-12-12).
        notice(2, None, [3, 4, 5], "high"),
    ],
    ids=["low confidence", "no type"],
)
async def test_a_notice_the_split_is_unsure_of_stays_listed_and_started_and_its_flag_reaches_its_child(
    unsure: dict[str, Any],
) -> None:
    packet, runs = Packet([notice(1, "levy_notice", [1, 2]), unsure]), FakeRuns()
    g, _, _ = start(packet, runs)
    await g.ainvoke({"input": {"file": PACKET}}, config("s4"), durability="sync")
    packet.finish()
    await wake(g, "s4")
    env = await split_out(g, "s4")
    assert env["port"] == "review" and env["out"]["count"] == 2, env
    assert [(d["typeId"], d["pages"], d["confidence"]) for d in env["out"]["documents"]] == [
        ("levy_notice", [1, 2], "high"),
        (unsure["typeId"], unsure["pages"], unsure["confidence"]),
    ]
    inputs = [c["input"] for c in runs.started.values()]
    assert [(i["pages"], i["confidence"], i.get("type")) for i in inputs] == [
        ([1, 2], "high", "levy_notice"),
        (unsure["pages"], unsure["confidence"], unsure["typeId"]),
    ]
    assert [(i["splitId"], i["documentId"]) for i in inputs] == [(SPLIT_ID, "seg_1"), (SPLIT_ID, "seg_2")]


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


def extract_ports(files: Files) -> EnginePorts:
    return EnginePorts(tools=FakeTools(), reviews=FakeReviews(), documents=files, file_data=files)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "read",
    [
        {"fields": [{"key": "debtor", "type": "text"}]},
        # A document type, Detect (a page the split could not type) and a proposed read each rebuild the request in
        # their own branch, which a forwarded `pages` must survive.
        {"documentType": {"id": "levy_notice", "version": 2}},
        {"detect": True},
        {"read": "propose"},
    ],
    ids=["fields", "type", "detect", "propose"],
)
async def test_a_child_reads_only_the_pages_it_was_given(read: dict[str, Any]) -> None:
    d = child(read)
    assert validate(d, default_registry()) == []
    files = Files({"id": "ext_1", "status": "done", "outcome": "ok", "corrections": [], **SCORED})
    g = compile_definition(
        d, default_registry(), ports=extract_ports(files), journal=MemoryJournal(), checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"file": PACKET, "pages": [3, 4]}}, config("c1"), durability="sync")
    assert [(file_id, request.get("pages")) for file_id, request, _ in files.asked] == [(PACKET, [3, 4])], files.asked


async def test_a_full_text_read_returns_only_the_pages_it_was_given_or_the_definition_check_refuses_them() -> None:
    d = child({"read": "text"})
    if problems := validate(d, default_registry()):
        assert any("pages" in str(p) for p in problems), problems
        return
    pages: list[dict[str, Any]] = [{"number": n, "text": f"Page {n}", "blocks": []} for n in range(1, 7)]
    reading: dict[str, Any] = {
        "fileId": PACKET,
        "digest": "d1",
        "status": "done",
        "readerVersion": "r1",
        "pages": pages,
    }
    files = Files({}, reading)
    g = compile_definition(
        d, default_registry(), ports=extract_ports(files), journal=MemoryJournal(), checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"file": PACKET, "pages": [3, 4]}}, config("c2"), durability="sync")
    out = (await g.aget_state(config("c2"))).values[channel("read")]["out"]
    assert [p["number"] for p in out["pages"]] == [3, 4], out["pages"]


@pytest.mark.parametrize("given", [{}, {"pages": []}], ids=["nothing", "empty list"])
async def test_a_step_whose_pages_resolve_to_nothing_takes_the_error_port_and_reads_no_file(
    given: dict[str, Any],
) -> None:
    """A step told to read pages that came to none read the whole packet for every notice."""
    files = Files({"id": "ext_1", "status": "done", "outcome": "ok", "corrections": [], **SCORED})
    d = child({"fields": [{"key": "debtor", "type": "text"}]})
    g = compile_definition(
        d, default_registry(), ports=extract_ports(files), journal=MemoryJournal(), checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"file": PACKET} | given}, config("c3"), durability="sync")
    env = (await g.aget_state(config("c3"))).values[channel("read")]
    assert env["port"] == "error" and env["out"].get("code"), env
    assert files.asked == [], "the request went out with no pages"


async def test_a_page_the_file_does_not_have_is_asked_once_and_takes_the_error_port_with_its_code() -> None:
    """The file cannot grow a page: a second request fails the same way, and the step left by the error port with no
    code, so a workflow could not tell a missing page from an outage."""
    error = {"code": "page_out_of_range", "message": "Page 5 is past the end: the file has 3 pages"}
    files = Files({"id": "ext_1", "status": "failed", "fileId": PACKET, "error": error})
    g = compile_definition(
        child({"fields": [{"key": "debtor", "type": "text"}]}),
        default_registry(),
        ports=extract_ports(files),
        journal=MemoryJournal(),
        checkpointer=InMemorySaver(),
    )
    await g.ainvoke({"input": {"file": PACKET, "pages": [5]}}, config("c4"), durability="sync")
    env = (await g.aget_state(config("c4"))).values[channel("read")]
    assert (len(files.asked), env["port"], env["out"].get("code")) == (1, "error", "page_out_of_range"), env
