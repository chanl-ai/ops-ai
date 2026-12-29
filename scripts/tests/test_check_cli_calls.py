"""The check that a command of `opsai` calls the client (scripts/check_cli_calls.py), by failure mode: a command that
sends a request to a service address itself passes, whatever library or helper it uses and however the address is made;
and the check cries at what only looks like a call, so people learn to ignore it."""

from __future__ import annotations

import os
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
    "a library loaded by the language": "__import__('httpx').get('x')\n",
    "the standard library": "def go(u):\n    import urllib.request\n    return urllib.request.urlopen(u)\n",
    "the client's transport": "def go(ops, op):\n    return ops._t.http.get(op)\n",
    "a client of its own": "class Mine(OpsAI):\n    def go(self, path):\n        return self._t.http.get(path)\n",
    "a library through the transport": "from .._transport import httpx\nhttpx.get('x')\n",
    "a library through another command": "from .workflows import httpx as h\nh.Client()\n",
    "a library as a part of a module": "from .. import _transport as t\nt.httpx.get('x')\n",
    "a library as a part of the package": "import ops_ai._transport\nops_ai._transport.httpx.get('x')\n",
    "every name of a library through another module": "from .._transport.httpx import *\n",
    "a transport of its own": "from .._transport import Transport\ndef go(c):\n    return Transport(c)\n",
    "a relative import of the module": "from .. import _transport\ndef go(c, op):\n    return _transport._url(c, op)\n",
    "a transport through the client's module": "from ops_ai._client import Transport\nTransport(None)\n",
    "a transport as a part of the client's module": (
        "from .. import _client\ndef go(c):\n    return _client.Transport(c)\n"
    ),
    "a waiting transport under another name": "from .._client import AsyncTransport as T\nT(None)\n",
    "a program named before": "import subprocess\ncmd = ['curl', '-s', 'x']\nsubprocess.run(cmd)\n",
    "another program": "import subprocess\nsubprocess.run(['curl', '-s', 'x'])\n",
    "a program by its path": "import subprocess\nsubprocess.run(['/usr/bin/wget', 'x'])\n",
    "a program after another word": "import subprocess\nsubprocess.run(['sudo', 'curl', 'x'])\n",
    "a program from a constant": "import subprocess\nPROGRAM = 'curl'\nsubprocess.run([PROGRAM, 'x'])\n",
    "a program added to": "import subprocess\ncmd = ['curl']\ncmd.append('x')\nsubprocess.run(cmd)\n",
    "a program run without subprocess": "import os\nos.execvp('curl', ['-s', 'x'])\n",
    "a program another module starts": "CURL = 'curl'\n",
    "a program another module starts too": "CURL = 'curl'\ndef go(f):\n    return f == CURL\n",
    "a program in a table": "import subprocess\nfor p in {'curl': 1}:\n    subprocess.run([p, 'x'])\n",
    "a program handed on by name": "from .common import start\nstart(default='curl')\n",
    "a shell line": "import os\nos.system('cd /tmp; curl -s x')\n",
    "a shell line with many programs before": f"import os\nos.system('{'|x' * 100_000}; curl -s x')\n",
    "a shell line read from": "import os\nos.popen('curl -s x')\n",
    "a shell line waited for": "import asyncio\nasyncio.create_subprocess_shell('curl -s x')\n",
    "a shell line in a list": "import subprocess\nsubprocess.run(['sh', '-c', 'curl -s x'])\n",
    "a plain connection": "import asyncio\nasync def go():\n    return await asyncio.open_connection('h', 1)\n",
    "every name of a library": "from httpx import *\nget('x')\n",
    "every name of the transport": "from .._transport import *\n",
    "every name of a library, then of another module": "from httpx import *\nfrom json import *\nget('x')\n",
    "httpcore": "import httpcore\nhttpcore.request('GET', 'x')\n",
    "requests": "import requests\nrequests.get('x')\n",
    "aiohttp": "import aiohttp\naiohttp.ClientSession()\n",
    "urllib3": "import urllib3\nurllib3.PoolManager()\n",
    "http.client": "import http.client\nhttp.client.HTTPSConnection('h')\n",
    "socket": "import socket\nsocket.create_connection(('h', 1))\n",
    "a client made for a typed name": "import httpx\ndef go(c: httpx.Client = httpx.Client()):\n    return c\n",
    "a call inside a type": "import httpx\nx: Annotated[object, httpx.get('x')] = None\n",
    "a subclass of a client": "import httpx\nclass Mine(httpx.Client):\n    pass\n",
    "a client beside its type": "import httpx\ndef go(c):\n    return isinstance(httpx.get('x'), httpx.Response)\n",
    "a client given a type": "import httpx\nfrom typing import cast\ncast(object, httpx.Client)('x')\n",
    "a sender in a cast of the file's own": (
        "import httpx\ndef cast(f, send):\n    return send(f)\ndef go(f):\n    return cast(httpx.get, f)\n"
    ),
    "a sender in a cast made over the imported one": (
        "import httpx\nfrom typing import cast\ndef go(f):\n"
        "    def cast(send, f):\n        return send(f)\n    return cast(httpx.get, f)\n"
    ),
    "a sender in another module's cast": "import httpx\nfrom .common import cast\ncast(httpx.get, 'x')\n",
    "a sender in an isinstance of the file's own": (
        "import httpx\ndef isinstance(f, send):\n    return send(f)\nisinstance('x', httpx.get)\n"
    ),
    "a library with a long name loaded by name": (
        f"import importlib\nimportlib.import_module('ops_ai.{'httpx.' * 40_000}\\n\\n')\n"
    ),
    "a sender in a method called issubclass": "import httpx\ndef go(o):\n    return o.issubclass('x', httpx.get)\n",
    "a program as another setting": "def go(p):\n    p.add_argument('--with', type='curl')\n",
    "a transport handed in and kept": "class Mine:\n    def __init__(self, t):\n        self._t = t\n",
    "a transport handed in or none": "class Mine:\n    def __init__(self, t=None):\n        self._t = t or None\n",
    "a transport out of a pair": (
        "class Mine:\n    _t = None\n    def __init__(self, pair):\n        self._t, self.n = pair\n"
    ),
    "a transport kept on the class": (
        "class Mine:\n    _t = SHARED\n    def go(self):\n        old = self._t\n"
        "        self._t = 1\n        return old\n"
    ),
    "a transport set by its name": (
        "class Mine:\n    _t = None\n    def __init__(self, t):\n        setattr(self, '_t', t)\n"
        "    def go(self):\n        return self._t\n"
    ),
    "a transport around a class that sets its own": (
        "class Mine(OpsAI):\n    def go(self):\n        return self._t\n"
        "    class Timer:\n        def __init__(self):\n            self._t = 1\n"
    ),
    "a transport used in a class that also sets it": (
        "class Mine(OpsAI):\n    def go(self):\n        self._t = 1\n        return self._t.http.get('x')\n"
    ),
    "a transport beside a class that sets its own": (
        "class Timer:\n    def __init__(self):\n        self._t = 1\n"
        "class Mine(OpsAI):\n    def go(self):\n        return self._t\n"
    ),
}
DIRECT |= {
    f"{library}.{name}": f"import {library}\n{library}.{name}('x')\n"
    for library, names in {
        "httpx": "put patch delete head options stream Request AsyncClient HTTPTransport",
        "urllib.request": "urlretrieve build_opener install_opener OpenerDirector",
        "requests": "Session",
        "urllib3": "HTTPConnectionPool ProxyManager connection_from_url",
        "socket": "socket",
    }.items()
    for name in names.split()
}
DIRECT |= {
    f"the client's {name}": f"from .._transport import {name}\n{name}\n"
    for name in ("AsyncTransport", "Operation", "PREFIX")
}
NOT_A_CALL = '''"""Reads `GET /v1/runs` as `httpx.get("http://127.0.0.1:8700/v1/runs")` would."""
import argparse
import subprocess
import time
import httpx
from json import *
import typing
from typing import Literal, cast
from ops_ai._client import AsyncTransport
from ops_ai._transport import Transport, every_page

# httpx.get("http://127.0.0.1:8700/v1/runs")
HELP = "the address, such as https://ops.example/api/agents/v1/runs"


class Timer:
    """`_t` is this class's own number, not the client's transport."""

    _t: float = 0

    def __init__(self):
        self._t = time.monotonic()

    def next(self):
        self._t += 1
        return self._t + 1


def typed(a: httpx.Client, b: httpx.Client | None, t: "Transport", u: Transport, f: Literal["curl"]) -> httpx.Client:
    kept: httpx.Client | None = a
    pipe: AsyncTransport | None = None
    if isinstance(a, httpx.Client) and isinstance(b, (httpx.Client, httpx.AsyncClient)):
        return cast(httpx.Client, b) if issubclass(type(b), httpx.Client) else typing.cast(httpx.Client, a)
    return kept


def shown(ns, p):
    p.add_argument("--as", choices=["json", "curl"], default="curl")
    p.add_parser("curl")
    p.add_argument("--with", choices=["curl"])
    p.add_argument("--from", default="curl")
    print("curl")
    if ns.shown.startswith("curl"):
        return None
    match ns.format:
        case "curl":
            return emit(ns, "curl")
    return ns.format == "curl" or ns.format in ("curl", "json") or ns.shown["curl"]


class Casts:
    """A method, a field or a parameter of that name elsewhere leaves the imported `cast` as it is."""

    isinstance: bool = False

    def cast(self, typing=None):
        return cast(httpx.Client, self)

    def other(self, cast=None):
        return typing.cast(httpx.Client, self)


class Counted:
    """A name with a type and no value yet is still this class's own."""

    _t: int

    def __init__(self):
        self._t = 0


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


def run(root: Path, *args: str, **env: str) -> tuple[int, str]:
    script = ROOT / "scripts/check_cli_calls.py"
    done = subprocess.run(
        [sys.executable, str(script), "--root", str(root), *args],
        env=os.environ | env, capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


def git(root: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@t.example", "-c", "core.hooksPath="]
    return subprocess.run(["git", *who, *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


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

    forms = {form: tmp_path / PACKAGE / f"_cli/planted_{n}.py" for n, form in enumerate(DIRECT)}
    for form, file in forms.items():
        file.write_text(DIRECT[form])
    status, out = run(tmp_path)
    assert status == 1 and "call a method of the client" in out, out
    assert [form for form, file in forms.items() if f"/{file.name}:" not in out] == [], "passes unseen"
    for file in forms.values():
        file.unlink()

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

    # A raised row waits for a maintainer's review, and says so where the history cannot be read.
    git(tmp_path, "init", "-q")
    listed.write_text(today)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "before")
    base = {"OPS_STANDARDS_BASE": git(tmp_path, "rev-parse", "HEAD")}
    assert run(tmp_path, "--commits", **base, OPS_STANDARDS_REVIEW="required")[0] == 0, "no row was raised"
    listed.write_text(f"{today}1 {PACKAGE}/_cli/planted.py\n")
    git(tmp_path, "commit", "-qam", "a raised row")
    status, out = run(tmp_path, "--commits", **base, OPS_STANDARDS_REVIEW="required")
    assert status == 1 and "planted.py" in out, out
    assert run(tmp_path, "--commits", **base, OPS_STANDARDS_REVIEW="approved")[0] == 0, "an approved rise fails"
    status, out = run(tmp_path, "--commits", OPS_STANDARDS_BASE="1" * 40)
    assert status == 0 and "not checked" in out, out

    # A check that read nothing never passes.
    listed.unlink()
    status, out = run(tmp_path)
    assert status == 1 and "is missing" in out, out
    listed.write_text(today)
    shutil.move(tmp_path / PACKAGE / "_cli", tmp_path / "elsewhere")
    status, out = run(tmp_path)
    assert status == 1 and "nothing was checked" in out, out
    shutil.move(tmp_path / "elsewhere", tmp_path / PACKAGE / "_cli")
    top.unlink()
    status, out = run(tmp_path)
    assert status == 1 and "nothing was checked" in out, out
