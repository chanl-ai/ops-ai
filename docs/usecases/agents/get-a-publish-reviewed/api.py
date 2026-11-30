# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-114 get a publish reviewed, api layer: docs/usecases/agents/get-a-publish-reviewed/page.md, steps 1 and 2.

A builder makes and edits an agent; a reviewer, who decides publish requests, is refused the same create and edit (403).
A viewer who asks to change how the team's agents are published is refused (403). The mode itself and the decision on a
waiting request change the team's setting, so the ui layer runs them on a stack of its own."""

from __future__ import annotations

from usecase_harness import check, client, data, finish, save_agent, scratch

with (
    scratch() as run,
    client("agents", "builder", run) as builder,
    client("agents", "approver", run) as reviewer,
    client("platform", "viewer", run) as viewer,
):
    made = builder.post("/v1/agents", json={"name": run.name("desk"), "role": "Answers"})
    agent = data(made) if made.status_code == 201 else {}
    edited = save_agent(builder, agent.get("id", "ag_none"), {"role": "Answers the branch's questions"})
    check(
        "1 a builder makes an agent and edits it",
        made.status_code == 201 and edited.status_code == 200,
        {"create": made.status_code, "edit": edited.status_code},
    )

    refused_create = reviewer.post("/v1/agents", json={"name": run.name("reviewers-agent"), "role": "Answers"})
    refused_edit = save_agent(reviewer, agent.get("id", "ag_none"), {"role": "Changed by a reviewer"})
    check(
        "2 a reviewer is refused the same create and edit (403)",
        refused_create.status_code == 403 and refused_edit.status_code == 403,
        {"create": refused_create.status_code, "edit": refused_edit.status_code},
    )

    refused_setting = viewer.put("/v1/policies/publishReview", json={"value": {"agents": "never"}})
    check(
        "3 a viewer is refused a change to how the team's agents are published (403)",
        refused_setting.status_code == 403,
        {"http": refused_setting.status_code, "body": refused_setting.text[:200]},
    )

finish()
