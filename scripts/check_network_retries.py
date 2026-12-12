"""A workflow or action step that fetches over the network outside scripts/retry-network.sh.

  python3 scripts/check_network_retries.py [--root <tree>]

Reads every `*.yml` under <root>/.github (workflows and composite actions), finds each step's `run:` script and prints
one line per offence, naming the file and the step. Exits 1 on any offence, 0 on a clean tree. It is on `make checks`.

An outage clears for a fetch that goes through the script and not for one that has its own loop or none: on 2026-12-11
apt answered 403 for minutes and Docker Hub answered pulls with 500, and the steps without the script ended the job on
the first answer. So the pipeline has one retry owner. A fetch is `apt-get`/`apt install`, `docker pull`, `docker
compose ... pull`, `git clone`, and `docker run` or `docker compose ... up` (each pulls a missing image once) unless a
retried `docker pull` came before it in the same script. A shell function named retry* is an offence by itself: it is a
second owner with limits of its own.

The script is read as shell, not searched for text: it is split into simple commands at `&& || ; | & ( )` and at line
ends, quotes are removed and comments dropped. A command is covered only when it is the one that the owner runs, the
words after the owner's `--`; naming the owner earlier on the line, after `&&`, in a comment or in a label does not
cover anything. The test is scripts/tests/test_check_network_retries.py.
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
OWNER = "retry-network.sh"

OWN_RETRY = re.compile(r"^[ \t]*(function[ \t]+)?retry\w*[ \t]*\(\)", re.MULTILINE)
# `<<` opens a heredoc; `<<<` is a here-string, and its word is not a terminator.
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# `bash -c`, `bash -ec`, `sh -lc`: the flag group that holds `c`; the next word is the script.
SHELL_C_FLAG = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")
# Words before the program that change how it is run, not what it is.
PREFIXES = {
    "if", "then", "else", "elif", "do", "while", "until", "!", "{",
    "time", "exec", "env", "sudo", "nohup", "command", "bash", "sh",
}  # fmt: skip
DOCKER = {"docker", "docker-compose"}


def without_heredocs(script: str) -> str:
    """The script with each heredoc body and its terminator removed: the body is data (a Python program, a config file),
    and its quotes would not balance as shell. A heredoc whose terminator is not found is kept as it is."""
    lines = script.split("\n")
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        found = None if line.lstrip().startswith("#") else HEREDOC.search(line)
        if found:
            for j in range(i, len(lines)):
                if lines[j].strip() == found.group(2):
                    i = j + 1
                    break
    return "\n".join(kept)


def commands(script: str) -> list[list[str]]:
    """The simple commands of a shell script, each as its words. Quotes are removed (an apostrophe inside double quotes
    is text), a `#` that starts a word begins a comment, a backslash before a line end joins the lines, and `&& || ; | &
    ( )`, backquotes and line ends separate commands. Raises ValueError for a quote that never closes."""
    out: list[list[str]] = []
    words: list[str] = []
    word: list[str] = []
    started = False  # a word is under way, an empty one such as "" included
    i, n = 0, len(script)

    def end_word() -> None:
        nonlocal started
        if started:
            words.append("".join(word))
            word.clear()
            started = False

    def end_command() -> None:
        end_word()
        if words:
            out.append(words.copy())
            words.clear()

    while i < n:
        c = script[i]
        if c == "\\":
            if script[i + 1 : i + 2] != "\n":
                word.append(script[i + 1 : i + 2])
                started = True
            i += 2
        elif c == "'":
            j = script.find("'", i + 1)
            if j < 0:
                raise ValueError("a single quote never closes")
            word.append(script[i + 1 : j])
            started = True
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and script[j] != '"':
                if script[j] == "\\" and script[j + 1 : j + 2] in ("$", "`", '"', "\\", "\n"):
                    word.append("" if script[j + 1] == "\n" else script[j + 1])
                    j += 2
                else:
                    word.append(script[j])
                    j += 1
            if j >= n:
                raise ValueError("a double quote never closes")
            started = True
            i = j + 1
        elif c == "#" and not started:
            while i < n and script[i] != "\n":
                i += 1
        elif c in " \t\r":
            end_word()
            i += 1
        elif c == "&" and (script[i - 1 : i] in ("<", ">") or script[i + 1 : i + 2] == ">"):
            word.append(c)  # a redirection: 2>&1, >&2, &>file
            started = True
            i += 1
        elif c in ";|&()`\n":
            end_command()
            i += 1
        else:
            word.append(c)
            started = True
            i += 1
    end_command()
    return out


def owner_call(words: list[str]) -> list[str] | None:
    """The words the owner runs, when `words` is a call to it; None when it is another command. The owner's options
    -n -s -t -l take one value each, and `--` ends them."""
    for k, w in enumerate(words):
        if ASSIGNMENT.match(w) or w in PREFIXES:
            continue
        if w.rsplit("/", 1)[-1] != OWNER:
            return None
        rest = words[k + 1 :]
        i = 0
        while i < len(rest) and rest[i].startswith("-") and rest[i] != "--":
            i += 2 if len(rest[i]) == 2 else 1
        return rest[i + 1 :] if i < len(rest) and rest[i] == "--" else rest[i:]
    return None


def shell_script(words: list[str]) -> str | None:
    """The script text of `bash -c SCRIPT` (or sh, with any flags before -c), None for any other command."""
    for k, w in enumerate(words):
        if w in ("bash", "sh"):
            for f in range(k + 1, len(words) - 1):
                if SHELL_C_FLAG.match(words[f]):
                    return words[f + 1]
    return None


def inner_commands(words: list[str]) -> list[list[str]]:
    """What running `words` runs: its script's commands for `bash -c`, else the command itself."""
    script = shell_script(words)
    if script is None:
        return [words]
    try:
        return commands(without_heredocs(script))
    except ValueError:
        return []


def after(words: list[str], names: set[str], later: set[str]) -> bool:
    """A word in `names` with a word in `later` somewhere after it: `docker compose -p x -f y pull`."""
    return any(w in names and later.intersection(words[k + 1 :]) for k, w in enumerate(words))


def pulls(words: list[str]) -> bool:
    return after(words, DOCKER, {"pull"})


def is_fetch(words: list[str]) -> bool:
    apt_verbs = (["install"], ["update"], ["upgrade"])
    apt = any(w == "apt-get" or (w == "apt" and words[k + 1 : k + 2] in apt_verbs) for k, w in enumerate(words))
    return apt or pulls(words) or after(words, {"git"}, {"clone"})


def runs_image(words: list[str]) -> bool:
    """`docker run` and `docker compose up` start an image the runner pulls when it is missing."""
    return after(words, DOCKER, {"run", "up"})


class Script:
    """The offences of one `run:` script. `pulled` is whether a retried docker pull came before the command at hand."""

    def __init__(self) -> None:
        self.found: list[str] = []
        self.pulled = False

    def run(self, text: str) -> None:
        if OWN_RETRY.search(text):
            self.found.append(f"defines its own retry function; run the command through scripts/{OWNER} instead")
        try:
            parsed = commands(without_heredocs(text))
        except ValueError as err:
            self.found.append(f"cannot be read as shell ({err}), so its fetches were not checked")
            return
        for words in parsed:
            self.command(words)

    def command(self, words: list[str]) -> None:
        wrapped = owner_call(words)
        if wrapped is not None:
            # Whatever the owner runs is retried, a `bash -c` script as one unit; only a pull in it covers a later run.
            self.pulled = self.pulled or any(pulls(c) for c in inner_commands(wrapped))
            return
        script = shell_script(words)
        if script is not None:
            self.run(script)  # an inline script outside the owner is read like the rest of the step
        elif is_fetch(words):
            self.found.append(f"fetches outside scripts/{OWNER}: {' '.join(words)[:90]}")
        elif runs_image(words) and not self.pulled:
            shown = " ".join(words)[:90]
            self.found.append(f"starts an image outside scripts/{OWNER} (no retried docker pull before it): {shown}")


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
        for step, text in run_scripts(document):
            script = Script()
            script.run(text)
            problems += [f"{rel}: step '{step}' {offence}" for offence in script.found]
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
