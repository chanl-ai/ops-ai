# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-998 a workflow splits a packet into its notices and reads each one apart, sdk layer:
docs/usecases/documents-service/one-notice-of-a-packet-is.md. The workflows the page describes, made, published and
run through the Python SDK in sdk/python (`ops.workflows`), on the target stack with its worker and its scripted model;
the packet (the loan packet with a routing sheet the split cannot type on its end), its team types and its upload are
the setup. Checks 4 to 7 are the api layer's, on what the SDK's runs return."""

from __future__ import annotations

import sys
from typing import Any

import packet_workflows as pw
from usecase_harness import ROOT, check, client, data, finish, put_in_files, scratch, service_url, target_team

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI

SERVICES = ("platform", "agents", "files", "documents")


def sdk_for(signed_in: Any) -> OpsAI:
    """The SDK as the builder a use case client is signed in as."""
    token = str(signed_in.headers["Authorization"]).removeprefix("Bearer ")
    return OpsAI(
        base_url=service_url("platform"),
        services={s: service_url(s) for s in SERVICES},
        access_token=token,
        team=str(signed_in.headers["X-Team-Id"]),
    )


def ai_steps(team: str, on: bool) -> bool:
    """Turns AI steps on for the acting team, as a builder may, and returns what the team had. The change moves the
    team's permission version, so each call signs in again."""
    with client("platform", "builder") as platform:
        listed = (data(platform.get("/v1/policies/aiSteps")) or {}).get("value")
        was = bool(listed.get(team)) if isinstance(listed, dict) else bool(listed)
        if was != on:
            platform.put("/v1/policies/aiSteps", json={"value": on})
        return was


def main() -> None:
    # The loan packet with a routing sheet of no known type on its end (the api layer's packet).
    built = pw.script("make_loan_packet").build(small=True, cover=True)
    rules = pw.script("loan_packet_rules")
    docs = built.truth["documents"]
    answers = rules.read_answers()
    wanted: list[tuple[str | None, list[int]]] = [
        (pw.kind_of(rules.TEAM_TYPE.get(d["type"], d["type"])), list(range(d["pages"][0], d["pages"][1] + 1)))
        for d in docs
    ]
    if wanted[-1][0] is not None:
        check("0 the packet ends with a notice of no type", False, wanted[-1])
        return
    team = target_team()
    was = ai_steps(team, True)
    try:
        with (
            scratch() as run,
            client("files", "builder", run) as files,
            client("documents", "builder", run) as documents,
            client("agents", "builder") as agents,
        ):
            file_id = put_in_files(files, run.name("loan-packet.pdf"), built.pdf, purpose="case_attachment")
            # A team type for each kind of notice the packet holds, none for the one the split cannot type.
            for each in dict.fromkeys(k for k, _ in wanted if k is not None):
                field = {"key": f"{each}_ref", "type": "text"}
                made = documents.post("/v1/document-types", json={"id": each, "name": each, "fields": [field]})
                if made.status_code not in (201, 409):
                    check(f"0 the team type {each} is made", False, made.text[:200])

            ops = sdk_for(agents)
            definitions = (pw.notice_workflow(), pw.packet_workflow())
            try:
                published = []
                for d in definitions:
                    ops.workflows.apply(d)
                    published.append((ops.workflows.publish(d["id"]) or {}).get("status"))
                check(
                    "4 a builder publishes the workflow that reads one notice and the one that splits a packet",
                    published == ["approved"] * 2,
                    published,
                )

                def get_run(run_id: str) -> dict[str, Any]:
                    return dict(ops.workflows.trace(run_id)["run"])

                def start() -> str:
                    return str(ops.workflows.run(pw.PARENT, input={"fileId": file_id}, mode="live")["runId"])

                def children() -> list[dict[str, Any]]:
                    rows: list[dict[str, Any]] = []
                    page = 1
                    while True:
                        got = ops.raw.agents.runs_list_engine(workflow_id=[pw.CHILD], page=page, page_size=50)
                        rows += [dict(r) for r in got["data"]]
                        if not got["pagination"].get("hasNext"):
                            return rows
                        page += 1

                parent, kids = pw.drive(start, get_run, children)
                pw.prove(parent, kids, wanted, answers, 5)
            finally:
                for d in definitions:
                    ops.workflows.pause(d["id"])
    finally:
        ai_steps(team, was)


main()
finish()
