"""A `opsai kb` command the guide shows that the command line does not parse. It reads docs/guide, which no service
job may read (scripts/ci_cache.py UNREAD), so it lives with the repo's script tests and not with the SDK's."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

GUIDE = ("docs/guide/knowledge.md", "docs/usecases/knowledge/*.md")
START = re.compile(r"\bopsai kb\s")
PLACEHOLDER = re.compile(r"<([a-z][a-z0-9_-]*)>")
ARRAY = re.compile(r"^\s*([A-Z_][A-Z0-9_]*)=\(([^)]*)\)\s*$", re.MULTILINE)
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _closing(text: str, at: int) -> int:
    """Where the bracket opened at `at` closes."""
    depth = 0
    for i in range(at, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return i
    return len(text) - 1


def _words(text: str) -> str:
    """One command's own words from where it starts: up to the pipe, redirect, semicolon, comment or closing bracket
    that ends it, with each `$(...)` inside it standing as one word."""
    out: list[str] = []
    quote, i = "", 0
    while i < len(text):
        ch = text[i]
        if text.startswith("$(", i):
            out.append("sample")
            i = _closing(text, i + 1) + 1
            continue
        if quote:
            quote = "" if ch == quote and text[i - 1] != "\\" else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "|;&><)" or (ch == "#" and text[i - 1].isspace()):
            break
        out.append(ch)
        i += 1
    words = "".join(out)
    # A redirect's stream number (`2> file`) is not a word of the command.
    return (re.sub(r"\s\d$", "", words) if text[i : i + 1] == ">" else words).strip()


def _block_lines(text: str, block: re.Match[str]) -> list[tuple[int, str]]:
    """A code block's lines with their numbers on the page; a command continued over several lines is one line, at
    the number of its first."""
    lines: list[tuple[int, str]] = []
    for number, line in enumerate(block.group(1).splitlines(), text.count("\n", 0, block.start(1)) + 1):
        if lines and lines[-1][1].endswith("\\"):
            lines[-1] = (lines[-1][0], lines[-1][1][:-1] + " " + line)
        else:
            lines.append((number, line))
    return [(number, line) for number, line in lines if not line.lstrip().startswith("#")]


def _filled(line: str, arrays: dict[str, str]) -> str:
    """The line with a sample value for each `<placeholder>` and each shell array (`"${NAME[@]}"`) written out."""
    line = PLACEHOLDER.sub(lambda m: "1" if m.group(1) in ("n", "page", "number") else "sample-id", line)
    return re.sub(r'"?\$\{([A-Z_][A-Z0-9_]*)\[@\]\}"?', lambda m: arrays.get(m.group(1), m.group(0)), line)


def _guide_commands(root: Path) -> list[tuple[str, list[str]]]:
    """Each `opsai kb` command the guide's code blocks show, with where it is and the words after `opsai kb`."""
    found: list[tuple[str, list[str]]] = []
    for page in sorted(p for pattern in GUIDE for p in root.glob(pattern)):
        text = page.read_text()
        arrays: dict[str, str] = dict(ARRAY.findall(text))
        for block in FENCE.finditer(text):
            for number, line in _block_lines(text, block):
                shown = _filled(line, arrays)
                for start in START.finditer(shown):
                    command = _words(shown[start.start() :])
                    found.append((f"{page.relative_to(root)}:{number}: {command}", shlex.split(command)[2:]))
    return found


def test_every_kb_command_the_guide_shows_parses(capsys: pytest.CaptureFixture[str]) -> None:
    root = next((p for p in Path(__file__).resolve().parents if (p / GUIDE[0]).is_file()), None)
    if root is None:
        pytest.skip("the guide is not beside an installed package")
    # Imported here so the rest of the file runs where the command has no parser of its own to hand out.
    from ops_ai._cli.kb import build_parser  # noqa: PLC0415  # pyright: ignore

    commands = _guide_commands(root)
    assert len(commands) > 10, "the guide's code blocks show its kb commands"
    refused: list[str] = []
    for where, words in commands:
        try:
            build_parser().parse_args(words)
        except SystemExit:
            why = capsys.readouterr().err.strip().splitlines()
            refused.append(f"{where} -> {why[-1] if why else 'refused'}")
    assert refused == [], "\n".join(["the guide shows commands that do not parse:", *refused])
