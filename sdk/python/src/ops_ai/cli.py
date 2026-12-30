"""`opsai`, the one command line, sitting on this SDK: each area is a few verbs over the client's methods, never a call
of its own to the API. `opsai plugin validate|test` is the operator's plugin kit (the ops-plugin-sdk package), forwarded
as it is. Exit 0 done, 1 refused or failing, 2 a usage or set-up problem, 130 stopped
by hand."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from . import __version__
from ._cli import done
from ._cli.agents import main as agents_main
from ._cli.apps import main as apps_main
from ._cli.audit import main as audit_main
from ._cli.batches import main as batches_main
from ._cli.catalog import guardrails_main, threads_main, widgets_main
from ._cli.chat import main as chat_main
from ._cli.connectors import main as connectors_main
from ._cli.kb import main as kb_main
from ._cli.login import main as login_main
from ._cli.logout import main as logout_main
from ._cli.memories import main as memories_main
from ._cli.people import models_main, people_main
from ._cli.records import cases_main, documents_main, files_main
from ._cli.resources import main as resources_main
from ._cli.risk import main as risk_main
from ._cli.runs import runs_main, tasks_main
from ._cli.secrets import egress_main, policies_main, secrets_main
from ._cli.skills import main as skills_main
from ._cli.templates import main as templates_main
from ._cli.testdata import main as testdata_main
from ._cli.tools import main as tools_main
from ._cli.workflows import main as workflows_main

# Each area's handler takes the arguments after the area's name.
Area = Callable[[list[str]], int]


def _plugin(argv: list[str]) -> int:
    # The plugin kit is a separate package an operator installs beside the SDK: a developer who only calls the API
    # needs neither its manifest checker nor its test runner, so the SDK depends on nothing for it.
    try:
        from ops_plugin_sdk.cli import main as plugin_main  # noqa: PLC0415
    except ImportError:
        sys.stderr.write(
            "opsai plugin: the plugin kit is not installed; https://opsai.chanl.ai/docs/guide/install-cli says how\n"
        )
        return 2
    return plugin_main(["plugin", *argv])


AREAS: dict[str, tuple[Area, str]] = {
    "login": (login_main, "sign in and keep the session in a profile"),
    "logout": (logout_main, "end a profile's sign-in and remove its tokens"),
    "plugin": (_plugin, "build and check a plugin: validate, test"),
    "workflows": (workflows_main, "author and run workflows: validate, apply, publish, run"),
    "agents": (agents_main, "author and chat with agents: apply, publish, chat, test"),
    "chat": (chat_main, "chat as the chat screen does: say, show, calls, connected, approve, reject, submit"),
    "resources": (
        resources_main,
        "an app's agents, skills, workflows and document types: list, plan, add, update, remove",
    ),
    "templates": (
        templates_main,
        "what a team can start from, by kind: list, install",
    ),
    "skills": (skills_main, "skills: list, show, versions, apply, export, publish, references"),
    "guardrails": (guardrails_main, "guardrails: list, show"),
    "widgets": (widgets_main, "widget templates: list, show"),
    "threads": (threads_main, "threads: list, show, inbox"),
    "kb": (kb_main, "knowledge: bases, sources, items, add-file, add-text, sync, search, changes"),
    "apps": (apps_main, "apps: list, show, add-tool, accounts, mine, connect, test, auth-configs"),
    "connectors": (connectors_main, "your connectors, one row per app that acts as you: list, disconnect"),
    "tools": (tools_main, "tools: list, show, run, discover, import, request-review, decide-review, publish, calls"),
    "secrets": (secrets_main, "the team's secrets: list, create, rotate, rename, delete"),
    "egress": (egress_main, "the hosts and ranges tools may reach: list, allow-host, allow-range"),
    "policies": (policies_main, "the team's policies: get, set"),
    "runs": (runs_main, "workflow runs: list, start, show, events, cancel, retry"),
    "tasks": (tasks_main, "Human Tasks: list, types, show, decide, approve"),
    "cases": (cases_main, "cases: list, types, show, note"),
    "files": (files_main, "files: list, show, upload, limits, watch (watched folders)"),
    "documents": (documents_main, "document types and extractions"),
    "people": (people_main, "members, invites (printed unless --send), roles, me"),
    "models": (models_main, "model aliases, providers, keys, and a test turn (--confirm)"),
    "batches": (batches_main, "a workflow's batch: get, retry, csv"),
    "memories": (memories_main, "your memories: list, forget, forget-agent, export"),
    "audit": (audit_main, "the team's audit log: export as CSV or JSON lines"),
    "risk": (risk_main, "AI Risk: business lines (lines list, lines add)"),
    "test-data": (testdata_main, "list what test runs made ([test] prefix); clean --confirm removes it"),
}


def main_ops(argv: Sequence[str] | None = None) -> int:
    """The `ops` console script, kept for one release: the command is called `opsai` because `ops` is a common name."""
    sys.stderr.write("note: this command is now called opsai; the ops name goes away in the next release.\n")
    return main(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(
        prog="opsai", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    # scripts/ops_cli.sh reads this line to confirm an installed command is this one.
    ap.add_argument("--version", action="version", version=f"ops-ai {__version__}")
    sub = ap.add_subparsers(dest="area", required=True, metavar="area")
    for name, (_, text) in AREAS.items():
        sub.add_parser(name, help=text, add_help=False)
    # Only the area is parsed here: everything after it belongs to the area's own parser.
    if not args or args[0] not in AREAS:
        ap.parse_args(args)  # prints usage and exits 2 for an unknown or missing area, or prints help and exits 0
        return 2
    handler, _ = AREAS[args[0]]
    done.clear()
    try:
        code = handler(args[1:])
    except KeyboardInterrupt:
        sys.stderr.write(f"Stopped.{f' {done.MAY_HAVE}' if done.waiting() else ''}\n")
        code = 130  # what a shell reports for a program ended by Ctrl-C
    if code:
        done.tell()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
