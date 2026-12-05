"""read_frames by failure mode: an event the SDK has no type for reaches the caller as an UnknownFrame, never an
error, and the stream goes on to the next event."""

from ops_ai import UnknownFrame, read_frames


def test_an_unknown_event_arrives_as_an_unknown_frame_and_the_next_typed_frame_still_reads() -> None:
    plan = {"event": "plan", "runId": "run_1", "seq": 1, "data": {"title": "Check", "steps": [], "revision": 0}}
    later = {"event": "later_thing", "runId": "run_1", "seq": 2, "data": {"anything": True}}
    mode = {"event": "mode", "runId": "run_1", "seq": 3, "data": {"mode": "plan", "step": 1}}
    got = list(read_frames({"event": e["event"], "data": e} for e in (plan, later, mode)))
    assert [f.event if isinstance(f, UnknownFrame) else f["event"] for f in got] == ["plan", "later_thing", "mode"]
    assert isinstance(got[1], UnknownFrame)
    assert (got[1].seq, got[1].raw["data"]) == (2, {"anything": True})
    assert not isinstance(got[0], UnknownFrame) and not isinstance(got[2], UnknownFrame)
