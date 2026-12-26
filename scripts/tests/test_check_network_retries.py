"""check_network_retries.py, by failure mode: a workflow or action that fetches over the network outside
scripts/retry-network.sh. Each outage the script rides out (packages.microsoft.com answering apt 403, Docker Hub
answering pulls 500) fails any fetch that skips it, and a retry function kept beside it has other limits, so one outage
clears for the first and not the second. `docker run` counts as a fetch: it pulls its image once when the image is
missing.

  python3 scripts/check_network_retries.py [--root <tree>]

The check reads `*.yml` under <root>/.github (workflows and actions), prints one line per offence that names the file,
and exits 1; a clean tree exits 0. It is on `make checks`, so a bare fetch added later fails the pull request.
"""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts" / "check_network_retries.py"
SETUP_ACTION = ROOT / ".github" / "actions" / "setup" / "action.yml"


def lines(*rows: str) -> str:
    return "\n".join(rows) + "\n"


BARE_APT = lines("sudo apt-get update -qq", "sudo apt-get install -y -qq --no-install-recommends pandoc")
BARE_PULL = lines('docker pull "$IMAGE"')
BARE_COMPOSE_PULL = lines("docker compose -p ops-ci -f deploy/compose/compose.yaml pull opa greenmail mailpit")
# No pull before it: this is the ZAP scan, whose image the runner fetches once inside `docker run`.
BARE_RUN = lines("mkdir -p zap", 'docker run --rm -v "$PWD/zap:/zap/wrk:rw" "$ZAP_IMAGE" zap-baseline.py -t "$ORIGIN"')
OWN_RETRY = lines(
    "retry() {",
    "  local secs=$1 try; shift",
    "  for try in 1 2 3; do",
    '    timeout "$secs" "$@" && return 0',
    "    sleep 5",
    "  done",
    "  return 1",
    "}",
)
# The same function beside a call to apt-get: a rule that accepts any wrapper in front of apt-get lets this through.
OWN_RETRY_APT = OWN_RETRY + "retry 120 sudo apt-get update -qq\n"
OWN_RETRY_CLONE = OWN_RETRY + "retry 60 git clone --quiet --depth 1 https://example.com/plugins.git plugins\n"
# Nothing here fetches, so the function is the only offence: the rule against a second owner must fail on it alone.
OWN_RETRY_NO_FETCH = OWN_RETRY + "retry 3 pnpm test\n"
# `docker image pull` is the long form of `docker pull`; no other rule matches it.
BARE_IMAGE_PULL = lines('docker image pull "$IMAGE"')
# The owner is named on the line and the fetch runs outside it: after `&&`, in a trailing comment, and on the line after
# a label with one apostrophe (an odd quote count reads as an argument that runs on to the next line).
AFTER_OWNER = lines("scripts/retry-network.sh -- true && sudo apt-get install -y foo")
NAMED_IN_COMMENT = lines('docker pull "$IMAGE"  # not through scripts/retry-network.sh')
LABEL_WITH_APOSTROPHE = lines('scripts/retry-network.sh -l "can\'t" -- docker pull a', "sudo apt-get install -y foo")

WRAPPED_APT = lines(
    "# A bare apt-get or `docker pull` here ends the job on one 403, so the script runs them.",
    'scripts/retry-network.sh -l "apt update" -- sudo apt-get update -qq',
    'scripts/retry-network.sh -l "apt install" -- sudo apt-get install -y -qq pandoc',
)
# docker run follows a retried pull of its image; exec, ps and restart fetch nothing.
WRAPPED_PULL_THEN_RUN = lines(
    "image=mcr.microsoft.com/mssql/server:2025-latest@sha256:abc",
    'scripts/retry-network.sh -l "docker pull mssql" -- docker pull "$image"',
    "docker run -d --name ops-mssql -e ACCEPT_EULA=Y \\",
    '  -p 127.0.0.1:1433:1433 "$image"',
    "docker exec ops-mssql true",
    "docker ps -q",
    "docker restart ops-mssql",
)
WRAPPED_COMPOSE = lines(
    'scripts/retry-network.sh -l "compose pull" -- docker compose -p ops-ci -f c.yaml pull opa greenmail mailpit',
    "docker compose -p ops-ci -f c.yaml up -d --wait opa greenmail mailpit",
)


def plant(root: Path, rel: str, *scripts: str) -> None:
    """A workflow, or a composite action when the path runs through actions/, with one step per script, written as the
    `run: |` blocks the real files use."""
    if "/actions/" in rel:
        text = "runs:\n  using: composite\n  steps:\n"
        for i, script in enumerate(scripts):
            text += f"    - name: step {i}\n      shell: bash\n      run: |\n" + textwrap.indent(script, " " * 8)
    else:
        text = "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n"
        for i, script in enumerate(scripts):
            text += f"      - name: step {i}\n        run: |\n" + textwrap.indent(script, " " * 10)
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root)], capture_output=True, text=True, check=False
    )


def test_a_fetch_outside_the_retry_script_or_a_retry_function_of_its_own_fails_and_wrapped_fetches_pass(
    tmp_path: Path,
) -> None:
    assert CHECKER.is_file(), f"the checker {CHECKER.relative_to(ROOT)} does not exist yet"
    plant(tmp_path, ".github/workflows/clean.yml", WRAPPED_APT, WRAPPED_PULL_THEN_RUN, WRAPPED_COMPOSE)
    offenders = {
        ".github/workflows/apt.yml": BARE_APT,
        ".github/workflows/pull.yml": BARE_PULL,
        ".github/workflows/compose-pull.yml": BARE_COMPOSE_PULL,
        ".github/workflows/run.yml": BARE_RUN,
        ".github/actions/own-retry-apt/action.yml": OWN_RETRY_APT,
        ".github/actions/own-retry-clone/action.yml": OWN_RETRY_CLONE,
        ".github/actions/own-retry-no-fetch/action.yml": OWN_RETRY_NO_FETCH,
        ".github/workflows/image-pull.yml": BARE_IMAGE_PULL,
        ".github/workflows/after-owner.yml": AFTER_OWNER,
        ".github/workflows/named-in-comment.yml": NAMED_IN_COMMENT,
        ".github/workflows/label-with-apostrophe.yml": LABEL_WITH_APOSTROPHE,
    }
    for rel, script in offenders.items():
        plant(tmp_path, rel, script)

    done = check(tmp_path)

    assert done.returncode == 1, done.stdout + done.stderr
    unnamed = [rel for rel in offenders if rel not in done.stdout]
    assert unnamed == [], f"no offence named for {unnamed}"
    assert "clean.yml" not in done.stdout, done.stdout
    for rel in offenders:
        (tmp_path / rel).unlink()
    done = check(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_pipeline_has_one_retry_owner_and_the_check_that_keeps_it_is_on_the_list() -> None:
    """Red on 138f93167 at setup/action.yml:87-99 (its own retry()), ci.yml:234-235 (documents-service apt),
    stg-deploy/action.yml:49 (apt) and ci.yml:1009 (the ZAP docker run)."""
    own = re.search(r"^[ \t]*(function[ \t]+)?retry\w*[ \t]*\(\)", SETUP_ACTION.read_text(), re.MULTILINE)
    assert own is None, f"{SETUP_ACTION.relative_to(ROOT)} defines its own retry function"
    assert CHECKER.is_file(), f"the checker {CHECKER.relative_to(ROOT)} does not exist yet"
    done = check(ROOT)
    assert done.returncode == 0, done.stdout + done.stderr
    listing = subprocess.run(["make", "-s", "checks-list"], cwd=ROOT, capture_output=True, text=True, check=True)
    assert "scripts/check_network_retries.py" in listing.stdout, "`make checks` does not run the check"
