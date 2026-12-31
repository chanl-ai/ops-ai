"""Stopping a thread's run while it runs: `POST /v1/threads/{id}/runs/{run}/cancel`.

The request sets a flag on the thread (`graph_threads.meta.stopRun`, the run's id), so it reaches the run whichever
process holds its lease. The kernel asks `ThreadStops` before each model call and each tool call of the run's agent
turns (ops_agent_kernel KernelPorts.stop): once the flag names the run, the turn ends with stop reason `cancelled`.
A tool call asked about then does not run. A model call asked about then is still sent, and is cancelled as it
answers: so a Stop that lands while a tool runs does not keep the next model call from starting. The flag names one
run, so the thread's next run is not stopped by it.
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
