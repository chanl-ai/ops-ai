"""install-oasdiff.sh: a program that cannot run is not an installed one, and two installs share nothing."""

from __future__ import annotations

import os
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "scripts" / "install-oasdiff.sh"


def install(case: Path, *, program: str | None) -> tuple[int, list[str]]:
    """Runs the installer with `program` already where it installs, and a curl that only notes where it was told to
    write. Returns the exit code and those places."""
    case.mkdir(exist_ok=True)
    asked = case / "asked"
    tools = case / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "curl").write_text(f'#!/usr/bin/env bash\necho "$4" >> {asked}\necho made-up > "$4"\n')
    (tools / "curl").chmod(0o755)
    env = {**os.environ, "OPS_TOOLS_DIR": str(case / "cache"), "PATH": f"{tools}:{os.environ['PATH']}"}
    where = subprocess.run(["bash", str(INSTALL), "--where"], env=env, capture_output=True, text=True, check=True)
    path = Path(where.stdout.strip())
    if program is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(program)
        path.chmod(0o755)
    out = subprocess.run(["bash", str(INSTALL)], env=env, capture_output=True, text=True, check=False)
    return out.returncode, asked.read_text().split() if asked.exists() else []


def test_a_program_that_cannot_run_is_fetched_again_and_a_working_one_is_kept(tmp_path: Path) -> None:
    code, asked = install(tmp_path / "works", program="#!/usr/bin/env bash\necho 'oasdiff version 1.46.0'\n")
    assert (code, asked) == (0, [])

    # Half a download, or a program built for another machine.
    code, asked = install(tmp_path / "broken", program="not a program\n\0")
    assert len(asked) == 1 and code != 0, (code, asked)


def test_two_installs_download_into_folders_of_their_own(tmp_path: Path) -> None:
    case = tmp_path / "twice"
    install(case, program=None)
    code, asked = install(case, program=None)

    # The made-up download does not match the checksum, so both fail and nothing is left behind.
    assert code != 0 and len({Path(to).parent for to in asked}) == 2, asked
    assert [p.name for p in (case / "cache").rglob("*") if p.name.startswith("download")] == []


def test_a_download_with_a_wrong_checksum_is_refused_and_leaves_no_program(tmp_path: Path) -> None:
    # A local archive that unpacks and runs, so only its checksum stands between it and the cache folder.
    program = tmp_path / "oasdiff"
    program.write_text("#!/usr/bin/env bash\necho 'oasdiff version 1.46.0'\n")
    program.chmod(0o755)
    archive = tmp_path / "release.tar.gz"
    with tarfile.open(archive, "w:gz") as packed:
        packed.add(program, arcname="oasdiff")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "curl").write_text(f'#!/usr/bin/env bash\ncp {archive} "$4"\n')
    (tools / "curl").chmod(0o755)
    env = {**os.environ, "OPS_TOOLS_DIR": str(tmp_path / "cache"), "PATH": f"{tools}:{os.environ['PATH']}"}

    out = subprocess.run(["bash", str(INSTALL)], env=env, capture_output=True, text=True, check=False)

    assert out.returncode != 0 and "does not match its pinned checksum" in out.stderr, (out.returncode, out.stderr)
    assert [p.name for p in (tmp_path / "cache").rglob("oasdiff")] == []
