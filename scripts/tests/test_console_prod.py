"""The production console's rebuild (scripts/console-prod.sh), by failure mode: a file edited again after a build is
served from that build, when the stamp holds the names of the changed files and not what is in them; and a start that
changed nothing builds again, which takes minutes. A stand-in pnpm notes each build."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_console_is_built_again_for_every_edit_and_only_then(tmp_path: Path) -> None:
    repo, tools, builds = tmp_path / "repo", tmp_path / "bin", tmp_path / "builds"
    src = repo / "apps/console/src"
    src.mkdir(parents=True)
    tools.mkdir()
    (tools / "pnpm").write_text(
        '#!/bin/sh\ncase "$*" in *"next build") mkdir -p apps/console/.next; echo x >>"$BUILDS" ;; esac\n'
    )
    (tools / "pnpm").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "NEXT_PUBLIC_"))}
    env |= {"PATH": f"{tools}:{env['PATH']}", "HOME": str(tmp_path), "BUILDS": str(builds)}

    def git(*args: str) -> None:
        who = ("-c", "user.name=t", "-c", "user.email=t@t.example")
        subprocess.run(["git", *who, *args], cwd=repo, env=env, check=True)

    def built() -> bool:
        """Whether a start built the console first."""
        before = builds.read_text() if builds.exists() else ""
        subprocess.run(["bash", str(ROOT / "scripts/console-prod.sh"), "3016"], cwd=repo, env=env, check=True)
        return builds.read_text() != before

    (repo / ".gitignore").write_text(".next/\n")
    (src / "page.tsx").write_text("one")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "x")
    assert (built(), built()) == (True, False)

    for step, name, text in [
        ("a first edit", "page.tsx", "two"),
        ("a second edit to the same file", "page.tsx", "six"),
        ("a new folder", "new/a file.tsx", "one"),
        ("a second edit to a new file", "new/a file.tsx", "two"),
        ("another file in the new folder", "new/b.tsx", "one"),
    ]:
        (src / name).parent.mkdir(exist_ok=True)
        (src / name).write_text(text)
        assert built(), f"{step} is served from the old build"
        assert not built(), f"nothing changed after {step}, and the console was built again"

    (src / "link.tsx").symlink_to(tmp_path / "nowhere")
    assert built() and not built(), "a new link with nothing behind it is not seen, or builds every time"

    (src / "new/b.tsx").unlink()
    (src / "page.tsx").unlink()
    assert built(), "a deleted file is served from the old build"
