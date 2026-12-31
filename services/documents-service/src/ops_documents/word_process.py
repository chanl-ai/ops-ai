# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A Word or PowerPoint file drawn in a process of its own, with limits on time and memory. Drawing holds Python's
lock for as long as it takes, so a large document drawn inside the service would stop it answering anything, /health
included, and one that takes too much memory would end the service with it.

The service starts `python -m ops_documents.word_process`, sends it one line of JSON saying what to draw and then each
picture's bytes, and reads the file back. The child is given none of the service's environment but what Python needs.

The memory reading is tools-service's (`ops_service_kit.child_memory`). Its `watch` is not used: it blocks a thread,
pickles what it sends both ways and allows one second."""

from __future__ import annotations

import asyncio
import io
import json
import os
import resource
import signal
import sys
import traceback
from datetime import date
from typing import TypedDict

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK
from ops_documents import word
from ops_service_kit.child_memory import resident
from ops_service_kit.http import Json, JsonList
from ops_service_kit.settings import environment

_BAD_PICTURE = 3
_NO_MEMORY = 4
# What Python needs to start and write a temporary file. The database address and signing keys are not among them.
_KEPT_ENV = ("PATH", "PYTHONPATH", "PYTHONHOME", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "TMPDIR", "SYSTEMROOT")
_CHUNK = 64 * 1024
_WATCH_S = 0.05
_SAID = "drawing failed: "


class OverLimit(Exception):
    """Drawing needed more than its time or its memory."""


class _Work(TypedDict):
    """The line the child is sent: what to draw and its limits."""

    title: str
    version: int
    saved: str | None
    pieces: JsonList
    page: Json
    pictures: list[tuple[str, int]]
    fields: dict[str, str]
    labels: dict[str, str]
    theme: Json | None
    format: str
    seconds: float
    memory: int


def _head(drawn: word.Drawn, file_format: str, seconds: float, memory: int) -> bytes:
    said: _Work = {
        "title": drawn.title,
        "version": drawn.version,
        "saved": None if drawn.saved is None else drawn.saved.isoformat(),
        "pieces": p.PIECES.dump_python(list(drawn.pieces), mode="json", by_alias=True),
        "page": drawn.page.model_dump(mode="json", by_alias=True),
        "pictures": [(file_id, len(data)) for file_id, data in drawn.pictures.items()],
        "fields": dict(drawn.fields),
        "labels": dict(drawn.labels),
        "theme": None if drawn.theme is None else dict(drawn.theme),
        "format": file_format,
        "seconds": seconds,
        "memory": memory,
    }
    # `dumps` escapes line breaks, so the first one ends what is said.
    return json.dumps(said).encode() + b"\n"


async def _feed(stdin: asyncio.StreamWriter, drawn: word.Drawn, file_format: str, seconds: float, memory: int) -> None:
    """Sends the work a chunk at a time, so no second copy of a picture is held here."""
    try:
        stdin.write(_head(drawn, file_format, seconds, memory))
        for data in drawn.pictures.values():
            source = io.BytesIO(data)
            while chunk := source.read(_CHUNK):
                stdin.write(chunk)
                await stdin.drain()
        await stdin.drain()
        stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass  # The child ended first; how it ended says why.


async def draw(drawn: word.Drawn, *, seconds: float, memory: int, file_format: str = "docx") -> bytes:
    """The file of `drawn`, `docx` or `pptx`. The process is stopped past `seconds`, past `memory` bytes and when the
    caller is cancelled."""
    held = environment()
    env = {name: held[name] for name in _KEPT_ENV if name in held}
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", __name__, stdin=pipe, stdout=pipe, stderr=pipe, env=env
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    over = False

    async def watched() -> None:
        nonlocal over
        while process.returncode is None:
            # /proc is read at once: the threads are shared with file readings, which may hold them all. Elsewhere
            # the size comes from `ps`, which would hold up the service if waited for here.
            linux = sys.platform.startswith("linux")
            size = resident(process.pid) if linux else await asyncio.to_thread(resident, process.pid)
            if size > memory:
                over = True
                process.kill()
                return
            await asyncio.sleep(_WATCH_S)

    try:
        async with asyncio.timeout(seconds), asyncio.TaskGroup() as group:
            group.create_task(_feed(process.stdin, drawn, file_format, seconds, memory))
            made = group.create_task(process.stdout.read())
            said = group.create_task(process.stderr.read())
            watching = group.create_task(watched())
            await process.wait()
            watching.cancel()
    except TimeoutError as e:
        raise OverLimit from e
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    # SIGXCPU is the child's own limit on processor time. SIGKILL is the machine ending it for its memory.
    if over or process.returncode in (_NO_MEMORY, -signal.SIGXCPU, -signal.SIGKILL):
        raise OverLimit
    if process.returncode == _BAD_PICTURE:
        # The last line the child wrote is the picture's file id.
        raise word.BadPicture(said.result().decode(errors="replace").rsplit("\n", 1)[-1])
    if process.returncode != 0:
        raise RuntimeError(f"the drawing process ended with {process.returncode}{_why(said.result())}")
    return made.result()


def _why(errors: bytes) -> str:
    """The last error line that cannot hold a document's words: the child's own, or a failure to load."""
    safe = (_SAID, "ImportError: ", "ModuleNotFoundError: ", "SyntaxError: ")
    lines = [x for x in errors.decode(errors="replace").splitlines() if x.startswith(safe)]
    return f": {lines[-1][:200]}" if lines else ""


def _limit(seconds: float, memory: int) -> None:
    """Limits the child puts on itself, which hold when the service is killed and can no longer watch it."""
    cpu = int(seconds) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
    if sys.platform.startswith("linux"):
        # What it allocates: a little above the parent's limit on what it holds, so the parent's check fires first.
        data = memory + memory // 4
        resource.setrlimit(resource.RLIMIT_DATA, (data, data))


def main() -> None:
    try:
        _draw()
    except Exception as e:
        # The kind of error and where it was raised. Its message may quote the document.
        at = traceback.extract_tb(e.__traceback__)[-1]
        sys.exit(f"{_SAID}{type(e).__name__} at {os.path.basename(at.filename)}:{at.lineno}")


def _slides(drawn: word.Drawn) -> bytes:
    """The document as slides. What makes them is loaded here alone, so a Word file does not wait for it."""
    from ops_document_model.slides import slides_of  # noqa: PLC0415
    from ops_office import slides_file  # noqa: PLC0415

    look = DEFAULT_LOOK if drawn.theme is None else p.ThemeLook.model_validate(drawn.theme)
    slides = slides_of(drawn.title, drawn.pieces)
    try:
        return slides_file.build(
            slides_file.Deck(drawn.title, slides, look, drawn.fields, drawn.labels, drawn.pictures)
        )
    except slides_file.BadPicture as e:
        raise word.BadPicture(e.args[0]) from e


def _draw() -> None:
    given: _Work = json.loads(sys.stdin.buffer.readline())
    _limit(given["seconds"], given["memory"])
    try:
        drawn = word.Drawn(
            title=given["title"],
            version=given["version"],
            saved=None if given["saved"] is None else date.fromisoformat(given["saved"]),
            pieces=p.PIECES.validate_python(given["pieces"]),
            page=p.PageSettings.model_validate(given["page"]),
            pictures={file_id: sys.stdin.buffer.read(size) for file_id, size in given["pictures"]},
            fields=given["fields"],
            labels=given["labels"],
            theme=given["theme"],
        )
        made = _slides(drawn) if given["format"] == "pptx" else word.build(drawn)
    except word.BadPicture as e:
        sys.stderr.write(f"\n{e.args[0]}")
        sys.exit(_BAD_PICTURE)
    except MemoryError:
        sys.exit(_NO_MEMORY)
    sys.stdout.buffer.write(made)


if __name__ == "__main__":
    main()
