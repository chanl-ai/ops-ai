"""make/box.mk hands what the caller typed to scripts/sprite-lane.sh as data, never as shell text."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = '/work" ; touch pwned ; echo "'


def make_box(tmp_path: Path, *args: str) -> list[str]:
    """Runs a box target against a sprite-lane.sh that only writes down the arguments it got, one per line."""
    stub = tmp_path / "scripts" / "sprite-lane.sh"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(f'printf "%s\\n" "$@" > "{tmp_path / "args"}"\n')
    out = subprocess.run(
        ["make", "-s", "-f", str(ROOT / "make" / "box.mk"), f"ROOT={tmp_path}", *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    return (tmp_path / "args").read_text().splitlines()


def test_a_quote_in_a_value_reaches_the_box_script_as_text_and_runs_nothing(tmp_path: Path) -> None:
    """ROUTES, AS, WIDTHS, UC and the rest were pasted into the recipe inside quotes, so a `"` in a value closed the
    quote and the rest ran in the caller's shell."""
    walked = make_box(tmp_path, "box-walk", "NAME=ops-ai-box-1", f"ROUTES={PAYLOAD}", f"AS={PAYLOAD}")
    assert walked == ["walk", "ops-ai-box-1", PAYLOAD, PAYLOAD, "1440,390"], walked
    ran = make_box(tmp_path, "box-usecases", "NAME=ops-ai-box-1", f"UC={PAYLOAD}", f"BRANCH={PAYLOAD}")
    assert ran == ["usecases", "ops-ai-box-1", PAYLOAD, PAYLOAD, ""], ran
    assert not (tmp_path / "pwned").exists()
