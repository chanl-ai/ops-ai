"""`opsai risk`: AI Risk in the acting team, as the console's risk pages show it. `lines` lists the team's business
lines and adds one (adding needs team.manage), the same list New project picks from and Settings, AI Risk keeps.
`owners` lists the team's people who can own a project, with the user id a create's `owner` takes. `inventory` lists
the team's AI systems (--not-assessed for those with no risk level yet), shows one, and adds one built elsewhere with
its provider, model and version. `assess` answers a project's five intake questions, which set its risk level, shows
the latest answers with --show, or lists the questions with --questions; `level` sets the level by hand with a
reason (team.manage). `projects set`
changes a project's name, business line, owner or whether it uses AI, from the revision you read (a new owner
needs team.manage); `projects send` sends a project for sign-off on its latest assessment;
`projects delete` deletes a project and its documents (team.manage), only with --confirm.
`evidence` saves a project's evidence file (audit view too), with each download audited. `ask` asks the Policy
library, or a project's
documents and the library with --project; each Ask is audited and counted toward the person's hourly limit. `register`
lists, adds, edits and closes a project's risks; an edit or close names the revision it read, so an older edit is
refused."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path
from typing import Any

from ops_ai import OpsAI
from ops_ai._generated.platform.models import RiskAskIn
from ops_ai._transport import every_page, iter_rows

from .common import client, emit, parser, refuse, verb_options

# The kinds a system added by hand takes; an agent or workflow built here is a project that names it.
KINDS = ["model", "vendor_feature", "outside_system"]
# The intake's question keys, so each has a flag. Their words, answers and points come from the server's assessment
# form (`assess --questions`), and the server alone refuses a wrong answer.
ANSWERED = ("decides", "personalData", "actsOnOutput", "vendorModel", "reach")


def _flag(key: str) -> str:
    return "--" + "".join(f"-{c.lower()}" if c.isupper() else c for c in key)


def _new_assessment_id() -> str:
    return f"ra_{secrets.token_hex(8)}"


def _unrated(platform: Any) -> str:
    """The words for a project with no level, from the server's assessment form, so the CLI never types them."""
    return str(platform.risk_assessment_form()["unrated"]["label"])


def _system_line(e: dict[str, Any], unrated: str) -> str:
    made = " ".join(str(e[k]) for k in ("provider", "model", "version") if e.get(k))
    level = e.get("riskLevel") or unrated
    return f"{e['id']}  {e['name']}  {made or '-'}  {level}  {e['source']}"


def _inventory(ns: argparse.Namespace, platform: Any) -> int:
    if ns.verb == "show":
        unrated = _unrated(platform)
        entry = platform.risk_inventory_entry(ns.project_id)
        return emit(ns, entry, text=_system_line(entry, unrated))
    if ns.verb == "add":
        asked = {"name": ns.name, "kind": ns.kind, "provider": ns.provider, "model": ns.model, "version": ns.version}
        asked |= {"ownerUserId": ns.owner, "residual": ns.risk_level}
        made = platform.risk_create_project({**{k: v for k, v in asked.items() if v is not None}, "usesAi": True})
        return emit(ns, made, text=f"Added {made['id']}  {made['name']}")
    level = ["not_rated"] if ns.not_assessed else None
    kind = [ns.kind] if ns.kind else None
    provider = [ns.provider] if ns.provider else None
    unrated = _unrated(platform)
    found = every_page(platform.risk_inventory, search=ns.search, kind=kind, provider=provider, risk_level=level)
    return emit(ns, found, text="\n".join(_system_line(e, unrated) for e in found) or "No AI systems match.")


def _questions(ns: argparse.Namespace, platform: Any) -> int:
    form = platform.risk_assessment_form()
    lines = []
    for q in form["questions"]:
        lines.append(f"{_flag(q['key'])}  {q['label']}")
        lines += [f"    {o['value']}  {o['label']} ({o['points']} points)" for o in q["options"]]
    return emit(ns, form, text="\n".join(lines))


def _assess(ns: argparse.Namespace, platform: Any) -> int:
    if ns.questions:
        return _questions(ns, platform)
    if ns.project_id is None:
        sys.stderr.write("Not sent: name the project, or add --questions to list the questions\n")
        return 2
    if ns.show:
        a = platform.risk_latest_assessment(ns.project_id)
        if a is None:
            return emit(ns, None, text=f"{ns.project_id}: {_unrated(platform)} yet")
    else:
        missing = [_flag(q) for q in ANSWERED if getattr(ns, q) is None]
        if missing:
            sys.stderr.write(f"Not sent: every question needs an answer; missing {', '.join(missing)}\n")
            return 2
        asked = {"id": ns.id or _new_assessment_id(), "answers": {q: getattr(ns, q) for q in ANSWERED}}
        a = platform.risk_submit_assessment(ns.project_id, asked)
    reviews = ", ".join(f"{r['kind']} review {r['status']}" for r in a["reviews"]) or "no reviews"
    return emit(ns, a, text=f"{ns.project_id}: {a['points']} points, {a['riskLevel']}; {reviews}")


def _risk_line(e: dict[str, Any]) -> str:
    residual = f", residual {e['residualScore']}" if e.get("residualScore") is not None else ""
    return (
        f"{e['id']}  {e['title']}  {e['inherentScore']}{residual}  {e['band']}  {e['status']}  revision {e['revision']}"
    )


def _register(ns: argparse.Namespace, platform: Any) -> int:
    if ns.verb == "list":
        rows = every_page(lambda **q: platform.risk_register(ns.project_id, **q))
        return emit(ns, rows, text="\n".join(_risk_line(e) for e in rows) or "No risks in this register yet.")
    if ns.verb == "close":
        done = platform.risk_close_entry(ns.project_id, ns.risk_id, {"revision": ns.revision})
        return emit(ns, done, text=f"Closed {_risk_line(done)}")
    fields = {
        "title": ns.title, "category": ns.category, "likelihood": ns.likelihood, "impact": ns.impact,
        "cause": ns.cause, "consequence": ns.consequence, "mitigation": ns.mitigation, "owner": ns.owner,
        "dueOn": ns.due_on, "residualLikelihood": ns.residual_likelihood, "residualImpact": ns.residual_impact,
    }  # fmt: skip
    asked = {k: v for k, v in fields.items() if v is not None}
    if ns.verb == "edit":
        done = platform.risk_edit_entry(ns.project_id, ns.risk_id, {**asked, "revision": ns.revision})
        return emit(ns, done, text=f"Saved {_risk_line(done)}")
    # The id is the add's key: sending the same --id again answers the saved risk instead of adding a second one.
    made = platform.risk_add_entry(ns.project_id, {**asked, "id": ns.id or new_risk_id(), "origin": ns.origin})
    return emit(ns, made, text=f"Added {_risk_line(made)}")


def new_risk_id() -> str:
    """`re_` and 12 lowercase letters and digits, the shape the add route takes."""
    return "re_" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))


def _register_parser(areas: Any, common: list[argparse.ArgumentParser]) -> None:
    register = areas.add_parser("register", help="a project's risk register").add_subparsers(dest="verb", required=True)
    register.add_parser("list", parents=common, help="the project's risks, open and closed").add_argument("project_id")
    add = register.add_parser("add", parents=common, help="add a risk, rated likelihood by impact, 1 to 5 each")
    edit = register.add_parser("edit", parents=common, help="change a risk; --revision is the one you last read")
    close = register.add_parser("close", parents=common, help="close a risk; it stays in the register")
    for p in (add, edit, close):
        p.add_argument("project_id")
    for p in (edit, close):
        p.add_argument("risk_id")
        p.add_argument("--revision", type=int, required=True, help="the revision `register list` shows")
    add.add_argument("title")
    add.add_argument("--category", required=True, help="such as accuracy, privacy, fairness")
    add.add_argument("--origin", choices=["internal", "third_party"], default="internal")
    add.add_argument("--id", help="re_ and 12 letters or digits; sending it again adds nothing new")
    edit.add_argument("--title")
    edit.add_argument("--category")
    for p in (add, edit):
        p.add_argument("--likelihood", type=int, choices=range(1, 6), required=p is add)
        p.add_argument("--impact", type=int, choices=range(1, 6), required=p is add)
        p.add_argument("--residual-likelihood", type=int, choices=range(1, 6), help="after the mitigation")
        p.add_argument("--residual-impact", type=int, choices=range(1, 6), help="after the mitigation")
        for flag in ("--cause", "--consequence", "--mitigation", "--owner", "--due-on"):
            p.add_argument(flag)


def main(argv: list[str]) -> int:
    ap = parser("opsai risk", "AI Risk: lines, owners, the AI inventory, projects and Ask.")
    areas = ap.add_subparsers(dest="area", required=True)
    lines = areas.add_parser("lines", help="the team's business lines").add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    lines.add_parser("list", parents=common, help="the team's business lines, in the order they were added")
    lines.add_parser("add", parents=common, help="add a business line (team.manage)").add_argument("name")
    owners = areas.add_parser("owners", parents=common, help="the team's people who can own a project")
    owners.add_argument("--search", help="part of a name or email")
    projects = areas.add_parser("projects", help="the team's risk projects").add_subparsers(dest="verb", required=True)
    edit = projects.add_parser("set", parents=common, help="change a project; --revision is the one you last read")
    edit.add_argument("project_id")
    edit.add_argument("--revision", type=int, required=True)
    edit.add_argument("--name")
    edit.add_argument("--business-line", help="one of the team's lines (opsai risk lines list)")
    edit.add_argument("--owner", help="the user id of who answers for it (opsai risk owners); needs team.manage")
    edit.add_argument("--uses-ai", choices=("yes", "no"))
    send = projects.add_parser("send", parents=common, help="send a project for sign-off on its latest assessment")
    send.add_argument("project_id")
    send.add_argument("--id", help="rr_... to retry a send that lost its answer; default a new one")
    drop = projects.add_parser("delete", parents=common, help="delete a project and its documents (team.manage)")
    drop.add_argument("project_id")
    drop.add_argument("--confirm", action="store_true", help="delete it; without this nothing is sent")
    inventory = areas.add_parser("inventory", help="the team's AI systems").add_subparsers(dest="verb", required=True)
    listed = inventory.add_parser("list", parents=common, help="the team's AI systems, by name")
    listed.add_argument("--search", help="part of a name")
    listed.add_argument("--kind", choices=KINDS)
    listed.add_argument("--provider", help="one provider, as saved")
    listed.add_argument("--not-assessed", action="store_true", help="only systems with no risk level yet")
    inventory.add_parser("show", parents=common, help="one AI system").add_argument("project_id")
    add = inventory.add_parser("add", parents=common, help="add an AI system built elsewhere")
    add.add_argument("name")
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--provider", help="who makes it; a new one is added by naming it")
    add.add_argument("--model", help="which of their models or products")
    add.add_argument("--version", help="the version in use")
    add.add_argument("--owner", help="the user id of who answers for it (opsai risk owners); default you")
    add.add_argument("--risk-level", help="a starting level the assessment form allows; critical comes from `level`")
    assess = areas.add_parser("assess", parents=common, help="answer a project's intake, which sets its level")
    assess.add_argument("project_id", nargs="?")
    assess.add_argument("--show", action="store_true", help="show the latest answers instead of sending new ones")
    assess.add_argument("--questions", action="store_true", help="list the questions and the answers each takes")
    assess.add_argument("--id", help="ra_... to retry a send that lost its answer; default a new one")
    for q in ANSWERED:
        assess.add_argument(_flag(q), dest=q, help="an answer --questions lists")
    level = areas.add_parser("level", parents=common, help="set a project's level by hand (team.manage)")
    level.add_argument("project_id")
    level.add_argument("risk_level", help="a level the assessment form lists")
    level.add_argument("--reason", required=True, help="why; the audit log keeps it")
    evidence = areas.add_parser(
        "evidence", parents=common, help="save a project's evidence file: the project, documents, assessment, audit"
    )
    evidence.add_argument("project_id")
    evidence.add_argument("--out", help="the file to write; default <project>-evidence-<date>.json")
    ask = areas.add_parser("ask", parents=common, help="ask the Policy library, or a project with --project")
    ask.add_argument("question")
    ask.add_argument("--project", help="a project id: its documents first, then the Policy library")
    _register_parser(areas, common)
    ns = ap.parse_args(argv)
    if ns.area == "projects" and ns.verb == "delete" and not ns.confirm:
        sys.stderr.write(f"Not deleted: {ns.project_id} and its documents go for good; add --confirm to delete them\n")
        return 2
    try:
        return _dispatch(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _dispatch(ns: argparse.Namespace, ops: OpsAI) -> int:
    platform = ops.raw.platform
    if ns.area == "inventory":
        return _inventory(ns, platform)
    if ns.area == "register":
        return _register(ns, platform)
    if ns.area == "assess":
        return _assess(ns, platform)
    if ns.area == "level":
        unrated = _unrated(platform)
        done = platform.risk_set_level(ns.project_id, {"riskLevel": ns.risk_level, "reason": ns.reason})
        before = done["previousLevel"] or unrated
        return emit(ns, done, text=f"{ns.project_id}: {before} -> {done['riskLevel']}")
    if ns.area == "evidence":
        made = platform.risk_project_evidence(ns.project_id)
        out = Path(ns.out or f"{ns.project_id}-evidence-{made['generatedAt'][:10]}.json")
        out.write_text(json.dumps(made, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        counts = made["counts"]
        docs = "no documents list" if counts["documents"] is None else f"{counts['documents']} documents"
        return emit(
            ns, {"saved": str(out), **counts}, text=f"Saved {out}: {counts['auditEntries']} audit entries, {docs}"
        )
    if ns.area == "ask":
        body: RiskAskIn = {"question": ns.question}
        answered = platform.risk_ask_project(ns.project, body) if ns.project else platform.risk_ask_portfolio(body)
        return emit(ns, answered, text=answered["answer"])
    if ns.area == "projects" and ns.verb == "set":
        change: dict[str, Any] = {"revision": ns.revision}
        for field, value in (("name", ns.name), ("businessLine", ns.business_line), ("ownerUserId", ns.owner)):
            if value is not None:
                change[field] = value
        if ns.uses_ai is not None:
            change["usesAi"] = ns.uses_ai == "yes"
        saved = platform.risk_edit_project(ns.project_id, change)
        return emit(ns, saved, text=f"{saved['id']}: {saved['name']}, revision {saved['revision']}")
    if ns.area == "projects" and ns.verb == "send":
        review_id = ns.id or f"rr_{secrets.token_hex(12)}"
        # Printed first: a send whose answer is lost is retried with this id, so it opens no second review.
        sys.stderr.write(f"Sending {ns.project_id} for sign-off as {review_id}; retry with --id {review_id}\n")
        sent = platform.risk_request_sign_off(ns.project_id, {"id": review_id})
        return emit(ns, sent, text=f"{sent['id']}: sent for sign-off ({review_id}), now {sent['status']}")
    if ns.area == "projects":
        platform.risk_delete_project(ns.project_id)
        return emit(ns, {"deleted": ns.project_id}, text=f"Deleted {ns.project_id} and its documents.")
    if ns.area == "owners":
        found = list(iter_rows(platform.risk_owner_options, search=ns.search))
        rows = [f"{o['id']}  {o['label']}  {o.get('hint') or ''}".rstrip() for o in found]
        return emit(ns, found, text="\n".join(rows) or "No one in this team matches.")
    if ns.verb == "add":
        shown = platform.risk_add_business_line({"name": ns.name})
        return emit(ns, shown, text="\n".join(shown["data"]))
    shown = platform.risk_business_lines()
    return emit(ns, shown, text="\n".join(shown["data"]) or "No business lines yet.")
