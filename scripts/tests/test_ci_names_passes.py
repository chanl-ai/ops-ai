"""CI's pytest logs name every passing test (DL9), so a criterion can be proven from the run at a commit.

The pm hub's proof reader counts a Python test as proven only from a `PASSED <path>::<test>` line in the log of a CI
job at the merge commit; pytest's default report names failures alone, so a green job proved nothing it could read.
The jobs the reader reads are `service`, `package` and `repo` (ci.yml), through the make recipes they call.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github/workflows/ci.yml"
READ_JOBS = ("service", "package", "repo")
# A -r on the command line replaces PYTEST_ADDOPTS's: pytest keeps the last one it reads.
OWN_REPORT = re.compile(r"\bpytest\b[^\n]*?\s-r[a-zA-Z]+")


def addopts() -> str:
    return yaml.safe_load(CI.read_text())["env"].get("PYTEST_ADDOPTS", "")


def test_a_passing_test_is_named_in_the_form_the_proof_reader_reads(tmp_path):
    # A suite whose own config sets a report (documents-service and files-service keep -rfs for their skips).
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "-q -rfs"\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("def test_named():\n    pass\n")
    env = {**os.environ, "PYTEST_ADDOPTS": addopts()}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert re.search(r"^PASSED tests/test_a\.py::test_named$", done.stdout, re.M), done.stdout


def test_no_recipe_the_reader_reads_sets_its_own_report():
    workflow = yaml.safe_load(CI.read_text())["jobs"]
    sources = {
        f"ci.yml job {job}": "\n".join(step.get("run", "") for step in workflow[job]["steps"]) for job in READ_JOBS
    }
    for path in [*ROOT.glob("services/*/Makefile"), ROOT / "make/python.mk", ROOT / "make/sdk.mk"]:
        sources[str(path.relative_to(ROOT))] = path.read_text()
    hits = [f"{name}: {m.group(0).strip()}" for name, text in sources.items() for m in OWN_REPORT.finditer(text)]
    assert not hits, (
        "a -r here hides the passes CI must name; set it in the suite's pytest addopts instead:\n" + "\n".join(hits)
    )
