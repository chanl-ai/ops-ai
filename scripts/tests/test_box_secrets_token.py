"""scripts/box-secrets-token.sh gives one box its own read-only secrets token. The token must reach the box without
being printed or written into a script, and a box that already holds one keeps it unless FORCE=1, so a box never
silently ends up with two live tokens."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-secrets-token.sh"


def give_token(tmp_path: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    (home / "box" / "bin").mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(exist_ok=True)
    # The box: the command after `--` runs with the box's home.
    (bin_dir / "sprite").write_text(
        f'#!/usr/bin/env bash\nwhile [ "$1" != "--" ]; do shift; done; shift; HOME="{home}" exec "$@"\n'
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OPS_BOX_TOKEN_CMD": "echo minted-{project}-{config}-{name}",
        "OPS_BOX_SECRETS_RUN": 'exec env FROM_SECRETS="$(cat ~/box/secrets-token)" "$@"',
        "OPS_BOX_SECRETS_INSTALL": "touch ~/box/bin/manager",
        **extra,
    }
    return subprocess.run(["bash", str(SCRIPT), "ops-ai-box-1"], env=env, capture_output=True, text=True, check=False)


def test_the_token_lands_on_the_box_private_and_unprinted_and_is_not_replaced_silently(tmp_path: Path) -> None:
    token = "minted-ops-ai-dev-ops-ai-box-1"
    out = give_token(tmp_path)
    assert out.returncode == 0, out.stderr
    box = tmp_path / "home" / "box"
    assert (box / "secrets-token").read_text().strip() == token
    assert stat.S_IMODE((box / "secrets-token").stat().st_mode) == 0o600
    assert token not in out.stdout + out.stderr + (box / "secrets-run").read_text()
    assert (box / "bin" / "manager").exists()
    ran = subprocess.run(
        [str(box / "secrets-run"), "sh", "-c", 'echo "$FROM_SECRETS"'],
        env={**os.environ, "HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.stdout.strip() == token, ran.stderr

    again = give_token(tmp_path, OPS_BOX_TOKEN_CMD="echo second")
    assert again.returncode == 1 and "FORCE=1" in again.stderr, again.stderr
    assert (box / "secrets-token").read_text().strip() == token
