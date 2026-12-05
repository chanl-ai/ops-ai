"""scripts/box-secrets-token.sh gives one box its own read-only secrets token, named after the box. The token must
reach the box without being printed, and a box must never be left with a live token it does not hold: a restore can drop
the file while the token stays live, and a failed write would leave the new one live."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-secrets-token.sh"
TOKEN = "minted-ops-ai-dev-ops-ai-box-1"


def give_token(tmp_path: Path, box_fails_on: str = "") -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Runs the script against a fake box, whose exec exits 7 when its command contains `box_fails_on` (any command
    for "*"), and a fake secrets manager that logs each mint and revoke. Returns the run and the manager's log."""
    home, bin_dir, log = tmp_path / "home", tmp_path / "bin", tmp_path / "manager.log"
    (home / "box" / "bin").mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(exist_ok=True)
    fails = f'case "$*" in *{box_fails_on}*) exit 7 ;; esac; ' if box_fails_on else ""
    sprite = f'while [ "$1" != "--" ]; do shift; done; shift; {fails}HOME="{home}" exec "$@"'
    (bin_dir / "sprite").write_text(f"#!/usr/bin/env bash\n{sprite}\n")
    (bin_dir / "sprite").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OPS_BOX_TOKEN_CMD": f'echo "mint {{name}}" >>"{log}"; echo minted-{{project}}-{{config}}-{{name}}',
        "OPS_BOX_TOKEN_REVOKE_CMD": f'echo "revoke {{name}}" >>"{log}"',
        "OPS_BOX_SECRETS_RUN": 'exec env FROM_SECRETS="$(cat ~/box/secrets-token)" "$@"',
    }
    out = subprocess.run(["bash", str(SCRIPT), "ops-ai-box-1"], env=env, capture_output=True, text=True, check=False)
    return out, (log.read_text().splitlines() if log.exists() else [])


def test_the_token_lands_on_the_box_private_and_unprinted(tmp_path: Path) -> None:
    out, _ = give_token(tmp_path)
    assert out.returncode == 0, out.stderr
    box = tmp_path / "home" / "box"
    assert (box / "secrets-token").read_text().strip() == TOKEN
    assert stat.S_IMODE((box / "secrets-token").stat().st_mode) == 0o600
    assert TOKEN not in out.stdout + out.stderr + (box / "secrets-run").read_text()
    ran = subprocess.run(
        [str(box / "secrets-run"), "sh", "-c", 'echo "$FROM_SECRETS"'],
        env={**os.environ, "HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.stdout.strip() == TOKEN, ran.stderr


def test_a_box_that_lost_its_token_file_gets_its_old_token_revoked_before_a_new_one(tmp_path: Path) -> None:
    """A base-checkpoint restore drops ~/box/secrets-token while the token stays live in the manager."""
    give_token(tmp_path)
    (tmp_path / "home" / "box" / "secrets-token").unlink()
    out, calls = give_token(tmp_path)
    assert out.returncode == 0, out.stderr
    assert calls[-2:] == ["revoke ops-ai-box-1", "mint ops-ai-box-1"], calls


def test_a_box_that_cannot_take_the_token_leaves_no_live_token(tmp_path: Path) -> None:
    """Unreachable from the start: nothing is minted. Failing on the write: the new token is revoked."""
    for fails_on, expected_last in (("*", None), ("secrets-token.part", "revoke ops-ai-box-1")):
        out, calls = give_token(tmp_path / fails_on.strip("*").replace(".", "-"), box_fails_on=fails_on)
        assert out.returncode != 0
        if expected_last is None:
            assert "mint ops-ai-box-1" not in calls, calls
        else:
            assert "mint ops-ai-box-1" in calls and calls[-1] == expected_last, calls
        assert TOKEN not in out.stdout + out.stderr
