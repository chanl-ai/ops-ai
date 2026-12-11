"""models-service's fake OpenAI with each chat call delayed and logged, for `make docs-load` on the walk box: a page
picture's call takes long enough that a documents process can be stopped in the middle of a reading.

    make docs-load-fake DELAY=2      (SLOWFAKE_LOG, default .logs/slow-fake.jsonl)

Each POST .../chat/completions is written as one JSON line to $SLOWFAKE_LOG (arrival time, the page number the prompt
names, a short hash of the picture it carries), then waits $SLOWFAKE_DELAY seconds, or the number in
$SLOWFAKE_DELAY_FILE (read per call, so it can change while it runs). Replies follow the script.json in the folder
$SLOWFAKE_RULES, or the fake's defaults."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services" / "models-service" / "scripts"))

import uvicorn  # noqa: E402

# models-service's fake, loaded from its scripts folder (not a package of this service).
fake: Any = importlib.import_module("fake_openai.app")

LOG = Path(os.environ.get("SLOWFAKE_LOG", ".logs/slow-fake.jsonl"))
PORT = int(os.environ.get("SLOWFAKE_PORT", "8747"))


def delay() -> float:
    path = os.environ.get("SLOWFAKE_DELAY_FILE")
    try:
        return float(Path(path).read_text().strip()) if path else float(os.environ.get("SLOWFAKE_DELAY", "2"))
    except (OSError, ValueError):
        return 0.0


def _get(value: object, key: str) -> Any:
    return cast(dict[str, Any], value).get(key) if isinstance(value, dict) else None


def _list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def facts(body: bytes) -> dict[str, Any]:
    try:
        sent: object = json.loads(body)
    except ValueError:
        return {"page": None, "img": None}
    page: int | None = None
    pictures: list[str] = []
    for m in _list(_get(sent, "messages")):
        content = _get(m, "content")
        for p in _list(content) or [{"type": "text", "text": content}]:
            if _get(p, "type") == "text" and (found := re.search(r"Page (\d+) of the document", str(_get(p, "text")))):
                page = int(found.group(1))
            if _get(p, "type") == "image_url":
                pictures.append(json.dumps(_get(p, "image_url")))
    img = hashlib.sha1("".join(pictures).encode()).hexdigest()[:16] if pictures else None
    return {"page": page, "img": img}


def log_call(body: bytes) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as out:
        out.write(json.dumps({"t": round(time.time(), 3), **facts(body)}) + "\n")


class Tap:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or not scope["path"].endswith("/chat/completions"):
            return await self.app(scope, receive, send)
        chunks: list[bytes] = []
        more = True
        while more:
            msg = await receive()
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
        body = b"".join(chunks)
        await asyncio.to_thread(log_call, body)
        await asyncio.sleep(delay())
        sent = False

        async def again() -> Any:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, again, send)


if __name__ == "__main__":
    # A folder with a script.json of rules; one without answers with the fake's defaults.
    app = Tap(fake.create_app(fake.load_script(Path(os.environ.get("SLOWFAKE_RULES", ".logs/slow-fake")))))
    print(f"slow fake model on {PORT}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
