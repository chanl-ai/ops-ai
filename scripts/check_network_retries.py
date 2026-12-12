"""A workflow or action step that fetches over the network outside scripts/retry-network.sh.

  python3 scripts/check_network_retries.py [--root <tree>]

Reads every `*.yml` under <root>/.github (workflows and composite actions), finds each step's `run:` script and prints
one line per offence, naming the file and the step. Exits 1 on any offence, 0 on a clean tree. It is on `make checks`.

An outage clears for a fetch that goes through the script and not for one that has its own loop or none: on 2026-12-11
apt answered 403 for minutes and Docker Hub answered pulls with 500, and the steps without the script ended the job on
the first answer. So the pipeline has one retry owner. A fetch is `apt-get`/`apt install`, `docker pull`, `docker
compose ... pull`, `git clone`, and `docker run` or `docker compose ... up` (each pulls a missing image once) unless a
retried `docker pull` came before it in the same script. A shell function named retry* is an offence by itself: it is a
second owner with limits of its own. The test is scripts/tests/test_check_network_retries.py.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
OWNER = "scripts/retry-network.sh"

OWN_RETRY = re.compile(r"^[ \t]*(function[ \t]+)?retry\w*[ \t]*\(\)", re.MULTILINE)
APT = re.compile(r"\bapt-get\b|\bapt\s+(install|update|upgrade)\b")
PULL = re.compile(r"\bdocker\s+(image\s+)?pull\b|\bdocker[\s-]compose\b.*\bpull\b")
CLONE = re.compile(r"\bgit\s+clone\b")
# These pull a missing image once, with no retry of their own, so they need a retried pull of the image before them.
RUNS_IMAGE = re.compile(r"\bdocker\s+run\b|\bdocker[\s-]compose\b.*\bup\b")


def logical_lines(script: str) -> list[str]:
    """The script's commands: a backslash continuation is one command, a whole-line comment is none, and a call to the
    owner whose single-quoted argument runs over several lines is one command (the quoted text is what it runs)."""
    out: list[str] = []
    pending = ""
    for raw in script.splitlines():
        line = raw.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        pending = f"{pending} {line}".strip() if pending else line
        if pending.endswith("\\"):
            pending = pending[:-1].rstrip()
            continue
        if OWNER.rsplit("/", 1)[1] in pending and pending.count("'") % 2 == 1:
            continue
        out.append(pending)
        pending = ""
    if pending:
        out.append(pending)
    return out


def offences_in(script: str) -> list[str]:
    found: list[str] = []
    if OWN_RETRY.search(script):
        found.append(f"defines its own retry function; run the command through {OWNER} instead")
    pulled = False
    for line in logical_lines(script):
        wrapped = OWNER.rsplit("/", 1)[1] in line
        if wrapped:
            pulled = pulled or bool(PULL.search(line))
            continue
        if APT.search(line) or PULL.search(line) or CLONE.search(line):
            found.append(f"fetches outside {OWNER}: {line[:90]}")
        elif RUNS_IMAGE.search(line) and not pulled:
            found.append(f"pulls an image outside {OWNER} (no retried docker pull before it): {line[:90]}")
    return found


def run_scripts(node: Any, name: str = "") -> Iterator[tuple[str, str]]:
    """Every (step name, script) under the parsed document: a `run:` holding text is a step's script, while the
    `defaults.run` mapping of a workflow holds none."""
    if isinstance(node, dict):
        label = str(node.get("name") or name)
        for key, value in node.items():
            if key == "run" and isinstance(value, str):
                yield label or "unnamed step", value
            else:
                yield from run_scripts(value, label)
    elif isinstance(node, list):
        for item in node:
            yield from run_scripts(item, name)


def check(root: Path) -> list[str]:
    problems: list[str] = []
    github = root / ".github"
    files = sorted([*github.rglob("*.yml"), *github.rglob("*.yaml")])
    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            document = yaml.safe_load(path.read_text())
        except yaml.YAMLError as err:
            problems.append(f"{rel}: not readable as YAML, so its steps were not checked: {err}")
            continue
        for step, script in run_scripts(document):
            problems += [f"{rel}: step '{step}' {offence}" for offence in offences_in(script)]
    return problems


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Names a workflow step that fetches outside scripts/retry-network.sh")
    parser.add_argument("--root", type=Path, default=ROOT, help="the tree whose .github folder is read")
    problems = check(parser.parse_args(argv).root)
    for problem in problems:
        print(problem)
    print(f"check-network-retries: {len(problems)} offences" if problems else "check-network-retries: 0 offences")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
