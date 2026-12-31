"""Stopping a thread's run while it runs: `POST /v1/threads/{id}/runs/{run}/cancel`.

The request sets a flag on the thread (`graph_threads.meta.stopRun`, the run's id), so it reaches the run whichever
process holds its lease. The kernel asks `ThreadStops` before each model call and each tool call of the run's agent
turns, every `stop_poll_seconds` while a model answers, and before a turn pauses for an approval (ops_agent_kernel
KernelPorts.stop): once the flag names the run, the turn ends with stop reason `cancelled`, what it wrote so far is
kept (a guarded agent's unchecked words leave the screen and the conversation), and no further call starts. Nobody
waits for a read made while a model answers: it runs in a task and a database transaction of its own, and one that
fails counts as not stopped. The flag names one run, so the thread's next run is not stopped by it.

An agent the reply asked (api/agent_calls.py) runs inside the asking run, and its turn keeps the run context the
asking turn set (graphs/agent_wrapper.py `acting_as`, which copies the thread and run already in the context), so its
model and tool calls read the asking run's flag. One it resumes after an approval is a run of its own and reads its
own thread's flag. A workflow run the reply started is its own run and goes on.
"""

from __future__ import annotations

from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso

from ..activities.gateway import current_run_context
from ..store.graphs import GraphStore

FLAG = "stopRun"


async def request_stop(store: GraphStore, thread_id: str, run_id: str, by: str) -> None:
    await store.merge_meta(thread_id, {FLAG: {"runId": run_id, "by": by, "at": now_iso()}}, lock=True)


def stop_of(meta: Json, run_id: str) -> Json | None:
    """The stop request for `run_id` in a thread's meta, if one was made."""
    flag = meta.get(FLAG)
    return dict(flag) if isinstance(flag, dict) and flag.get("runId") == run_id else None


class ThreadStops:
    """The kernel's stop port: whether a person stopped the run making this call, or one that started it (the run
    context names them all)."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store

    async def __call__(self) -> bool:
        ctx = current_run_context()
        for thread, run_id in ((ctx.thread, ctx.run_id), *ctx.starters):
            if thread and run_id and stop_of(await self.store.meta(thread), run_id) is not None:
                return True
        return False
