"""Services seed from their own seed/ folders, never test fixtures, by failure mode: a dev service still
reading tests/ (so a test change changes what the product shows), production starting with the demo seed, a named
seed directory being dropped outside dev, and rule 3b missing a tests/ path in source code or flagging a name that
is not one. Also rule 7 missing a route that builds its own stream of events, rule 8 a turn's request written outside
its one place, and rule 9 a model request that writes its own text."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from ops_agents.activities.catalog import load_catalog
from ops_service_kit import standards
from ops_service_kit.settings import Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_standards  # pyright: ignore[reportMissingImports]

SERVICE = Path(__file__).resolve().parents[1]


def production(**kw: object) -> Settings:
    return Settings(
        environment="production",
        auth_mode="platform",
        review_key=SecretStr("r" * 40),
        secrets_key=SecretStr("ab" * 32),
        **kw,  # pyright: ignore[reportArgumentType]
    )


def test_dev_services_read_their_seed_folders_not_tests() -> None:
    dev = Settings()
    assert dev.seed_dir is not None and dev.seed_dir == SERVICE / "seed"
    assert dev.platform_seed_file == SERVICE.parent / "platform-service" / "seed" / "people.json"
    assert dev.platform_seed_file.is_file()
    for p in (dev.seed_dir, dev.platform_seed_file, dev.tools_seed_file):
        assert "tests" not in p.parts, p


def test_production_starts_with_no_seed_unless_one_is_named(tmp_path: Path) -> None:
    assert production().seed_dir is None
    empty = load_catalog(None)
    assert (empty.agents, empty.tools, empty.knowledge_bases) == ([], [], [])
    assert production(seed_dir=tmp_path).seed_dir == tmp_path


def findings(source: str) -> list[str]:
    out: list[str] = []
    root = Path(str(check_standards.ROOT))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    path = root / "services" / "x-service" / "src" / "ops_x" / "m.py"
    check_standards.check_tests_paths(path, ast.parse(source), out)  # pyright: ignore[reportUnknownMemberType]
    return out


def test_rule_3b_finds_a_tests_path_in_source_code() -> None:
    assert findings('SEED = ROOT / "services" / "agents-service" / "tests" / "fixtures" / "seed"\n')
    assert findings('SEED = Path("services/agents-service/tests/fixtures/seed")\n')
    assert findings('PEOPLE = ROOT / "tests/fixtures/people.json"\n')


def test_rule_3b_leaves_names_and_docstrings_alone() -> None:
    assert findings('"""Seeded like tests/fixtures/seed is."""\nBODY = {"tests": [], "runs": []}\n') == []


def test_rule_5_counts_a_route_a_person_or_any_service_of_the_tenant_calls_as_authenticated() -> None:
    """Knowledge usage and workflow refs authenticate through current_tenant_caller; rule 5 read them as
    open."""
    out: list[str] = []
    scripts: Any = check_standards
    app = scripts.create_app(Settings(database_url="sqlite+aiosqlite://"))
    public = standards.PUBLIC_ROUTES | scripts.PUBLIC_ROUTES
    checked = standards.check_routes(app, set(scripts.AUTHENTICATED), public, out)
    assert checked and not [o for o in out if "rule 5" in o], out


def test_rule_7_finds_a_route_that_builds_its_own_stream() -> None:
    scripts: Any = check_standards
    api = scripts.STREAM_OWNER.parent

    def found(path: Path, source: str) -> int:
        out: list[str] = []
        scripts.check_streams(path, ast.parse(source), out)
        return len(out)

    route = api / "routers" / "graphs.py"
    assert found(route, "x = EventSourceResponse(frames)\n") == 1
    assert found(route, "import sse_starlette\nx = sse_starlette.EventSourceResponse(frames)\n") == 1
    assert found(route, "from sse_starlette import EventSourceResponse as Sse\nx = Sse(frames)\n") == 1
    assert found(route, "def run() -> EventSourceResponse:\n    return event_stream(frames)\n") == 0
    assert found(scripts.STREAM_OWNER, scripts.STREAM_OWNER.read_text()) == 0


def test_rule_8_finds_a_turn_request_written_outside_its_one_place() -> None:
    scripts: Any = check_standards

    def found(path: Path, source: str) -> int:
        out: list[str] = []
        scripts.check_turn_requests(path, ast.parse(source), out)
        return len(out)

    graph = scripts.REQUEST_OWNER.parent / "definition.py"
    assert found(graph, "req = TurnRequest(turn_id=t, run_id=r, settings=s, tools=[])\n") == 1
    assert found(graph, "from ops_agent_kernel import types\nreq = types.TurnRequest(t, r, s, [])\n") == 1
    assert found(graph, "def run(req: TurnRequest) -> None: ...\n") == 0
    assert found(scripts.REQUEST_OWNER, scripts.REQUEST_OWNER.read_text()) == 0


def test_rule_9_finds_a_model_request_that_writes_its_own_text() -> None:
    scripts: Any = check_standards
    kernel, driver, _ = scripts.SENDERS

    def found(path: Path, sent: str) -> int:
        out: list[str] = []
        scripts.check_model_requests(path, ast.parse(f"b = build(kind, start, said, tail)\nc = other()\n{sent}\n"), out)
        return len(out)

    assert found(kernel, "structured.ask(m, system=b.system, messages=b.messages, purpose=p)") == 0
    assert found(kernel, "structured.ask(m, system=b.system, messages=b.messages, prompt='Again.', purpose=p)") == 1
    assert found(kernel, "structured.ask(m, system=b.system + rule, messages=b.messages, purpose=p)") == 1
    assert found(kernel, "structured.ask(m, system=c.system, messages=c.messages, purpose=p)") == 1
    sent = "class M(Base):\n    def stream(self): super().stream({}, None, b.system)"
    assert found(driver, sent.format("cast(Any, b.messages)")) == 0
    assert found(driver, sent.format("messages")) == 1
    assert all(found(p, p.read_text()) == 0 for p in scripts.SENDERS)
