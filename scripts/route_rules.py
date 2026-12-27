"""Every route of every service's app with the rule that lets a caller in today, and the shrink-only baseline of the
routes that declare none.

    uv run python scripts/route_rules.py            counts by service and rule; exit 1 when an undeclared route is
                                                    not on the baseline
    uv run python scripts/route_rules.py --json     every row, the JSON list on the last line
    uv run python scripts/route_rules.py --write    rewrite the baseline to today's undeclared routes (it may only
                                                    shrink: a route added to it needs a reason in review)

The apps are built as the standards check builds them (scripts/check_service_standards.py `targets`), and their routes
walked with FastAPI's `iter_route_contexts`, so routes outside the committed OpenAPI (the chat API, event streams,
websockets) are counted. A route's rule is read from the dependencies it declares, first match wins:

    reader_of:<area>   ops_access `reader_of(area)`, the read gate
    people_only        a dependency that refuses API keys (platform-service's bearer token, AI Risk's `person_only`)
    public             reached before any token exists (platform-service's sign-in and invite routes, the documents)
    principal          `CurrentPrincipal`: a person or an API key
    caller             `CurrentCaller` or `CurrentTenantCaller`: a person, an API key or a scoped service token
    service            `CurrentService`, a ServiceAuth mount, or models-service's model key
    widget             the embedded chat's own checks: a page's widget session, a deployment's mint key, or (its
                       config) a listed origin
    undeclared         none of these, including a check made only inside the handler

A baseline line is `<service> <METHOD> <path>`.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts

from ops_agents.api.app import create_app
from ops_identity import current_caller, current_principal, current_service, current_tenant_caller
from ops_service_kit import contract
from ops_service_kit.settings import Settings, isolate_from_stack

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts/access-baselines/route-rules.txt"


@dataclass(frozen=True)
class Row:
    service: str
    method: str
    path: str
    rule: str

    def line(self) -> str:
        return f"{self.service} {self.method.upper()} {self.path}"


def _standards() -> Any:
    path = ROOT / "scripts/check_service_standards.py"
    spec = importlib.util.spec_from_file_location("check_service_standards", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_service_standards"] = module
    spec.loader.exec_module(module)
    return module


def _reader_area(call: Callable[..., Any]) -> str | None:
    if getattr(call, "__qualname__", "") != "reader_of.<locals>.dependency":
        return None
    area = inspect.getclosurevars(call).nonlocals.get("area")
    return area if isinstance(area, str) else None


PRINCIPAL = {current_principal}
CALLER = {current_caller, current_tenant_caller}
SERVICE = {current_service}


def _named(call: Callable[..., Any], module: str, name: str) -> bool:
    return getattr(call, "__module__", "") == module and getattr(call, "__name__", "") == name


def _people_only(call: Callable[..., Any]) -> bool:
    return _named(call, "ops_platform.api.app", "_bearer") or _named(
        call, "ops_platform.api.risk_routes", "person_only"
    )


def _service(call: Callable[..., Any]) -> bool:
    owner = getattr(call, "__self__", None)
    return call in SERVICE or type(owner).__name__ == "ServiceAuth" or _named(call, "ops_models.app", "model_key")


def _identity_caller(call: Callable[..., Any]) -> bool:
    """`Identity.principal` named directly as a dependency: a person, a key or a service, as `CurrentCaller`."""
    return type(getattr(call, "__self__", None)).__name__ == "Identity"


def _widget(call: Callable[..., Any]) -> bool:
    module = "ops_agents.api.routers.widget"
    return any(_named(call, module, name) for name in ("widget_caller", "mint_key_caller", "config_deployment"))


def rule_of(dependant: Any, path: str, public: frozenset[str]) -> str:
    # The kit's walk of a route's endpoint and every dependency it takes, as the contract check reads them.
    calls = list(contract._calls(dependant))  # pyright: ignore[reportPrivateUsage]
    for call in calls:
        area = _reader_area(call)
        if area is not None:
            return f"reader_of:{area}"
    if any(_people_only(c) for c in calls):
        return "people_only" if path not in public else "public"
    if path in public:
        return "public"
    if any(c in PRINCIPAL for c in calls):
        return "principal"
    if any(c in CALLER or _identity_caller(c) for c in calls):
        return "caller"
    if any(_service(c) for c in calls):
        return "service"
    if any(_widget(c) for c in calls):
        return "widget"
    return "undeclared"


def _docs_paths(app: FastAPI) -> set[str]:
    """FastAPI's own document routes, which serve the OpenAPI document and its viewers."""
    docs = {app.openapi_url, app.docs_url, app.redoc_url}
    if app.docs_url and app.swagger_ui_oauth2_redirect_url:
        docs.add(app.swagger_ui_oauth2_redirect_url)
    return {p for p in docs if p}


def inventory(app: FastAPI, *, service: str, public: frozenset[str] = frozenset()) -> list[Row]:
    """Every route of `app` with its rule. A websocket's method is `WEBSOCKET`; a mounted app is one `MOUNT` row,
    undeclared, since what it lets in is decided inside it."""
    docs = _docs_paths(app)
    rows: set[Row] = set()
    for ctx in iter_route_contexts(app.routes):
        route = ctx.original_route
        path = ctx.path_format or ctx.path or getattr(route, "path", "")
        if isinstance(route, APIRoute):
            rule = rule_of(ctx.dependant, path, public)
            rows |= {Row(service, m.upper(), path, rule) for m in ctx.methods or () if m.upper() != "HEAD"}
        elif isinstance(route, APIWebSocketRoute):
            rows.add(Row(service, "WEBSOCKET", path, rule_of(route.dependant, path, public)))
        elif path in docs:
            rows.add(Row(service, "GET", path, "public"))
        else:
            methods = getattr(route, "methods", None)
            if methods:
                rows |= {Row(service, m.upper(), path, "undeclared") for m in methods if m.upper() != "HEAD"}
            else:
                rows.add(
                    Row(
                        service,
                        "WEBSOCKET" if type(route).__name__ == "WebSocketRoute" else "MOUNT",
                        path,
                        "undeclared",
                    )
                )
    return sorted(rows, key=lambda r: (r.service, r.path, r.method))


def _agents_app() -> FastAPI:
    """agents-service's app as its document is built (services/agents-service/scripts/check_openapi.py), which the
    standards check leaves out."""
    folder = ROOT / "services/agents-service"
    return create_app(Settings(database_url="sqlite+aiosqlite://", seed_dir=folder / "tests" / "fixtures" / "seed"))


def all_rows() -> list[Row]:
    # The apps are built to read their routes: the fixed dev user, and none of a running stack's addresses.
    isolate_from_stack()
    std = _standards()
    rows: list[Row] = []
    for folder in std.services():
        if folder in std.NO_APP:
            continue
        service = folder.removesuffix("-service")
        if folder == "agents-service":
            rows += inventory(_agents_app(), service=service)
            continue
        for target in std.targets(folder):
            rows += inventory(target.app, service=service, public=frozenset(target.public))
    return sorted(set(rows), key=lambda r: (r.service, r.path, r.method))


def grown(rows: list[Row], baseline_text: str) -> list[str]:
    """The undeclared routes not on the baseline, as baseline lines."""
    known = {line.strip() for line in baseline_text.splitlines() if line.strip() and not line.startswith("#")}
    return sorted({r.line() for r in rows if r.rule == "undeclared"} - known)


HEADER = (
    "# Routes that declare no access rule today (scripts/route_rules.py). This list may only shrink: a route\n"
    "# leaves it when it declares its rule, and a new route is never added to it.\n"
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print every row; the JSON list is the last line")
    ap.add_argument("--write", action="store_true", help="rewrite the baseline to today's undeclared routes")
    args = ap.parse_args(argv)
    rows = all_rows()
    if args.json:
        print(json.dumps([asdict(r) for r in rows]))
        return 0
    if args.write:
        undeclared = sorted(r.line() for r in rows if r.rule == "undeclared")
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(HEADER + "".join(f"{line}\n" for line in undeclared))
        print(f"route-rules: wrote {len(undeclared)} undeclared routes to {BASELINE.relative_to(ROOT)}")
        return 0
    counts = Counter((r.service, r.rule.split(":")[0]) for r in rows)
    for (service, rule), n in sorted(counts.items()):
        print(f"{service:<10} {rule:<12} {n}")
    new = grown(rows, BASELINE.read_text() if BASELINE.exists() else "")
    for line in new:
        print(f"UNDECLARED {line}: declare its rule; the baseline may only shrink")
    print(f"route-rules: {len(rows)} routes, {sum(r.rule == 'undeclared' for r in rows)} undeclared, {len(new)} new")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
