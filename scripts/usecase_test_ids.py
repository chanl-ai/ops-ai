"""The test ids use-case scripts name, against the source that draws them (`make usecase-lint`, rule `test-id`).

A script that counts a test id nobody draws passes whatever the page shows, so each id a script writes out has to be
one the console, the website chat or a shared package can draw. Most ids are put together from parts, so an id counts
as drawn when the source can compose it. Not seen: ids passed through a variable or a list, ids matched by a pattern,
`$=` selectors, and the end of a completed id. Any quoted string of the source counts, and an id that exists and is
never drawn where a script looks still passes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

SOURCES = ("apps/console/src", "apps/embed/src", "packages/*/src")
CODE = {".ts", ".tsx", ".js", ".mjs", ".html"}
SCRIPTS = {".ts", ".js", ".mjs", ".py"}
SKIP = {"node_modules", ".next", "dist"}
# A quoted or template literal made of the characters an id is made of.
LITERAL = re.compile(r"(?<![\w\\])'([\w.:/-]+)'|\"([\w.:/-]+)\"|`((?:[\w.:/-]|\$\{(?:[^{}`]|\{[^{}]*\})*\})+)`")
HOLE = re.compile(r"\$\{(?:[^{}`]|\{[^{}]*\})*\}")
# A block comment opens at a line start or after a space or bracket, so `"image/*"` does not start one.
COMMENT = re.compile(r"(?<![^\s{(])/\*.*?\*/|^\s*//[^\n]*", re.DOTALL | re.MULTILINE)
# `idPrefix="as"` composes with a name the data gives; `name="kb-preset"` composes a radio with its value.
ID_PREFIX = re.compile(r"\b(?:idPrefix|testIdPrefix)=[{\s]*[\"']([\w-]+)[\"']")
RADIO_NAME = re.compile(r"\bname=[\"']([\w]+-[\w-]+)[\"']")
NAMED = (
    re.compile(r"(?:getByTestId|get_by_test_id)\(\s*(?P<q>['\"`])(?P<id>(?:(?!(?P=q)).)+)(?P=q)"),
    re.compile(r"data-testid(?P<op>\^?)=\\?(?P<q>['\"])(?P<id>(?:(?!\\?(?P=q)\]).)+)\\?(?P=q)"),
    re.compile(r"data-testid(?P<op>\^?)=(?P<id>[\w-]+)\]"),
)


def _files(base: Path, suffixes: set[str]) -> Iterator[Path]:
    for path in sorted(base.rglob("*")):
        if path.suffix in suffixes and path.is_file() and not SKIP & set(path.parts) and ".test." not in path.name:
            yield path


class Drawn:
    """What the source under `root` can draw as a test id."""

    def __init__(self, root: Path) -> None:
        self.literals: set[str] = set()
        self.templates: set[tuple[str, ...]] = set()
        self.prefixes: set[str] = set()
        self.radios: set[str] = set()
        for pattern in SOURCES:
            for base in sorted(root.glob(pattern)):
                for path in _files(base, CODE):
                    text = COMMENT.sub("", path.read_text(errors="ignore"))
                    self.prefixes.update(ID_PREFIX.findall(text))
                    self.radios.update(RADIO_NAME.findall(text))
                    for match in LITERAL.finditer(text):
                        value = next(group for group in match.groups() if group is not None)
                        if "${" in value:
                            self.templates.add(tuple(HOLE.split(value)))
                        else:
                            self.literals.add(value)
        self.shapes = [(re.compile(".+".join(map(re.escape, parts))), parts) for parts in self.templates]
        self.tails = {parts[-1] for parts in self.templates if parts[-1].startswith("-")}

    def whole(self, test_id: str, depth: int = 0) -> bool:
        if test_id in self.literals:
            return True
        for shape, parts in self.shapes:
            if not shape.fullmatch(test_id):
                continue
            head, tail = parts[0], parts[-1]
            if len(head) > 2 and "-" in head:
                return True
            if len(tail) > 2 and "-" in tail and depth < 3 and self.whole(test_id[: -len(tail)], depth + 1):
                return True
            # `${list}-option-${id}`: the fixed middle after a stem that is drawn.
            for middle in parts[1:-1]:
                if len(middle) > 3 and middle[0] == middle[-1] == "-":
                    stem = test_id.split(middle, maxsplit=1)[0]
                    if stem != test_id and self.whole(stem, depth + 1):
                        return True
        if any(test_id.startswith(f"{p}-") and test_id.endswith(t) for p in self.prefixes for t in self.tails):
            return True
        return any(test_id.startswith(f"{n}-") and test_id[len(n) + 1 :] in self.literals for n in self.radios)

    def start(self, head: str) -> bool:
        """Whether an id that begins with `head` can be drawn: a `^=` selector, or an id the script completes."""
        if not head:
            return True
        stem = head.rstrip("-")
        if any(value.startswith(head) for value in self.literals) or self.whole(stem):
            return True
        if any(t[0] and "-" in t[0] and (t[0].startswith(head) or head.startswith(t[0])) for t in self.templates):
            return True
        for parts in self.templates:
            for middle in parts[1:-1]:
                if len(middle) > 3 and head.endswith(middle) and self.whole(head[: -len(middle)]):
                    return True
        return False


def undrawn(root: Path, scripts: Path) -> list[tuple[str, str]]:
    """(script, id) for every test id a script under `scripts` names that the source cannot draw."""
    drawn = Drawn(root)
    out: set[tuple[str, str]] = set()
    for path in _files(scripts, SCRIPTS):
        text = path.read_text(errors="ignore")
        for pattern in NAMED:
            for match in pattern.finditer(text):
                test_id = match.group("id")
                head = re.split(r"\$?\{", test_id)[0]
                part = (
                    match.groupdict().get("op") == "^"
                    or head != test_id
                    or text[match.end() :].lstrip().startswith("+")
                )
                if not (drawn.start(head) if part else drawn.whole(test_id)):
                    out.add((path.relative_to(root).as_posix(), test_id))
    return sorted(out)
