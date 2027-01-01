"""Standards spec 17 section 8 enforces. Exits non-zero with file:line for each breach.

1 layers import one direction · 3 fixtures only under tests/fixtures · 3b source names no tests/ path · 1b
ops_engine imports nothing from ops_agents (docs/architecture/workflow-runner.md section 2). Rules 4 to 6 (the
environment read in one module, every route authenticated, no print or logging.getLogger, one log setup) are
`ops_service_kit.standards.check`, which every service can call. Database drivers outside a store are the
drivers-only-in-stores contract in .importlinter (`uv run lint-imports`). 7 a route of agents-service answers with a
stream of events only through `event_stream` (ops_agents/api/sse.py). 8 agents-service writes a
turn's request only in `turn_request` (ops_agents/graphs/turn_requests.py). 9 a model request of a reply is written by
`build` (ops_agent_kernel/context.py).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from ops_agents.api.app import create_app
from ops_agents.api.auth import principal, service_principal
from ops_agents.api.routers.run_resume import resume_caller
from ops_agents.api.routers.widget import mint_key_caller, widget_caller
from ops_identity import current_caller, current_principal, current_service, current_tenant_caller
from ops_service_kit import standards
from ops_service_kit.settings import Settings, isolate_from_stack

ROOT = Path(__file__).resolve().parents[3]
# Source trees of the Python workspace: reusable libraries and the services built from them.
SRC_ROOTS = sorted([*ROOT.glob("packages/*/src"), *ROOT.glob("services/*-service/src")])
ORDER = [
    "ops_contracts",
    # The rules of written documents, and the Office files drawn from them: above the contracts alone.
    "ops_document_model",
    "ops_office",
    # What a plugin is built with: imports no other ops package, so every service may import it.
    "ops_plugin_sdk",
    "ops_pii",
    "ops_policy",
    "ops_service_kit",
    # Below ops_identity, which enters each request's isolation context (ops_store.isolation).
    "ops_store",
    "ops_identity",
    "ops_access",
    "ops_metering",
    "ops_storage",
    "ops_ingest",
    "ops_extract",
    # Reading a source through its tools, shared by kb-service and files-service: below both.
    "ops_sources",
    "ops_files",
    "ops_files_client",
    "ops_documents_client",
    "ops_documents",
    "ops_email",
    "ops_signin",
    # Code tools' runner: the kit and identity below it, reached by tools-service over HTTP only.
    "ops_runner",
    "ops_agent_kernel",
    "ops_checkpointer",
    # The workflow runner sits below every ops_agents layer, so rule 1 refuses any import of ops_agents from it.
    "ops_engine",
    "ops_agents.domain",
    "ops_agents.app",
    "ops_agents.activities",
    "ops_agents.graphs",
    "ops_agents.store",
    "ops_tools",
    "ops_models",
    "ops_kb",
    "ops_platform",
    "ops_agents.api",
]
# /widget/v1.js answers 410 Gone (retired); /embed/v1.js is the loader a page loads: no key, no data.
PUBLIC_ROUTES = {
    "/widget/v1.js",
    "/embed/v1.js",
    # The embed app's pre-session read: agent name, pause and the origins for frame-ancestors.
    "/v1/widget/{deployment_id}/config",
    # A hosted form's link: the signed token in `t` names the tenant, team and form and is checked against the
    # form's hash; a person outside the console has no sign-in to show.
    "/v1/forms/public/{slug}",
    "/v1/forms/public/{slug}/submit",
    "/v1/forms/public/{slug}/files",
}


# The app is built to read its routes: the fixed dev user, and none of a running stack's addresses.
isolate_from_stack()


def sources() -> list[Path]:
    return sorted(p for src in SRC_ROOTS for p in src.rglob("*.py"))


# ops_agents holds three layers of its own; the others are one layer per top-level module.
SPLIT = {"ops_agents"}


def layer_of(module: str) -> str:
    """Layer of a dotted module: `ops_agents.api.app` -> `ops_agents.api`; `ops_tools.x` -> `ops_tools`."""
    parts = module.split(".")
    return ".".join(parts[:2]) if parts[0] in SPLIT and len(parts) > 1 else parts[0]


def package_of(path: Path) -> str:
    """The layer a file belongs to, from its path under `src/`."""
    parts = path.relative_to(ROOT).parts
    i = parts.index("src") + 1
    if parts[i] in SPLIT and parts[i + 1].endswith(".py"):
        # A file at the top of a split module (its __init__) belongs to its outermost layer.
        return max((name for name in ORDER if name.startswith(f"{parts[i]}.")), key=ORDER.index)
    return layer_of(".".join(parts[i : i + 2]))


def check_layers(path: Path, tree: ast.AST, out: list[str]) -> None:
    if package_of(path) not in ORDER:
        out.append(f"{path.relative_to(ROOT)} rule 1: {package_of(path)} is not in ORDER; place it in the layer order")
        return
    own = ORDER.index(package_of(path))
    for node in ast.walk(tree):
        names = (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom) and node.level == 0
            else []
        )
        for name in names:
            if package_of(path) == "ops_engine" and name.split(".")[0] == "ops_agents":
                where = f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
                out.append(f"{where} rule 1b: ops_engine imports {name}; reach agents-service through a port")
                continue
            top = layer_of(name)
            if top in ORDER and ORDER.index(top) > own:
                where = f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
                out.append(f"{where} rule 1: {package_of(path)} imports {top}, a later layer")


def check_fixtures(out: list[str]) -> None:
    for p in (f for src in SRC_ROOTS for f in src.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix in {".json", ".yaml", ".yml", ".eml"}:
            out.append(f"{p.relative_to(ROOT)} rule 3: data file in source code; fixtures live in tests/fixtures/")
        if p.suffix == ".py":
            for node in ast.walk(ast.parse(p.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) > 2048:
                    out.append(f"{p.relative_to(ROOT)}:{node.lineno} rule 3: string literal over 2 KB")
    for p in (f for top in ("packages", "services", "deploy") for f in (ROOT / top).rglob(".env*")):
        if ".venv" not in p.parts:
            out.append(f"{p.relative_to(ROOT)} rule 4: .env file (read settings from the environment)")


TESTS_PATH = re.compile(r"(^|/)tests(/|$)")


def check_tests_paths(path: Path, tree: ast.AST, out: list[str]) -> None:
    """Rule 3b: a running service reads its own seed/ folder, never a tests/ path, so a test change cannot change what
    the product shows. Docstrings may mention tests; a string the code uses may not name one."""
    docs = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    # A bare "tests" is a path only as a segment joined with `/` (ROOT / "tests" / ...); as a dict key it is a name.
    segments = {
        id(side)
        for n in ast.walk(tree)
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
        for side in (n.left, n.right)
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in docs:
            continue
        if ("/" in node.value and TESTS_PATH.search(node.value)) or (node.value == "tests" and id(node) in segments):
            out.append(
                f"{path.relative_to(ROOT)}:{node.lineno} rule 3b: names a tests/ path; read the service's seed/ folder"
            )


def _called(node: ast.Call) -> str:
    """The name a call goes to, without what it is reached through."""
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


STREAM_OWNER = ROOT / "services" / "agents-service" / "src" / "ops_agents" / "api" / "sse.py"


def check_streams(path: Path, tree: ast.AST, out: list[str]) -> None:
    """Rule 7: `event_stream` sets the headers and the keep-alive every stream needs, so nothing else in ops_agents
    builds the response. Naming the class as a return type or a response_class is fine; calling it is not."""
    if path == STREAM_OWNER or not package_of(path).startswith("ops_agents."):
        return
    names = {"EventSourceResponse"} | {
        a.asname
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
        for a in n.names
        if a.name == "EventSourceResponse" and a.asname
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _called(node) in names:
            out.append(
                f"{path.relative_to(ROOT)}:{node.lineno} rule 7: calls EventSourceResponse; answer with event_stream "
                "(ops_agents/api/sse.py)"
            )


REQUEST_OWNER = ROOT / "services" / "agents-service" / "src" / "ops_agents" / "graphs" / "turn_requests.py"


def check_turn_requests(path: Path, tree: ast.AST, out: list[str]) -> None:
    """Rule 8: a turn started anywhere in ops_agents says what sets it apart in one place, so a rule for every turn (its
    ids, its bases) is written once."""
    if path == REQUEST_OWNER or not package_of(path).startswith("ops_agents."):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called(node) == "TurnRequest":
            out.append(
                f"{path.relative_to(ROOT)}:{node.lineno} rule 8: calls TurnRequest; use turn_request "
                "(ops_agents/graphs/turn_requests.py)"
            )


KERNEL = ROOT / "packages" / "ops_agent_kernel" / "src" / "ops_agent_kernel"
# The files that send a model what a conversation holds. A judge, a guardrail's check and a workflow's model step carry
# no conversation and write their own.
SENDERS = (
    KERNEL / "kernel.py",
    KERNEL / "strands_loop" / "driver.py",
    ROOT / "services" / "agents-service" / "src" / "ops_agents" / "api" / "routers" / "chat.py",
)


def check_model_requests(path: Path, tree: ast.AST, out: list[str]) -> None:
    """Rule 9: what a request of a reply says is written in one place, so a closing answer or a correction reads the
    same context as a step. In a sender, the system text and the messages of a request are those of one `build`."""
    if path not in SENDERS:
        return
    built = {
        t.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and _called(n.value) == "build"
        for t in n.targets
        if isinstance(t, ast.Name)
    }

    def of(node: ast.expr | None, part: str) -> str | None:
        """The build a request takes `part` from."""
        if isinstance(node, ast.Call) and _called(node) == "cast":
            node = node.args[-1]
        if not isinstance(node, ast.Attribute) or node.attr != part or not isinstance(node.value, ast.Name):
            return None
        return node.value.id if node.value.id in built else None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        reached = node.func.value
        given = {k.arg: k.value for k in node.keywords}
        if node.func.attr == "ask" and isinstance(reached, ast.Name) and reached.id == "structured":
            system, messages, own = given.get("system"), given.get("messages"), "prompt" in given
        elif node.func.attr == "stream" and isinstance(reached, ast.Call) and _called(reached) == "super":
            places = [*node.args, None, None, None]
            system, messages, own = places[2], places[0], False
        else:
            continue
        if own or of(system, "system") is None or of(system, "system") != of(messages, "messages"):
            out.append(
                f"{path.relative_to(ROOT)}:{node.lineno} rule 9: writes its own model request; send what context.build "
                "returns (ops_agent_kernel/context.py)"
            )


# A user route depends on principal; an internal route (a scheduler's timer fire) on service_principal; a widget page
# route on widget_caller (the X-Widget-Session the page was minted); the bank server's mint on mint_key_caller (the
# deployment's mint key). A route a person or a service may call reaches ops_identity's current_caller, and a
# service-only one its current_service, through whatever wraps them; one a person or any service of the tenant may
# call, whether or not its token names a team, current_tenant_caller. An outside system resuming a parked workflow
# step holds that step's signed token, resume_caller.
AUTHENTICATED = {
    principal,
    service_principal,
    widget_caller,
    mint_key_caller,
    resume_caller,
    current_caller,
    current_principal,
    current_service,
    current_tenant_caller,
}


def main() -> int:
    out: list[str] = []
    for path in sources():
        tree = ast.parse(path.read_text(), filename=str(path))
        check_layers(path, tree, out)
        check_tests_paths(path, tree, out)
        check_streams(path, tree, out)
        check_turn_requests(path, tree, out)
        check_model_requests(path, tree, out)
    check_fixtures(out)
    app = create_app(Settings(database_url="sqlite+aiosqlite://"))
    out += standards.check(
        app, settings_module="ops_service_kit.settings", authenticated=AUTHENTICATED, public=PUBLIC_ROUTES
    )
    for line in out:
        sys.stderr.write(line + "\n")
    sys.stdout.write(f"check_standards: {len(sources())} files, {len(out)} problems\n")
    return 1 if out else 0


if __name__ == "__main__":
    raise SystemExit(main())
