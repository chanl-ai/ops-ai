"""uc-108 a chat shows when its budget is spent and the person continues, sdk layer:
docs/usecases/console/chat-budget-continue.md, step 3. James answers a conversation's budget through the Python SDK in
sdk/python. The SDK sends the answer as a resume on `/v1/threads/{id}/runs/stream`; this checks the route answers
there with the chat's own refusals. Pausing on a spent budget needs models-service and its gateway budgets, which the ui layer's stack runs
(test-uc-108-ui.mjs); the paused turn's Continue is proved there. Platform sign-in and agents-service on the scripted
model."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any

from usecase_harness import AGENTS_PORT, PLATFORM_INTERNAL_PORT, PLATFORM_PORT, agents, check, finish, platform

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai.errors import OpsError

PASSWORD = "northfield-demo"
AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
CONN: dict[str, Any] = {
    "base_url": "http://127.0.0.1",
    "services": {"platform": f"http://127.0.0.1:{PLATFORM_PORT}", "agents": f"http://127.0.0.1:{AGENTS_PORT}"},
}


def refusal(call: Any) -> tuple[int, str] | str:
    try:
        return f"answered {call()}"
    except OpsError as e:
        return (e.status, str(e.code))


with platform(), agents(env=AUTH):
    james = OpsAI.sign_in("j.richardson@harborpine.example", PASSWORD, team="team_ops", **CONN)
    made = james.raw.agents.agents_create({"name": f"Budget Desk {uuid.uuid4().hex[:4]}", "role": "Answers questions"})
    james.agents.publish(made["id"], version=made["version"], note="first")
    thread = str(james.chat.start(made["id"])["id"])
    list(james.chat.say(thread, "What are your opening hours?"))

    got = refusal(lambda: james.chat.budget(thread, "continue"))
    check(
        "3 the SDK's budget call reaches the thread stream: a conversation not paused answers 409 not_paused",
        got == (409, "not_paused"),
        got,
    )

finish()
