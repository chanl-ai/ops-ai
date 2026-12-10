"""scripts/staging_order.py and the plan step of deploy-staging.yml, by failure mode: a develop push whose full run took
longer than a newer push's deploys its older commit over the newer one; a deploy that cannot read what staging runs, or
a newer or diverged commit, is skipped as if it were older; a deploy started by hand is held back by the order rule."""

from __future__ import annotations

import json
import os
import subprocess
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


def releases(tmp: Path, *rows: tuple[str, str]) -> Path:
    """fly releases --json, newest first: (status, image tag) per row."""
    path = tmp / f"releases-{len(list(tmp.glob('releases-*.json')))}.json"
    listing = [
        {"Version": len(rows) - i, "Status": status, "ImageRef": f"registry.fly.io/ops-stg:{tag}"}
        for i, (status, tag) in enumerate(rows)
    ]
    path.write_text(json.dumps(listing))
    return path


def order(repo: Path, sha: str, listing: Path) -> dict[str, str]:
    out = subprocess.run(
        ["python3", str(SCRIPT)],
        cwd=repo,
        env={**os.environ, "SHA": sha, "RELEASES": str(listing)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_a_deploy_is_skipped_only_when_staging_runs_that_commit_or_a_later_one(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    c = history(repo)
    short = {name: sha[:8] for name, sha in c.items()}
    # Staging runs c: the older commits a and b, and c itself, are already in it.
    on_c = releases(tmp_path, ("complete", short["c"]), ("complete", short["a"]))
    for name in ("a", "b", "c"):
        assert order(repo, c[name], on_c)["state"] == "contained", name
    # Staging runs a: b, c and d are newer.
    on_a = releases(tmp_path, ("complete", short["a"]))
    for name in ("b", "c", "d"):
        assert order(repo, c[name], on_a)["state"] == "proceed", name
    # d is on another branch: it is not in c, and b is not in d, so neither deploy is older than the other.
    assert order(repo, c["d"], on_c)["state"] == "proceed"
    assert order(repo, c["b"], releases(tmp_path, ("complete", short["d"])))["state"] == "proceed"
    assert order(repo, c["a"], releases(tmp_path, ("complete", short["d"])))["state"] == "contained"
    # A release that failed never ran, so it says nothing about what staging runs.
    failed_on_top = releases(tmp_path, ("failed", short["c"]), ("complete", short["a"]))
    assert order(repo, c["b"], failed_on_top)["state"] == "proceed"
    # What staging runs cannot be read as a commit: the deploy goes on.
    for tag in ("deployment-01HXYZ", "deadbeef"):
        assert order(repo, c["a"], releases(tmp_path, ("complete", tag)))["state"] == "unknown", tag
    assert order(repo, c["a"], releases(tmp_path))["state"] == "unknown"


def _plan_run(
    repo: Path, manual: str, asked: str, listing: Path, *, fly_exit: int = 0, image_tag: str = ""
) -> dict[str, str]:
    """The plan step of deploy-staging.yml, run as the runner runs it (strict bash) in `repo`, with the repo's scripts
    and a flyctl that prints `listing` for `releases` and the image `image_tag` for `image show`."""
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["deploy"]["steps"]
    run = next(s for s in steps if s.get("id") == "plan")["run"]
    tmp_path = repo.parent
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fly = bin_dir / "flyctl"
    fly.write_text(
        f"#!/bin/sh\n[ {fly_exit} = 0 ] || exit {fly_exit}\n"
        f'case "$1" in\n  releases) cat "{listing}" ;;\n'
        f'  image) [ -n "{image_tag}" ] || exit 2; echo \'{{"Tag": "{image_tag}"}}\' ;;\n  *) exit 2 ;;\nesac\n'
    )
    fly.chmod(0o755)
    out = tmp_path / "github_output"
    out.write_text("")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "ASKED": asked,
        "HOLD": "",
        "MANUAL": manual,
        "STG_APP": "ops-stg",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_ENV": str(tmp_path / "github_env"),
    }
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", run], cwd=repo, env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)


def test_the_deploy_step_skips_an_older_commit_unless_started_by_hand_or_staging_is_unreadable(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    c = history(repo)
    (repo / "scripts").symlink_to(ROOT / "scripts")
    on_c = releases(tmp_path, ("complete", c["c"][:8]))
    # A develop push whose run finished after a newer commit deployed.
    older = _plan_run(repo, "false", c["a"], on_c)
    assert (older["go"], older["ahead"]) == ("false", "true"), older
    assert c["c"][:8] in older["note"], older
    # The newer commit, and a run that deploys by hand, go ahead.
    assert _plan_run(repo, "false", c["c"], releases(tmp_path, ("complete", c["a"][:8])))["go"] == "true"
    manual = _plan_run(repo, "true", c["a"], on_c)
    assert (manual["go"], manual["ahead"]) == ("true", "false"), manual
    # fly cannot list the releases: the deploy goes on rather than staying where it is.
    unreadable = _plan_run(repo, "false", c["a"], on_c, fly_exit=1)
    assert (unreadable["go"], unreadable["ahead"]) == ("true", "false"), unreadable


def test_a_rolled_back_staging_is_judged_by_the_image_it_runs_not_by_its_releases(tmp_path: Path) -> None:
    # `fly machine update` puts the older image back and adds no release, so the newest complete release still names
    # the commit that was rolled back. b is newer than the image staging runs (a), so its deploy goes ahead.
    repo = tmp_path / "repo"
    c = history(repo)
    (repo / "scripts").symlink_to(ROOT / "scripts")
    still_on_c = releases(tmp_path, ("complete", c["c"][:8]), ("complete", c["a"][:8]))
    plan = _plan_run(repo, "false", c["b"], still_on_c, image_tag=c["a"][:8])
    assert (plan["go"], plan["ahead"]) == ("true", "false"), plan
