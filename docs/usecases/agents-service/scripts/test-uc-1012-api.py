# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1012 fair run turns, api layer: docs/usecases/agents-service/fair-run-turns.md.

The banker demo's stack (models-service on the fake OpenAI, tools-service with the core bank, kb-service, the agents
service) and a workflow worker of 4 places. A tool operation's test mock holds each slow row for two seconds, so a
batch of 200 rows keeps every place busy. Team A (team_ops) starts the batch; team B (team_security) starts single
runs beside it. The same stack is then started again with a team cap of 1, filled by a small batch, for the chat
replies of step 7. No model key is used."""

from __future__ import annotations

import csv
import io
import os
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import (
    AGENTS_DIR,
    AGENTS_PORT,
    DB,
    DEMO_MAYA,
    DEMO_RULES,
    KB_PORT,
    LOG_DIR,
    MODELS_PORT,
    TOOLS_PORT,
    _env,  # pyright: ignore[reportPrivateUsage]
    _prepare,  # pyright: ignore[reportPrivateUsage]
    agents,
    check,
    core_bank,
    data,
    every_page,
    fake_openai,
    finish,
    in_team,
    kb,
    models,
    pg_url,
    publish_bank_module,
    put_in_files,
    seed_demo_knowledge,
    seed_fixture_knowledge,
    sse,
    tools,
)

OPS = in_team("team_ops")
SECURITY = in_team("team_security")
RUN = uuid.uuid4().hex[:6]
SETTLED = {"succeeded", "failed", "cancelled"}
ROW_SECONDS = 2.0
# Team B's single run must reach its first step within this many seconds of being started. Measured 1.4 s with fair
# turns and 288 to 307 s on develop (the 200 rows queued ahead of it).
WAIT_BOUND = 5.0
# Team A's own single runs queue beside its batch; measured 27 s locally and 64 s on the box with fair turns, and 321 to
# 352 s on develop.
SINGLE_BOUND = 100.0
WINDOW_SECONDS = 60
AGENT = "ag_advisor"
PLAIN_QUESTION = "Which apps can you reach?"
WORKFLOW_QUESTION = "Run the customer summary workflow for Priya Natarajan."
SUMMARY = "customer_summary"


# ---- helpers ----


def got(res: httpx.Response) -> Any:
    try:
        body = res.json()
    except ValueError:
        return None
    return body.get("data") if isinstance(body, dict) else None


def said(res: httpx.Response) -> str:
    return f"{res.request.method} {res.request.url.path} answered {res.status_code}: {res.text[:200]}"


def until(what: Any, timeout: float = 90, pause: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := what():
            return found
        time.sleep(pause)
    return None


def moment(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def definition(wid: str, nodes: list[dict[str, Any]], links: list[tuple[str, str, str]]) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": wid,
        "name": wid,
        "nodes": nodes,
        "connections": [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in links],
    }


def end(nid: str, outcome: str) -> dict[str, Any]:
    return {"id": nid, "type": "ops.flow.end", "typeVersion": 1, "name": nid, "parameters": {"outcome": outcome}}


def slow_flow(wid: str) -> dict[str, Any]:
    """Request, then one core bank read the test mock holds for ROW_SECONDS, then Done."""
    start = {
        "id": "start",
        "type": "ops.trigger.request",
        "typeVersion": 1,
        "name": "Request",
        "parameters": {
            "inputSchema": {
                "type": "object",
                "required": ["customerId"],
                "properties": {"customerId": {"type": "string"}},
            }
        },
    }
    lookup = {
        "id": "lookup",
        "type": "ops.action.tool",
        "typeVersion": 1,
        "name": "Look up the customer",
        "parameters": {"operation": "get_customer", "input": {"customer_id": "$.input.customerId"}},
    }
    return definition(
        wid,
        [start, lookup, end("done", "found"), end("failed", "failed")],
        [
            ("start", "payload", "lookup"),
            ("lookup", "ok", "done"),
            ("lookup", "refused", "failed"),
            ("lookup", "error", "failed"),
        ],
    )


def quick_flow(wid: str) -> dict[str, Any]:
    start = {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Request"}
    return definition(wid, [start, end("done", "received")], [("start", "payload", "done")])


def publish(api: httpx.Client, flow: dict[str, Any], who: dict[str, str]) -> str:
    saved = api.post("/v1/workflows/definitions", json={"definition": flow}, headers=who)
    if saved.status_code not in (200, 201):
        return said(saved)
    asked = api.post(f"/v1/workflows/definitions/{flow['id']}/publish-requests", json={}, headers=who)
    return str((got(asked) or {}).get("status") or said(asked))


def start_run(api: httpx.Client, wid: str, who: dict[str, str], payload: dict[str, Any]) -> str:
    body = {"workflowId": wid, "mode": "test", "input": payload, "runKey": f"uc1012-{uuid.uuid4().hex[:10]}"}
    res = api.post("/v1/runs", json=body, headers=who)
    return str((got(res) or {}).get("runId") or "")


def first_step_wait(api: httpx.Client, run_id: str, who: dict[str, str], timeout: float = 400) -> float | None:
    """Seconds from the run being created to its first step starting, from the service's own timestamps."""

    def seen() -> float | None:
        run = got(api.get(f"/v1/runs/{run_id}", headers=who)) or {}
        steps = run.get("steps") or []
        begun = [moment(a["startedAt"]) for s in steps for a in s.get("attempts") or []]
        return min(begun) - moment(run["createdAt"]) if begun else None

    found = until(lambda: seen() is not None, timeout, 0.3)
    return seen() if found else None


def batch_state(api: httpx.Client, bid: str) -> dict[str, Any]:
    return got(api.get(f"/v1/batches/{bid}", headers=OPS)) or {}


def start_batch(api: httpx.Client, files_url: str, wid: str, rows: int, label: str) -> tuple[str, httpx.Response]:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["customerId"])
    w.writerows([[f"CUS-{label}{i:04}"] for i in range(1, rows + 1)])
    fid = put_in_files(files_url, f"{label}.csv", buf.getvalue().encode(), mime="text/csv", headers=OPS)
    res = api.post(f"/v1/workflows/{wid}/batches", json={"fileId": fid, "mode": "test", "dryRun": False}, headers=OPS)
    return str((got(res) or {}).get("id") or ""), res


def runs_of(api: httpx.Client, wid: str) -> list[dict[str, Any]]:
    return every_page(api, "/v1/runs", headers=OPS, workflowId=wid, pageSize=50)


def reply(api: httpx.Client, question: str, *, timeout: float = 150) -> tuple[int, str | None, list[dict[str, Any]]]:
    """One chat turn with the advisor as a person in team_ops: the status, the error code, the stream's events. The
    harness's chat() ends the script on a refusal, and a refusal is what step 7 reads."""
    team = {"X-Team-Id": "team_ops", "X-Dev-User": DEMO_MAYA}
    thread = api.post("/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=team)
    tid = (got(thread) or {}).get("id")
    res = api.post(
        f"/chat/threads/{tid}/messages",
        json={"content": question},
        headers={**team, "Accept": "text/event-stream"},
        timeout=timeout,
    )
    if res.status_code != 200:
        try:
            error = res.json().get("error") or {}
        except ValueError:
            error = {}
        return res.status_code, error.get("code"), []
    return 200, None, sse(res.text)


def tool_calls(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e["call"] for e in events if e.get("type") == "tool_end" and e["call"]["name"] == name]


@contextmanager
def worker() -> Generator[subprocess.Popen[bytes]]:
    """A worker with the agents service's settings; the team cap in the environment reaches it as it reaches the API."""
    env = _env() | {
        "OPS_DATABASE_URL": pg_url(),
        "OPS_GATEWAY_URL": f"http://127.0.0.1:{TOOLS_PORT}",
        "OPS_MODELS_URL": f"http://127.0.0.1:{MODELS_PORT}",
        "OPS_MODELS_KEY": "mk_dev_agents",
        "OPS_KB_URL": f"http://127.0.0.1:{KB_PORT}",
        "OPS_AGENTS_SEED_FILE": "seed/chat_agents.json",
        "OPS_ENGINE_POLL_SECONDS": "0.2",
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / "worker-uc1012.log").open("ab") as fh:
        proc = subprocess.Popen(
            ["uv", "run", "python", "-m", "ops_agents.api.worker"], cwd=AGENTS_DIR, env=env, stdout=fh, stderr=fh
        )
    try:
        yield proc
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---- the stories ----


def beside_a_batch(api: httpx.Client, files_url: str, slow: str, quick: str) -> None:
    # 0. The mock holds a test run for its two seconds, so a batch of rows really fills the worker's places.
    probe = start_run(api, slow, OPS, {"customerId": "CUS-PROBE"})
    until(lambda: (got(api.get(f"/v1/runs/{probe}", headers=OPS)) or {}).get("status") in SETTLED, 60)
    run = got(api.get(f"/v1/runs/{probe}", headers=OPS)) or {}
    took = moment(run["finishedAt"]) - moment(run["createdAt"]) if run.get("finishedAt") else 0.0
    check(
        "0 a test run of the slow workflow takes the mocked two seconds",
        run.get("status") == "succeeded" and ROW_SECONDS - 0.3 <= took <= ROW_SECONDS + 6,
        {"status": run.get("status"), "took": round(took, 2), "error": run.get("error")},
    )

    # 1. Team A starts 200 rows; every row has a run waiting before team B starts.
    bid, started = start_batch(api, files_url, slow, 200, "A")
    queued = until(lambda: len(runs_of(api, slow)) >= 201, 90)
    before = batch_state(api, bid)
    check(
        "1 team A's batch of 200 rows starts and all 200 rows have a run waiting for a place",
        started.status_code == 202 and bool(queued) and before.get("total") == 200,
        {"start": said(started), "runs": len(runs_of(api, slow)), "batch": before},
    )

    # 7 (no cap). With no team cap a chat reply starts while the batch runs, on every build.
    status, code, events = reply(api, PLAIN_QUESTION)
    check(
        "7 with no team cap, a team A chat reply starts while team A's batch runs",
        # The reply is accepted and its stream starts; what the scripted model then answers is not under test.
        status == 200 and any(e.get("type") == "start" for e in events),
        {"status": status, "code": code},
    )

    # 4 (the feeder). Team A's single runs keep arriving for a minute; the batch's finished count is sampled.
    singles: list[str] = []
    samples: list[tuple[float, int]] = []
    stop = threading.Event()

    def feed() -> None:
        with httpx.Client(base_url=str(api.base_url), timeout=30) as c:
            end_at = time.monotonic() + WINDOW_SECONDS
            while time.monotonic() < end_at:
                if rid := start_run(c, slow, OPS, {"customerId": f"CUS-S{len(singles):04}"}):
                    singles.append(rid)
                # One every two seconds asks for about a place and a half of the worker's four, leaving the batch its own.
                time.sleep(2)
        stop.set()

    def sample() -> None:
        with httpx.Client(base_url=str(api.base_url), timeout=30) as c:
            while not stop.is_set():
                samples.append((time.monotonic(), int(batch_state(c, bid).get("finished") or 0)))
                time.sleep(5)

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=sample, daemon=True)]
    for t in threads:
        t.start()

    # 2. Team B starts one run while the rows wait: its time to first step is the one number this use case is for.
    b_run = start_run(api, quick, SECURITY, {})
    waited = first_step_wait(api, b_run, SECURITY) if b_run else None
    check(
        f"2 team B's single run reaches its first step within {WAIT_BOUND:.0f} s while team A's rows wait",
        waited is not None and waited < WAIT_BOUND,
        {"seconds": None if waited is None else round(waited, 2), "bound": WAIT_BOUND, "run": b_run or "not started"},
    )

    print(f"measured step 2: team B first step after {waited if waited is None else round(waited, 2)} s", flush=True)

    for t in threads:
        t.join(timeout=WINDOW_SECONDS + 30)
    waits = sorted(w for rid in singles if (w := first_step_wait(api, rid, OPS, 300)) is not None)
    p90 = waits[int(len(waits) * 0.9)] if waits else None
    grew = (samples[-1][1] - samples[0][1]) if len(samples) > 1 else 0
    check(
        "4 team A's single runs keep starting within the bound for a minute, and the batch's finished count keeps rising",
        p90 is not None and p90 < SINGLE_BOUND and len(waits) == len(singles) and grew >= 10,
        {"singles": len(singles), "started": len(waits), "p90": None if p90 is None else round(p90, 2),
         "finished at each sample": [n for _, n in samples]},
    )  # fmt: skip
    print(f"measured step 4: p90 {p90 if p90 is None else round(p90, 2)} s, batch finished +{grew}", flush=True)

    # 6. Everything finishes, and each row ran exactly once.
    def drained() -> dict[str, Any] | None:
        b = batch_state(api, bid)
        done = int(b.get("finished") or 0) + int(b.get("failed") or 0) == b.get("total")
        # The singles queue beside the rows, so the last of them can end after the batch does.
        return b if b.get("total") and done and all(r.get("status") in SETTLED for r in runs_of(api, slow)) else None

    last = until(drained, 600, 2) or batch_state(api, bid)
    every = runs_of(api, slow)
    open_runs = [r["id"] for r in every if r.get("status") not in SETTLED]
    check(
        "6 every row finished once: 200 finished, 0 failed, and no run beyond the 200 rows, the probe and the singles",
        last.get("finished") == 200 and last.get("failed") == 0 and not open_runs
        and len(every) == 200 + 1 + len(singles),
        {"batch": {k: last.get(k) for k in ("total", "finished", "failed", "running")}, "runs": len(every),
         "wanted": 200 + 1 + len(singles), "open": open_runs[:3]},
    )  # fmt: skip


def at_the_cap(api: httpx.Client, files_url: str, slow: str) -> None:
    bid, started = start_batch(api, files_url, slow, 12, "C")

    def claimed() -> bool:
        return any(r.get("status") == "running" for r in runs_of(api, slow))

    filled = bool(until(claimed, 60, 0.3))
    check("7 the batch fills team A's cap of 1", started.status_code == 202 and filled, said(started))

    # A new reply while the batch holds the cap: refused on a build that counts a batch row against replies.
    status, code, events = reply(api, PLAIN_QUESTION)
    check(
        "7 with the cap of 1 filled by team A's batch, a new team A chat reply starts",
        # The reply is accepted and its stream starts; what the scripted model then answers is not under test.
        status == 200 and any(e.get("type") == "start" for e in events),
        {"status": status, "code": code},
    )

    until(lambda: int(batch_state(api, bid).get("finished") or 0) == 12, 180, 2)
    # A reply that starts a workflow: the run must not wait for the place its own reply holds.
    began = time.monotonic()
    status, code, events = reply(api, WORKFLOW_QUESTION)
    took = time.monotonic() - began
    started_run = tool_calls(events, f"workflow__{SUMMARY}")
    out: dict[str, Any] = dict(started_run[0].get("output") or {}) if started_run else {}
    check(
        "7 with the cap of 1, a reply that starts a workflow gets the workflow's answer, not a wait for its own place",
        status == 200 and out.get("status") == "finished" and took < 60,
        {
            "status": status,
            "code": code,
            "run": out.get("status"),
            "error": out.get("error"),
            "seconds": round(took, 1),
        },
    )


def main() -> None:
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    agents_url = f"http://127.0.0.1:{AGENTS_PORT}"
    with ExitStack() as stack:
        fake = stack.enter_context(fake_openai(DEMO_RULES))
        models_url = stack.enter_context(models({"OPS_MODELS_FAKE_OPENAI_URL": fake}))
        bank = stack.enter_context(core_bank())
        gw = stack.enter_context(tools({**bank["settings"], "OPS_AGENTS_URL": agents_url}, approval_rules=True))
        kb_client = stack.enter_context(kb(Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="uc1012-kb-")))))
        kb_url = str(kb_client.base_url).rstrip("/")
        files_url = kb_client.files_url
        seed_fixture_knowledge(kb_url, files_url)

        def serve() -> ExitStack:
            """The agents service and its worker, on whatever team cap the environment holds."""
            inner = ExitStack()
            api = inner.enter_context(
                agents(
                    gateway_url=f"http://127.0.0.1:{TOOLS_PORT}",
                    models_url=models_url,
                    models_key="mk_dev_agents",
                    kb_url=kb_url,
                    env={
                        "OPS_AGENTS_SEED_FILE": "seed/chat_agents.json",
                        "OPS_FILES_URL": files_url,
                        "OPS_DOCUMENTS_URL": kb_client.documents_url,
                    },
                )
            )
            inner.enter_context(worker())
            inner.api = api  # type: ignore[attr-defined]
            return inner

        slow, quick = f"uc1012_slow_{RUN}", f"uc1012_quick_{RUN}"
        os.environ.pop("OPS_ENGINE_TEAM_CAP", None)
        with serve() as first:
            api: httpx.Client = first.api  # type: ignore[attr-defined]
            gw.post("/v1/egress/hosts", json={"value": bank["host"], "note": "uc-1012"})
            gw.post("/v1/egress/ranges", json={"value": bank["range"], "note": "uc-1012"})
            gw.post("/v1/secrets", json={"name": "BANK_API_KEY", "value": "dev-bank-key"})
            module = publish_bank_module(gw, bank["host"])
            seed_demo_knowledge(kb_url, files_url, agents_url=agents_url)
            op = next(
                o for o in data(gw.get(f"/v1/tool-modules/{module}"))["operations"] if o["name"] == "get_customer"
            )
            mock = {"name": "Slow core bank", "default": True, "delay_ms": int(ROW_SECONDS * 1000),
                    "body": {"id": "CUS-1001", "name": "Priya Natarajan"}}  # fmt: skip
            mocked = gw.post(f"/v1/tool-modules/{module}/operations/{op['id']}/mocks", json=mock)
            live = {publish(api, slow_flow(slow), OPS), publish(api, quick_flow(quick), SECURITY)}
            check("setup the slow mock and both workflows go live", mocked.status_code == 201 and live == {"approved"},
                  {"mock": said(mocked), "publish": sorted(live)})  # fmt: skip
            beside_a_batch(api, files_url, slow, quick)

        os.environ["OPS_ENGINE_TEAM_CAP"] = "1"
        try:
            with serve() as capped:
                at_the_cap(capped.api, files_url, slow)  # type: ignore[attr-defined]
        finally:
            os.environ.pop("OPS_ENGINE_TEAM_CAP", None)
    finish()


if __name__ == "__main__":
    main()
