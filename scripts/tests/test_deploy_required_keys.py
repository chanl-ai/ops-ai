"""Every key a service refuses to start without (`keys` on the `SERVICE` its entry module declares) reaches that
service's process on Fly (deploy/fly/processes.toml). The account key store made models-service require secrets_key;
Fly never passed it, and staging's models process restarted in a loop until a deploy found it. The converter's process
is held to the same file: it starts before documents, on a port of its own, at the address documents calls."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ops_mono.__main__ import MODULES

ROOT = Path(__file__).resolve().parents[2]


def required() -> dict[str, set[str]]:
    """Per process, the keys its service declares to the shared start (`SERVICE.keys`), which refuses to start it
    outside dev while one still holds its public default."""
    out: dict[str, set[str]] = {}
    for process, module in MODULES.items():
        keys = importlib.import_module(module).SERVICE.keys
        if keys:
            out[process] = {f"OPS_{key.upper()}" for key in keys}
    return out


def process_env(path: Path) -> dict[str, set[str]]:
    processes = tomllib.loads(path.read_text()).get("process", {})
    return {name: set((spec.get("env") or {}).keys()) for name, spec in processes.items()}


def missing(path: Path) -> list[str]:
    env = process_env(path)
    return [
        f"{svc}: {key}" for svc, keys in required().items() if svc in env for key in sorted(keys) if key not in env[svc]
    ]


def test_every_required_key_reaches_its_fly_process() -> None:
    assert len(required()) >= 6, f"too few services declare a key; the scan is looking in the wrong place: {required()}"
    assert missing(ROOT / "deploy/fly/processes.toml") == []


def staging_processes() -> dict[str, Any]:
    return tomllib.loads((ROOT / "deploy/fly/processes.toml").read_text()).get("process", {})


def ports_held(spec: dict[str, Any]) -> set[int | None]:
    """The ports a process listens on, as far as the file says: its gate URLs and any *_PORT setting."""
    urls = [spec.get(key) for key in ("ready", "check") if spec.get(key)]
    held = {urlparse(url).port for url in urls}
    held |= {int(v) for k, v in (spec.get("env") or {}).items() if k.endswith("PORT") and str(v).isdigit()}
    return held


def test_the_converter_starts_before_documents_on_a_port_no_other_process_holds() -> None:
    """Fails when the converter is missing or listed after documents (documents' first reading finds nothing to call),
    has no ready gate on /health, runs a script that is not in the image, or listens on a port another process holds
    (the code runner's 8770: the second bind fails, and the runner answers the converter's gate for it)."""
    processes = staging_processes()
    converter = processes.get("converter")
    assert converter, "processes.toml has no [process.converter]"
    names = list(processes)
    assert names.index("converter") < names.index("documents"), "the converter is listed after documents"
    script = Path(converter["command"][1])
    assert converter["command"][0] == "/app/.venv/bin/python" and (ROOT / script.relative_to("/app")).is_file(), (
        f"the converter's command {converter['command']} does not run a script in the image"
    )
    ready = urlparse(converter.get("ready", ""))
    assert ready.path == "/health", f"the converter's ready gate is {converter.get('ready')!r}, not a /health URL"
    port = int((converter.get("env") or {}).get("OPS_CONVERTER_PORT", 8770))  # server.py's default
    assert ready.port == port, f"the gate waits on port {ready.port}, the converter listens on {port}"
    clash = sorted(n for n, spec in processes.items() if n != "converter" and port in ports_held(spec))
    assert not clash, f"port {port} is also held by: {', '.join(clash)}"


def test_documents_calls_the_address_the_converter_answers_on() -> None:
    """Fails when documents has no OPS_DOCUMENTS_CONVERTER_URL (Word files and decks stay text-only, with no error) or
    the URL names another host or port than the converter's ready URL."""
    processes = staging_processes()
    ready = urlparse((processes.get("converter") or {}).get("ready", ""))
    assert ready.port, "processes.toml has no [process.converter] with a ready URL"
    url = ((processes.get("documents") or {}).get("env") or {}).get("OPS_DOCUMENTS_CONVERTER_URL")
    assert url, "documents has no OPS_DOCUMENTS_CONVERTER_URL in its env"
    called = urlparse(url)
    assert (called.hostname, called.port) == (ready.hostname, ready.port), (
        f"documents calls {url}, the converter answers on {ready.geturl()}"
    )
