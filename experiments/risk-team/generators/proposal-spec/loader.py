"""YAML loading that keeps line numbers and refuses duplicate keys, with parse errors translated to plain advice.

PyYAML on its own accepts a key written twice (the last one wins, silently) and reports `{{ x }}` written without
quotes as an unhashable-key error. Both are the first mistakes a model makes writing this spec."""

from __future__ import annotations

import re
from pathlib import Path

import yaml


class LMap(dict):
    line: int = 0
    keylines: dict

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.keylines = {}


class LSeq(list):
    line: int = 0
    itemlines: list


class SpecSyntaxError(Exception):
    def __init__(self, message: str, line: int | None = None):
        super().__init__(message)
        self.line = line


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        out = LMap()
        out.line = node.start_mark.line + 1
        for knode, vnode in node.value:
            key = self.construct_object(knode, deep=True)
            try:
                hash(key)
            except TypeError:
                raise SpecSyntaxError(_unhashable_hint(self, knode), knode.start_mark.line + 1) from None
            if key in out:
                raise SpecSyntaxError(f"`{key}` is written twice in the same mapping (first at line {out.keylines[key]}); keep one", knode.start_mark.line + 1)
            out[key] = self.construct_object(vnode, deep=deep)
            out.keylines[key] = knode.start_mark.line + 1
        return out

    def construct_sequence(self, node, deep=False):
        out = LSeq(self.construct_object(n, deep=deep) for n in node.value)
        out.line = node.start_mark.line + 1
        out.itemlines = [n.start_mark.line + 1 for n in node.value]
        return out


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _Loader.construct_mapping)
_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_SEQUENCE_TAG, _Loader.construct_sequence)


def _unhashable_hint(loader, knode) -> str:
    return "a value starts with `{{` but is not in quotes, so YAML reads it as a mapping; wrap the whole value in double quotes"


def _source_line(text: str, line: int) -> str:
    lines = text.splitlines()
    return lines[line - 1] if 0 < line <= len(lines) else ""


def load_text(text: str, what: str = "spec"):
    try:
        return yaml.load(text, Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    except SpecSyntaxError:
        raise
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        line = mark.line + 1 if mark else None
        src = _source_line(text, line) if line else ""
        problem = getattr(e, "problem", None) or str(e)
        if "{{" in src and re.search(r":\s+\{\{", src):
            raise SpecSyntaxError("a value starts with `{{` but is not in quotes, so YAML reads it as a mapping; wrap the whole value in double quotes: "
                                  + re.sub(r"(:\s+)(.*)$", lambda m: f'{m.group(1)}"{m.group(2).strip()}"', src.strip(), count=1), line) from None
        if "mapping values are not allowed" in problem:
            raise SpecSyntaxError("a value contains `: ` (colon and space), which YAML reads as a new key; wrap the whole value in double quotes", line) from None
        if "found character '\\t'" in problem or "\t" in src:
            raise SpecSyntaxError("a tab character is used for indentation; YAML allows spaces only (use 2 spaces per level)", line) from None
        if "did not find expected key" in problem or "expected <block end>" in problem:
            raise SpecSyntaxError("indentation does not line up with the lines above it; use 2 spaces per level and keep list dashes aligned", line) from None
        if "found undefined alias" in problem or "expected alphabetic or numeric character" in problem or "*" in src.split(":", 1)[-1][:3]:
            raise SpecSyntaxError("a value starts with `*` or `&`, which YAML treats as a reference; wrap the whole value in double quotes", line) from None
        raise SpecSyntaxError(f"{problem}", line) from None


def load_file(path: Path):
    return load_text(Path(path).read_text(encoding="utf-8"), str(path))


_UNQUOTED = re.compile(r"^(?P<lead>\s*(?:-\s+)?(?:[A-Za-z_][\w-]*:\s+)?)(?P<val>\{\{.*)$")


def repair_unquoted(text: str) -> tuple[str, list[tuple[int, str]]]:
    """Quote every value that starts with `{{`, and say which lines needed it. A model leaves this out often and PyYAML
    stops at the first one, so without this a spec with five of them takes five rounds to fix."""
    found, out = [], []
    for n, line in enumerate(text.splitlines(), 1):
        m = _UNQUOTED.match(line)
        if m and not m["val"].lstrip().startswith("{{ #"):
            val = m["val"].rstrip()
            fixed = '"' + val.replace("\\", "\\\\").replace('"', '\\"') + '"'
            found.append((n, f"value starts with `{{{{` but is not in quotes (YAML reads that as a mapping); write: {m['lead'].strip()} {fixed}".replace("  ", " ")))
            line = m["lead"] + fixed
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), found


def load_spec_file(path: Path) -> tuple[object, list[tuple[int, str]]]:
    """(document, [(line, message)]) with unquoted `{{` values repaired in memory so later problems are still reported."""
    fixed, found = repair_unquoted(Path(path).read_text(encoding="utf-8"))
    return load_text(fixed, str(path)), found


def line_at(root, path: list):
    """Best line for a path of keys and indexes into a loaded document."""
    cur, line = root, getattr(root, "line", None)
    for step in path:
        if isinstance(cur, LMap) and step in cur:
            line = cur.keylines.get(step, line)
            cur = cur[step]
        elif isinstance(cur, LSeq) and isinstance(step, int) and step < len(cur):
            line = cur.itemlines[step] if step < len(cur.itemlines) else line
            cur = cur[step]
        else:
            break
    return line
