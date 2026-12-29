"""The check that a command of `opsai` calls the client (scripts/check_cli_calls.py), by failure mode: a command that
sends a request to a service address itself passes, whatever library or helper it uses and however the address is made;
and the check cries at what only looks like a call, so people learn to ignore it."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "sdk/python/src/ops_ai"
BASELINE = "sdk/python/cli-calls-baseline.txt"

DIRECT = {
    "a whole address": "import httpx\nhttpx.get('http://127.0.0.1:8700/v1/runs')\n",
    "an address in parts": "import httpx as h\ndef go(base, id):\n    return h.post(base + '/v1/runs/' + id)\n",
    "an address from a setting": "import os\nfrom httpx import Client\nClient().get(os.environ['OPS_BASE_URL'])\n",
    "a sender handed on": "import httpx\ndef go(send=httpx.request):\n    return send('GET', 'x')\n",
    "the library handed on": "import httpx\ngetattr(httpx, 'get')('x')\n",
    "a library loaded by name": "import importlib\nimportlib.import_module('httpx').get('x')\n",
    "the standard library": "def go(u):\n    import urllib.request\n    return urllib.request.urlopen(u)\n",
    "the client's transport": "def go(ops, op):\n    return ops._t.http.get(op)\n",
    "a client of its own": "class Mine(OpsAI):\n    def go(self, path):\n        return self._t.http.get(path)\n",
    "a transport of its own": "from .._transport import Transport\ndef go(c):\n    return Transport(c)\n",
    "a relative import of the module": "from .. import _transport\ndef go(c, op):\n    return _transport._url(c, op)\n",
    "a program named before": "import subprocess\ncmd = ['curl', '-s', 'x']\nsubprocess.run(cmd)\n",
    "another program": "import subprocess\nsubprocess.run(['curl', '-s', 'x'])\n",
}
NOT_A_CALL = '''"""Reads `GET /v1/runs` as `httpx.get("http://127.0.0.1:8700/v1/runs")` would."""
import argparse
import subprocess
import httpx
from ops_ai._transport import every_page

# httpx.get("http://127.0.0.1:8700/v1/runs")
HELP = "the address, such as https://ops.example/api/agents/v1/runs"


def go(ops, port):
    requests = []
    requests.append(f"http://localhost:{port}/runs")
    subprocess.run(["make", "-s", "health", "install curl first"])
    try:
        every_page(ops.raw.agents.runs_list)
        return ops.runs.get("r")
    except httpx.HTTPStatusError as err:
        if err.response.status_code == httpx.codes.NOT_FOUND:
            return httpx.URL(f"http://localhost:{port}").host
        return OpsAI(base_url=f"http://127.0.0.1:{port}")
'''


def run(root: Path) -> tuple[int, str]:
    script = ROOT / "scripts/check_cli_calls.py"
    done = subprocess.run(
        [sys.executable, str(script), "--root", str(root)], capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout + done.stderr


def test_a_command_that_calls_a_service_itself_fails_and_what_looks_like_one_does_not(tmp_path: Path) -> None:
    """On a copy of today's command line and its list, so the list is right for today's code too."""
    shutil.copytree(ROOT / PACKAGE, tmp_path / PACKAGE, ignore=shutil.ignore_patterns("_generated", "__pycache__"))
    shutil.copy(ROOT / BASELINE, tmp_path / BASELINE)
    planted, listed = tmp_path / PACKAGE / "_cli/planted.py", tmp_path / BASELINE
    today = listed.read_text()
    (tmp_path / "sdk/python/tests").mkdir()
    (tmp_path / "sdk/python/tests/test_cli.py").write_text(DIRECT["a whole address"])
    planted.write_text(NOT_A_CALL)
    assert run(tmp_path)[0] == 0, run(tmp_path)[1]

    for form, code in DIRECT.items():
        planted.write_text(code)
        status, out = run(tmp_path)
        assert status == 1 and f"{PACKAGE}/_cli/planted.py:" in out and "call a method of the client" in out, (
            form,
            out,
        )

    # The same in cli.py, whose relative imports start one folder higher.
    planted.write_text(NOT_A_CALL)
    top = tmp_path / PACKAGE / "cli.py"
    clean = top.read_text()
    top.write_text(clean + "\nfrom ._transport import Transport\nTransport(None)\n")
    status, out = run(tmp_path)
    assert status == 1 and f"{PACKAGE}/cli.py:" in out, out
    top.write_text(clean)

    planted.write_text(DIRECT["a whole address"])
    listed.write_text(f"{today}1 {PACKAGE}/_cli/planted.py\n")
    assert run(tmp_path)[0] == 0, "a listed call blocks"
    planted.write_text(DIRECT["a whole address"] + "httpx.get('y')\n")
    assert run(tmp_path)[0] == 1, "a second call hides behind the listed one"
    for gone in (lambda: planted.write_text(NOT_A_CALL), planted.unlink):
        gone()
        status, out = run(tmp_path)
        assert status == 1 and "delete its row" in out, out
