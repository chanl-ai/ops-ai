"""`opsai agents` over the public SDK: the spec verbs (draft, try, apply, export, validate, diff, loops), publish,
eval, chat, test, trace, references and the publish check.

Exit codes of the spec verbs (docs/design/agents-v2/cli.md): 0 done, 1 a check failed (validate found problems), 2 the
service refused the input (a spec that breaks a rule), 3 the service refused the call (a newer copy was saved since the
file was read), 4 a dependency could not answer, 5 timed out."""

from __future__ import annotations

import argparse
import json
import sys

from ops_ai._agents import _is_spec, agent_file
from ops_ai._io import dump_definition, load_data, load_definition
from ops_ai.errors import BadRequest, StaleBase

from .common import client, emit, parser, refuse, table, verb_options

KINDS = ("tool", "knowledge", "skill", "agent", "workflow")


def main(argv: list[str]) -> int:
    ap = parser("opsai agents", "Author and chat with agents through the public SDK.")
    sub = ap.add_subparsers(dest="verb", required=True)
    # The connection options are also read after the verb, as the other nouns take them.
    common = [verb_options()]
    for name, help_text in (
        ("validate", "check an agent spec file against every rule a save checks; exit 1 when one fails"),
        ("apply", "create the agent from a spec file, or save the file on it; exit 3 when a newer copy was saved"),
    ):
        p = sub.add_parser(name, parents=common, help=help_text)
        p.add_argument("definition", nargs="?")
        p.add_argument("-f", "--file", dest="file", help="the agent spec file (YAML or JSON)")
        if name == "apply":
            p.add_argument("--note", default="")
    export = sub.add_parser("export", parents=common, help="print an agent as a spec file")
    export.add_argument("id")
    export.add_argument("--format", default="yaml", choices=("yaml", "json"))
    export.add_argument("--version", type=int)
    diff = sub.add_parser("diff", parents=common, help="what applying a spec file would change on the agent")
    diff.add_argument("id")
    diff.add_argument("-f", "--file", dest="file", required=True)
    diff.add_argument("--against", default="draft", choices=("draft", "live"))
    sub.add_parser("loops", parents=common, help="the loop kinds a spec may name")
    draft = sub.add_parser(
        "draft",
        parents=common,
        help="draft a spec file from a description; nothing is saved",
        description=(
            "Asks the chat builder for a spec from DESCRIPTION and writes it to --out (YAML), printing one line per "
            "part. To revise, pass the file as --from with the parts to keep (--accept) or leave empty (--skip). "
            "Past the hourly draft limit the error names the time drafting returns."
        ),
    )
    draft.add_argument("description")
    draft.add_argument("-o", "--out", help="write the drafted spec to this file")
    draft.add_argument("--from", dest="base", help="the spec file to revise")
    draft.add_argument("--accept", action="append", default=[], metavar="PART", help="keep this part as in --from")
    draft.add_argument("--skip", action="append", default=[], metavar="PART", help="leave this part empty")
    draft.add_argument("--message", help="what to change, when revising")
    draft.add_argument("--agent", dest="agent_id", help="the agent the draft changes (needs edit on it)")
    tried = sub.add_parser("try", parents=common, help="one test turn of a spec file, nothing kept; writes never run")
    tried.add_argument("-f", "--file", dest="file", required=True)
    tried.add_argument("--say", required=True)
    update = sub.add_parser(
        "update",
        parents=common,
        help="change fields of the agent's draft; what it does is saved on its spec",
        description=(
            "A rename alone is saved on the agent; any other field is written over the agent's spec and saved with "
            "PUT /spec from the copy read, as `apply` saves a file. Exit 3 when a newer copy was saved since."
        ),
    )
    update.add_argument("id")
    update.add_argument("--name")
    update.add_argument("--role")
    update.add_argument("--instructions")
    update.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=JSON", help="a spec field")
    update.add_argument("--note", default="")
    publish = sub.add_parser(
        "publish",
        parents=common,
        help="run the eval cases, then request publish; exit 3 when something blocks it",
        description=(
            "Runs the newest version's eval cases (as `eval` does, kept as a cli run), then requests publish. Prints "
            "published, or waiting for review with the request id when the team reviews publishes. Exit 3 when the "
            "eval gate or another rule blocks it, with each problem on its own line."
        ),
    )
    publish.add_argument("id")
    publish.add_argument("--note", default="")
    publish.add_argument("--no-eval", action="store_true", help="request publish without running the cases first")
    for name in ("pause",):
        sub.add_parser(name, parents=common).add_argument("id")
    chat = sub.add_parser("chat", parents=common, help="send one message on the published agent")
    chat.add_argument("id")
    chat.add_argument("--message", required=True)
    run = sub.add_parser("run", parents=common, help="start the published agent in wait, stream or background")
    run.add_argument("id")
    run.add_argument("--message", required=True)
    run.add_argument("--mode", default="wait", choices=("wait", "stream", "background"))
    test = sub.add_parser("test", parents=common, help="run one test turn")
    test.add_argument("id")
    test.add_argument("--message", required=True)
    trace = sub.add_parser("trace", parents=common, help="recent runs")
    trace.add_argument("id")
    listing = sub.add_parser("list", parents=common, help="the team's agents")
    listing.add_argument("--search")
    options = sub.add_parser("tool-options", parents=common, help="the operations an agent may be granted")
    options.add_argument("--search")
    grant = sub.add_parser(
        "grant-tools", parents=common, help="add tools to an agent's draft, keeping the ones it holds"
    )
    grant.add_argument("id")
    grant.add_argument("tools", nargs="+", help="tool ids from tool-options")
    refs = sub.add_parser("references", parents=common, help="what the agent's brief can mention with @")
    refs.add_argument("id")
    refs.add_argument("--search", default="")
    refs.add_argument("--kind", choices=KINDS)
    add = sub.add_parser(
        "add-reference", parents=common, help="grant the agent something its brief mentions, as a new draft"
    )
    add.add_argument("id")
    add.add_argument("kind", choices=KINDS)
    add.add_argument("ref", help="the id of the tool, knowledge base, skill, agent or workflow")
    sub.add_parser("sections", parents=common, help="the workspace's instruction section list")
    apply_sections = sub.add_parser(
        "sections-apply", parents=common, help="replace the workspace's instruction section list from a file"
    )
    apply_sections.add_argument("file")
    sub.add_parser("sections-reset", parents=common, help="bring the default instruction section list back")
    check = sub.add_parser("publish-check", parents=common, help="what stops the newest draft from being published")
    check.add_argument("id")
    evals = sub.add_parser(
        "eval",
        parents=common,
        help="run the agent's eval cases; exit 0 passing, 1 blocked (or a case failed with --cases), 2 could not run",
        description=(
            "Without --cases, runs the saved cases on the newest version and keeps the run. Exit 0 when the "
            "publish gate is open, 1 when a blocking step failed, 2 when the run could not happen (no model, "
            "not found, not allowed). With --cases FILE, scores the cases in the file and keeps nothing: exit 0 "
            "when every case passes, 1 when any fails."
        ),
    )
    evals.add_argument("id")
    evals.add_argument("--cases", metavar="FILE", help="score the cases in this JSON or YAML file instead")
    ns = ap.parse_args(argv)
    try:
        return _dispatch(ns)
    except Exception as exc:
        return refuse(exc, refused=2 if ns.verb == "eval" else None)


def _dispatch(ns: argparse.Namespace) -> int:
    ops = client(ns)
    agents = ops.agents
    if ns.verb == "list":
        return table(ns, agents.list(search=ns.search), "id", "name", "role", "version")
    if ns.verb in ("validate", "apply"):
        source = ns.file or ns.definition
        if not source:
            raise ValueError(f"opsai agents {ns.verb} needs a spec file: -f agent.yaml")
        data = load_definition(agent_file(source))
        if not _is_spec(data):
            return emit(ns, agents.validate(data) if ns.verb == "validate" else agents.apply(data))
        if ns.verb == "validate":
            return _validate(ns, agents, data)
        return _apply(ns, agents, data)
    if ns.verb == "export":
        spec = agents.spec(ns.id, version=ns.version)["spec"]
        return emit(ns, spec, text=dump_definition(spec, ns.format).rstrip("\n"))
    if ns.verb == "diff":
        found = agents.diff(ns.id, load_definition(agent_file(ns.file)), against=ns.against)
        lines = [f"{c['op']} {c['path']}" for c in found["changes"]] or ["no changes"]
        return emit(ns, found, text="\n".join(lines))
    if ns.verb == "draft":
        return _draft(ns, agents)
    if ns.verb == "try":
        return _try(ns, agents)
    if ns.verb == "loops":
        return emit(ns, agents.loops(), text="\n".join(f"{k['kind']}  {k.get('label', '')}" for k in agents.loops()))
    if ns.verb == "update":
        return _update(ns, agents)
    if ns.verb == "publish":
        return _publish(ns, agents)
    if ns.verb == "pause":
        return emit(ns, agents.pause(ns.id))
    if ns.verb == "chat":
        return emit(ns, agents.chat(ns.id, ns.message))
    if ns.verb == "run":
        return emit(ns, agents.run(ns.id, ns.message, mode=ns.mode))
    if ns.verb == "test":
        return emit(ns, agents.test(ns.id, ns.message))
    if ns.verb == "trace":
        return emit(ns, agents.trace(ns.id))
    if ns.verb == "tool-options":
        return emit(ns, agents.tool_options(ns.search))
    if ns.verb == "grant-tools":
        return emit(ns, agents.grant_tools(ns.id, ns.tools))
    if ns.verb == "references":
        found = agents.references(ns.search, for_agent=ns.id, kind=ns.kind)
        return emit(ns, [{"kind": g["kind"], **item} for g in found["groups"] for item in g["items"]])
    if ns.verb == "add-reference":
        return emit(ns, agents.add_reference(ns.id, ns.kind, ns.ref))
    if ns.verb == "sections":
        return emit(ns, agents.instruction_sections())
    if ns.verb == "sections-apply":
        return emit(ns, agents.set_instruction_sections(load_data(ns.file)))
    if ns.verb == "sections-reset":
        return emit(ns, agents.reset_instruction_sections())
    if ns.verb == "publish-check":
        return emit(ns, agents.publish_check(ns.id))
    if ns.verb == "eval":
        return _eval(ns, agents)
    return 2


def _update(ns: argparse.Namespace, agents) -> int:
    fields: dict = {k: v for k, v in (("name", ns.name), ("role", ns.role), ("instructions", ns.instructions)) if v}
    for pair in ns.sets:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ValueError(f"--set takes KEY=JSON, got {pair!r}")
        try:
            fields[key] = json.loads(value)
        except json.JSONDecodeError:
            fields[key] = value
    if not fields:
        raise ValueError("opsai agents update needs a field: --name, --role, --instructions or --set KEY=JSON")
    if ns.note:
        fields["note"] = ns.note
    try:
        saved = agents.update(ns.id, fields)
    except StaleBase as exc:
        who = f" by {exc.saved_by}" if exc.saved_by else ""
        sys.stderr.write(f"stale_base: version {exc.version} was saved{who} after the agent was read; run it again\n")
        return 3
    return emit(ns, saved, text=f"saved {ns.id} as version {saved.get('version')}")


def _draft(ns: argparse.Namespace, agents) -> int:
    base = load_definition(agent_file(ns.base)) if ns.base else None
    found = agents.draft(
        ns.description,
        draft=base,
        accepted=ns.accept,
        skipped=ns.skip,
        message=ns.message,
        agent_id=ns.agent_id,
    )
    if ns.out:
        with open(ns.out, "w", encoding="utf-8") as out:
            out.write(dump_definition(found["spec"], "json" if ns.out.endswith(".json") else "yaml"))
    lines = [found["reply"]] + [
        f"{s['name']}: {s['status']}" + (f" - {s['why']}" if s.get("why") else "")
        for s in found["sections"]
        if s["status"] != "empty" or s.get("why")
    ]
    if ns.out:
        lines.append(f"wrote {ns.out}")
    return emit(ns, found, text="\n".join(lines))


def _try(ns: argparse.Namespace, agents) -> int:
    turn = agents.try_spec(load_definition(agent_file(ns.file)), ns.say)
    lines = []
    for e in turn["events"]:
        if e["type"] == "tool_call":
            lines.append(f"tool {e['name']}: {e['status']}")
        elif e["type"] == "would_pause":
            lines.append(f"would pause before {e.get('tool')}")
        elif e["type"] == "handoff":
            lines.append(f"hands over to {e.get('toName') or e['to']}: {e.get('message', '')}")
        elif e["type"] == "reply":
            lines.append(str(e.get("text") or ""))
    return emit(ns, turn, text="\n".join(lines))


def _validate(ns: argparse.Namespace, agents, data: dict) -> int:
    found = agents.validate_spec(data)
    lines = [f"{p['path']}: {p['code']}: {p['message']}" for p in found["problems"]] or ["ok"]
    emit(ns, found, text="\n".join(lines))
    return 0 if found["ok"] else 1


def _apply(ns: argparse.Namespace, agents, data: dict) -> int:
    try:
        done = agents.apply_spec(data, note=ns.note)
    except StaleBase as exc:
        who = f" by {exc.saved_by}" if exc.saved_by else ""
        sys.stderr.write(f"stale_base: version {exc.version} was saved{who} after this file was read; export again\n")
        return 3
    return emit(ns, done, text=f"{done['action']} {done['agentId']} version {done['version']}")


def _outcome(result: dict) -> tuple[bool, str]:
    """Whether a case passed on the draft, and the reasons of its failed checks (a judge's reason when it judged)."""
    draft = result["draft"]
    why = "; ".join(
        f"{c['label']}: {c['reason']}" if c.get("reason") else c["label"]
        for c in draft.get("checks", [])
        if c.get("status") == "fail"
    )
    return draft["status"] == "pass", why


def _publish(ns: argparse.Namespace, agents) -> int:
    """Runs the cases first so the gate reads a run of this version; with none, the request says whether it may go."""
    if not ns.no_eval:
        try:
            agents.eval(ns.id, trigger="cli")
        except BadRequest as exc:
            if exc.code != "empty_cases":
                raise
    req = agents.publish(ns.id, note=ns.note)
    if req.get("status") == "approved":
        text = f"published {ns.id}"
    else:
        text = f"waiting for review: request {req.get('id')} ({req.get('status')})"
    return emit(ns, req, text=text)


def _eval(ns: argparse.Namespace, agents) -> int:
    """Exit codes are the CI contract: 0 gate open, 1 gate blocked (read from the reply's `gate.blocked`, never
    decided here), 2 the run could not happen (raised, so `refuse` answers it)."""
    scored = ns.cases is not None
    try:
        run = agents.eval(ns.id, load_data(ns.cases)) if scored else agents.eval(ns.id, trigger="cli")
    except BadRequest as exc:
        # An empty --cases file is a bad input and keeps the service's words; no saved cases is a state of the agent,
        # and still exits 2 so a CI step that expects cases fails.
        if exc.code != "empty_cases" or scored:
            raise
        sys.stderr.write(
            f"no_eval_cases: {ns.id} has no eval cases yet. Add them under `evals` in its agent file and run "
            f"`opsai agents apply`, or score a file without saving it: `opsai agents eval {ns.id} --cases FILE`.\n"
        )
        return 2
    results = run.get("results", [])
    passed = [_outcome(r)[0] for r in results]
    gate = run.get("gate") or {"blocked": False, "steps": []}
    failed = not all(passed) if scored else bool(gate["blocked"])
    if ns.as_json:
        emit(ns, run)
        return 1 if failed else 0
    summary = run.get("summary", {})
    lines = []
    for r in results:
        ok, why = _outcome(r)
        lines.append(f"{'pass' if ok else 'fail'}  {r['caseName']}" + (f"  ({why})" if why else ""))
    lines.append(f"pass rate: {summary.get('passed', 0)} of {summary.get('total', 0)}")
    lines.append(f"regressions: {summary.get('regressions', 0)}")
    lines.append(f"cost: ${run.get('costUsd', 0):.4f}" + (" (some calls unpriced)" if run.get("unpriced") else ""))
    if not scored:
        for step in gate["steps"]:
            lines.append(f"gate {step['label']} [{step['mode']}] {step['result']}: {step['detail']}")
        lines.append("gate: " + ("BLOCKED" if gate["blocked"] else "open"))
    code = 1 if failed else 0
    emit(ns, run, text="\n".join(lines))
    return code
