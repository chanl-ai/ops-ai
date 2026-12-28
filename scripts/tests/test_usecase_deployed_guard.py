"""A use case run against a deployed host (OPS_USECASE_BASE_URL), by failure mode: any origin was accepted, a name that
looks like production was reachable, seeding wrote through the API, a ui script or a script that deletes was run, and
a use case nobody marked safe was run. Each refusal is driven through the harness a script imports."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs/usecases/lib"))
from deployed_guard import deployed_use_cases, mark_layers, safe_layers

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "docs/usecases/lib"
STAGING = "https://acme-web.fly.dev"

# The script a use case runs: named for its use case and layer, as the runner names them. `act` picks what it calls.
SCRIPT = """
import sys
sys.path.insert(0, {lib!r})
import usecase_harness as h
h.USECASES = h.Path({case_dir!r})
import subprocess
calls = []
subprocess.run = lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("ran " + repr(a)))
h.httpx.get = lambda *a, **k: type("R", (), {{"status_code": 200}})()
act = sys.argv[1]
if act == "serve":
    with h._serve("agents", ["false"], 1, {{}}) as base:
        print("base", base)
elif act == "seed":
    h.seed_demo_knowledge("http://k", "http://f")
    print("SEED-RAN")
"""


def _run(
    tmp: Path,
    base: str,
    act: str,
    *,
    uc: str = "uc-901",
    layer: str = "api",
    safe: bool = True,
    mark: str | None = None,
    staging: str | None = "acme-web.fly.dev",
) -> tuple[int, str]:
    case = tmp / "usecases"
    case.mkdir(exist_ok=True)
    mark = mark if mark is not None else ("safe" if safe else "")
    (case / "README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        f"| {uc} | agents-service | t | api, ui | passing | {mark} |\n"
        "| uc-902 | agents-service | t | api | passing | |\n"
    )
    script = tmp / f"test-{uc}-{layer}.py"
    script.write_text(textwrap.dedent(SCRIPT).format(lib=str(LIB), case_dir=str(case)))
    done = subprocess.run(
        [sys.executable, str(script), act],
        capture_output=True,
        text=True,
        env={"OPS_USECASE_BASE_URL": base, "PATH": "", **({"OPS_USECASE_STAGING_HOST": staging} if staging else {})},
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_the_staging_host_named_in_the_environment_is_called(tmp_path: Path) -> None:
    code, out = _run(tmp_path, STAGING, "serve")
    assert code == 0 and f"base {STAGING}" in out, out


@pytest.mark.parametrize(
    "host",
    [
        "https://example.com",
        "https://acme-web.fly.dev.evil.example",
        "https://evil.example/acme-web.fly.dev",
        "http://acme-web.fly.dev",
        "https://acme-web.fly.dev/api",
        "https://user@acme-web.fly.dev",
        "https://prod-web.fly.dev",
        "https://acme-production-web.fly.dev",
        "https://other-web.fly.dev",
    ],
)
def test_any_other_host_and_any_production_name_is_refused(tmp_path: Path, host: str) -> None:
    code, out = _run(tmp_path, host, "serve")
    assert code != 0 and "deployed-host guard" in out and "base " not in out, out


def test_seeding_is_refused_on_a_deployed_host(tmp_path: Path) -> None:
    code, out = _run(tmp_path, STAGING, "seed")
    assert code != 0 and "deployed-host guard" in out and "SEED-RAN" not in out, out


def test_a_layer_the_safe_row_does_not_list_is_refused_and_one_it_lists_runs(tmp_path: Path) -> None:
    code, out = _run(tmp_path, STAGING, "serve", layer="sdk")
    assert code != 0 and "deployed-host guard" in out and "not marked safe" in out and "base " not in out, out
    code, out = _run(tmp_path, STAGING, "serve", layer="ui")
    assert code == 0 and f"base {STAGING}" in out, out


def test_a_use_case_not_marked_safe_is_refused(tmp_path: Path) -> None:
    code, out = _run(tmp_path, STAGING, "serve", safe=False)
    assert code != 0 and "deployed-host guard" in out and "base " not in out, out
    code, out = _run(tmp_path, STAGING, "serve", uc="uc-902", safe=False)
    assert code != 0 and "deployed-host guard" in out, out


@pytest.mark.parametrize("staging", [None, "", "*-web.fly.dev", ".fly.dev", "acme-web.fly.dev/x"])
def test_an_unset_or_pattern_staging_host_allows_nothing(tmp_path: Path, staging: str | None) -> None:
    code, out = _run(tmp_path, STAGING, "serve", staging=staging)
    assert code != 0 and "deployed-host guard" in out and "base " not in out, out


def test_the_registry_is_found_after_the_readmes_other_tables() -> None:
    """The README opens with a table of commands; reading its first table as the registry marked nothing safe."""
    readme = (
        "| Task | Command |\n|---|---|\n| One | `make usecase-test` |\n\n"
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-955 | platform-service | t | api | passing | safe |\n| uc-956 | platform-service | t | api | passing |\n"
    )
    assert deployed_use_cases(readme) == {"uc-955"}
    assert deployed_use_cases((ROOT / "docs/usecases/README.md").read_text()) >= {"uc-958"}


def _by_hand(tmp: Path, script: str, *args: str) -> tuple[int, str]:
    """A staging helper started by hand, past the runner: its own guard answers."""
    case = tmp / "usecases"
    case.mkdir(exist_ok=True)
    (case / "README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | console | t | api, sdk, ui | passing | safe |\n"
        "| uc-902 | console | t | api, sdk, ui | passing | |\n"
    )
    code = (
        f"import sys, runpy; sys.path.insert(0, {str(LIB)!r}); import usecase_harness as h; "
        f"h.USECASES = h.Path({str(case)!r}); sys.argv = [{script!r}, *{list(args)!r}]; "
        f"runpy.run_path({str(LIB / script)!r}, run_name='__main__')"
    )
    env = {
        "OPS_USECASE_BASE_URL": STAGING,
        "OPS_ENV": "staging",
        "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev",
        "PATH": "",
    }
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    return done.returncode, done.stdout + done.stderr


def test_a_page_and_a_ui_script_not_marked_safe_are_refused_with_the_api_message(tmp_path: Path) -> None:
    uc = "uc-902"
    code, out = _by_hand(
        tmp_path,
        "page_staging.py",
        "--config",
        str(tmp_path / "c.json"),
        "--profiles",
        "builder",
        "--uc",
        uc,
        "--layer",
        "sdk",
    )
    assert code != 0 and f"{uc} is not marked safe for a deployed host" in out, out
    code, out = _by_hand(tmp_path, "ui_staging.py", "guard", f"test-{uc}-ui.mjs")
    assert code != 0 and f"{uc} is not marked safe for a deployed host" in out, out


def test_a_safe_row_refuses_a_layer_it_does_not_list(tmp_path: Path) -> None:
    code, out = _by_hand(
        tmp_path,
        "page_staging.py",
        "--config",
        str(tmp_path / "c.json"),
        "--profiles",
        "builder",
        "--uc",
        "uc-901",
        "--layer",
        "cli",
    )
    assert code != 0 and "uc-901 is not marked safe for a deployed host" in out, out


def test_a_row_marked_safe_for_named_layers_refuses_the_others_with_the_one_message(tmp_path: Path) -> None:
    code, out = _run(tmp_path, STAGING, "serve", layer="api", mark="safe: api")
    assert code == 0 and f"base {STAGING}" in out, out
    code, out = _run(tmp_path, STAGING, "serve", layer="ui", mark="safe: api")
    assert code != 0 and "uc-901 is not marked safe for a deployed host" in out and "base " not in out, out


def test_both_parsers_read_every_deployed_cell_the_same_way() -> None:
    """The Python guard and the runner (registry.ts deployedOf) disagreed on `safe: xyz`; both tests read one table."""
    cases = json.loads((ROOT / "packages/usecase-runner/tests/fixtures/deployed-cells.json").read_text())["cases"]
    got = [mark_layers(c["cell"], c["layers"]) for c in cases]
    assert got == [set(c["allowed"]) if c["allowed"] else None for c in cases]


@pytest.mark.parametrize(
    ("prefix", "env", "why"),
    [
        ("", {"OPS_USECASE_BASE_URL": STAGING, "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev"}, "refuses the prefix"),
        ("uc", {"OPS_USECASE_BASE_URL": STAGING, "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev"}, "refuses the prefix"),
        ("uc1234abcd", {"OPS_USECASE_BASE_URL": "https://acme-prod.fly.dev"}, "deployed-host guard"),
    ],
)
def test_the_sweep_refuses_a_prefix_that_is_not_a_runs_and_any_host_but_staging(
    prefix: str, env: dict[str, str], why: str
) -> None:
    """An empty prefix matched every workflow and file in the roles team, and the sweep never checked the host."""
    done = subprocess.run(
        [sys.executable, str(LIB / "ui_staging.py"), "sweep", prefix],
        capture_output=True,
        text=True,
        env={"PATH": "", **env},
        cwd=LIB,
        check=False,
    )
    assert done.returncode != 0 and why in done.stdout + done.stderr, done.stdout + done.stderr
    assert "SWEEP before" not in done.stdout


def test_deployed_report_fails_on_a_row_marked_safe_that_is_not(tmp_path: Path) -> None:
    """--deployed printed "marked safe but not safe" and exited 0, so no check could stop it."""
    area = tmp_path / "docs/usecases/area/scripts"
    area.mkdir(parents=True)
    (tmp_path / "docs/usecases/README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | agents-service | t | api | passing | safe |\n"
    )
    (area / "test-uc-901-api.py").write_text("import httpx\nhttpx.get('http://127.0.0.1:8002/v1/agents')\n")
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_usecases.py"), "--root", str(tmp_path), "--deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1 and "marked safe but not safe: uc-901 api" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize(
    "line",
    [
        "import { agents, until } from '../../lib/workflow_ui.mjs';",
        "import { AGENTS_PORT, check } from '@ops-ai/usecase-runner/harness';",
        "import { maker } from '../../lib/builder_walk.mjs';",
    ],
)
def test_deployed_report_fails_on_a_marked_ui_script_that_imports_a_local_address(tmp_path: Path, line: str) -> None:
    """The address sits in the shared file, so the script's own text names none."""
    area = tmp_path / "docs/usecases/area/scripts"
    area.mkdir(parents=True)
    (tmp_path / "docs/usecases/README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | console | t | ui | passing | safe |\n| uc-902 | console | t | ui | passing | safe |\n"
    )
    body = "const T = uiTarget('builder', {});\nT.cleanUp();\n"
    (area / "test-uc-901-ui.mjs").write_text(f"{line}\n{body}")
    (area / "test-uc-902-ui.mjs").write_text("import { until } from '../../lib/workflow_ui.mjs';\n" + body)
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_usecases.py"), "--root", str(tmp_path), "--deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1 and "uc-901 ui" in done.stdout, done.stdout + done.stderr
    assert "uc-902 ui" not in done.stdout, "a helper that takes its address from the caller is fine"


def test_deployed_report_never_calls_a_script_that_makes_the_model_answer_safe(tmp_path: Path) -> None:
    """A script that posts a chat message was reported safe, though the harness refuses it on a deployed host."""
    area = tmp_path / "docs/usecases/area/scripts"
    area.mkdir(parents=True)
    (tmp_path / "docs/usecases/README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | agents-service | t | api | passing | safe |\n"
    )
    (area / "test-uc-901-api.py").write_text(
        "from usecase_harness import client, scratch\n"
        "with scratch() as run, client('agents', 'builder', run) as api:\n"
        "    api.post(f\"/chat/threads/{run.prefix}/messages\", json={'content': 'hi'})\n"
    )
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_usecases.py"), "--root", str(tmp_path), "--deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1 and "marked safe but not safe: uc-901 api" in done.stdout, done.stdout + done.stderr


def test_deployed_report_never_calls_a_script_safe_that_names_another_roles_team_or_acts_in(tmp_path: Path) -> None:
    """On staging the harness refuses team=2, team=3 and acts_in=, so a script naming one was reported safe, and --write
    marked it, though every run of it is refused. A script on the plain client stays safe."""
    area = tmp_path / "docs/usecases/area/scripts"
    area.mkdir(parents=True)
    calls = {
        "uc-901": "client('agents', 'admin', run, team=2)",
        "uc-902": "client('agents', 'admin', run, team=3)",
        "uc-903": "client('agents', 'admin', run, acts_in=2)",
        "uc-904": "client('agents', 'admin', run)",
    }
    (tmp_path / "docs/usecases/README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        + "".join(f"| {uc} | agents-service | t | api | passing | |\n" for uc in calls)
    )
    for uc, call in calls.items():
        (area / f"test-{uc}-api.py").write_text(
            "from usecase_harness import client, scratch\n"
            f"with scratch() as run, {call} as api:\n"
            "    api.post('/v1/agents', json={'name': run.name('a')})\n"
        )
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_usecases.py"), "--root", str(tmp_path), "--deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert "deployed: 1 safe (uc-904)," in done.stdout, done.stdout + done.stderr


# The staging host behind the sweep: rows per team (the X-Team-Id a call carries). Every request is kept as
# [team, method, path, sign-in email], so a request made for a team the sweep should not enter shows.
SWEEP_SCRIPT = """
import json, sys
sys.path.insert(0, "__LIB__")
import httpx
rows = {
    "team_a": {"flows": ["uc1234abcd-a", "uc9999ffff-a"], "files": ["uc1234abcd-a.txt"]},
    "team_b": {"flows": ["uc1234abcd-b"], "files": ["uc1234abcd-b.txt"]},
    "team_c": {"flows": ["uc1234abcd-c"], "files": ["uc1234abcd-c.txt"]},
}
sent = []
def handle(req):
    team, path = req.headers.get("x-team-id", ""), req.url.path
    who = json.loads(req.content)["email"] if path.endswith("/v1/auth/sign-in") else ""
    sent.append([team, req.method, path, who])
    if who:
        return httpx.Response(200, json={"data": {"token": "t"}})
    held = rows.get(team, {"flows": [], "files": []})
    if req.method == "DELETE":
        name = path.rsplit("/", 1)[1]
        for kind in held.values():
            if name in kind:
                kind.remove(name)
        return httpx.Response(204)
    if path.endswith("/v1/workflows/definitions"):
        return httpx.Response(200, json={"data": [{"workflowId": f} for f in held["flows"]]})
    if path.endswith("/v1/files"):
        return httpx.Response(200, json={"data": [{"id": f, "name": f} for f in held["files"]]})
    return httpx.Response(200, json={"data": {"definition": {"nodes": []}}})
real = httpx.Client.__init__
def init(self, *a, **kw):
    kw["transport"] = httpx.MockTransport(handle)
    real(self, *a, **kw)
httpx.Client.__init__ = init
import usecase_harness as h
h._GUARDED = True
print("HAS-CLEANUP-ONLY", hasattr(h, "cleanup_only"))
from page_staging import sweep
try:
    sweep("uc1234abcd")
finally:
    print("SENT", json.dumps(sent))
"""


def test_the_sweep_on_staging_enters_roles_team_1_only_and_sends_nothing_for_teams_2_and_3(tmp_path: Path) -> None:
    """The roles file names teams 2 and 3 with a builder account each. Nothing on staging makes rows there any more, so
    the sweep neither signs in nor sends a request for them (and the harness has no cleanup_only opening for it)."""
    accounts = "STG_ROLES_TEAM=team_a\nSTG_ROLES_TEAM_2=team_b\nSTG_ROLES_TEAM_3=team_c\n" + "".join(
        f"STG_ROLE{n}_BUILDER_EMAIL=b{n or 1}@x\nSTG_ROLE{n}_BUILDER_PASSWORD=pw\n" for n in ("", "2", "3")
    )
    (tmp_path / "staging-roles.env").write_text(accounts)
    script = tmp_path / "sweep.py"
    script.write_text(textwrap.dedent(SWEEP_SCRIPT).replace("__LIB__", str(LIB)))
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "OPS_ENV": "staging",
            "OPS_USECASE_BASE_URL": STAGING,
            "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev",
            "OPS_STAGING_CONFIG": str(tmp_path),
            "OPS_EVIDENCE_DIR": str(tmp_path / "evidence"),
        },
        cwd=LIB,
        check=False,
    )
    out = done.stdout + done.stderr
    sent = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith("SENT ")), [])
    assert done.returncode == 0 and "HAS-CLEANUP-ONLY False" in out, out
    # Team 1's own rows go and another run's stay; teams 2 and 3 get no sign-in and no request of any kind.
    deleted = sorted(s[2].rsplit("/", 1)[1] for s in sent if s[1] == "DELETE")
    assert deleted == ["uc1234abcd-a", "uc1234abcd-a.txt"], sent
    assert {s[3] for s in sent if s[3]} == {"b1@x"}, sent
    assert {s[0] for s in sent} <= {"", "team_a"}, sent


# An opted-in use case on the staging host, every call answered by a stub that records it. `act` picks the step.
RUN_SCRIPT = """
import json, sys
sys.path.insert(0, {lib!r})
import httpx
sent = []
# The agents staging holds, by id: a name with a run's prefix is that run's own.
names = {{"a1": "uc", "left1": "uc0001beef-a", "x1": "uc0003beef-x", "other1": "someone-else"}}
def handle(req):
    sent.append([req.method, str(req.url)])
    if req.method == "POST" and req.url.path.endswith("/v1/agents"):
        return httpx.Response(201, json={{"data": {{"id": "a1"}}}})
    if req.method == "GET" and "/v1/agents/" in req.url.path:
        item = req.url.path.rsplit("/", 1)[1]
        if item not in names:
            return httpx.Response(404, json={{"error": "not_found"}})
        return httpx.Response(200, json={{"data": {{"id": item, "name": names[item]}}}})
    return httpx.Response(204 if req.method == "DELETE" else 200, json={{"data": {{}}}})
real = httpx.Client.__init__
def init(self, *a, **kw):
    kw["transport"] = httpx.MockTransport(handle)
    real(self, *a, **kw)
httpx.Client.__init__ = init
httpx.get = lambda *a, **k: type("R", (), {{"status_code": 200}})()
import usecase_harness as h
h.USECASES = h.Path({case_dir!r})
h._role_headers = lambda role, roles_team=1: {{"X-Team-Id": "team_a"}}
h.target_team = lambda roles_team=1: f"team_{{roles_team}}"
act = sys.argv[1]
try:
    if act == "local-service":
        with h._serve("proxy", ["false"], h.free_port(), {{}}) as base:
            print("base", base)
    elif act == "model":
        with h.client("agents") as c:
            c.post("/v1/chat/threads/t1/messages", json={{"text": "hi"}})
    elif act == "fail-part-way":
        with h.scratch() as run, h.client("agents", run=run) as c:
            c.post("/v1/agents", json={{"name": run.name("a")}})
            raise RuntimeError("step 2 failed")
    elif act == "fresh-run":
        with h.scratch() as run:
            print("PREFIX", run.prefix)
    elif act.startswith("post:"):
        with h.client("agents") as c:
            c.post(act[5:], json={{"question": "q"}})
    elif act == "stream":
        with h.client("agents") as c, c.stream("POST", "/v1/chat/threads/t1/messages", json={{"text": "hi"}}):
            pass
    elif act == "core-bank":
        with h.core_bank() as bank:
            print("bank", bank)
    elif act == "proxy":
        with h.proxy() as origin:
            print("origin", origin)
finally:
    print("SENT", json.dumps(sent))
"""


def _staging_run(tmp: Path, act: str) -> tuple[int, str, list[list[str]]]:
    case = tmp / "usecases"
    case.mkdir(exist_ok=True)
    (case / "README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | agents-service | t | api | passing | safe |\n"
    )
    script = tmp / "test-uc-901-api.py"
    script.write_text(textwrap.dedent(RUN_SCRIPT).format(lib=str(LIB), case_dir=str(case)))
    done = subprocess.run(
        [sys.executable, str(script), act],
        capture_output=True,
        text=True,
        env={
            "PATH": "",
            "OPS_ENV": "staging",
            "OPS_USECASE_BASE_URL": STAGING,
            "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev",
            "OPS_EVIDENCE_DIR": str(tmp / "evidence"),
        },
        check=False,
    )
    out = done.stdout + done.stderr
    sent = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith("SENT ")), [])
    return done.returncode, out, sent


def test_an_opted_in_case_that_starts_a_local_service_on_staging_is_refused_naming_the_rule(tmp_path: Path) -> None:
    code, out, _ = _staging_run(tmp_path, "local-service")
    assert code != 0 and "deployed-host guard" in out and "local service" in out and "base " not in out, out


def test_a_model_call_on_staging_is_refused_before_it_is_sent(tmp_path: Path) -> None:
    code, out, sent = _staging_run(tmp_path, "model")
    assert code != 0 and "deployed-host guard" in out and "model" in out, out
    assert not any("/messages" in url for _, url in sent), sent


def test_a_run_that_fails_part_way_deletes_what_it_made_and_leaves_an_empty_ledger(tmp_path: Path) -> None:
    code, out, sent = _staging_run(tmp_path, "fail-part-way")
    assert code != 0 and "step 2 failed" in out, out
    assert ["DELETE", f"{STAGING}/api/agents/v1/agents/a1"] in sent, sent
    ledgers = list((tmp_path / "evidence/901/scratch").glob("*.txt"))
    assert all(not p.read_text().strip() for p in ledgers), [p.read_text() for p in ledgers]


def test_a_new_run_first_deletes_what_a_killed_run_left_in_its_ledger(tmp_path: Path) -> None:
    left = tmp_path / "evidence/901/scratch/uc0001beef.txt"
    left.parent.mkdir(parents=True)
    left.write_text(f"# pid 9999999\n{STAGING}/api/agents/v1/agents/left1\t1\n")
    code, out, sent = _staging_run(tmp_path, "fresh-run")
    assert code == 0, out
    assert ["DELETE", f"{STAGING}/api/agents/v1/agents/left1"] in sent, sent
    assert not left.exists() or not left.read_text().strip(), left.read_text()


def _leave(tmp: Path, prefix: str, text: str) -> Path:
    left = tmp / f"evidence/901/scratch/{prefix}.txt"
    left.parent.mkdir(parents=True, exist_ok=True)
    left.write_text(text)
    return left


def test_the_sweep_deletes_nothing_a_forged_ledger_line_names(tmp_path: Path) -> None:
    """The ledger's team picked the admin the sweep signed in as, and any path under /api/ was deleted: a line naming
    roles team 3 (the Security team) or an item without the ledger's run prefix must not be deleted."""
    other_team = _leave(tmp_path, "uc0003beef", f"# pid 9999999\n{STAGING}/api/agents/v1/agents/x1\t3\n")
    not_ours = _leave(tmp_path, "uc0004beef", f"# pid 9999999\n{STAGING}/api/agents/v1/agents/other1\t1\n")
    code, out, sent = _staging_run(tmp_path, "fresh-run")
    assert code == 0 and "PREFIX" in out, out
    assert not [s for s in sent if s[0] == "DELETE"], sent
    assert "not swept" in out and other_team.exists() and not_ours.exists(), out


def test_a_corrupt_ledger_is_skipped_and_named_and_the_run_goes_on(tmp_path: Path) -> None:
    _leave(tmp_path, "uc0005beef", "# pid not-a-pid\n")
    _leave(tmp_path, "uc0006beef", f"# pid 9999999\n{STAGING}/api/agents/v1/agents/left1\tnot-a-team\n")
    _leave(tmp_path, "not-a-prefix", f"# pid 9999999\n{STAGING}/api/agents/v1/agents/left1\t1\n")
    code, out, sent = _staging_run(tmp_path, "fresh-run")
    assert code == 0 and "PREFIX" in out, out
    assert out.count("not swept") >= 3 and not [s for s in sent if s[0] == "DELETE"], (out, sent)


def test_a_streamed_model_call_on_staging_is_refused_before_it_is_sent(tmp_path: Path) -> None:
    code, out, sent = _staging_run(tmp_path, "stream")
    assert code != 0 and "deployed-host guard" in out and "model" in out, out
    assert not any("/messages" in url for _, url in sent), sent


@pytest.mark.parametrize("act", ["core-bank", "proxy"])
def test_a_local_fake_or_container_on_staging_is_refused_before_it_starts(tmp_path: Path, act: str) -> None:
    code, out, _ = _staging_run(tmp_path, act)
    assert code != 0 and "deployed-host guard" in out and "local process" in out, out
    assert "bank " not in out and "origin " not in out, out


# POSTs that make the model answer outside chat and runs: a document split, a document read, and a risk question.
MODEL_POSTS = [
    "/v1/documents/splits",
    "/v1/documents/extractions",
    "/v1/risk/projects/p1/answers",
    "/v1/risk/answers",
]


def test_a_split_read_or_risk_answer_on_staging_is_refused_before_it_is_sent(tmp_path: Path) -> None:
    """The guard's model routes held only chat and runs, so a split, a document read or a risk answer reached the
    staging model."""
    for path in MODEL_POSTS:
        code, out, sent = _staging_run(tmp_path, f"post:{path}")
        assert code != 0 and "deployed-host guard" in out and "model" in out, (path, out)
        assert not any(url.endswith(path) for _, url in sent), (path, sent)


def _deployed_report(tmp: Path, scripts: dict[str, str]) -> str:
    """check_usecases.py --deployed over a registry whose every row is marked safe, one api script per row."""
    area = tmp / "docs/usecases/area/scripts"
    area.mkdir(parents=True)
    rows = "".join(f"| {uc} | agents-service | t | api | passing | safe |\n" for uc in scripts)
    (tmp / "docs/usecases/README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n" + rows
    )
    for uc, body in scripts.items():
        (area / f"test-{uc}-api.py").write_text("from usecase_harness import client, scratch\n" + textwrap.dedent(body))
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_usecases.py"), "--root", str(tmp), "--deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    return f"exit {done.returncode}\n{done.stdout}{done.stderr}"


def test_deployed_report_never_calls_a_split_read_or_risk_answer_safe(tmp_path: Path) -> None:
    """The report read the same short route list, so a script that splits a packet or asks a risk question was called
    safe and --write would mark it."""
    scripts = {
        f"uc-90{n}": f"""
        with scratch() as run, client("documents", "builder", run) as api:
            api.post(f"{path}", json={{"question": run.prefix}})
        """
        for n, path in enumerate(MODEL_POSTS, start=1)
    }
    out = _deployed_report(tmp_path, scripts)
    for uc in scripts:
        assert f"marked safe but not safe: {uc} api" in out and "model" in out, (uc, out)
    assert out.startswith("exit 1"), out


def test_deployed_report_never_calls_a_script_signed_in_outside_roles_team_1_safe(tmp_path: Path) -> None:
    """A script that signs in as the security role (it decides as the Security team) or as a role of roles team 2 or 3
    acts in another team, and the report called it safe."""
    scripts = {
        "uc-901": """
        with scratch() as run, client("agents", "admin", run) as api, client("agents", "security", run) as security:
            security.get("/reviews")
        """,
        "uc-902": """
        with scratch() as run, client("agents", "builder", run, team=2) as api:
            api.get("/v1/agents")
        """,
        "uc-903": """
        with scratch() as run, client("agents", "admin", run, team=3) as api:
            api.get("/v1/agents")
        """,
    }
    out = _deployed_report(tmp_path, scripts)
    for uc in scripts:
        assert f"marked safe but not safe: {uc} api" in out, (uc, out)
    assert out.startswith("exit 1"), out


def test_uc_990_is_marked_safe_and_the_local_only_five_are_not() -> None:
    """uc-990 makes its own knowledge base in roles team 1 and deletes it; uc-983, uc-996, uc-997, uc-1000 and uc-1002
    need another team, the model or a local service, so marking them would send them to staging."""
    safe = safe_layers((ROOT / "docs/usecases/README.md").read_text())
    assert "api" in safe.get("uc-990", set()), safe.get("uc-990")
    assert not {"uc-983", "uc-996", "uc-997", "uc-1000", "uc-1002"} & set(safe), sorted(safe)


def test_deployed_report_never_calls_a_risk_answer_on_a_project_id_read_from_a_dict_safe(tmp_path: Path) -> None:
    """The risk-answer pattern stops a path segment at any quote, so a route built with {body['id']} or
    {project["id"]} matched nothing and the script that asks the risk question was called safe."""
    scripts = {
        "uc-901": """
        with scratch() as run, client("platform", "builder", run) as api:
            body = api.post("/v1/risk/projects", json={"name": run.name("p")}).json()
            api.post(f"/v1/risk/projects/{body['id']}/answers", json={"question": run.prefix})
        """,
        "uc-902": """
        with scratch() as run, client("platform", "builder", run) as api:
            project = api.post("/v1/risk/projects", json={"name": run.name("p")}).json()
            api.post(f'/v1/risk/projects/{project["id"]}/answers', json={"question": run.prefix})
        """,
    }
    out = _deployed_report(tmp_path, scripts)
    unflagged = [uc for uc in scripts if f"marked safe but not safe: {uc} api" not in out]
    assert not unflagged and "model" in out and out.startswith("exit 1"), (unflagged, out)


def test_a_knowledge_base_query_and_a_classification_are_never_deployed_safe(tmp_path: Path) -> None:
    """A knowledge base's query writes a model answer and so does a document classification, but the model routes
    named only chat, runs, splits, reads and risk answers. Each of the three checks is collected, so one red run shows
    which of them still lets the call through."""
    problems = []
    (tmp_path / "staging").mkdir()
    for path in ("/v1/knowledge-bases/kb1/query", "/v1/documents/classifications"):
        code, out, sent = _staging_run(tmp_path / "staging", f"post:{path}")
        reached = [url for _, url in sent if url.endswith(path)]
        if code == 0 or "deployed-host guard" not in out or "model" not in out or reached:
            problems.append(f"POST {path} on staging: exit {code}, sent {reached}, output {out.strip()[-300:]!r}")

    scripts = {
        "uc-901": """
        with scratch() as run, client("kb", "builder", run) as k:
            kb = k.post("/v1/knowledge-bases", json={"name": run.name("kb")}).json()["id"]
            k.post(f"/v1/knowledge-bases/{kb}/query", json={"question": run.prefix})
        """,
        "uc-902": """
        with scratch() as run, client("documents", "builder", run) as api:
            api.post("/v1/documents/classifications", json={"name": run.prefix})
        """,
    }
    report = _deployed_report(tmp_path / "report", scripts)
    problems += [
        f"the report calls {uc} safe though it makes the model answer"
        for uc in scripts
        if f"marked safe but not safe: {uc} api" not in report
    ]

    safe = safe_layers((ROOT / "docs/usecases/README.md").read_text())
    problems += [
        f"{uc} posts a knowledge base query and the registry marks it safe" for uc in ("uc-984", "uc-985") if uc in safe
    ]
    assert not problems, "\n".join(problems)


# A ui or page helper started the way the runner starts it, past its own guard, against a roles file the test writes
# (OPS_STAGING_CONFIG: unset, the helper would read the machine's real staging accounts) and a network that records
# every request, so a refusal can be shown to come before any sign-in.
HELPER_DRIVER = """
import json, runpy, sys
sys.path.insert(0, "__LIB__")
import httpx
import usecase_harness as h
h.USECASES = h.Path("__CASES__")
sent = []
def handle(req):
    who = json.loads(req.content)["email"] if req.url.path.endswith("/v1/auth/sign-in") else ""
    sent.append([req.method, req.url.path, who])
    return httpx.Response(200, json={"data": {"token": "tok", "refreshToken": "ref"}})
real = httpx.Client.__init__
def init(self, *a, **kw):
    kw["transport"] = httpx.MockTransport(handle)
    real(self, *a, **kw)
httpx.Client.__init__ = init
script, *args = sys.argv[1:]
sys.argv = [script, *args]
try:
    runpy.run_path(script, run_name="__main__")
finally:
    print("SENT", json.dumps(sent))
"""
TEAM_ONE_ROLES = (
    "STG_ROLES_TEAM=team_1\n"
    "STG_ROLE_ADMIN_EMAIL=admin1@x.example\nSTG_ROLE_ADMIN_PASSWORD=admin-canary-pw\n"
    "STG_ROLE_BUILDER_EMAIL=builder1@x.example\nSTG_ROLE_BUILDER_PASSWORD=builder-canary-pw\n"
)
# What a hand-edited roles file adds: the security role's person, whose account sits in the Security team.
SECURITY_ROLE_LINES = "STG_ROLE_SECURITY_EMAIL=sec1@x.example\nSTG_ROLE_SECURITY_PASSWORD=security-canary-pw\n"


def _helper(tmp: Path, script: str, *args: str, roles: str) -> tuple[int, str, list[list[str]]]:
    """`script` (ui_staging.py or page_staging.py) run as a process on the staging host with a use case marked safe for
    ui and sdk, a ui script that takes its target from uiTarget, and `roles` as the roles file."""
    cases = tmp / "usecases"
    cases.mkdir(exist_ok=True)
    (cases / "README.md").write_text(
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-901 | console | t | api, sdk, ui | passing | safe |\n"
    )
    conf = tmp / "conf"
    conf.mkdir(exist_ok=True)
    (conf / "staging-roles.env").write_text(roles)
    (tmp / "test-uc-901-ui.mjs").write_text("const T = uiTarget('builder', {});\n")
    driver = tmp / "driver.py"
    driver.write_text(HELPER_DRIVER.replace("__LIB__", str(LIB)).replace("__CASES__", str(cases)))
    done = subprocess.run(
        [sys.executable, str(driver), str(LIB / script), *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={
            "PATH": "",
            "OPS_ENV": "staging",
            "OPS_USECASE_BASE_URL": STAGING,
            "OPS_USECASE_STAGING_HOST": "acme-web.fly.dev",
            "OPS_STAGING_CONFIG": str(conf),
            "OPS_EVIDENCE_DIR": str(tmp / "evidence"),
        },
        check=False,
    )
    out = done.stdout + done.stderr
    sent = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith("SENT ")), [])
    return done.returncode, out, sent


@pytest.mark.parametrize("hand_edited", [True, False], ids=["file-has-a-security-line", "file-as-the-seed-wrote-it"])
def test_a_ui_script_on_staging_is_refused_the_security_role_before_its_account_is_read(
    tmp_path: Path, hand_edited: bool
) -> None:
    """ui_staging.py account read the role's line from the roles file and printed its email and password: for a security
    line a hand-edited file holds, the Security team's person, and for a seed-written file, "no staging account for
    security; fix: make seed-roles", a fix that cannot make one. api scripts are refused by the harness helper, so a
    ui script must be refused by the same sentence."""
    roles = TEAM_ONE_ROLES + (SECURITY_ROLE_LINES if hand_edited else "")
    script = str(tmp_path / "test-uc-901-ui.mjs")
    # The control: a roles team 1 role still gets its account, so a refusal below is the security role's and not a
    # fixture that never reached the account step.
    code, out, _ = _helper(tmp_path, "ui_staging.py", "account", script, "admin", roles=roles)
    assert code == 0 and '"email": "admin1@x.example"' in out and '"team": "team_1"' in out, out
    code, out, _ = _helper(tmp_path, "ui_staging.py", "account", script, "security", roles=roles)
    assert code != 0 and "deployed-host guard" in out and "security" in out, out
    assert "sec1@x.example" not in out and "security-canary-pw" not in out and '"email"' not in out, out


def test_a_page_naming_the_security_profile_is_refused_with_the_guards_sentence_before_any_sign_in(
    tmp_path: Path,
) -> None:
    """page_staging.py refused a profile outside role_accounts.ROLES with "no staging account for the profile", not the
    deployed-host guard's sentence the api client gives; it must also refuse before any profile signs in, so a page that
    lists a good role first sends nothing."""
    roles = TEAM_ONE_ROLES + SECURITY_ROLE_LINES
    page = ("--config", str(tmp_path / "c.json"), "--uc", "uc-901", "--layer", "sdk")
    # The control: a roles team 1 profile still signs in on the page path.
    _, out, sent = _helper(tmp_path, "page_staging.py", *page, "--profiles", "admin", roles=roles)
    assert any(m == "POST" and p.endswith("/v1/auth/sign-in") and who == "admin1@x.example" for m, p, who in sent), out
    code, out, sent = _helper(tmp_path, "page_staging.py", *page, "--profiles", "admin,security", roles=roles)
    assert code != 0 and "deployed-host guard" in out and "security" in out, out
    assert sent == [], f"a request went out before the refusal: {sent}"
