"""uc-959 a test chat streams typed events and a turn can be stopped, sdk layer:
docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 3, 5 and 10. Maya chats through the Python SDK in
sdk/python: the reply's start frame names its run, and stopping that run once it has ended is refused. Platform
sign-in and agents-service on the scripted model."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from usecase_harness import AGENTS_PORT, PLATFORM_INTERNAL_PORT, PLATFORM_PORT, agents, check, finish, platform

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai.errors import OpsError

MAYA, PASSWORD = "m.okafor@harborpine.example", "northfield-demo"
AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
CONN: dict[str, Any] = {
    "base_url": "http://127.0.0.1",
    "services": {"platform": f"http://127.0.0.1:{PLATFORM_PORT}", "agents": f"http://127.0.0.1:{AGENTS_PORT}"},
}

with platform(), agents(env=AUTH):
    maya = OpsAI.sign_in(MAYA, PASSWORD, team="team_ops", **CONN)
    thread = maya.chat.start()
    frames = list(maya.chat.say(str(thread["id"]), "Hello"))
    start = next((f for f in frames if f.get("type") == "start"), {})
    run_id = str(start.get("runId") or "")
    check("5 the reply's start frame, read through the SDK, names its run", run_id.startswith("run"), start)

    seqs = [f.get("seq") for f in frames]
    later = list(maya.chat.resume(str(thread["id"]), run_id, after=int(seqs[1] or 0))) if len(frames) > 2 else []
    check(
        "10 picked up after the second frame's seq, each later frame arrives once, ending at done",
        [f.get("seq") for f in later] == seqs[2:] and bool(later) and later[-1].get("type") == "done",
        (seqs, [f.get("seq") for f in later]),
    )

    refused: OpsError | None = None
    try:
        maya.chat.stop(str(thread["id"]), run_id or "run_missing")
    except OpsError as e:
        refused = e
    check(
        "3 stopping the reply after it ended is refused (409 run_finished)",
        refused is not None and refused.status == 409 and refused.code == "run_finished",
        refused and (refused.status, refused.code),
    )

finish()
