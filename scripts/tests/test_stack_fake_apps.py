"""The fake apps beside a dev stack (scripts/stack.sh), by failure mode: Microsoft's own names sent to the fake on a
machine that turned the fakes off or whose fakes have stopped, so a real account can no longer be reached from it; and
the fakes running with tools-service told neither their names nor their certificate."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MICROSOFT = ("graph.microsoft.com", "login.microsoftonline.com")
HOSTS = [*MICROSOFT, "contoso.sharepoint.com", "acme.atlassian.test", "api.media.atlassian.com"]
# A process id no process has: above the kernel's largest.
NO_PROCESS = 4_194_305


def stack(tmp_path: Path, owner: int) -> Path:
    """A checkout holding the stack script, whose fake apps wrote where they listen; `owner` is their process."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    fakes = tmp_path / ".run/fake-apps"
    fakes.mkdir(parents=True)
    (fakes / "apps.crt").write_text("fake apps certificate\n")
    (fakes / "info.json").write_text(json.dumps({"owner": owner, "address": "10.0.0.7", "port": 8747, "hosts": HOSTS}))
    (tmp_path / ".run/fake-bank").mkdir()
    (tmp_path / ".run/fake-bank/bank.crt").write_text("bank certificate\n")
    return tmp_path


def tools_command(root: Path, **settings: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **settings}
    ran = subprocess.run(
        ["bash", "scripts/stack.sh", "cmd", "tools"], cwd=root, env=env, capture_output=True, text=True, check=True
    )
    return ran.stdout


def resolved(command: str) -> dict[str, str]:
    found = re.search(r"OPS_EGRESS_RESOLVE=(\{\S*\})", command)
    assert found is not None, command
    return json.loads(found.group(1))


def test_running_fake_apps_are_named_and_trusted_by_tools_service(tmp_path: Path) -> None:
    command = tools_command(stack(tmp_path, os.getpid()))
    names = resolved(command)
    assert {h: names.get(h) for h in HOSTS} == dict.fromkeys(HOSTS, "10.0.0.7:8747")
    trusted = re.search(r"OPS_EGRESS_CA_FILE=(\S+)", command)
    assert trusted is not None, command
    assert "fake apps certificate" in Path(trusted.group(1)).read_text()
    assert "bank certificate" in Path(trusted.group(1)).read_text()


def test_with_the_fake_apps_off_no_microsoft_name_is_mapped(tmp_path: Path) -> None:
    names = resolved(tools_command(stack(tmp_path, os.getpid()), OPS_FAKEAPPS="off"))
    assert not [h for h in HOSTS if h in names], names
    assert "api.bank.test" in names


def test_fake_apps_that_stopped_leave_microsofts_names_alone(tmp_path: Path) -> None:
    names = resolved(tools_command(stack(tmp_path, NO_PROCESS)))
    assert not [h for h in MICROSOFT if h in names], names
