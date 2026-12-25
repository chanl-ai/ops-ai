"""`make console-test FILE=<path>` (make/console.mk) runs one console or embed unit test file, and cannot pass without
running it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BODY = 'import {{ test }} from "node:test";\ntest("planted", () => {{ if ({fails}) throw Error("planted red"); }});\n'


def make_tree(tmp_path: Path) -> Path:
    """The real make/console.mk over an empty console, with the SDK build step stubbed out."""
    (tmp_path / "make").mkdir()
    shutil.copy(ROOT / "make/console.mk", tmp_path / "make/console.mk")
    (tmp_path / "Makefile").write_text("include make/console.mk\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ensure-sdk-ts-built.sh").write_text("exit 0\n")
    return tmp_path


def console_test(tree: Path, file: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "MFLAGS", "NODE_TEST"))}
    return subprocess.run(
        ["make", "-s", "console-test", f"FILE={file}"], cwd=tree, env=env, capture_output=True, text=True, check=False
    )


def plant(tree: Path, file: str, *, fails: bool) -> None:
    (tree / file).parent.mkdir(parents=True, exist_ok=True)
    (tree / file).write_text(BODY.format(fails=str(fails).lower()))


@pytest.mark.parametrize(
    "file",
    [
        "apps/console/src/app/build/[id]/_parts/a.test.ts",
        "apps/console/src/app/[...slug]/c.test.ts",
        "apps/embed/src/lib/b.test.ts",
    ],
)
def test_the_named_file_runs_and_its_red_fails_the_target(tmp_path: Path, file: str) -> None:
    # A route folder in brackets is a character class to node's own file matching, so the path is escaped.
    tree = make_tree(tmp_path)
    plant(tree, file, fails=False)
    green = console_test(tree, file)
    assert green.returncode == 0 and "planted" in green.stdout, green.stdout + green.stderr
    plant(tree, file, fails=True)
    red = console_test(tree, file)
    assert red.returncode != 0 and "planted red" in red.stdout, red.stdout + red.stderr


REFUSED = ["", "apps/console/src/lib/gone.test.ts", "apps/console/src/lib/a.ts", "apps/console/../../out.test.ts"]


@pytest.mark.parametrize("file", REFUSED)
def test_no_file_a_missing_one_a_source_file_or_a_path_out_of_the_apps_is_refused(tmp_path: Path, file: str) -> None:
    tree = make_tree(tmp_path)
    plant(tree, "apps/console/src/lib/a.ts", fails=False)
    plant(tree, "out.test.ts", fails=False)
    done = console_test(tree, file)
    assert done.returncode != 0 and "make console-test: FILE=" in done.stdout, done.stdout + done.stderr
