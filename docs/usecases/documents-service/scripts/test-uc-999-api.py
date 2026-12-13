# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-999 A read the model could not finish goes to a person who must fill the required fields, api layer:
docs/usecases/documents-service/a-read-the-model-could-not.md.

Own services, no real model: models-service on the fake OpenAI, whose answer to the restraining notice TEST001.pdf
ends early (cut off) on every ask, files-service with scanning off, platform-service for the team's policies,
documents-service with the seeded document types, and agents-service with a workflow worker for steps 5 and 6. The fake
ends the reply as a real model's does when its answer is cut off, so this proves what happens around the model: the
second ask, the handoff to a person, the refused confirm and the refused Approve."""

from __future__ import annotations

import signal
import subprocess
import tempfile
import time
import traceback
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import unfinished_read as notice
from usecase_harness import (
    AGENTS_DIR,
    AGENTS_PORT,
    LOG_DIR,
    TOOLS_PORT,
    _env,  # pyright: ignore[reportPrivateUsage]
    agents,
    bearer,
    check,
    data,
    fake_openai,
    finish,
    in_team,
    kb,
    models,
    pg_url,
    platform,
    signed_in,
    tools,
)

OPS = in_team("team_ops")
REQUIRED = notice.REQUIRED
DEBTOR, CASE = "Priya Natarajan", "RN-2041"
SETTLED = ("succeeded", "failed", "cancelled")
FILE_INPUT = {"type": "object", "required": ["fileId"], "properties": {"fileId": {"type": "string", "format": "file"}}}
RUN = uuid.uuid4().hex[:6]


def until(what: Callable[[], Any], timeout: float = 120) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := what():
            return found
        time.sleep(0.5)
    return None


def refusal(r: httpx.Response) -> tuple[int, Any, Any]:
    """What a refused call came to: its status, the error's code and the keys it names."""
    error: dict[str, Any] = r.json().get("error") or {}
    return r.status_code, error.get("code"), (error.get("details") or {}).get("fields")


@contextmanager
def worker(files_url: str, models_url: str, documents_url: str) -> Generator[None]:
    env = _env() | {
        "OPS_DATABASE_URL": pg_url(),
        "OPS_MODELS_URL": models_url,
        "OPS_MODELS_KEY": "mk_dev_agents",
        "OPS_FILES_URL": files_url,
        "OPS_DOCUMENTS_URL": documents_url,
        "OPS_ENGINE_POLL_SECONDS": "0.2",
        "OPS_GATEWAY_URL": f"http://127.0.0.1:{TOOLS_PORT}",
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / "worker-uc999.log").open("ab") as fh:
        argv = ["uv", "run", "python", "-m", "ops_agents.api.worker"]
        proc = subprocess.Popen(argv, cwd=AGENTS_DIR, env=env, stdout=fh, stderr=fh)
    try:
        yield
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def end(nid: str, outcome: str, output: str | None = None) -> dict[str, Any]:
    parameters = {"outcome": outcome} | ({"output": output} if output else {})
    return {"id": nid, "type": "ops.flow.end", "typeVersion": 1, "name": outcome, "parameters": parameters}


def court_orders(wid: str) -> dict[str, Any]:
    """A builder's workflow: the notice read with the restraining notice type, a person's check of the read, and an end
    that carries what the person typed."""
    read = {
        "id": "read",
        "type": "ops.ai.extract",
        "typeVersion": 1,
        "name": "Read the notice",
        "parameters": {"file": "$.input.fileId", "documentType": {"id": notice.TYPE, "version": 1}},
    }
    person = {
        "id": "check",
        "type": "ops.flow.humanReview",
        "typeVersion": 1,
        "name": "Check the read",
        "parameters": {
            "title": "Type what was not read",
            "summary": {"document": "TEST001.pdf", "read": "$.nodes.read.out"},
            "editable": "$.nodes.read.out.fields",
        },
    }
    ends = [end("whole", "read_whole"), end("unreadable", "unreadable"), end("failed", "failed"), end("rejected", "rejected")]
    typed = end("typed", "typed", "$.nodes.check.out.edited")

    def wire(a: str, port: str, b: str) -> dict[str, Any]:
        return {"from": {"node": a, "port": port}, "to": {"node": b, "port": "in"}}

    return {
        "schemaVersion": 2,
        "id": wid,
        "name": f"Court orders {RUN}",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {"inputSchema": FILE_INPUT}},
            read,
            person,
            *ends,
            typed,
        ],
        "connections": [
            wire("start", "payload", "read"),
            wire("read", "ok", "whole"),
            wire("read", "review", "check"),
            wire("read", "unreadable", "unreadable"),
            wire("read", "error", "failed"),
            wire("check", "approve", "typed"),
            wire("check", "reject", "rejected"),
        ],
    }


def main() -> None:
    agents_url = f"http://127.0.0.1:{AGENTS_PORT}"
    with (
        tempfile.TemporaryDirectory(prefix="uc999-") as tmp,
        platform() as (people, _inner),
        fake_openai(notice.rules_folder(notice.RULES, Path(tmp) / "fake-model")) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(
            Path(tmp) / "files",
            models_url=models_url,
            platform_url=str(people.base_url).rstrip("/"),
            document_types=True,
            agents_url=agents_url,
        ) as knowledge,
        agents(
            kb_url=str(knowledge.base_url).rstrip("/"),
            gateway_url=f"http://127.0.0.1:{TOOLS_PORT}",
            models_url=models_url,
            models_key="mk_dev_agents",
            env={"OPS_FILES_URL": knowledge.files_url, "OPS_DOCUMENTS_URL": knowledge.documents_url},
        ) as api,
        tools(),
        worker(knowledge.files_url, models_url, knowledge.documents_url),
        httpx.Client(base_url=knowledge.files_url, headers=OPS, timeout=60) as files,
        httpx.Client(base_url=knowledge.documents_url, headers=OPS, timeout=180) as documents,
    ):
        first = notice.read_it(files, documents)
        fields = first.get("fields") or {}
        reason = first.get("reason") or {}
        check(
            "1 a notice whose replies keep ending early is asked twice, then waits for a person with its required "
            "fields named",
            (first.get("status"), first.get("outcome")) == ("done", "review")
            and all(k in fields and (fields[k] or {}).get("value") is None for k in REQUIRED)
            and first.get("needsReview") == REQUIRED
            and (reason.get("code"), reason.get("cause"), reason.get("tries")) == ("incomplete_reply", "reply_cut_off", 2),
            {"read": {k: first.get(k) for k in ("status", "outcome", "needsReview", "reason")}, "required": REQUIRED},
        )

        base = f"/v1/documents/extractions/{first.get('id')}"
        refused = documents.post(f"{base}/confirm", json={"paths": [REQUIRED[0]], "revision": first.get("revision", 0)})
        check(
            "2 confirming the read is refused with 409, naming every required field still empty",
            refusal(refused) == (409, "required_fields_empty", REQUIRED),
            {"got": refusal(refused), "want": REQUIRED},
        )

        revision = first.get("revision", 0)
        for key, text in zip(REQUIRED, (CASE, DEBTOR), strict=True):
            typed = documents.patch(f"{base}/fields/{key}", json={"value": text, "revision": revision})
            revision = (data(typed) or {}).get("revision", revision)
        confirmed = documents.post(f"{base}/confirm", json={"paths": REQUIRED, "revision": revision})
        now = data(documents.get(base)) or {}
        check(
            "3 with both required fields typed, the same confirm is accepted and keeps the typed values",
            confirmed.status_code == 200
            and [(now.get("fields") or {}).get(k, {}).get("value") for k in REQUIRED] == [CASE, DEBTOR],
            {"confirm": confirmed.text[:300], "values": {k: (now.get("fields") or {}).get(k) for k in REQUIRED}},
        )

        admin = signed_in(people, "w.kamau@harborpine.example")
        policy = people.put("/v1/policies/extractAfterRetry", json={"value": "fail"}, headers=bearer(admin, "team_ops"))
        failed = notice.read_it(files, documents)
        # Back to the default, so the workflow below reads the notice the way a team that chose nothing does.
        people.put("/v1/policies/extractAfterRetry", json={"value": "review"}, headers=bearer(admin, "team_ops"))
        check(
            "4 a team that chose to fail an unfinished read gets a failed read that says how the reply ended",
            policy.status_code == 200
            and failed.get("status") == "failed"
            and (failed.get("error") or {}).get("code") == "reply_cut_off",
            {"policy": policy.text[:200], "read": {k: failed.get(k) for k in ("status", "outcome", "error", "reason")}},
        )

        wid = f"uc999_court_orders_{RUN}"
        saved = api.post("/v1/workflows/definitions", json={"definition": court_orders(wid)}, headers=OPS)
        asked = api.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=OPS)
        # A different file from the notice read above, so this read is the workflow's own and not one already stored.
        variant = notice.NOTICE.read_bytes() + f"\n% uc-999 {RUN}\n".encode()
        started = api.post(
            "/v1/runs/start",
            json={"workflowId": wid, "values": {"fileId": notice.upload(files, variant, f"TEST001-{RUN}.pdf")}},
            headers=OPS,
        )
        run_id = str((data(started) or {}).get("id") or (data(started) or {}).get("runId") or "")
        task = f"/reviews/{run_id}:check:1"
        waiting = until(lambda: (r := data(api.get(task, headers=OPS))) and r.get("status") in ("pending", "open") and r)
        plain = api.post(f"{task}/decision", json={"decision": "approved"}, headers=OPS)
        still = data(api.get(task, headers=OPS)) or {}
        check(
            "5 approving the task with nothing typed is refused with 400, naming the required fields, and the task stays "
            "open",
            saved.status_code in (200, 201)
            and (data(asked) or {}).get("status") == "approved"
            and started.status_code in (200, 201, 202)
            and waiting is not None
            and refusal(plain) == (400, "required_fields_empty", REQUIRED)
            and still.get("status") in ("pending", "open"),
            {
                "saved": saved.text[:200],
                "asked": asked.text[:200],
                "started": started.text[:200],
                "waiting": bool(waiting),
                "approve": refusal(plain),
                "task": still.get("status"),
            },
        )

        # The console sends the whole records list on Approve, each record's values with the person's changes.
        edited = [{"values": {REQUIRED[0]: CASE, REQUIRED[1]: DEBTOR}}]
        approved = api.post(f"{task}/decision", json={"decision": "approved", "inputs": {"edited": edited}}, headers=OPS)
        run = (
            until(lambda: (r := data(api.get(f"/v1/runs/{run_id}", headers=OPS))) and r.get("status") in SETTLED and r)
            or {}
        )
        received = str(run.get("output"))
        check(
            "6 approving with both required fields typed is accepted, and the next step receives what was typed",
            approved.status_code == 200
            and run.get("status") == "succeeded"
            and run.get("outcome") == "typed"
            and CASE in received
            and DEBTOR in received,
            {"approve": approved.text[:300], "run": {k: run.get(k) for k in ("status", "outcome", "error")}, "output": received[:300]},
        )
    finish()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        check("uc-999 api ran to its end", False, f"{type(e).__name__}: {e} | {traceback.format_exc(limit=3)[-400:]}")
        finish()
