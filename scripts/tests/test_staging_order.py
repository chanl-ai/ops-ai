"""scripts/staging_order.py and the plan step of deploy-staging.yml, by failure mode: a develop push whose full run took
longer than a newer push's deploys its older commit over the newer one; a staging that was rolled back is judged by a
release it no longer runs; a deploy that cannot read what staging runs is skipped as if it were older; a deploy started
by hand is held back by the order rule."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/staging_order.py"
WORKFLOW = ROOT / ".github/workflows/deploy-staging.yml"


def git(repo: Path, *args: str) -> str:
    ident = ("-c", "user.name=t", "-c", "user.email=t@t")
    done = subprocess.run(["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def history(repo: Path) -> dict[str, str]:
    """a <- b <- c on main, and d on its own branch off a. Returns each commit's full sha."""
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    shas = {}
    for name in ("a", "b", "c"):
        git(repo, "commit", "-q", "--allow-empty", "-m", name)
        shas[name] = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "-c", "side", shas["a"])
    git(repo, "commit", "-q", "--allow-empty", "-m", "d")
    shas["d"] = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    return shas


def image_of(tag: str) -> str:
    """The body of a flyctl that answers `image show --json` with an image tagged `tag`."""
    return f"echo '{json.dumps({'Registry': 'registry.fly.io', 'Repository': 'ops-stg', 'Tag': tag})}'"


def flyctl(tmp: Path, body: str) -> Path:
    """A directory holding a `flyctl` that runs `body`; put it first on PATH."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "flyctl"
    stub.write_text(f"#!/bin/sh\n{body}\n")
    stub.chmod(0o755)
    return bin_dir


def order(repo: Path, sha: str, body: str, **extra: str) -> dict[str, str]:
    env = {**os.environ, "SHA": sha, "STG_APP": "ops-stg", **extra}
    env["PATH"] = f"{flyctl(repo.parent, body)}{os.pathsep}{env['PATH']}"
    out = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=True
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_a_deploy_is_skipped_only_when_staging_runs_that_commit_or_a_later_one(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    c = history(repo)
    short = {name: sha[:8] for name, sha in c.items()}
    # Staging runs c: the older commits a and b, and c itself, are already in it.
    for name in ("a", "b", "c"):
        assert order(repo, c[name], image_of(short["c"]))["state"] == "contained", name
    # Staging runs a: b, c and d are newer.
    for name in ("b", "c", "d"):
        assert order(repo, c[name], image_of(short["a"]))["state"] == "proceed", name
    # d is on another branch: it is not in c, and b is not in d, so neither deploy is older than the other.
    assert order(repo, c["d"], image_of(short["c"]))["state"] == "proceed"
    assert order(repo, c["b"], image_of(short["d"]))["state"] == "proceed"
    assert order(repo, c["a"], image_of(short["d"]))["state"] == "contained"
    # The image JSON is an object, or a list whose first row is the app's image.
    assert order(repo, c["a"], f'echo \'[{{"Tag": "{short["c"]}"}}]\'')["state"] == "contained"


def _plan_run(repo: Path, manual: str, asked: str, fly: str, **extra: str) -> dict[str, str]:
    """The plan step of deploy-staging.yml, run as the runner runs it (strict bash) in `repo`, with the repo's scripts
    and a flyctl that runs `fly`."""
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["deploy"]["steps"]
    run = next(s for s in steps if s.get("id") == "plan")["run"]
    tmp_path = repo.parent
    out = tmp_path / "github_output"
    out.write_text("")
    env = {
        **os.environ,
        "PATH": f"{flyctl(tmp_path, fly)}{os.pathsep}{os.environ['PATH']}",
        "ASKED": asked,
        "HOLD": "",
        "MANUAL": manual,
        "STG_APP": "ops-stg",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_ENV": str(tmp_path / "github_env"),
        **extra,
    }
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", run], cwd=repo, env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)


def test_the_deploy_step_skips_an_older_commit_unless_started_by_hand(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    c = history(repo)
    (repo / "scripts").symlink_to(ROOT / "scripts")
    on_c = image_of(c["c"][:8])
    # A develop push whose run finished after a newer commit deployed.
    older = _plan_run(repo, "false", c["a"], on_c)
    assert (older["go"], older["ahead"]) == ("false", "true"), older
    assert c["c"][:8] in older["note"], older
    # The newer commit, and a run that deploys by hand, go ahead.
    assert _plan_run(repo, "false", c["c"], image_of(c["a"][:8]))["go"] == "true"
    manual = _plan_run(repo, "true", c["a"], on_c)
    assert (manual["go"], manual["ahead"]) == ("true", "false"), manual


def test_a_rolled_back_staging_is_judged_by_the_image_it_runs_not_by_its_releases(tmp_path: Path) -> None:
    # `fly machine update` puts the older image back and adds no release, so the newest complete release still names
    # the commit that was rolled back. b is newer than the image staging runs (a), so its deploy goes ahead.
    repo = tmp_path / "repo"
    c = history(repo)
    (repo / "scripts").symlink_to(ROOT / "scripts")
    releases = [{"Status": "complete", "ImageRef": f"registry.fly.io/ops-stg:{c['c'][:8]}"}]
    fly = (
        f"case \"$1\" in releases) echo '{json.dumps(releases)}' ;; image) {image_of(c['a'][:8])} ;; *) exit 2 ;; esac"
    )
    plan = _plan_run(repo, "false", c["b"], fly)
    assert (plan["go"], plan["ahead"]) == ("true", "false"), plan


def test_the_deploy_goes_ahead_when_the_order_cannot_be_judged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    c = history(repo)
    (repo / "scripts").symlink_to(ROOT / "scripts")
    unreadable = {
        "an image tagged by something other than a commit": image_of("deployment-01HXYZ"),
        "a commit this checkout never fetched": image_of("deadbeef"),
        "flyctl fails": "exit 1",
        "flyctl prints no JSON": "echo not-json",
        "flyctl hangs": "exec sleep 30",
    }
    for why, fly in unreadable.items():
        started = time.monotonic()
        plan = _plan_run(repo, "false", c["a"], fly, STAGING_ORDER_TIMEOUT="1")
        assert (plan["go"], plan["ahead"]) == ("true", "false"), (why, plan)
        # The hung flyctl sleeps for 30 seconds; the timeout gives up on it after one.
        assert time.monotonic() - started < 15, why
    # No flyctl at all (its install step failed): the script answers unknown, git is not even needed.
    empty = tmp_path / "empty"
    empty.mkdir()
    env = {"PATH": str(empty), "SHA": c["a"], "STG_APP": "ops-stg"}
    out = subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert out.stdout.startswith("state=unknown"), out.stdout
