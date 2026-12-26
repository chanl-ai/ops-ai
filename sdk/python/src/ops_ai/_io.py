"""Load a definition or payload from a dict, a file path, or YAML/JSON text. YAML needs PyYAML; JSON always works."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

Definition = dict[str, Any] | str | Path

# Where `opsai workflows export` writes the version and digest a file was read at, beside the definition's own fields.
BASE = "base"
# The digest of the working copy `opsai workflows save-copy` last stored from the file, kept under BASE.
COPY = "copy"


class Text(str):
    """What a file held, already read, so it is never taken for a path. A pipe gives its text only once."""

    __slots__ = ()


class YamlMissing(ValueError):
    """YAML was to be read and PyYAML, which the client does not need otherwise, is not installed."""


def _yaml_load(text: str) -> Any:
    try:
        import yaml  # noqa: PLC0415
    except ImportError as e:
        raise YamlMissing("YAML needs PyYAML; pass JSON or install pyyaml") from e
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as e:
        said = [(e.context, e.context_mark), (e.problem, e.problem_mark)] if isinstance(e, yaml.MarkedYAMLError) else []
        parts = [f"{what} (line {at.line + 1}, column {at.column + 1})" if at else what for what, at in said if what]
        raise ValueError(": ".join(parts) or str(e).splitlines()[0]) from e


def _yaml_dump(data: Any) -> str:
    try:
        import yaml  # noqa: PLC0415
    except ImportError as e:
        raise ValueError("YAML needs PyYAML; install pyyaml") from e
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def load_data(source: Any) -> Any:
    """A dict as-is; a path or YAML/JSON text parsed. `key=value` pairs stay for the CLI to handle."""
    if source is None or isinstance(source, (dict, list)):
        return source
    return _parsed(Path(source).read_text() if _looks_like_path(source) else str(source))


def _is_json(text: str) -> bool:
    return text.lstrip().startswith(("{", "["))


def _parsed(text: str) -> Any:
    return json.loads(text) if _is_json(text) else _yaml_load(text)


def load_definition(source: Definition) -> dict[str, Any]:
    """A schema v2 workflow object from a dict, a file, or YAML/JSON text."""
    if isinstance(source, dict):
        return source
    data = load_data(source)
    if not isinstance(data, dict):
        raise ValueError("a workflow definition is a mapping")
    return data


def definition_body(source: Definition) -> dict[str, Any]:
    """The validate/create body: YAML or JSON text when the source is a file or string, else the object."""
    if isinstance(source, dict):
        return {"definition": source}
    if _looks_like_path(source):
        return {"yaml": Path(source).read_text()}
    text = str(source)
    return {"yaml": text}


def read_definition(source: Definition) -> tuple[Definition, dict[str, Any] | None]:
    """The definition to send, and the base `export` wrote beside it, which is no part of a definition. A definition
    without one is sent as written. The source is read here once: what follows works on the answer."""
    held = Text(Path(source).read_text()) if not isinstance(source, dict) and _looks_like_path(source) else source
    try:
        data = load_definition(held)
    except YamlMissing:
        # Sent as written, the service would refuse the `base` export wrote, as if it did not belong in the file.
        if re.search(rf"^{BASE}\s*:", str(held), re.MULTILINE):
            raise
        return held, None
    except Exception:  # an unreadable definition is sent as written, so the service says what is wrong with it
        return held, None
    if BASE not in data:
        return held, None
    base = data[BASE]
    try:
        # A version typed in quotes is the same version.
        base = {**base, "version": int(base["version"]), "digest": base["digest"]}
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"`{BASE}` holds the version and digest export wrote; export again") from None
    return {k: v for k, v in data.items() if k != BASE}, base


def copy_base(held: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a working copy saved from a file is made on: the copy last saved from it, or the version it was read at."""
    return {"version": held["version"], "digest": held.get(COPY) or held["digest"]} if held else None


def keep_base(path: Path, base: dict[str, Any]) -> None:
    """Writes `base` over the one the file at `path` holds and leaves every other character as it is, comments and
    order included. A source that is no regular file, such as a pipe, has nowhere to keep it. Raises, with the file
    untouched, when it cannot be written or holds no base to write over."""
    target = path.resolve()
    if not target.is_file():
        return
    with target.open(encoding="utf-8", newline="") as f:
        text = f.read()
    # `/dev/stdin` over a file reads nothing the second time on some systems: there is no file to write to.
    if not text:
        return
    wanted = {**_parsed(text), BASE: base}
    changed = (_json_with_base if _is_json(text) else _yaml_with_base)(text, base)
    if changed is None or _parsed(changed) != wanted:
        raise ValueError(f"the file has no `{BASE}` that can be changed in place")
    if changed == text:
        return
    # Moving a file over another asks no right on the one replaced, so a read-only file would change without this.
    if not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
    # Written beside the file and moved over it, so a write cut short never leaves half a workflow.
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(changed)
        shutil.copymode(target, name)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _json_with_base(text: str, base: dict[str, Any]) -> str | None:
    """JSON `text` with its top-level base's values replaced; None when it has none."""
    wanted = {**json.loads(text), BASE: base}
    for held in re.finditer(rf'("{BASE}"\s*:\s*\{{)([^{{}}]*)\}}', text):
        inner = held[2]
        for name in json.loads(f"{{{inner}}}").keys() - base.keys():
            inner = re.sub(rf',\s*"{name}"\s*:\s*"[^"]*"|"{name}"\s*:\s*"[^"]*"\s*,\s*', "", inner, count=1)
        for name, value in base.items():
            said = json.dumps(value)
            inner, found = re.subn(rf'("{name}"\s*:\s*)("[^"]*"|\d+)', rf"\g<1>{said}", inner, count=1)
            if not found:
                gap = re.match(r"\s*", inner)
                end = len(inner.rstrip())
                inner = f'{inner[:end]},{gap[0] if gap and gap[0] else " "}"{name}": {said}{inner[end:]}'
        changed = f"{text[: held.start(2)]}{inner}{text[held.end(2) :]}"
        # A step's own setting may be called the same: the right one is the one that changes the file's base.
        if json.loads(changed) == wanted:
            return changed
    return None


def _yaml_with_base(text: str, base: dict[str, Any]) -> str | None:
    """YAML `text` with its top-level base's values replaced; None when it has none."""
    import yaml  # noqa: PLC0415 - _parsed has read this text with it

    root: Any = yaml.compose(text, Loader=yaml.SafeLoader)
    held = next((v for k, v in root.value if k.value == BASE), None)
    if held is None or not held.value:
        return None
    pairs = {k.value: (k, v) for k, v in held.value}
    first, last = held.value[0][0], held.value[-1][1]
    edits: list[tuple[int, int, str]] = []
    for name, value in base.items():
        if name in pairs:
            at = pairs[name][1]
            quote = at.style if isinstance(value, str) and at.style in ('"', "'") else ""
            edits.append((at.start_mark.index, at.end_mark.index, f"{quote}{value}{quote}"))
        elif held.flow_style:
            edits.append((last.end_mark.index, last.end_mark.index, f", {name}: {value}"))
        else:
            line_end = re.compile(r"\r?\n|\Z").search(text, last.end_mark.index)
            at_end = line_end.start() if line_end else len(text)
            newline = "\r\n" if "\r\n" in text else "\n"
            edits.append((at_end, at_end, f"{newline}{' ' * first.start_mark.column}{name}: {value}"))
    for at, (key, value) in enumerate(held.value):
        if key.value in base:
            continue
        if held.flow_style:
            # Its comma goes with it: the one after it, or before it when it is the last.
            start = key.start_mark.index if at + 1 < len(held.value) else held.value[at - 1][1].end_mark.index
            end = held.value[at + 1][0].start_mark.index if at + 1 < len(held.value) else value.end_mark.index
            edits.append((start, end, ""))
        else:
            line_end = text.find("\n", value.end_mark.index)
            edits.append(
                (text.rfind("\n", 0, key.start_mark.index) + 1, len(text) if line_end < 0 else line_end + 1, "")
            )
    for start, end, said in sorted(edits, reverse=True):
        text = f"{text[:start]}{said}{text[end:]}"
    return text


def dump_definition(definition: dict[str, Any], fmt: str) -> str:
    if fmt == "yaml":
        return _yaml_dump(definition)
    if fmt == "json":
        return json.dumps(definition, indent=2, ensure_ascii=False) + "\n"
    raise ValueError(f"format {fmt} is not yaml or json")


def as_folder(source: str | Path) -> Path | None:
    path = Path(source)
    return path if path.is_dir() else None


def definition_in(source: str | Path | dict[str, Any]) -> Definition:
    """A file or object a workflow command accepts: the folder's workflow.yaml when a directory is given."""
    if isinstance(source, dict):
        return source
    folder = as_folder(source)
    if folder is None:
        return Path(source)
    for name in ("resources/workflow.yaml", "workflow.yaml"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"{folder} has no resources/workflow.yaml or workflow.yaml")


def _looks_like_path(source: Any) -> bool:
    if not isinstance(source, str | Path) or isinstance(source, Text):
        return False
    # JSON text is data even when it holds a "/" (a date, a ratio); a name the OS cannot stat is never a file.
    if isinstance(source, str) and source.lstrip().startswith(("{", "[")):
        return False
    path = Path(source)
    try:
        exists = path.exists()
    except OSError:
        return False
    return exists or (isinstance(source, str) and ("/" in source or source.endswith((".yaml", ".yml", ".json"))))
