"""Loads documents-service's job queue through a running stack and reports whether every page was read once
(`make docs-load`): FILES picture-only PDFs of PAGES pages each are uploaded and their readings asked for, in turn of
each documents process named (two machines: DOCUMENTS=http://a:8760,http://b:8761), then the run waits until every
reading ends and prints the counts.

    uv run python services/documents-service/scripts/measure_job_load.py [--files 20] [--pages 3] [--as admin]
        [--documents URL,URL] [--fake URL] [--kill PID --kill-owner WORKER] [--pg DSN] [--timeout 1800]

`--fake URL` first points the `extract` alias at that OpenAI-compatible model (the walk box's slow fake,
`slow_fake_model.py`) and turns page pictures on, so each page is one model call that takes long enough to stop a
process in the middle. `--kill PID --kill-owner WORKER` stops that documents process (its worker name is its
heartbeat instance on /health/background) once it holds a reading past its second page, and then reports which
worker took each of its readings over and how long that took.

What it prints, from the database (`--pg`, read only) and the readings API:
  readings by status        every reading done, none failed or left queued
  model calls per file      from models-service's call log: exactly PAGES each when no page was read twice
  jobs                      by status, lapses and the worker that held them last

Every page is drawn from its own seed, so no two pages or files share bytes (a reading is kept per file digest)."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import random
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SENSITIVITY = "internal"
DONE = ("done", "failed")


def _module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _get(value: object, key: str) -> Any:
    return cast(dict[str, Any], value).get(key) if isinstance(value, dict) else None


def _list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def picture_pdf(tag: str, i: int, pages: int) -> bytes:
    """A PDF of `pages` pages, each one picture of coloured squares and no text, unique to (tag, i, page)."""
    from PIL import Image  # noqa: PLC0415
    from reportlab.lib.utils import ImageReader  # noqa: PLC0415
    from reportlab.pdfgen.canvas import Canvas  # noqa: PLC0415

    out = io.BytesIO()
    c = Canvas(out, pagesize=(300, 200))
    for p in range(1, pages + 1):
        rng = random.Random(f"{tag}:{i}:{p}")
        img = Image.new("RGB", (15, 10))
        img.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(150)])  # pyright: ignore[reportUnknownMemberType]
        png = io.BytesIO()
        img.resize((300, 200), Image.Resampling.NEAREST).save(png, "PNG")  # pyright: ignore[reportUnknownMemberType]
        png.seek(0)
        c.drawImage(ImageReader(png), 0, 0, width=300, height=200)  # pyright: ignore[reportUnknownMemberType]
        c.showPage()
    c.save()
    return out.getvalue()


READINGS = (
    "select r.file_id, coalesce(j.claimed_by,''), coalesce(j.status,''), r.status, r.pages_done, "
    "coalesce(j.lapses,0), coalesce(j.attempts,0) from documents_readings r left join documents_jobs j "
    "on j.kind = 'reading' and j.key like r.team||':'||r.file_digest||':%' "
    "where r.file_id = any({values}) order by r.file_id"
)
RUNS = "select 'reading:'||left(file_digest,24) from documents_reading_files where file_id = any({values})"
CALLS = (
    "select run_id, count(*) from model_call_log where run_id = any({values}) and attempt_of is null "
    "and outcome = 'ok' group by 1"
)


def sql(dsn: str, template: str, values: list[str]) -> list[list[str]]:
    """Rows of one of the read-only queries above over `values` (ids this run made, quoted), through psql; none when
    psql or the database is not reachable here."""
    query = template.format(values=arr(values))  # fixed templates; the values are this run's ids, quoted
    try:
        out = subprocess.run(["psql", dsn, "-At", "-F", "|", "-c", query], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return []
    if out.returncode:
        print(f"  (database not read: {out.stderr.strip()[:200]})")
        return []
    return [line.split("|") for line in out.stdout.splitlines() if line]


def arr(values: list[str]) -> str:
    return "array[" + ",".join("'" + v.replace("'", "''") + "'" for v in values) + "]"


def point_at_fake(urls: dict[str, str], headers: dict[str, str], fake: str, data: Any) -> None:
    with httpx.Client(headers=headers, timeout=60) as http:
        provider = data(http.post(f"{urls['models']}/v1/models/providers", json={
            "name": f"load-fake-{int(time.time())}", "type": "openai-compatible", "baseUrl": fake,
        }))  # fmt: skip
        shape = {
            "providerId": provider["id"], "modelId": "default", "images": True, "clearedSensitivity": "confidential",
            "inputPerMillion": "1.25", "outputPerMillion": "10",
        }  # fmt: skip
        listed: object = data(http.get(f"{urls['models']}/v1/models/aliases"))
        names = {str(_get(a, "name")) for a in _list(_get(listed, "data")) or _list(listed)}
        if "extract" in names:
            data(http.post(f"{urls['models']}/v1/models/aliases/extract/versions", json=shape))
        else:
            data(http.post(f"{urls['models']}/v1/models/aliases", json={"name": "extract", **shape}))
        data(http.put(f"{urls['platform']}/v1/policies/pageImages", json={"value": True}))
    print(f"extract alias on {fake}; page pictures on")


def job_rows(dsn: str, files: list[str]) -> list[dict[str, str]]:
    keys = ("file", "owner", "job", "reading", "done", "lapses", "attempts")
    return [dict(zip(keys, r, strict=True)) for r in sql(dsn, READINGS, files)]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--files", type=int, default=20)
    p.add_argument("--pages", type=int, default=3)
    p.add_argument("--as", dest="role", default="admin")
    p.add_argument("--documents", default="", help="documents processes to ask in turn, comma-separated")
    p.add_argument("--fake", default="", help="point the extract alias at this OpenAI-compatible URL first")
    p.add_argument("--kill", type=int, default=0, help="pid of a documents process to stop mid-reading")
    p.add_argument("--kill-owner", default="", help="that process's worker name")
    p.add_argument("--pg", default=os.environ.get("OPS_LOAD_PG", "postgresql://ops:ops@127.0.0.1:5432/ops_runtime"))
    p.add_argument("--threads", type=int, default=6)
    p.add_argument("--timeout", type=float, default=1800)
    a = p.parse_args(argv)

    loan = _module(HERE / "measure_loan_packet.py", "measure_loan_packet")
    api = _module(ROOT / "scripts" / "api_as.py", "api_as")
    urls = api.addresses("local")
    session = api.token("local", a.role, urls)
    headers = {"Authorization": f"Bearer {session['token']}", "X-Team-Id": str(session.get("team") or "")}
    if a.fake:
        point_at_fake(urls, headers, a.fake, loan._data)  # pyright: ignore[reportPrivateUsage]
    documents = [u for u in a.documents.split(",") if u] or [urls["documents"]]
    tag = f"load-{int(time.time())}"

    def ask(i: int) -> str:
        with (
            httpx.Client(headers=headers, timeout=120) as http,
            httpx.Client(base_url=urls["files"], headers=headers, timeout=120) as files,
        ):
            file_id = loan.upload(files, f"{tag}-{i:04d}.pdf", picture_pdf(tag, i, a.pages))
            body = {"fileId": file_id, "ocr": "auto", "pictureSensitivity": SENSITIVITY}
            asked = http.post(f"{documents[i % len(documents)]}/v1/documents/readings", json=body)
            if asked.status_code not in (200, 202):
                raise SystemExit(f"docs-load: asking for {file_id} answered {asked.status_code}: {asked.text[:300]}")
            return file_id

    started = time.time()
    with ThreadPoolExecutor(a.threads) as pool:
        ids = list(pool.map(ask, range(a.files)))
    print(f"{tag}: {a.files} files of {a.pages} pages asked through {len(documents)} process(es) in "
          f"{time.time() - started:.0f} s")  # fmt: skip

    killed: set[str] = set()
    killed_at = 0.0
    took_over: dict[str, str] = {}
    statuses: list[str | None] = []
    with httpx.Client(base_url=documents[-1], headers=headers, timeout=30) as http:
        while time.time() - started < a.timeout:
            if a.kill and not killed:
                held = [r for r in job_rows(a.pg, ids) if r["owner"] == a.kill_owner and int(r["done"]) >= 2]
                held = [r for r in held if r["job"] == "claimed" and int(r["done"]) < a.pages]
                if held:
                    os.kill(a.kill, signal.SIGKILL)
                    killed = {r["file"] for r in held}
                    killed_at = time.time()
                    print(f"stopped pid {a.kill} ({a.kill_owner}) holding {len(killed)} reading(s) mid-file")
            if killed:
                for r in job_rows(a.pg, ids):
                    if r["file"] in killed and r["file"] not in took_over and r["owner"] not in ("", a.kill_owner):
                        took_over[r["file"]] = r["owner"]
                        print(f"  taken over by {r['owner']} after {time.time() - killed_at:.0f} s")
            states = [http.get(f"/v1/documents/readings/{f}", params={"pictureSensitivity": SENSITIVITY}) for f in ids]
            statuses = [s.json().get("data", {}).get("status") if s.status_code == 200 else "missing" for s in states]
            if all(s in DONE for s in statuses):
                break
            time.sleep(3)
    print(f"all readings ended after {time.time() - started:.0f} s" if all(s in DONE for s in statuses)
          else f"docs-load: readings still open after {a.timeout:.0f} s")  # fmt: skip
    print("readings by status:", {s: statuses.count(s) for s in sorted(set(map(str, statuses)))})

    runs = [r[0] for r in sql(a.pg, RUNS, ids)]
    calls = {r[0]: int(r[1]) for r in sql(a.pg, CALLS, runs)}
    if calls:
        per = [calls.get(r, 0) for r in runs]
        print(f"model calls per file: exactly {a.pages}: {per.count(a.pages)}, more: {sum(n > a.pages for n in per)}, "
              f"fewer: {sum(n < a.pages for n in per)}; {sum(per)} calls for {a.files * a.pages} pages")  # fmt: skip
    rows = job_rows(a.pg, ids)
    if rows:
        by: dict[str, int] = {}
        for r in rows:
            by[f"{r['job']} lapses={r['lapses']}"] = by.get(f"{r['job']} lapses={r['lapses']}", 0) + 1
        print("jobs (status, lapses: count):", json.dumps(by, sort_keys=True))
        workers: dict[str, int] = {}
        for r in rows:
            workers[r["owner"] or "-"] = workers.get(r["owner"] or "-", 0) + 1
        print("jobs by the worker that held them last:", json.dumps(workers, sort_keys=True))
    if killed:
        print(f"stopped process's readings taken over: {len(took_over)} of {len(killed)}")
    ok = all(s == "done" for s in statuses) and (not killed or len(took_over) == len(killed))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
