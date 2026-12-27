"""Loads documents-service's job queue through a running stack and reports whether every page was read once
(`make docs-load`): FILES picture-only PDFs of PAGES pages each are uploaded and their readings asked for, in turn of
each documents process named (two machines: DOCUMENTS=http://a:8760,http://b:8761), then the run waits until every
reading ends and prints the counts.

    uv run python services/documents-service/scripts/measure_job_load.py [--files 20] [--pages 3] [--as admin]
        [--documents URL,URL] [--fake URL] [--setup-as platform] [--kill PID --kill-owner WORKER] [--pg DSN]
        [--timeout 1800]

`--fake URL` first points the `extract` alias at that OpenAI-compatible model (the walk box's slow fake,
`slow_fake_model.py`; a host with no path gets `/v1`, which is where the models service calls a model) and turns page
pictures on, so each page is one model call that takes long enough to stop a process in the middle. A model provider,
an alias and a team's page-picture policy need settings.manage, which a team admin does not hold, so that step signs in
as `--setup-as` (the install's Owner) and sets the policy for the team `--as` reads in. The policy change ends every
session issued before it (401 permissions_changed), so `--as` signs in again after it. `--kill PID --kill-owner WORKER`
stops that documents process (its worker name is its heartbeat instance on /health/background) once it holds a reading
past its second page, and then reports which worker took each of its readings over, how long that took and the page
the reading resumed from.

What it prints, from the database (`--pg`, read only) and the readings API:
  readings by status        every reading done, none failed or left queued
  model calls per file      from models-service's call log: exactly PAGES each when no page was read twice; "not
                            counted" and a failing exit when the database cannot be read
  model cost                the spend of those calls, per page and in all, with the tokens (the same log)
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
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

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
# What those calls cost: the spend of the answered calls, as models-service priced them from the alias's rates.
COST = (
    "select coalesce(sum(cost),0), coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), count(*) "
    "from model_call_log where run_id = any({values}) and attempt_of is null and outcome = 'ok'"
)


def sql(dsn: str, template: str, values: list[str]) -> list[list[str]] | None:
    """Rows of one of the read-only queries above over `values` (ids this run made, quoted), through psql. None when
    psql or the database cannot be reached, which is not the same answer as no rows."""
    query = template.format(values=arr(values))  # fixed templates; the values are this run's ids, quoted
    try:
        out = subprocess.run(["psql", dsn, "-At", "-F", "|", "-c", query], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return unread("psql is not installed here")
    if out.returncode:
        return unread(out.stderr.strip()[:200])
    return [line.split("|") for line in out.stdout.splitlines() if line]


UNREAD: set[str] = set()


def unread(why: str) -> None:
    """Says once per reason that the database was not read; the kill run asks it every poll."""
    if why not in UNREAD:
        UNREAD.add(why)
        print(f"  (database not read: {why})")


def arr(values: list[str]) -> str:
    return "array[" + ",".join("'" + v.replace("'", "''") + "'" for v in values) + "]"


def fake_url(url: str) -> str:
    """Where models-service calls an OpenAI-compatible model: the host's /v1. A host given with no path gets it, since
    every page call to a provider at the bare host is a provider_bad_request while the readings still end done."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SystemExit(f"docs-load: --fake needs a full URL such as http://127.0.0.1:8747/v1, not {url!r}")
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path or "/v1", "", ""))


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


def spend_line(rows: list[list[str]] | None, pages: int) -> str:
    """What the run's answered model calls cost, from models-service's call log: the total, per page asked for, and the
    tokens. A run whose pages were read twice shows it here as well as in the call counts."""
    if not rows or len(rows[0]) != 4:
        return "model cost: not counted, the call log could not be read"
    cost, tokens_in, tokens_out, calls = Decimal(rows[0][0]), rows[0][1], rows[0][2], rows[0][3]
    per_page = cost / pages if pages else Decimal(0)
    return (
        f"model cost: {cost:.4f} for {calls} answered call(s), {per_page:.5f} per page; "
        f"{tokens_in} tokens in, {tokens_out} out"
    )


def job_rows(dsn: str, files: list[str]) -> list[dict[str, str]] | None:
    keys = ("file", "owner", "job", "reading", "done", "lapses", "attempts")
    rows = sql(dsn, READINGS, files)
    return None if rows is None else [dict(zip(keys, r, strict=True)) for r in rows]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--files", type=int, default=20)
    p.add_argument("--pages", type=int, default=3)
    p.add_argument("--as", dest="role", default="admin")
    p.add_argument("--documents", default="", help="documents processes to ask in turn, comma-separated")
    p.add_argument("--fake", default="", help="point the extract alias at this OpenAI-compatible URL first")
    p.add_argument("--setup-as", dest="setup_role", default="platform", help="the account that sets --fake up")
    p.add_argument("--kill", type=int, default=0, help="pid of a documents process to stop mid-reading")
    p.add_argument("--kill-owner", default="", help="that process's worker name")
    p.add_argument("--pg", default=os.environ.get("OPS_LOAD_PG", "postgresql://ops:ops@127.0.0.1:5432/ops_runtime"))
    p.add_argument("--threads", type=int, default=6)
    p.add_argument("--timeout", type=float, default=1800)
    a = p.parse_args(argv)
    UNREAD.clear()

    loan = _module(HERE / "measure_loan_packet.py", "measure_loan_packet")
    api = _module(ROOT / "scripts" / "api_as.py", "api_as")
    urls = api.addresses("local")
    fake = fake_url(a.fake) if a.fake else ""
    session = api.token("local", a.role, urls)
    if fake:
        # A provider, an alias and a team's policy need settings.manage, which a team admin lacks, so another account
        # sets them, acting in the team the readings are made in. Neither session is kept from before: the setup's
        # last run, and every session the policy change ends (401 permissions_changed), are older than this change.
        setup = api.token("local", a.setup_role, urls, fresh=True)
        team = str(session.get("team") or "")
        set_up = {"Authorization": f"Bearer {setup['token']}", "X-Team-Id": team}
        point_at_fake(urls, set_up, fake, loan._data)  # pyright: ignore[reportPrivateUsage]
        session = api.token("local", a.role, urls, fresh=True)
    headers = {"Authorization": f"Bearer {session['token']}", "X-Team-Id": str(session.get("team") or "")}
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
    stopped = False
    killed_at = 0.0
    resume_from: dict[str, int] = {}
    took_over: dict[str, str] = {}
    statuses: list[str | None] = []
    with httpx.Client(base_url=documents[-1], headers=headers, timeout=30) as http:
        while time.time() - started < a.timeout:
            if a.kill and not stopped:
                held = [r for r in job_rows(a.pg, ids) or [] if r["owner"] == a.kill_owner and int(r["done"]) >= 2]
                held = [r for r in held if r["job"] == "claimed" and int(r["done"]) < a.pages]
                if held:
                    os.kill(a.kill, signal.SIGKILL)
                    stopped = True
                    killed = {r["file"] for r in held}
                    killed_at = time.time()
                    after = job_rows(a.pg, ids) or held
                    # The read above is older than the signal, and a reading on its last page can end in between. A
                    # reading done by then was not held when the process stopped, so no worker owes it a takeover.
                    ended = {r["file"] for r in after if r["file"] in killed and r["job"] == "done"}
                    killed -= ended
                    # The pages a stopped process had read are the ones its readings start after: a page it finished
                    # between the read above and the signal counts, a page the next worker reads does not.
                    pages_read = {r["file"]: int(r["done"]) for r in after}
                    resume_from = {f: pages_read[f] + 1 for f in killed if f in pages_read}
                    ended_note = f"; {len(ended)} more ended before the signal landed" if ended else ""
                    print(
                        f"stopped pid {a.kill} ({a.kill_owner}) holding {len(killed)} reading(s) mid-file{ended_note}"
                    )
            if killed:
                for r in job_rows(a.pg, ids) or []:
                    if r["file"] in killed and r["file"] not in took_over and r["owner"] not in ("", a.kill_owner):
                        took_over[r["file"]] = r["owner"]
                        page = f", resumed from page {resume_from[r['file']]}" if r["file"] in resume_from else ""
                        print(f"  taken over by {r['owner']} after {time.time() - killed_at:.0f} s{page}")
            # A 300-file run outlasts a session, and a poll with an expired one answers 401 for every reading, so no
            # reading is ever seen to end. api_as returns the cached session while it lasts and signs in again after.
            http.headers["Authorization"] = f"Bearer {api.token('local', a.role, urls)['token']}"
            states = [http.get(f"/v1/documents/readings/{f}", params={"pictureSensitivity": SENSITIVITY}) for f in ids]
            statuses = [s.json().get("data", {}).get("status") if s.status_code == 200 else "missing" for s in states]
            if all(s in DONE for s in statuses):
                break
            time.sleep(3)
    print(f"all readings ended after {time.time() - started:.0f} s" if all(s in DONE for s in statuses)
          else f"docs-load: readings still open after {a.timeout:.0f} s")  # fmt: skip
    print("readings by status:", {s: statuses.count(s) for s in sorted(set(map(str, statuses)))})

    # A database that cannot be read is not a run that made no calls: the line says so and the run fails, where it used
    # to go missing and leave the readings' status alone to pass the run.
    run_rows = sql(a.pg, RUNS, ids)
    call_rows = sql(a.pg, CALLS, [r[0] for r in run_rows]) if run_rows is not None else None
    # Each file is read once, one model call per page: a file with more calls read a page twice (the takeover this run
    # exists to catch), and one with fewer, or with no reading run at all, was not read through the model.
    exact = False
    if run_rows is None or call_rows is None:
        print("model calls per file: not counted, the database could not be read (--pg, and psql on this machine)")
    else:
        calls = {r[0]: int(r[1]) for r in call_rows}
        per = [(r[0], calls.get(r[0], 0)) for r in run_rows]
        unrun = max(a.files - len(run_rows), 0)
        counts = [n for _, n in per] + [0] * unrun
        off = [f"{run} ({n})" for run, n in per if n != a.pages]
        if unrun:
            off.append(f"{unrun} file(s) with no reading run")
        exact = not off and len(run_rows) == a.files
        named = f"; off: {', '.join(off)}" if off else ""
        print(f"model calls per file: exactly {a.pages}: {counts.count(a.pages)}, "
              f"more: {sum(n > a.pages for n in counts)}, fewer: {sum(n < a.pages for n in counts)}; "
              f"{sum(counts)} calls for {a.files * a.pages} pages{named}")  # fmt: skip
        print(spend_line(sql(a.pg, COST, [r[0] for r in run_rows]), a.files * a.pages))
    rows = job_rows(a.pg, ids)
    if rows is None:
        print("jobs: not read, the database could not be read")
    elif rows:
        by: dict[str, int] = {}
        for r in rows:
            by[f"{r['job']} lapses={r['lapses']}"] = by.get(f"{r['job']} lapses={r['lapses']}", 0) + 1
        print("jobs (status, lapses: count):", json.dumps(by, sort_keys=True))
        workers: dict[str, int] = {}
        for r in rows:
            workers[r["owner"] or "-"] = workers.get(r["owner"] or "-", 0) + 1
        print("jobs by the worker that held them last:", json.dumps(workers, sort_keys=True))
    never_stopped = bool(a.kill) and not stopped
    nothing_taken_over = stopped and not killed
    if killed:
        print(f"stopped process's readings taken over: {len(took_over)} of {len(killed)}")
    elif never_stopped:
        print(
            f"docs-load: pid {a.kill} was never stopped: no reading of {a.kill_owner!r} was held past its second page"
        )
    elif nothing_taken_over:
        print(f"docs-load: pid {a.kill} was stopped after every reading it held had ended: no takeover was exercised")
    # `exact` holds only when the database was read and every file had one model call per page.
    ok = all(s == "done" for s in statuses) and exact and not never_stopped and not nothing_taken_over
    ok = ok and len(took_over) == len(killed)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
