"""docs/usecases/lib/usecase_harness.py `proxy()`: the one public origin of a use case run, Caddy in docker. Its image
is fetched before the limit on the container's start, and it listens on this machine alone on Linux and on a Mac."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

import usecase_harness as harness

# A docker without the image, whose registry refuses the first pull; it writes down every call.
DOCKER = """#!/bin/sh
echo "$@" >> "$CALLS"
case "$1" in
  image) exit 1 ;;
  pull) [ "$(grep -c ^pull "$CALLS")" -gt 1 ] || { echo "500 Internal Server Error" >&2; exit 1; } ;;
  run) echo cid ;;
esac
"""


def test_the_image_is_pulled_with_retries_before_the_container_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name, text in {"docker": DOCKER, "sleep": "#!/bin/sh\n"}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    monkeypatch.setattr(harness, "_port_free", lambda _port: True)
    with harness.proxy():
        pass
    calls = [line.split()[0] for line in (tmp_path / "calls").read_text().splitlines()]
    assert calls == ["image", "pull", "pull", "ps", "run", "rm"]


@pytest.mark.parametrize(
    ("platform", "network", "bind"),
    [
        ("linux", "--network host -e OPS_PUBLIC_PORT=8890", ["\tdefault_bind 127.0.0.1"]),
        ("darwin", "-p 127.0.0.1:8890:8080 --add-host host.docker.internal:host-gateway", []),
    ],
)
def test_the_proxy_listens_on_this_machine_alone_and_routes_to_the_ports_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, network: str, bind: list[str]
) -> None:
    started: list[list[str]] = []

    def run(args: list[str]) -> subprocess.CompletedProcess[str]:
        started.append(args)
        return subprocess.CompletedProcess(args, 1, "", "stop here")

    areas = ("PLATFORM", "AGENTS", "TOOLS", "KB", "FILES", "DOCUMENTS", "MODELS", "CONSOLE")
    for port, area in enumerate(areas, 9001):
        monkeypatch.setattr(harness, f"{area}_PORT", port)
    monkeypatch.setattr(harness, "FILES_PORT", 0)
    monkeypatch.setattr(harness, "PROXY_PORT", 8890)
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(SystemExit, match="stop here"):
        next(harness._caddy(run, tmp_path))
    args = started[0]
    assert " ".join(args).startswith(f"{network} -v ")
    upstream = "127.0.0.1" if platform == "linux" else "host.docker.internal"
    # An area without a port of this run is sent to port 1, never to the Caddyfile's default, the usual stack's port.
    ports = [f"OPS_UPSTREAM_{area}={upstream}:{port}" for port, area in enumerate(areas, 9001)]
    ports[areas.index("FILES")] = f"OPS_UPSTREAM_FILES={upstream}:1"
    assert [arg for arg in args if arg.startswith("OPS_UPSTREAM_")] == ports
    caddyfile = Path(args[args.index("-v") + 1].split(":")[0]).read_text()
    assert [line for line in caddyfile.splitlines() if "default_bind" in line] == bind
