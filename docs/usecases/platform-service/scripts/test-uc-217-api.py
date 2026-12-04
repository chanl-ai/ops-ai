"""uc-217 a person invited as a builder builds the team's agents and asks to publish, and runs no people or
policies, api layer: docs/usecases/platform-service/role-builder.md. Builders decide their team's reviews since D59, so
the review refusal is a viewer's."""

from __future__ import annotations

import secrets

from usecase_harness import bearer, check, data, finish, invited, people_stack, save_agent, signed_in, new_agent

PRIYA = "p.shah@harborpine.example"

# Publish requests wait for a reviewer instead of going live at once.
with people_stack(agents_env={"OPS_REGISTRY_AUTO_APPROVE": "false"}) as (api, agents):
    priya = bearer(signed_in(api, PRIYA), "team_ops")
    # Reviews are optional: a new workspace publishes at once until an admin turns review on in Settings › Policies.
    r = api.put("/v1/policies/publishReview", json={"value": {"agents": "always"}}, headers=priya)
    check("Priya turns publish review on for the team's agents", r.status_code == 200, r.text[:200])
    priya = bearer(signed_in(api, PRIYA), "team_ops")  # a policy change refreshes every token
    me = invited(api, priya, f"builder.{secrets.token_hex(3)}@harborpine.example", "builder")
    h = bearer(me, "team_ops")

    r = agents.post("/v1/agents", json=new_agent(f"Desk {secrets.token_hex(2)}", "Answers"), headers=h)
    agent = data(r) if r.status_code in (200, 201) else {}
    check("the builder creates an agent in the team", bool(agent.get("id")), r.text[:200])
    r = save_agent(agents, agent.get("id", "ag_x"), {"role": "Answers branch questions"}, headers=h)
    check("the builder edits it (200)", r.status_code == 200, r.text[:200])
    version = data(r).get("version", agent.get("version", 1)) if r.status_code == 200 else 1
    r = agents.post(f"/v1/agents/{agent.get('id', 'ag_x')}/publish-requests", json={"version": version}, headers=h)
    request = data(r) if r.status_code in (200, 201) else {}
    check("the builder asks to publish, and the request waits", request.get("status") == "pending", r.text[:200])
    viewer = bearer(invited(api, priya, f"viewer.{secrets.token_hex(3)}@harborpine.example", "viewer"), "team_ops")
    r = agents.post(
        f"/v1/publish-requests/{request.get('id', 'pr_x')}/decision", json={"decision": "approved"}, headers=viewer
    )
    check("a viewer cannot decide the review (403)", r.status_code == 403, r.text[:200])
    r = api.post("/v1/settings/members/invite", json={"emails": ["x@harborpine.example"], "role": "viewer"}, headers=h)
    check("the builder cannot invite anyone (403)", r.status_code == 403, r.text[:200])
    r = api.put("/v1/policies/requesterMayDecide", json={"value": False}, headers=h)
    check("the builder cannot change a policy (403)", r.status_code == 403, r.text[:200])

finish()
