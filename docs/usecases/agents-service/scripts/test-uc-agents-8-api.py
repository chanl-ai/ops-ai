# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-8 an agent names its owner, api layer: docs/usecases/agents-service/an-agent-names-its-owner.md, steps 1
to 8.

platform-service and agents-service on the target, with the workflow worker whose relay carries audit entries to the
account's audit log. A builder makes an agent and is its owner, with the team's one admin as sponsor; the agent the
install seeded has neither. A person of another team is refused as owner, and only who may edit the agent changes the
three fields. Each change is one audit entry; a publish, a new version and an exported file applied back leave them
alone. With the team's owner rule on, an agent with no owner is refused at the publish check and the publish request.
No model is called.

A policy change refuses every token issued before it, so each part of step 8 signs in anew; the agents are deleted by
the last sign-in, and the rule is put back to off, also when a step fails."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, new_agent, person, role_accounts, scratch, until

RULE = "/v1/policies/ownerRequired"
CHANGED = "agent.governance.changed"
# The agent the install seeds for the team: made by the install, not by a person.
SEEDED = "ag_branch"
NOTE = {"note": "uc-agents-8"}


def governance(api: httpx.Client, agent_id: str) -> dict[str, Any]:
    """The agent's owner, sponsor and class as its page reads them: emails and the declared and effective class."""
    read = api.get(f"/v1/agents/{agent_id}")
    held = (data(read) or {}).get("governance") or {} if read.status_code == 200 else {}
    klass = held.get("dataClass") or {}
    return {
        "owner": (held.get("owner") or {}).get("email"),
        "sponsor": (held.get("sponsor") or {}).get("email"),
        "declared": klass.get("declared"),
        "value": klass.get("value"),
    }


def problem_kinds(res: httpx.Response) -> list[str]:
    """The kinds a refused publish names, from the check's reply or the request's error."""
    body = res.json()
    listed = (body.get("data") or {}).get("problems")
    listed = listed or ((body.get("error") or {}).get("details") or {}).get("problems")
    return [str(p.get("kind")) for p in listed or []]


def code(res: httpx.Response) -> str:
    return str((res.json().get("error") or {}).get("code"))


def the_rule(on: bool) -> int:
    """The team's admin sets "Require an owner to publish"; the status of the save."""
    with client("platform", "admin") as priya:
        return priya.put(RULE, json={"value": on}).status_code


JAMES, PRIYA, MAYA = person("builder"), person("admin"), person("approver")
# A person of another team: the second roles team's approver in the dev seed.
OUTSIDER = role_accounts().dev_account("approver", 2).email
made: list[str] = []
rule_on = False

with scratch() as run:
    try:
        with (
            client("agents", "builder") as james,
            client("platform", "admin") as priya,
            client("agents", "viewer") as viewer,
            client("agents", "approver") as approver,
            client("agents", "chat_user") as chat_user,
            client("agents", "admin", team=2) as elsewhere,
        ):
            # 1. The person who makes an agent answers for it; the team's one admin is its sponsor.
            created = james.post("/v1/agents", json=new_agent(run.name("Card disputes"), "Opens card disputes"))
            assert created.status_code == 201, created.text[:300]
            agent = str(data(created)["id"])
            made.append(agent)
            start = governance(james, agent)
            check(
                "1 a builder's new agent names the builder as owner and the team's one admin as sponsor",
                start == {"owner": JAMES, "sponsor": PRIYA, "declared": None, "value": None},
                start,
            )

            # 2. Nobody answers for an agent no person made, until someone is named. The install's own agent is the
            # one a client can read: a key's create is refused (403 role_required), so a key never makes one.
            seeded = james.get(f"/v1/agents/{SEEDED}")
            by_seed = governance(james, SEEDED)
            check(
                "2 an agent the install seeded, made by no person, has no owner and no sponsor",
                seeded.status_code == 200
                and (by_seed["owner"], by_seed["sponsor"], by_seed["declared"]) == (None,) * 3,
                {"http": seeded.status_code, "governance": (data(seeded) or {}).get("governance")},
            )

            # 3. An owner must be in the agent's team: a person of another team is refused and nothing is saved.
            path = f"/v1/agents/{agent}/governance"
            refused = james.put(path, json={"owner": OUTSIDER})
            check(
                "3 naming a person of another team as owner is 422 not_in_team, and the agent reads as before",
                refused.status_code == 422 and code(refused) == "not_in_team" and governance(james, agent) == start,
                {"http": refused.status_code, "body": refused.text[:300], "after": governance(james, agent)},
            )

            # 4. Only who may edit the agent changes who answers for it; another team is not told it exists.
            asked = {"viewer": viewer, "approver": approver, "chat user": chat_user, "admin of another team": elsewhere}
            answers = {who: api.put(path, json={"owner": None}).status_code for who, api in asked.items()}
            check(
                "4 a viewer, an approver and a chat user get 403, an admin of another team 404, and nothing changed",
                answers == {"viewer": 403, "approver": 403, "chat user": 403, "admin of another team": 404}
                and governance(james, agent) == start,
                {"answers": answers, "after": governance(james, agent)},
            )

            # 5. The builder hands the agent over; the account's audit log says who changed what, from what, to what.
            changed = james.put(path, json={"owner": MAYA, "sponsor": None, "dataClass": "confidential"})
            handed = {"owner": MAYA, "sponsor": None, "declared": "confidential", "value": "confidential"}
            check(
                "5 the builder changes the owner, clears the sponsor and declares the class (200)",
                changed.status_code == 200 and governance(james, agent) == handed,
                {"http": changed.status_code, "body": changed.text[:300], "after": governance(james, agent)},
            )

            def entries() -> list[dict[str, Any]] | None:
                page = data(priya.get("/v1/audit", params={"action": CHANGED, "pageSize": 200})) or {}
                mine = [e for e in page.get("data") or [] if e.get("targetId") == agent]
                return mine if len(mine) >= 3 else None

            logged = until(entries, timeout=60) or []
            fields = sorted(
                (
                    str((e.get("detail") or {}).get("field")),
                    str(e.get("actorEmail") or e.get("actor")),
                    str(e.get("targetKind")),
                    (e.get("detail") or {}).get("before"),
                    (e.get("detail") or {}).get("after"),
                )
                for e in logged
            )
            check(
                "5 the audit log holds one entry per changed field with the actor, the agent, before and after",
                fields
                == [
                    ("dataClass", JAMES, "agent", None, "confidential"),
                    ("owner", JAMES, "agent", JAMES, MAYA),
                    ("sponsor", JAMES, "agent", PRIYA, None),
                ],
                logged,
            )

            # 6. Who answers for an agent belongs to the agent, not a version: a publish and a new version keep it.
            sent = james.post(f"/v1/agents/{agent}/publish-requests", json={"version": 1, **NOTE})
            after_publish = governance(james, agent)
            view = data(james.get(f"/v1/agents/{agent}/spec"))
            changed_spec = {**view["spec"], "role": "Opens card disputes and asks for the receipt"}
            base = {"baseVersion": view["version"], "baseDigest": view["digest"]}
            saved = james.put(f"/v1/agents/{agent}/spec", json={"spec": changed_spec, **base})
            version = (data(saved) or {}).get("version") if saved.status_code == 200 else None
            check(
                "6 a publish and a saved new version keep the owner, the sponsor and the class",
                sent.status_code == 201
                and after_publish == handed
                and saved.status_code == 200
                and version == 2
                and governance(james, agent) == handed,
                {"publish": sent.text[:200], "save": saved.status_code, "version": version, "after": after_publish},
            )

            # 7. The exported file shows who answers for the agent, and applying a file never changes it: the file as
            # exported and a copy naming another owner both differ from the agent in nothing, and the copy, saved,
            # leaves the owner as it was.
            exported = data(james.get(f"/v1/agents/{agent}/spec"))
            block = exported["spec"].get("governance")
            copy = {**exported["spec"], "governance": {**(block or {}), "owner": JAMES}}
            same = james.post(f"/v1/agents/{agent}/spec/diff", json={"spec": exported["spec"]})
            other = james.post(f"/v1/agents/{agent}/spec/diff", json={"spec": copy})
            base = {"baseVersion": exported["version"], "baseDigest": exported["digest"]}
            applied = james.put(f"/v1/agents/{agent}/spec", json={"spec": copy, **base})
            reread = data(james.get(f"/v1/agents/{agent}/spec"))
            check(
                "7 the exported spec carries governance, and applying it or a copy naming another owner changes nothing",
                block == {"owner": MAYA, "sponsor": None, "dataClass": "confidential"}
                and (same.status_code, other.status_code) == (200, 200)
                and data(same)["changes"] == []
                and data(other)["changes"] == []
                and applied.status_code == 200
                and reread["digest"] == exported["digest"]
                and reread["spec"].get("governance") == block
                and governance(james, agent) == handed,
                {
                    "governance": block,
                    "same": same.text[:200],
                    "other": other.text[:200],
                    "applied": applied.status_code,
                },
            )

            # 8. With the team's owner rule on, an agent nobody answers for is not published; with it off it is.
            bare_made = james.post("/v1/agents", json=new_agent(run.name("Fee waivers"), "Answers fee questions"))
            assert bare_made.status_code == 201, bare_made.text[:300]
            bare = str(data(bare_made)["id"])
            made.append(bare)
            cleared = james.put(f"/v1/agents/{bare}/governance", json={"owner": None})
            assert cleared.status_code == 200, cleared.text[:300]

        turned_on = the_rule(True)
        rule_on = turned_on == 200
        with client("agents", "builder") as james:
            checked = james.get(f"/v1/agents/{bare}/publish-check", params={"version": 1})
            asked_bare = james.post(f"/v1/agents/{bare}/publish-requests", json={"version": 1, **NOTE})
            owned = james.get(f"/v1/agents/{agent}/publish-check", params={"version": version})
            check(
                "8 with the owner rule on, the publish check and the publish request refuse the agent with no owner",
                turned_on == 200
                and checked.status_code == 200
                and data(checked).get("canRequest") is False
                and problem_kinds(checked) == ["owner_missing"]
                and asked_bare.status_code == 422
                and code(asked_bare) == "cannot_publish"
                and problem_kinds(asked_bare) == ["owner_missing"],
                {"rule": turned_on, "check": checked.text[:300], "request": asked_bare.text[:300]},
            )
            check(
                "8 the same rule lets an agent with an owner through the publish check",
                owned.status_code == 200 and data(owned).get("canRequest") is True,
                owned.text[:300],
            )

        turned_off = the_rule(False)
        rule_on = turned_off != 200
        with client("agents", "builder") as james:
            published = james.post(f"/v1/agents/{bare}/publish-requests", json={"version": 1, **NOTE})
            check(
                "8 with the rule off, the same agent with no owner publishes",
                turned_off == 200 and published.status_code == 201,
                {"rule": turned_off, "request": published.text[:300]},
            )
    finally:
        if rule_on:
            the_rule(False)
        # Deleted by a sign-in made after the last policy change; leaving this client deletes what it tracks.
        with client("agents", "builder", run) as last:
            for agent_id in made:
                run.track(last, f"/v1/agents/{agent_id}")

finish()
