"""scripts/box-stack.sh box_browser: install the Chromium a checkout's Playwright asks for when it is missing. Box
setup calls it for ~/ops-ai; the use-case run calls it for ~/uc (tests/test_sprite_lane.py runs that path)."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "scripts" / "box-stack.sh"
SETUP = (ROOT / "scripts" / "box-setup.sh").read_text()

# What the installed Playwright wants: the install locations its own dry run prints.
WANTED = ("chromium-1254", "ffmpeg-1013", "chromium_headless_shell-1254")
SYSTEM_PATH = "/usr/bin:/bin"

# A pnpm that answers a dry run as asked and logs the folder each install was asked for, whether the function entered
# the folder or named it with -C or --dir.
PNPM = """#!/bin/sh
dir=$PWD; prev=
for a in "$@"; do
  case "$prev" in -C|--dir) dir=$a ;; esac
  case "$a" in --dir=*) dir=${a#--dir=} ;; esac
  prev=$a
done
case "$*" in
  *--dry-run*) @DRY_RUN@ ;;
  *install*) echo "$dir" >> "@CALLS@"; exit @INSTALL_RC@ ;;
esac
"""


def run_box_browser(
    tmp_path: Path, cached: tuple[str, ...], *, dry_run: str = "names", error: str = "", install_rc: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[Path]]:
    """Runs box_browser on a checkout with `cached` folders in the Playwright cache. `dry_run` is "names" (the dry run
    names WANTED), "fails" (it exits 1 saying `error`) or "silent" (it exits 0 and names nothing). Returns the run and
    the folders it was asked to install in."""
    home, bin_dir, calls, checkout = tmp_path / "home", tmp_path / "bin", tmp_path / "calls", tmp_path / "checkout"
    cache = home / ".cache" / "ms-playwright"
    for name in cached:
        (cache / name).mkdir(parents=True)
    for d in (bin_dir, checkout, home, home / "box"):  # ~/box is where a box keeps its logs
        d.mkdir(parents=True, exist_ok=True)
    locations = "".join(
        f'echo "Tool"; echo "  Install location:    {cache}/{name}"; echo "  Download url: x"; ' for name in WANTED
    )
    answers = {
        "names": locations + "exit 0",
        "fails": f'echo "{error}" >&2; exit 1',
        "silent": 'echo "Playwright has nothing to report"; exit 0',
    }
    pnpm = bin_dir / "pnpm"
    pnpm.write_text(
        PNPM.replace("@DRY_RUN@", answers[dry_run])
        .replace("@CALLS@", str(calls))
        .replace("@INSTALL_RC@", str(install_rc))
    )
    pnpm.chmod(0o755)
    # Sourced, not run with an argument: the file's mode block reads $1 and would start the stack.
    done = subprocess.run(
        ["bash", "-c", 'source "$STACK" && box_browser "$CHECKOUT"'],
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}:{SYSTEM_PATH}", "HOME": str(home), "STACK": str(STACK), "CHECKOUT": str(checkout)},
        capture_output=True,
        text=True,
        check=False,
    )
    return done, [Path(p).resolve() for p in calls.read_text().split()] if calls.exists() else []


def test_an_older_chromium_in_the_cache_does_not_count(tmp_path: Path) -> None:
    """After an install brought a newer Playwright, the cache still held the older Chromium: the step saw a chromium
    folder, skipped the install, and the walk then failed with a missing browser."""
    done, installs = run_box_browser(tmp_path, ("chromium-1187",))
    assert done.returncode == 0, done.stderr
    assert installs == [(tmp_path / "checkout").resolve()]


def test_the_browsers_playwright_asks_for_are_not_installed_again(tmp_path: Path) -> None:
    done, installs = run_box_browser(tmp_path, WANTED)
    assert done.returncode == 0, done.stderr
    assert installs == []


def test_a_failed_dry_run_stops_the_step_with_its_own_message(tmp_path: Path) -> None:
    """The dry run's error went to /dev/null, so a Playwright that could not run looked like a cache with nothing
    missing, and the box went on to a walk with no browser."""
    done, installs = run_box_browser(tmp_path, WANTED, dry_run="fails", error="playwright: cannot find module")
    assert done.returncode != 0 and "playwright: cannot find module" in done.stderr, done.stderr
    assert installs == []


def test_a_dry_run_that_names_no_browser_is_a_failure_not_a_cache_with_nothing_missing(tmp_path: Path) -> None:
    """A Playwright that prints its locations in another form, or a filter that matches no package, exits 0 with no
    install location. The step then found nothing missing, and any older chromium folder in the cache let it pass."""
    control, _ = run_box_browser(tmp_path / "control", ("chromium-1187",))
    assert control.returncode == 0, control.stderr  # the same cache with a dry run that names its browsers is fine
    done, installs = run_box_browser(tmp_path / "silent", ("chromium-1187",), dry_run="silent")
    assert done.returncode != 0 and done.stderr.strip(), (done.returncode, done.stderr)
    assert installs == []


def test_setup_installs_the_browser_through_box_browser_and_stops_when_it_fails(tmp_path: Path) -> None:
    """Runs box-setup.sh's browser step with box_browser recording its call: the step must hand it the checkout folder
    and not carry a copy of the dry run, and setup must stop when it fails."""
    start = SETUP.index('step "browser"')
    body = SETUP[start : SETUP.index("done_step", start)]
    repo, calls, bin_dir = tmp_path / "repo", tmp_path / "calls", tmp_path / "bin"
    repo.mkdir()
    bin_dir.mkdir()
    (bin_dir / "pnpm").write_text("#!/bin/sh\nexit 1\n")  # a copy of the step left in setup would die on this
    (bin_dir / "pnpm").chmod(0o755)
    head = (
        "set -euo pipefail\n"
        'step() { :; }; done_step() { :; }; die() { echo "died: $*" >&2; exit 1; }\n'
        f'box_browser() {{ echo "$*" >> "{calls}"; return "${{BROWSER_RC:-0}}"; }}\n'
        f'REPO="{repo}"; BOX="{tmp_path}"\n'
    )
    env = {"PATH": f"{bin_dir}:{SYSTEM_PATH}", "HOME": str(tmp_path)}
    ok = subprocess.run(
        ["bash", "-c", head + body + "echo after\n"], env=env, capture_output=True, text=True, check=False
    )
    assert ok.returncode == 0 and "after" in ok.stdout, ok.stdout + ok.stderr
    assert calls.read_text().split() == [str(repo)]
    failed = subprocess.run(
        ["bash", "-c", head + body + "echo after\n"],
        env={**env, "BROWSER_RC": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0 and "after" not in failed.stdout, failed.stdout + failed.stderr
