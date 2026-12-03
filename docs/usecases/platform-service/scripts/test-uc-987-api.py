# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-987 a person of another team cannot read this team's knowledge or tools, api layer:
docs/usecases/platform-service/a-person-of-another-team-cannot.md. Writes one knowledge base in the roles team and
deletes it; on staging the second team's accounts come from staging-roles.env (make seed-roles ENV=staging)."""

from __future__ import annotations

from usecase_harness import check, client, data, finish, person, scratch, target_team

with scratch() as run:
    # The other team's person signs in first, so a missing second-team account fails before anything is written.
    with (
        client("kb", "admin", team=2) as outsider_kb,
        client("kb", "admin", team=2, acts_in=1) as naming_kb,
        client("agents", "admin", team=2, acts_in=1) as naming_agents,
    ):
        check("1 the other team's admin acts in a team of their own", target_team(2) != target_team(), target_team(2))
        with client("kb", "builder", run) as kb, client("kb", "viewer") as reader:
            made = kb.post("/v1/knowledge-bases", json={"name": run.name("loan-policies"), "owner": person("builder")})
            base = data(made) if made.status_code == 201 else {}
            check("2 the builder makes a knowledge base (201)", made.status_code == 201, made.text[:200])

            r = reader.get(f"/v1/knowledge-bases/{base.get('id')}")
            check("3 a viewer of the same team reads it (200)", r.status_code == 200, r.status_code)

            r = outsider_kb.get(f"/v1/knowledge-bases/{base.get('id')}")
            check("4 the other team's admin, in their own team, does not find it (404)", r.status_code == 404, r.text[:200])

            r = naming_kb.get(f"/v1/knowledge-bases/{base.get('id')}")
            check("5 naming this team on their own sign-in is refused (403)", r.status_code == 403, r.text[:200])

        with client("agents", "viewer") as reader_agents:
            r = reader_agents.get("/v1/tools")
            check("6 a viewer of this team lists its tools (200)", r.status_code == 200, r.status_code)
        r = naming_agents.get("/v1/tools")
        check("7 the other team's admin cannot list this team's tools (403)", r.status_code == 403, r.text[:200])

finish()
