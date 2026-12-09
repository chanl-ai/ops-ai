"""Runs one generator job for the lab's Generate page.

The form is reachable from the internet behind one shared password, so every job is checked before it runs:
input of at most 64 KB, only one job at a time, 60 seconds of wall time for the whole job, file references confined
to a copy of the sample files inside the job folder, and a child environment that holds no secrets. The generators
fill templates with their own path lookups (no eval, no Jinja), so input text cannot run code.
"""

from __future__ import annotations

import json
import os
import re
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

LAB = Path(__file__).resolve().parent.parent
GEN = LAB / "generators"
FONTS = GEN / "fonts" / "blocks-container"
MAX_INPUT = 64 * 1024
TIME_LIMIT_S = 60.0
BRANDS = ("forest", "harbor")
KEEP_JOBS_S = 1800
DOWNLOADS = (".pptx", ".docx", ".xlsx", ".pdf", ".html")

SAMPLES = {
    "proposal": GEN / "proposal-spec" / "proposal.yaml",
    "deck": GEN / "deck-blocks" / "deck-sample.json",
    "loan": GEN / "doc-generation" / "loan.json",
}
TITLES = {
    "proposal": "Proposal spec to deck, letter and workbook",
    "deck": "Deck JSON to PowerPoint",
    "loan": "Loan data to Word",
}

_lock = threading.Lock()


class Refused(Exception):
    """The input cannot run; `status` is the HTTP status the page answers with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Result:
    job_id: str
    ok: bool
    files: list[str] = field(default_factory=list[str])
    log: str = ""


def plain_error(log: str) -> str:
    """One sentence for the page: the generator's own message without a traceback or a server path."""
    if "ModuleNotFoundError" in log or "command not found" in log or "No such file or directory: 'soffice'" in log:
        return "This server is missing a tool the generator needs, so nothing was made."
    if "ran over" in log:
        return f"The job ran over {TIME_LIMIT_S} seconds and was stopped. Try a smaller input."
    lines = [ln.strip() for ln in log.splitlines() if ln.strip() and not ln.startswith(("Traceback", "  File", "    "))]
    msg = next((ln for ln in reversed(lines) if re.search(r"(Error|error|invalid|must|expected)", ln)), "")
    msg = re.sub(r"^[A-Za-z_.]*(Error|Exception):\s*", "", msg)
    msg = re.sub(r"(/[\w.@+-]+)+/([\w.@+-]+)", r"\2", msg)
    return f"The generator stopped: {msg}" if msg else "The generator stopped. Check the input and try again."


def work_root() -> Path:
    root = Path(os.environ.get("OPS_RISK_LAB_WORK", "/tmp/risk-lab"))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def job_dir(job_id: str) -> Path | None:
    """The folder of a job that still exists. It is picked from the work folder's own listing, so the id is only ever
    compared, never joined into a path."""
    if not re.fullmatch(r"[0-9a-f]{16}", job_id):
        return None
    return next((d for d in work_root().iterdir() if d.name == job_id and d.is_dir()), None)


def _say(detail: str) -> None:
    # Library and parser text goes to the server log; the page gets a fixed sentence.
    sys.stderr.write(f"risk-lab refused: {detail}\n")


def _sweep(root: Path) -> None:
    cutoff = time.time() - KEEP_JOBS_S
    for d in root.iterdir():
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def _inside(base: Path, rel: str) -> bool:
    if not rel or rel.startswith(("/", "~")) or "\\" in rel:
        return False
    p = (base / rel).resolve()
    return p.is_relative_to(base.resolve()) and p.is_file()


def _prepare_proposal(text: str, job: Path, brand: str) -> list[list[str]]:
    try:
        spec = yaml.safe_load(text)
    except yaml.YAMLError as e:
        _say(f"yaml: {e}")
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        raise Refused(400, f"the spec is not valid YAML{where}") from None
    if not isinstance(spec, dict):
        raise Refused(400, "the spec must be a mapping with spec, brand, data, outputs and blocks")
    if spec.get("brand", brand) not in BRANDS:
        raise Refused(400, f"brand must be one of {', '.join(BRANDS)}")
    shutil.copytree(GEN / "proposal-spec" / "data", job / "data")
    data = spec.get("data")
    if isinstance(data, dict):
        for key, rel in data.items():
            if not isinstance(rel, str) or not rel.startswith("data/") or not _inside(job / "data", rel[5:]):
                names = ", ".join(sorted(p.name for p in (job / "data").iterdir()))
                raise Refused(400, f"data.{key} must name a sample file in data/ ({names})")
    (job / "spec.yaml").write_text(text)
    py = [sys.executable, "-B", str(GEN / "proposal-spec" / "proposal.py")]
    return [
        [*py, "export", str(job / "spec.yaml"), "--brand", brand, "--out", str(job / "out"), "--fonts-dir", str(FONTS)]
    ]


def _check_deck_refs(node: object, job: Path) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "image" and not (isinstance(v, str) and _inside(job, v)):
                raise Refused(400, "an image must name a picture in the sample folder (assets/...)")
            if k == "icon" and not (isinstance(v, str) and re.fullmatch(r"[a-z0-9-]{1,40}", v)):
                raise Refused(400, f"icon {v!r} must be a lucide icon name like file-text")
            _check_deck_refs(v, job)
    elif isinstance(node, list):
        for v in node:
            _check_deck_refs(v, job)


def _prepare_deck(text: str, job: Path, brand: str) -> list[list[str]]:
    try:
        deck = json.loads(text)
    except json.JSONDecodeError as e:
        _say(f"deck json: {e}")
        raise Refused(400, f"the deck is not valid JSON (line {e.lineno}, column {e.colno})") from None
    # The sample names its pictures as assets/<name>.png, the same folder build_deck.py ships them in.
    pictures = job / "assets"
    pictures.mkdir()
    for p in (GEN / "deck-blocks" / "assets").glob("*.png"):
        shutil.copy(p, pictures / p.name)
    _check_deck_refs(deck, job)
    (job / "deck.json").write_text(text)
    out = job / "out" / f"deck-{brand}.pptx"
    return [
        [
            sys.executable,
            "-B",
            str(GEN / "deck-blocks" / "build_deck.py"),
            str(job / "deck.json"),
            "--brand",
            str(GEN / "deck-blocks" / f"brand-{brand}.json"),
            "--out",
            str(out),
            "--fonts-dir",
            str(FONTS),
        ]
    ]


def _prepare_loan(text: str, job: Path, _brand: str) -> list[list[str]]:
    try:
        json.loads(text)
    except json.JSONDecodeError as e:
        _say(f"loan json: {e}")
        raise Refused(400, f"the loan data is not valid JSON (line {e.lineno}, column {e.colno})") from None
    (job / "loan.json").write_text(text)
    return [
        [
            sys.executable,
            "-B",
            str(GEN / "doc-generation" / "generate_loan_agreement.py"),
            str(job / "loan.json"),
            "--out",
            str(job / "out"),
            "--pdf",
        ]
    ]


PREPARE = {"proposal": _prepare_proposal, "deck": _prepare_deck, "loan": _prepare_loan}


def _node_dir() -> list[str]:
    # The proposal export runs node; a host may keep it outside the fixed PATH below (Homebrew, nvm).
    node = shutil.which("node")
    return [str(Path(node).parent)] if node else []


def _child_env(job: Path) -> dict[str, str]:
    """Only what the generators read: no keys, no database logins, nothing from the host's environment."""
    env = {
        "PATH": os.pathsep.join([*_node_dir(), "/usr/local/bin", "/usr/bin", "/bin"]),
        "HOME": str(job),
        "TMPDIR": str(job),
        "LANG": "C.UTF-8",
        "DECK_FONTS_DIR": str(FONTS),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if os.environ.get("CHROMIUM_PATH"):
        env["CHROMIUM_PATH"] = os.environ["CHROMIUM_PATH"]
    return env


def _limits() -> None:
    # Address-space limits break Chromium and LibreOffice, which reserve large ranges; CPU time and file size bound a
    # runaway job, and the wall-clock kill in run() (the whole process group) bounds the rest. No process-count limit is
    # set: RLIMIT_NPROC counts every process of the user, so it would also count the services on the same machine.
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 * 1024, 200 * 1024 * 1024))


def run(kind: str, text: str, brand: str = "forest", time_limit_s: float = TIME_LIMIT_S) -> Result:
    if kind not in PREPARE:
        raise Refused(400, f"unknown generator {kind!r}")
    if brand not in BRANDS:
        raise Refused(400, f"brand must be one of {', '.join(BRANDS)}")
    if len(text.encode()) > MAX_INPUT:
        raise Refused(413, f"input is over {MAX_INPUT // 1024} KB")
    if not _lock.acquire(blocking=False):
        raise Refused(429, "another job is running; try again when it finishes")
    try:
        root = work_root()
        _sweep(root)
        job_id = secrets.token_hex(8)
        job = root / job_id
        job.mkdir(mode=0o700)
        (job / "out").mkdir()
        commands = PREPARE[kind](text, job, brand)
        deadline = time.monotonic() + time_limit_s
        log: list[str] = []
        for cmd in commands:
            proc = subprocess.Popen(
                cmd,
                cwd=job,
                env=_child_env(job),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                preexec_fn=_limits,  # noqa: PLW1509  sets limits only; the lab starts one job at a time
            )
            try:
                out, _ = proc.communicate(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                return Result(
                    job_id, False, log="\n".join([*log, f"stopped: the job ran over {time_limit_s:.0f} seconds"])
                )
            log.append(out.decode(errors="replace")[-4000:])
            if proc.returncode != 0:
                return Result(job_id, False, log="\n".join(log))
        files = sorted(str(p.relative_to(job / "out")) for p in (job / "out").rglob("*") if p.suffix in DOWNLOADS)
        return Result(job_id, bool(files), files, "\n".join(log))
    finally:
        _lock.release()
