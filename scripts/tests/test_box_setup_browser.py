"""scripts/box-setup.sh, the browser step: install Chromium when the one Playwright asks for is missing."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETUP = (ROOT / "scripts" / "box-setup.sh").read_text()

# What the installed Playwright wants: the install locations its own dry run prints.
WANTED = ("chromium-1254", "ffmpeg-1013", "chromium_headless_shell-1254")
SYSTEM_PATH = "/usr/bin:/bin"


def browser_step() -> str:
    """The lines of the step as the box runs them, from its `step "browser"` to the next `done_step`."""
    start = SETUP.index('step "browser"')
    return SETUP[start : SETUP.index("done_step", start)]


def run_script(
    tmp_path: Path, cached: tuple[str, ...], dry_run_error: str | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Runs the step with `cached` folders in the Playwright cache and a pnpm that reports WANTED from a dry run, or
    fails it with `dry_run_error`, and logs an install; returns the run and the installs it was asked for."""
    home, bin_dir, calls = tmp_path / "home", tmp_path / "bin", tmp_path / "calls"
    cache = home / ".cache" / "ms-playwright"
    for name in cached:
        (cache / name).mkdir(parents=True)
    bin_dir.mkdir()
    locations = "".join(
        f'echo "Tool"; echo "  Install location:    {cache}/{name}"; echo "  Download url: x"\n' for name in WANTED
    )
    pnpm = bin_dir / "pnpm"
    dry_run = f'echo "{dry_run_error}" >&2; exit 1' if dry_run_error else locations
    pnpm.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *--dry-run*) {dry_run} ;;\n"
        f'  *"install --with-deps"*) echo install >> "{calls}" ;;\n'
        "esac\n"
    )
    pnpm.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(
        "set -e\n"
        "step() { :; }\ndone_step() { :; }\n"
        'die() { echo "$*" >&2; exit 9; }\n'
        f'BOX="{tmp_path / "box"}"\nmkdir -p "$BOX"\n' + browser_step()
    )
    done = subprocess.run(
        ["/bin/sh", str(script)],
        env={"PATH": f"{bin_dir}:{SYSTEM_PATH}", "HOME": str(home)},
        capture_output=True,
        text=True,
        check=False,
    )
    return done, calls.read_text().split() if calls.exists() else []


def run_step(tmp_path: Path, cached: tuple[str, ...]) -> list[str]:
    done, installs = run_script(tmp_path, cached)
    assert done.returncode == 0, done.stderr
    return installs


def test_an_older_chromium_in_the_cache_does_not_count(tmp_path: Path) -> None:
    """After an install brought a newer Playwright, the cache still held the older Chromium: the step saw a chromium
    folder, skipped the install, and the walk then failed with a missing browser."""
    assert run_step(tmp_path, ("chromium-1187",)) == ["install"]


def test_the_browsers_playwright_asks_for_are_not_installed_again(tmp_path: Path) -> None:
    assert run_step(tmp_path, WANTED) == []


def test_a_failed_dry_run_stops_the_step_with_its_own_message(tmp_path: Path) -> None:
    """The dry run's error went to /dev/null, so a Playwright that could not run looked like a cache with nothing
    missing, and the box went on to a walk with no browser."""
    done, installs = run_script(tmp_path, WANTED, dry_run_error="playwright: cannot find module")
    assert done.returncode == 9 and "playwright: cannot find module" in done.stderr and installs == []
