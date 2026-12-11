"""uc-216 a person invited as a viewer reads the team's work and changes none of it, api layer:
docs/usecases/platform-service/role-viewer.md."""

from __future__ import annotations

import secrets

from usecase_harness import (
    INVITED_PASSWORD,
    bearer,
    check,
    data,
    finish,
    invited,
    new_agent,
    people_stack,
    save_agent,
    signed_in,
)

PRIYA = "p.shah@harborpine.example"
# The workspace admin: roles apply in every team, so only an admin of every team edits one.
WANJIRU = "w.kamau@harborpine.example"

with people_stack() as (api, agents):
    priya = bearer(signed_in(api, PRIYA), "team_ops")
    email = f"viewer.{secrets.token_hex(3)}@harborpine.example"
    me = invited(api, priya, email, "viewer")
    h = bearer(me, "team_ops")
    check(
        "the viewer's token names team_ops as viewer",
        me.get("principal", {}).get("roles") == {"team_ops": "viewer"},
        me.get("principal"),
    )

    listed = agents.get("/v1/agents?page=1&pageSize=5", headers=h)
    rows = data(listed).get("data", []) if listed.status_code == 200 else []
    check("the viewer reads the team's agents (200)", listed.status_code == 200 and bool(rows), listed.text[:200])
    agent = rows[0] if rows else {"id": "ag_missing", "version": 1}
    r = agents.post("/v1/agents", json=new_agent("Viewer's agent", "Answers"), headers=h)
    check("the viewer cannot create an agent (403)", r.status_code == 403, r.text[:200])
    r = save_agent(agents, agent["id"], {"role": "Changed by a viewer"}, headers=h)
    check("the viewer cannot edit an agent (403)", r.status_code == 403, r.text[:200])
    r = agents.post(f"/v1/agents/{agent['id']}/publish-requests", json={"version": agent.get("version", 1)}, headers=h)
    check("the viewer cannot ask to publish an agent (403)", r.status_code == 403, r.text[:200])
    r = agents.delete(f"/v1/agents/{agent['id']}", headers=h)
    check("the viewer cannot delete an agent (403)", r.status_code == 403, r.text[:200])
    r = api.post("/v1/settings/members/invite", json={"emails": ["x@harborpine.example"], "role": "viewer"}, headers=h)
    check("the viewer cannot invite anyone (403)", r.status_code == 403, r.text[:200])
    r = agents.get("/v1/agents?page=1&pageSize=5", headers=bearer(me, "team_fraud"))
    check(
        "the viewer cannot act in a team they are not in (403 team_forbidden)",
        r.status_code == 403 and r.json()["error"]["code"] == "team_forbidden",
        r.text[:200],
    )

    # A viewer chats with the team's agents; once an admin takes chat run off the role, they still read their
    # conversation, but no way of starting a reply in it works.
    stream = {**h, "Accept": "text/event-stream"}
    offered = agents.get("/v1/chat/agents", headers=h)
    chattable = data(offered) if offered.status_code == 200 else []
    check("the viewer is offered an agent to chat with (200)", bool(chattable), offered.text[:200])
    agent_id = str(chattable[0]["id"]) if chattable else "ag_missing"
    made = agents.post("/v1/chat/threads", json={"agentId": agent_id, "kbIds": []}, headers=h)
    check("the viewer starts a conversation (201)", made.status_code == 201, made.text[:200])
    thread = str(data(made).get("id", "th_missing")) if made.status_code == 201 else "th_missing"
    sent = agents.post(f"/v1/chat/threads/{thread}/messages", json={"content": "Hello"}, headers=stream, timeout=120)
    check("the viewer chats with the team's default agent (200)", sent.status_code == 200, sent.text[:200])
    wanjiru = bearer(signed_in(api, WANJIRU))
    role = data(api.get("/v1/roles/viewer", headers=wanjiru))
    # Chat run goes back on the role whatever happens between, so a failed step leaves no later run without it.
    try:
        cells = [c for c in role.get("permissions", []) if (c["area"], c["action"]) != ("chat", "run")]
        r = api.put("/v1/roles/viewer/permissions", json={"permissions": cells}, headers=wanjiru)
        check("Wanjiru, the workspace admin, takes chat run off the viewer role (200)", r.status_code == 200, r.text[:200])
        h = bearer(signed_in(api, email, INVITED_PASSWORD), "team_ops")
        stream = {**h, "Accept": "text/event-stream"}
        read = agents.get(f"/v1/chat/threads/{thread}", headers=h)
        shown = data(read).get("messages", []) if read.status_code == 200 else []
        check("the viewer still reads their conversation (200)", read.status_code == 200 and len(shown) >= 2, read.text[:200])
        reply = str(shown[-1]["id"]) if shown else "m_missing"
        asks = {
            "send": (f"/v1/chat/threads/{thread}/messages", {"content": "And again?"}),
            "regenerate": (f"/v1/chat/threads/{thread}/messages", {"content": "", "regenerate": reply}),
            "retry": (f"/v1/threads/{thread}/messages/{reply}/retry", {}),
        }
        for name, (path, body) in asks.items():
            r = agents.post(path, json=body, headers=stream, timeout=120)
            check(f"the viewer without chat run cannot {name} a reply (403)", r.status_code == 403, r.text[:200])
        after = agents.get(f"/v1/chat/threads/{thread}", headers=h)
        kept = data(after).get("messages", []) if after.status_code == 200 else None
        check("no refused reply changed the conversation", kept is not None and len(kept) == len(shown), after.text[:200])
    finally:
        r = api.put("/v1/roles/viewer/permissions", json={"permissions": role.get("permissions", [])}, headers=wanjiru)
        check("Wanjiru puts chat run back on the viewer role (200)", r.status_code == 200, r.text[:200])

finish()
