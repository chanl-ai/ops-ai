"""deploy/fly/mssql/run-usecases.sh sends the runner a tar of named files. The image holds packages, services and
deploy only, so a module the use cases import from docs/usecases/lib or scripts must be named in the tar, or the run
fails on the runner with ModuleNotFoundError."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "deploy" / "fly" / "mssql" / "run-usecases.sh"
FOLDERS = ("docs/usecases/lib", "scripts")


def test_the_tar_holds_every_local_module_its_files_import() -> None:
    command = RUNNER.read_text().split('"${BUNDLES[@]}" \\\n', 1)[1].split("\n\n", 1)[0]
    sent = {word for word in command.replace("\\", " ").split() if word.endswith(".py")}
    assert "docs/usecases/lib/usecase_harness.py" in sent, sent
    missing: set[str] = set()
    for file in sent:
        for node in ast.walk(ast.parse((ROOT / file).read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            # Only what is imported at the top of a module: a function's own import runs on paths the runner skips.
            if node.col_offset:
                continue
            local = {f"{folder}/{name}.py" for name in names for folder in FOLDERS}
            missing |= {path for path in local - sent if (ROOT / path).is_file()}
    assert not missing, sorted(missing)
