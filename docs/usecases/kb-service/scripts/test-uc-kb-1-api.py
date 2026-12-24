# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-1, api layer: docs/usecases/kb-service/a-sync-survives-a-stopped-worker.md. Own kb-service with its
files-service and documents-service, so that the kb-service process it started can be killed; local stacks only, no
model is called."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import real_documents as docs
import usecase_harness as h

OWNER = "maya@harborpine.example"
FILES = 20


def kill_listener(port: int) -> None:
    """Kills, without warning, the process group of the kb-service this script started on `port`."""
    out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, check=True)
    for pid in out.stdout.split():
        os.killpg(os.getpgid(int(pid)), signal.SIGKILL)


def runs(k: Any, source: str) -> list[dict[str, Any]]:
    return h.data(k.get(f"/v1/sources/{source}/runs"))["data"]


def processes(url: str) -> list[str]:
    return [p["key"] for p in httpx.get(f"{url}/health/background", timeout=30).json()["processes"]]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-1-") as tmp, h.kb(Path(tmp) / "files") as k:
        base = h.data(k.post("/v1/knowledge-bases", json={"name": "Hardship", "owner": OWNER}))
        ids = [h.put_in_files(k.files_url, f"policy-{n}.pdf", docs.policy(200 + n)) for n in range(FILES)]
        body = {"type": "file", "name": "Policies", "owner": OWNER, "kbIds": [base["id"]], "fileIds": ids, "sync": True}

        def create() -> None:
            # The request dies with the server it was sent to.
            with suppress(httpx.HTTPError):
                k.post("/v1/sources", json=body, timeout=600)

        asked = threading.Thread(target=create, daemon=True)
        asked.start()

        def under_way() -> str | None:
            for src in h.data(k.get("/v1/sources"))["data"]:
                if src["name"] == "Policies" and any(r["status"] == "running" for r in runs(k, src["id"])):
                    return str(src["id"])
            return None

        source = h.until(under_way, timeout=120)
        h.check("1 the first sync of 20 files is running", bool(source), "no running run seen")
        if not source:
            h.finish()
        kill_listener(h.KB_PORT)
        asked.join(30)
        h.until(lambda: h._port_free(h.KB_PORT), timeout=30)
        env = h._env() | {
            "OPS_DATABASE_URL": h.pg_url(),
            "OPS_KB_PORT": str(h.KB_PORT),
            "OPS_FILES_URL": k.files_url,
            "OPS_DOCUMENTS_URL": k.documents_url,
            "OPS_AGENTS_URL": f"http://127.0.0.1:{h.AGENTS_PORT}",
        }
        argv = ["uv", "run", "python", "-m", "ops_kb"]
        with h._serve("kb", argv, h.KB_PORT, env, cwd=h.ROOT / "services" / "kb-service") as url:

            def ended() -> dict[str, Any] | None:
                latest = runs(k, source)[0]
                return latest if latest["status"] not in ("queued", "running") else None

            run = h.until(ended, timeout=300) or runs(k, source)[0]
            h.check("2 after the restart the run ends success without anyone asking", run["status"] == "success", run)
            listed = h.data(k.get(f"/v1/knowledge-bases/{base['id']}/documents"))["data"]
            indexed = [d for d in listed if d["status"] == "indexed"]
            h.check("3 all 20 files are indexed, each once", len(indexed) == FILES == len(listed), len(indexed))
            h.check("4 kb-service reports its job worker once", processes(url).count("knowledge_jobs") == 1, processes(url))
            reader = processes(k.documents_url)
            h.check("5 documents-service reports its job worker once", reader.count("document_jobs") == 1, reader)
    h.finish()


main()
