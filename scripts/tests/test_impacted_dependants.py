"""A package change selects the tests of what imports it, directly or through another package; a shared file selects
every test; a path selection cannot place selects every test rather than none; a gate, changelog or deploy file picks
the script tests that drive it and no service's; a service that uses a package only in its tests is not counted as
depending on it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from impacted_tests import dependants, pick, python_tests  # pyright: ignore[reportMissingImports]


def tree(tmp_path: Path) -> Path:
    """Package a, imported by package b, imported by service s; service t imports nothing; service u has no tests."""
    files = {
        "packages/a/src/a/__init__.py": "A = 1\n",
        "packages/a/tests/test_a.py": "def test_a(): pass\n",
        "packages/b/src/b/m.py": "import a\n",
        "packages/b/tests/test_b.py": "def test_b(): pass\n",
        "services/s-service/src/s/x.py": "from b import m\n",
        "services/s-service/tests/test_s.py": "def test_s(): pass\n",
        "services/t-service/src/t/y.py": "Y = 1\n",
        "services/t-service/tests/test_t.py": "def test_t(): pass\n",
        "services/u-service/src/u/z.py": "Z = 1\n",
    }
    for name, text in files.items():
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return tmp_path


def test_a_package_change_picks_the_tests_of_what_imports_it_directly(tmp_path: Path) -> None:
    py, _, _ = pick(["packages/b/src/b/m.py"], tree(tmp_path))
    assert set(py) == {"packages/b/tests/test_b.py", "services/s-service/tests/test_s.py"}


def test_a_package_change_follows_imports_through_another_package(tmp_path: Path) -> None:
    py, _, _ = pick(["packages/a/src/a/__init__.py"], tree(tmp_path))
    assert set(py) == {
        "packages/a/tests/test_a.py",
        "packages/b/tests/test_b.py",
        "services/s-service/tests/test_s.py",
    }


def test_a_shared_contract_sdk_dependency_or_workflow_file_picks_every_test(tmp_path: Path) -> None:
    root = tree(tmp_path)
    everything = set(python_tests(root))
    for path in (
        "packages/contracts/src/c/x.py",
        "sdk/python/x.py",
        "services/t-service/pyproject.toml",
        "packages/a/pyproject.toml",
        "deploy/database/pyproject.toml",
        ".github/workflows/ci.yml",
    ):
        py, _, _ = pick([path], root)
        assert set(py) == everything, path


def test_a_change_the_selection_cannot_place_runs_everything_never_nothing(tmp_path: Path) -> None:
    root = tree(tmp_path)
    py, _, notes = pick(["services/u-service/src/u/z.py"], root)
    assert set(py) == set(python_tests(root)) and any(n.startswith("unsure") for n in notes)


def test_a_path_outside_every_package_and_service_runs_everything_never_nothing(tmp_path: Path) -> None:
    root = tree(tmp_path)
    picked = {}
    for path in (
        "builtin-plugins/ops_plugin_confluence/pages.py",
        "sdk/typescript/src/agents.ts",
        "apps/embed/next.config.ts",
        "examples/readme-only.txt",
    ):
        py, _, notes = pick([path], root)
        picked[path] = (len(py) == len(python_tests(root)) > 0, any(n.startswith("unsure") for n in notes))
    assert picked == dict.fromkeys(picked, (True, True))


def test_a_config_hook_gitignore_or_shell_script_change_picks_the_script_tests_not_every_service(
    tmp_path: Path,
) -> None:
    # ci.yml's checks job runs `make checks` for any code change and `pytest scripts/tests` when scripts/ changes; the
    # script tests are the only pytest that drives these files (hooks, quarantine and leak config, shell gates).
    root = tree(tmp_path)
    (root / "scripts/tests").mkdir(parents=True)
    (root / "scripts/tests/test_tool.py").write_text("def test_tool(): pass\n")
    picked = {}
    for path in ("config/quarantine.json", ".gitignore", ".githooks/commit-msg", "scripts/run-thing.sh"):
        py, _, notes = pick([path], root)
        picked[path] = (set(py) == {"scripts/tests/test_tool.py"}, any(n.startswith("unsure") for n in notes))
    assert picked == dict.fromkeys(picked, (True, True))


def script_tests(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        f = root / "scripts/tests" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)


def test_a_changelog_file_picks_the_script_tests_not_every_service(tmp_path: Path) -> None:
    # changelog-check.mjs and changelog-fold.mjs read these files, and only the script tests drive them.
    root = tree(tmp_path)
    script_tests(root, {"test_tool.py": "def test_tool(): pass\n"})
    py, _, _ = pick(["changelog/documents-reading-layer.json"], root)
    assert sorted(py) == ["scripts/tests/test_tool.py"]


def test_a_docs_app_file_picks_the_docs_build_and_no_python_test(tmp_path: Path) -> None:
    # apps/docs has no test files: its `build` script (links, tables, icons, then next build) is its only check. No
    # selection key names a job that is not a test file yet, so the key is pinned here as (cwd, script).
    root = tree(tmp_path)
    picked = {}
    for path in ("apps/docs/src/app/api/search/route.ts", "apps/docs/scripts/check-links.mjs"):
        py, node, _ = pick([path], root)
        picked[path] = (sorted(py), node)
    assert picked == dict.fromkeys(picked, ([], [("apps/docs", "build")]))


def test_a_deploy_file_picks_the_script_tests_that_drive_deploy_not_every_service(tmp_path: Path) -> None:
    root = tree(tmp_path)
    script_tests(
        root,
        {
            "test_stg_deploy.py": 'SCRIPT = "deploy/fly/stg_deploy.sh"\n\ndef test_stg(): pass\n',
            "test_tool.py": "def test_tool(): pass\n",
        },
    )
    py, _, _ = pick(["deploy/fly/stg_deploy.sh"], root)
    assert sorted(py) == ["scripts/tests/test_stg_deploy.py"]


@pytest.mark.parametrize(
    ("changed", "import_line"),
    [
        ("packages/ops_plug/src/ops_plug/__init__.py", "from ops_plug import X\n"),
        ("packages/ops_plug/src/ops_plug/testing.py", "from ops_plug.testing import fake\n"),
    ],
    ids=["the package itself", "the package's testing helpers"],
)
def test_a_service_that_imports_a_package_only_in_its_tests_depends_on_it(
    tmp_path: Path, changed: str, import_line: str
) -> None:
    files = {
        "packages/ops_plug/src/ops_plug/__init__.py": "X = 1\n",
        "packages/ops_plug/src/ops_plug/testing.py": "def fake() -> None: ...\n",
        "services/k-service/src/k/x.py": "K = 1\n",
        "services/k-service/tests/test_plugins.py": import_line,
    }
    for name, text in files.items():
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    assert "services/k-service" in dependants("packages/ops_plug", tmp_path), "its tests import the package"
    py, _, _ = pick([changed], tmp_path)
    assert "services/k-service/tests/test_plugins.py" in py
