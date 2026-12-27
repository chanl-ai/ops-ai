"""Which files of a folder on disk an add sends. Only a client sees the disk, so this is where a link that leads out of
the folder is stopped: nothing outside the folder a person chose is ever read or sent, and each link left out is named
with the reason."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Why a path of the folder was not sent.
OUTSIDE_FOLDER = "outside_folder"

# What an operating system or a package manager leaves in a folder, in lower case. None is a document.
SYSTEM_NAMES = frozenset({"thumbs.db", "desktop.ini", "__macosx", "node_modules"})


@dataclass(frozen=True)
class Found:
    """A file to send: where it is on disk, and its path inside the folder, with `/` between the parts."""

    path: Path
    inside: str


@dataclass(frozen=True)
class Skipped:
    """A path of the folder that was not sent, by its path inside the folder, with the reason as a code."""

    inside: str
    code: str


def files_in(folder: Path) -> tuple[list[Found], list[Skipped]]:
    """Every file under `folder`, in name order, and what was left out with the reason. A link is never followed: one
    whose target is outside the folder is skipped and named, and one whose target is inside is left out without a
    word, because the file or folder it points at is sent once under its own path. Hidden files and folders (a name
    starting with a dot), system files and an open document's lock file (`~$fees.docx`) are left out."""
    root = folder.resolve()
    found: list[Found] = []
    skipped: list[Skipped] = []
    for here, folders, files in os.walk(root, followlinks=False):
        at = Path(here)
        folders.sort()
        for name in [*folders, *sorted(files)]:
            path = at / name
            inside = path.relative_to(root)
            if _no_document(name):
                continue
            if path.is_symlink():
                if not _within(path, root):
                    skipped.append(Skipped(inside.as_posix(), OUTSIDE_FOLDER))
                continue
            if path.is_file():
                found.append(Found(path, inside.as_posix()))
        # A hidden folder is not walked, and neither is a link to a folder (os.walk lists it and does not enter it).
        folders[:] = [name for name in folders if not _no_document(name)]
    found.sort(key=lambda f: Path(f.inside).parts)
    return found, skipped


def _no_document(name: str) -> bool:
    return name.startswith((".", "~$")) or name.lower() in SYSTEM_NAMES


def _within(link: Path, root: Path) -> bool:
    """Whether what the link points at, followed to its end, is inside `root`. A link that points nowhere is not."""
    try:
        return link.resolve(strict=True).is_relative_to(root)
    except (OSError, RuntimeError):
        return False
