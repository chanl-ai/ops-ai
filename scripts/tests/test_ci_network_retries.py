"""The CI steps that fetch over the network ride out an outage of a few minutes at packages.microsoft.com or Docker Hub.

The stand-ins below replace sudo, apt-get, curl, docker and sleep on PATH, so no test installs, pulls or waits. The 403
text is what apt printed on a runner on 2026-12-11; the 500 and the timeout are what Docker Hub answered the same day.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "scripts" / "install-sql-server-driver.sh"
SETUP_ACTION = ROOT / ".github" / "actions" / "setup" / "action.yml"

MICROSOFT = "https://packages.microsoft.com/ubuntu/24.04/prod"
APT_403_ON_INRELEASE = "\n".join(
    [
        f"Err:23 {MICROSOFT} noble InRelease",
        "  403  Forbidden [IP: 13.107.246.70 443]",
        f"E: Failed to fetch {MICROSOFT}/dists/noble/InRelease  403  Forbidden [IP: 13.107.246.70 443]",
        f"E: The repository '{MICROSOFT} noble InRelease' is no longer signed.",
    ]
)
APT_403_ON_THE_DEB = "\n".join(
    [
        f"Err:6 {MICROSOFT} noble/main amd64 msodbcsql18 amd64 18.7.2.1-1",
        "  403  Forbidden [IP: 13.107.253.70 443]",
        f"E: Failed to fetch {MICROSOFT}/pool/main/m/msodbcsql18/msodbcsql18_18.7.2.1-1_amd64.deb"
        "  403  Forbidden [IP: 13.107.253.70 443]",
        "E: Unable to fetch some archives, maybe run apt-get update or try with --fix-missing?",
    ]
)
DOCKER_HUB_500 = (
    ' mailpit Error Head "https://registry-1.docker.io/v2/axllent/mailpit/manifests/v1.27": '
    "received unexpected HTTP status: 500 Internal Server Error"
)


def stand_in(bin_dir: Path, name: str, body: str) -> None:
    exe = bin_dir / name
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o755)


def stand_ins(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """sleep logs the seconds it was asked for and returns at once; sudo runs only the apt-get stand-in beside it."""
    bin_dir, sleeps = tmp_path / "bin", tmp_path / "sleeps"
    bin_dir.mkdir(parents=True)
    stand_in(bin_dir, "sleep", f'echo "$1" >> "{sleeps}"\n')
    # The key step runs where the runner image lacks Microsoft's repository (a laptop); it must reach no network and
    # write nothing under /usr or /etc. gpg and tee are skipped after their piped input is drained.
    stand_in(bin_dir, "curl", "echo key\n")
    stand_in(
        bin_dir,
        "sudo",
        'while [ $# -gt 0 ]; do case "$1" in *=*) shift ;; *) break ;; esac; done\n'
        'case "$1" in apt-get|dpkg|rm|chown) exec "$@" ;; esac\n'
        "cat > /dev/null\n",
    )
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    return env, bin_dir, sleeps


def fake_apt(bin_dir: Path, tmp_path: Path, update_fails: int, install_fails: int) -> None:
    """apt-get whose first `update_fails` updates and first `install_fails` installs end in the 403 apt printed."""
    stand_in(
        bin_dir,
        "apt-get",
        f'echo "$*" >> "{tmp_path}/apt-calls"\n'
        'case " $* " in\n'
        f'  *" update "*) echo x >> "{tmp_path}/updates"; n=$(wc -l < "{tmp_path}/updates" | tr -d " ")\n'
        f"    if [ \"$n\" -le {update_fails} ]; then cat <<'EOF'\n{APT_403_ON_INRELEASE}\nEOF\n      exit 100; fi ;;\n"
        f'  *" install "*) echo x >> "{tmp_path}/installs"; n=$(wc -l < "{tmp_path}/installs" | tr -d " ")\n'
        f"    if [ \"$n\" -le {install_fails} ]; then cat <<'EOF'\n{APT_403_ON_THE_DEB}\nEOF\n      exit 100; fi ;;\n"
        "esac\n",
    )


def run_driver(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(DRIVER)], cwd=ROOT, env=env, capture_output=True, text=True, check=False)


def test_a_403_that_clears_on_the_fifth_try_ends_green_and_each_failed_try_names_the_status(tmp_path: Path) -> None:
    """17:03Z, 18:53Z and 20:07Z: the update answered 403, then the .deb did, for longer than 60 seconds of waiting."""
    env, bin_dir, sleeps = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=1, install_fails=3)

    out = run_driver(env)

    assert out.returncode == 0, out.stdout + out.stderr
    failed_tries = [ln for ln in out.stdout.splitlines() if ln.startswith("::warning::") and "retrying" in ln]
    assert len(failed_tries) == 4 and all("HTTP 403 Forbidden" in ln for ln in failed_tries), failed_tries
    assert sum(int(s) for s in sleeps.read_text().split()) > 60, "it must wait longer than the 20s and 40s it waited"


def test_a_403_that_never_clears_stops_after_all_tries_with_one_line_that_names_the_status(tmp_path: Path) -> None:
    env, bin_dir, sleeps = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=99, install_fails=0)

    out = run_driver(env)

    assert out.returncode == 1
    assert (tmp_path / "updates").read_text().count("x") == 6, "six tries"
    assert sum(int(s) for s in sleeps.read_text().split()) >= 240, "several minutes of waiting in all"
    last = out.stdout.strip().splitlines()[-1]
    assert last.startswith("::error::") and "SQL Server driver install" in last, last
    assert "6 tries" in last and "HTTP 403 Forbidden" in last, last


DRIVER_VERSION = "18.7.2.1-1"
SAVED_COPY_ENV = "OPS_MSSQL_DEB_CACHE"


def fake_dpkg(bin_dir: Path, tmp_path: Path, fails: bool) -> None:
    stand_in(bin_dir, "dpkg", f'echo "$*" >> "{tmp_path}/dpkg-calls"\nexit {1 if fails else 0}\n')


def saved_copy(tmp_path: Path) -> Path:
    cache = tmp_path / "driver-cache"
    cache.mkdir()
    for deb in (f"msodbcsql18_{DRIVER_VERSION}_amd64.deb", "unixodbc_2.3.12-1ubuntu0.24.04.1_amd64.deb"):
        (cache / deb).write_text("deb")
    return cache


def test_a_saved_copy_of_the_driver_installs_with_no_download_while_microsoft_answers_403(tmp_path: Path) -> None:
    """17:30Z: store-mssql platform-service got 403 on all six tries and #666 left the merge queue, though nothing in
    it had changed. A saved copy of the same version needs no answer from packages.microsoft.com."""
    env, bin_dir, _ = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=99, install_fails=99)
    fake_dpkg(bin_dir, tmp_path, fails=False)
    cache = saved_copy(tmp_path)

    out = run_driver({**env, SAVED_COPY_ENV: str(cache)})

    assert out.returncode == 0, out.stdout + out.stderr
    assert not (tmp_path / "apt-calls").exists(), (tmp_path / "apt-calls").read_text()
    dpkg = (tmp_path / "dpkg-calls").read_text()
    assert "-i" in dpkg and f"msodbcsql18_{DRIVER_VERSION}_amd64.deb" in dpkg, dpkg


def test_with_no_saved_copy_the_pinned_version_is_downloaded_into_the_folder_ci_saves(tmp_path: Path) -> None:
    """The saved copy is keyed on the version, so the download must be that version and land where the cache step
    picks it up; an unpinned install would save whatever Microsoft published that day under the old key."""
    env, bin_dir, _ = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=0, install_fails=0)
    cache = tmp_path / "empty-cache"

    out = run_driver({**env, SAVED_COPY_ENV: str(cache)})

    assert out.returncode == 0, out.stdout + out.stderr
    install = next(c for c in (tmp_path / "apt-calls").read_text().splitlines() if " install " in f" {c} ")
    assert f"msodbcsql18={DRIVER_VERSION}" in install, install
    assert f"Dir::Cache::archives={cache}" in install, install


def test_a_saved_copy_that_will_not_install_falls_back_to_the_download(tmp_path: Path) -> None:
    """A newer runner image can need a package the saved copy lacks; the job then downloads, as it did before."""
    env, bin_dir, _ = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=0, install_fails=0)
    fake_dpkg(bin_dir, tmp_path, fails=True)
    cache = saved_copy(tmp_path)

    out = run_driver({**env, SAVED_COPY_ENV: str(cache)})

    assert out.returncode == 0, out.stdout + out.stderr
    assert (tmp_path / "dpkg-calls").exists(), "the saved copy was never tried"
    assert (tmp_path / "installs").read_text().count("x") == 1, "the download did not run after the saved copy failed"


def test_a_driver_the_runner_image_already_has_is_kept_with_no_download_and_no_downgrade(tmp_path: Path) -> None:
    """A later image that ships a newer msodbcsql18 would turn the pinned install into a downgrade, which apt -y
    refuses; any installed 18.x opens the store's connections."""
    env, bin_dir, _ = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=99, install_fails=99)
    stand_in(
        bin_dir,
        "dpkg-query",
        'case "$*" in *msodbcsql18*) echo "install ok installed 18.8.1.1-1"; exit 0;; esac\nexit 1\n',
    )

    out = run_driver(env)

    assert out.returncode == 0, out.stdout + out.stderr
    assert not (tmp_path / "apt-calls").exists(), (tmp_path / "apt-calls").read_text()
    assert "18.8.1.1-1" in out.stdout, out.stdout


def _driver_copy_key(tmp_path: Path, image: str | None) -> str:
    """The key as the cache step reads it: the runner's process variables (ImageVersion) never reach the env context,
    so only what the action's earlier steps wrote to GITHUB_ENV fills an env.* part."""
    steps = yaml.safe_load(SETUP_ACTION.read_text())["runs"]["steps"]
    cached = next(s for s in steps if "actions/cache" in s.get("uses", "") and "mssql" in str(s.get("with", {})))
    github_env = tmp_path / "github-env"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GITHUB_ENV": str(github_env)}
    if image is not None:
        env["ImageVersion"] = image
    for step in steps[: steps.index(cached)]:
        if "mssql_driver" in str(step.get("if", "")) and "run" in step:
            subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], cwd=ROOT, env=env, check=True
            )
    exported = dict(line.split("=", 1) for line in github_env.read_text().splitlines()) if github_env.exists() else {}
    key = re.sub(r"\$\{\{\s*runner\.os\s*\}\}", "Linux", cached["with"]["key"])
    return re.sub(r"\$\{\{\s*env\.(\w+)\s*\}\}", lambda m: exported.get(m.group(1), ""), key)


@pytest.mark.parametrize("image", ["20261214.1.0", None])
def test_the_driver_copy_key_carries_the_runner_image_and_the_pinned_version(tmp_path: Path, image: str | None) -> None:
    """A copy that will not install on a newer image is never replaced under the same key, since a cache hit saves
    nothing; an empty part would let every image share one key. A runner with no ImageVersion still gets a named one."""
    pinned = re.search(r"^MSODBCSQL_VERSION=(\S+)$", DRIVER.read_text(), re.M)
    assert pinned, "the driver script pins no version"

    key = _driver_copy_key(tmp_path, image)

    assert pinned.group(1) in key, key
    assert image is None or image in key, key
    assert "--" not in key and not key.endswith("-") and "${{" not in key, key


def test_the_driver_copy_is_saved_on_the_default_branch_where_queue_runs_can_restore_it() -> None:
    """A merge-queue run restores caches from its own ref and the default branch only, so a copy saved by develop or a
    queue run never reaches the next queue run; a scheduled job on the default branch saves the one they all read."""
    seed = yaml.safe_load((ROOT / ".github" / "workflows" / "mssql-driver-seed.yml").read_text())
    triggers = seed.get("on", seed.get(True))
    assert "schedule" in triggers and "workflow_dispatch" in triggers, triggers
    (job,) = seed["jobs"].values()
    assert "default_branch" in job.get("if", ""), "a manual run from another branch saves a copy no queue run reads"
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert job["runs-on"] == ci["jobs"]["store-mssql"]["runs-on"], (
        "a different image saves a key store-mssql never reads"
    )
    setup_use = next(s for s in job["steps"] if s.get("uses") == "./.github/actions/setup")
    assert setup_use["with"].get("mssql_driver") == "true", setup_use
    assert any("scripts/install-sql-server-driver.sh" in s.get("run", "") for s in job["steps"]), job["steps"]


def test_ci_restores_and_saves_the_driver_copy() -> None:
    """The folder the cache saves is the one the script installs from, and store-mssql turns the copy on."""
    setup = yaml.safe_load(SETUP_ACTION.read_text())
    steps = setup["runs"]["steps"]
    cached = [s for s in steps if "actions/cache" in s.get("uses", "") and "mssql" in str(s.get("with", {}))]
    assert len(cached) == 1, "no driver cache step in the setup action"
    path = cached[0]["with"]["path"]
    exported = [s.get("run", "") for s in steps if SAVED_COPY_ENV in s.get("run", "")]
    assert exported and path in exported[0], "the folder the cache saves is not the one the script is told to use"
    assert "mssql_driver" in setup["inputs"], "the setup action has no input to turn the driver copy on"
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    setup_use = next(s for s in ci["jobs"]["store-mssql"]["steps"] if s.get("uses") == "./.github/actions/setup")
    assert setup_use["with"].get("mssql_driver") == "true", setup_use


def test_the_compose_pull_of_the_test_servers_is_retried_before_they_start(tmp_path: Path) -> None:
    """20 jobs died at 20:07Z in `docker compose up`, which pulls once: Docker Hub answered 500 and token timeouts."""
    env, bin_dir, _ = stand_ins(tmp_path)
    log = tmp_path / "docker-calls"
    stand_in(
        bin_dir,
        "docker",
        f'echo "$*" >> "{log}"\n'
        'case "$1" in\n'
        "  ps) echo abc123 ;;\n"
        '  compose) case " $* " in *" pull "*)\n'
        f'    echo x >> "{tmp_path}/pulls"; n=$(wc -l < "{tmp_path}/pulls" | tr -d " ")\n'
        f"    if [ \"$n\" -le 2 ]; then echo '{DOCKER_HUB_500}' >&2; exit 1; fi ;; esac ;;\n"
        "esac\n",
    )
    steps = yaml.safe_load(SETUP_ACTION.read_text())["runs"]["steps"]
    script = next(s["run"] for s in steps if "compose" in s.get("run", ""))

    out = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert out.returncode == 0, out.stdout + out.stderr
    calls = log.read_text().splitlines()
    pulls = [i for i, c in enumerate(calls) if c.startswith("compose") and " pull" in c]
    ups = [i for i, c in enumerate(calls) if c.startswith("compose") and " up " in c]
    assert len(pulls) == 3 and len(ups) == 1 and max(pulls) < ups[0], calls
    # Only the three servers: a bare `pull` would also fetch pgvector, which the job's own service container holds.
    assert {calls[i] for i in pulls} == {"compose -p ops-ci -f deploy/compose/compose.yaml pull opa greenmail mailpit"}


# Seconds one try may run before it is killed and counted as failed; the number a step passes as `-t` is this variable's
# default, and the test sets it here so the limit is three seconds instead of minutes.
TRY_LIMIT_ENV = "OPS_RETRY_TRY_TIMEOUT_S"


def test_a_try_that_hangs_is_killed_at_the_limit_and_the_step_ends_in_one_error_line(tmp_path: Path) -> None:
    """A stalled apt or a Docker Hub token timeout never exits. With no per-try limit one hang holds the job until its
    own timeout cancels it, and a cancelled job prints no ::error:: line for the queue to show."""
    env, bin_dir, _ = stand_ins(tmp_path)
    # /bin/sleep by path, since the sleep stand-in on PATH returns at once. The limit is three seconds so a loaded
    # machine can start the stand-in and let it write its marker before the kill; ten seconds of hang tells a kill at
    # the limit from a finish, and is short enough that a child the kill leaves behind cannot stall the test.
    stand_in(bin_dir, "hang", f'echo x >> "{tmp_path}/starts"\n/bin/sleep 10\necho x >> "{tmp_path}/survived"\n')

    out = subprocess.run(
        ["bash", str(ROOT / "scripts" / "retry-network.sh"), "-n", "2", "-s", "1", "-l", "hung fetch", "--", "hang"],
        cwd=ROOT,
        env={**env, TRY_LIMIT_ENV: "3"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert out.returncode == 1, "a try that outlasted the limit was not killed: " + out.stdout + out.stderr
    assert (tmp_path / "starts").read_text().count("x") == 2, "a killed try is a failed try and is retried"
    assert not (tmp_path / "survived").exists(), "the hung command ran to its end"
    errors = [ln for ln in out.stdout.splitlines() if ln.startswith("::error::")]
    assert len(errors) == 1 and out.stdout.strip().splitlines()[-1] == errors[0], out.stdout
    assert "timed out after 3s" in errors[0] and "2 tries" in errors[0], errors[0]


def test_a_try_whose_child_leaves_the_process_group_still_ends_at_the_limit(tmp_path: Path) -> None:
    """A child that starts its own session is outside the group `timeout` signals, and the output pipe it inherits kept
    the step waiting for it: 15 s on a 2 s limit when measured on a runner-style command."""
    env, bin_dir, _ = stand_ins(tmp_path)
    child = "import subprocess, time; subprocess.Popen(['/bin/sleep', '15'], start_new_session=True); time.sleep(60)"
    stand_in(bin_dir, "escape", f'exec "{sys.executable}" -c "{child}"\n')
    limit, grace = 3, 6

    started = time.monotonic()
    retry = ["bash", str(ROOT / "scripts" / "retry-network.sh"), "-n", "1", "-t", str(limit), "-l", "escaped child"]
    out = subprocess.run(
        [*retry, "--", "escape"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    elapsed = time.monotonic() - started

    assert out.returncode == 1, out.stdout + out.stderr
    assert elapsed < limit + grace, f"took {elapsed:.0f}s: a child outside the try's group held the step past {limit}s"


# What retry-network.sh itself runs, so a PATH holding only these (and the stand-ins) is a host with no apt-get.
RETRY_TOOLS = ("mktemp", "rm", "ps", "awk", "seq", "sort", "tee", "grep", "sed", "tr", "tail", "sleep")
RETRY_SCRIPT = ROOT / "scripts" / "retry-network.sh"


def host_without_apt(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """A PATH of its own, so the result is the same on a Mac and on the runner, which has a real apt-get and sudo. Its
    sudo records each call and fails; a call it records means the step tried to install."""
    bin_dir, calls = tmp_path / "host", tmp_path / "sudo-calls"
    bin_dir.mkdir()
    for tool in RETRY_TOOLS:
        os.symlink(shutil.which(tool) or pytest.fail(f"{tool} is not on this machine"), bin_dir / tool)
    stand_in(bin_dir, "sudo", f'echo "$*" >> "{calls}"\nexit 1\n')
    assert shutil.which("apt-get", path=str(bin_dir)) is None
    return {"PATH": str(bin_dir)}, calls


def retry(env: dict[str, str], label: str, *command: str) -> subprocess.CompletedProcess[str]:
    """Two tries and a one second wait, so a step that does fail ends in a few seconds."""
    args = [shutil.which("bash") or "bash", str(RETRY_SCRIPT), "-n", "2", "-s", "1", "-l", label, "--", *command]
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=60)


APT_STEPS = {
    "update": ("sudo", "apt-get", "update", "-qq"),
    "install": ("sudo", "apt-get", "install", "-y", "-qq", "--no-install-recommends", "pandoc", "tesseract-ocr"),
    "sudo flag": ("sudo", "-n", "apt-get", "update"),
    "env word": ("sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "update"),
    "no sudo": ("apt-get", "update"),
}


@pytest.mark.parametrize("command", APT_STEPS.values(), ids=APT_STEPS.keys())
def test_an_apt_step_on_a_host_with_no_apt_is_skipped_with_one_line_and_never_reaches_sudo(
    tmp_path: Path, command: tuple[str, ...]
) -> None:
    """`make ci-local` on a Mac runs ci.yml's own step text: `sudo apt-get update` asked for a password four times and
    ended in `infrastructure: apt update failed after 4 tries`, so twelve service jobs were red for a tool the Mac gets
    from brew."""
    env, calls = host_without_apt(tmp_path)

    out = retry(env, "apt update", *command)

    assert out.returncode == 0, out.stdout + out.stderr
    assert not calls.exists(), f"the step reached sudo: {calls.read_text()}"
    lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
    assert len(lines) == 1 and "apt update" in lines[0] and "apt-get is not on this host" in lines[0], out.stdout


def test_an_apt_step_on_a_github_runner_with_no_apt_fails_and_is_never_skipped(tmp_path: Path) -> None:
    """The skip is for a laptop. A GitHub runner that has lost apt-get has lost the packages the job installs, and a
    green skip there would run the job without them."""
    env, calls = host_without_apt(tmp_path)

    out = retry({**env, "GITHUB_ACTIONS": "true"}, "apt update", "sudo", "apt-get", "update", "-qq")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "skipped" not in out.stdout, out.stdout
    assert calls.exists(), "the step was never run"
    assert out.stdout.strip().splitlines()[-1].startswith("::error::infrastructure: apt update failed after 2 tries")


def test_a_missing_command_that_is_not_apt_still_fails_the_step(tmp_path: Path) -> None:
    """Only apt-get is skipped: a docker pull on a host with no docker is a step that cannot do its job."""
    env, _ = host_without_apt(tmp_path)

    out = retry(env, "docker pull", "docker", "pull", "image")

    assert out.returncode == 1, out.stdout + out.stderr
    assert out.stdout.strip().splitlines()[-1].startswith("::error::infrastructure: docker pull failed after 2 tries")


def test_an_apt_step_on_a_host_with_apt_runs_and_is_retried_as_before(tmp_path: Path) -> None:
    """The runner has apt-get: the 403 is retried and the step ends green, and nothing is reported skipped."""
    env, bin_dir, _ = stand_ins(tmp_path)
    fake_apt(bin_dir, tmp_path, update_fails=1, install_fails=0)

    out = retry(env, "apt update", "sudo", "apt-get", "update", "-qq")

    assert out.returncode == 0, out.stdout + out.stderr
    assert (tmp_path / "updates").read_text().count("x") == 2, "one 403, then the update that went through"
    assert "not on this host" not in out.stdout
