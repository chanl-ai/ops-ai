"""Every script test runs without the release script's controls in the environment: the release intake runs these
tests through ci-local with its own RESUME, TRAIN or INTAKE_DIR set, and release.py in a fixture repository would
read them and refuse. Nor the make variables an outer `make ci-local RERUN=...` passes down through MAKEFLAGS, which
a test's own `make ci-local JOB=...` would read as its own."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

RELEASE_CONTROLS = ("TRAIN", "PRS", "DRY", "RESUME", "RERUN", "REPORT", "INTAKE_DIR", "INTAKE_SETUP", "BRANCH", "FROM")
RELEASE_CONTROLS += ("HOTFIX", "V", "MAKEFLAGS", "MFLAGS", "MAKELEVEL")


@pytest.fixture(autouse=True)
def _no_release_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in RELEASE_CONTROLS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _box_verbs_do_not_ask_whether_the_checkout_is_current(monkeypatch: pytest.MonkeyPatch) -> None:
    """scripts/sprite-lane.sh refuses to send box scripts from a checkout that lacks a develop commit on them, and
    asks origin to find out. The tests that drive its verbs must give the same answer on any checkout and offline;
    the check's own test removes this."""
    monkeypatch.setenv("BOX_STALE_OK", "1")


@pytest.fixture
def mkdir_accepts_an_existing_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Some systems' mkdir reports success to two callers making the same folder at once. This one, first on PATH,
    succeeds for a folder that already exists, so the fault shows on every run."""
    real = shutil.which("mkdir")
    assert real
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "mkdir").write_text(f'#!/bin/sh\nexec "{real}" -p "$@"\n', encoding="utf-8")
    (bin_dir / "mkdir").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
