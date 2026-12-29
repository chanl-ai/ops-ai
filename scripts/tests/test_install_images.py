"""./install.sh has every image an install starts before it starts anything, from the compose files' own list. Runs the
real script against a stand-in `docker` that knows which images exist and, like Docker, will not start one that is
neither built, loaded nor pulled. Needs no Docker and no network."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
IMAGES_SH = ROOT / "deploy/release/images.sh"

FAKE_DOCKER = r"""
import json, os, re, sys, yaml
from pathlib import Path

STATE = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]


def lines(name):
    f = STATE / name
    return f.read_text().split("\n")[:-1] if f.exists() else []


def add(name, value):
    with (STATE / name).open("a") as f:
        f.write(value + "\n")


def pull(image):
    ours = "/ops-ai/" in image or image.startswith("ops-ai")
    if ours and image not in lines("published"):
        sys.exit(f"Error response from daemon: pull access denied for {image}")
    add("present", image)


def compose(rest):
    files, profiles, env = [], [], {}
    while rest and rest[0].startswith("-"):
        flag, value, rest = rest[0], rest[1], rest[2:]
        if flag == "-f":
            files.append(value)
        elif flag == "--profile":
            profiles.append(value)
        elif flag == "--env-file":
            env = dict(l.split("=", 1) for l in Path(value).read_text().splitlines() if "=" in l and l[0] != "#")
    env.update(os.environ)  # the shell wins over --env-file, as in Compose
    profiles = profiles or env.get("COMPOSE_PROFILES", "").split(",")  # the flag replaces the setting, as in Compose
    fill = lambda text: re.sub(r"\$\{(\w+)(?::?-([^}]*))?\}", lambda m: env.get(m[1]) or m[2] or "", text)
    images = {}
    for f in files:
        for name, service in yaml.safe_load(Path(f).read_text())["services"].items():
            if "image" in service and (not service.get("profiles") or set(service["profiles"]) & set(profiles)):
                images[name] = fill(service["image"])
    verb, rest = rest[0], rest[1:]
    if verb == "config" and "--images" in rest and "FAKE_LIST" in os.environ:
        sys.exit(os.environ["FAKE_LIST"] or 0)
    if verb == "config":
        print("\n".join(images if "--services" in rest else images.values()))
    elif verb == "pull":
        for image in images.values():
            pull(image)
    elif verb == "up":
        named = [a for a in rest if a in images] or list(images)
        for name in named:
            if images[name] not in lines("present"):
                pull(images[name])
            add("started", images[name])
    elif verb == "ps":
        for name, image in images.items():
            if name != "migrate" and name != os.environ.get("FAKE_DOWN"):
                print(name, image, "running", "healthy")
    elif verb == "run" and "agents" in rest:
        if "--password-stdin" in rest:
            sys.stdin.read()
        print("OPS_MODELS_KEY=key")
    elif verb == "exec":
        print("dump")


match args:
    case ["version", *_]:
        print("28.0.0")
    case ["compose", "version", *_]:
        print("2.40.3")
    case ["compose", *rest]:
        compose(rest)
    case ["info", "--format", what]:
        print({"{{.MemTotal}}": 8 << 30, "{{.DockerRootDir}}": "/", "{{.Architecture}}": "x86_64"}[what])
    case ["buildx", "build", *rest]:
        target = rest[rest.index("--target") + 1]
        stages = re.findall(r"^FROM .* AS (\S+)$", Path(rest[rest.index("-f") + 1]).read_text(), re.M)
        if target not in stages:
            sys.exit(f"target stage {target} could not be found")
        add("present", rest[rest.index("-t") + 1])
    case ["pull", *rest]:
        pull(rest[-1])
    case ["load", "-i", file]:
        for image in Path(file).read_text().split():
            add("present", image)
            print(f"Loaded image: {image}")
    case ["image", "inspect", *rest]:
        sys.exit(0 if rest[-1] in lines("present") else 1)
    case ["create", image, *_]:
        if image not in lines("present"):
            pull(image)
        print("container")
    case ["cp", _, to]:
        Path(to).mkdir(parents=True)
"""
# Reads what it is told to send (`--data-binary @-`): one that ends first breaks the installer's pipe. No other call has
# an input, so none waits for one.
FAKE_CURL = """#!/bin/sh
case " $* " in *" @- "*) cat >/dev/null ;; esac
case " $* " in *" -w "*) printf 200 ;; *) printf '{"token":"t","teamId":"team"}' ;; esac
"""


class Machine:
    """A clone of the install files in a folder of its own, on a machine that has pulled nothing yet."""

    def __init__(self, tmp: Path) -> None:
        self.clone, self.state, self.bin = tmp / "clone", tmp / "state", tmp / "bin"
        for d in (self.clone, self.state, self.bin):
            d.mkdir()
        copied = ["install.sh", "deploy/compose", "deploy/release", "deploy/install", "deploy/fly/Dockerfile"]
        for name in copied:
            source, to = ROOT / name, self.clone / name
            to.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, to, symlinks=True)
            else:
                shutil.copy2(source, to)
        (tmp / "docker.py").write_text(FAKE_DOCKER)
        (self.bin / "docker").write_text(f'#!/bin/sh\nexec {sys.executable} {tmp / "docker.py"} "$@"\n')
        (self.bin / "curl").write_text(FAKE_CURL)
        for f in self.bin.iterdir():
            f.chmod(0o755)
        self.commit()

    def commit(self) -> None:
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
        for args in (["init", "-q"], ["add", "-A", "-f"], ["commit", "-qm", "clone"]):
            subprocess.run([*git, *args], cwd=self.clone, check=True)

    def install(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "COMPOSE_", "GIT_"))}
        return subprocess.run(
            [str(self.clone / "install.sh"), *args],
            env={**keep, "PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_STATE": str(self.state), **env},
            cwd=self.clone,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def images(self, name: str) -> set[str]:
        f = self.state / name
        return set(f.read_text().split()) if f.exists() else set()

    def publish(self, version: str) -> None:
        with (self.state / "published").open("a") as f:
            f.writelines(f"ghcr.io/chanl-ai/ops-ai/{t}:{version}\n" for t in release_images())


def release_images() -> list[str]:
    """The one list of the images a release holds."""
    return subprocess.run(["sh", str(IMAGES_SH), "--list"], capture_output=True, text=True, check=True).stdout.split()


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


OWN_DATABASE = ["--database", "postgresql://ops:pw@db.example:5432/ops"]
OWN_MODEL = ["--model", "https://models.example/v1", "--model-name", "m", "--model-key-file", "key.txt"]


@pytest.mark.parametrize(
    ("args", "env"),
    [
        pytest.param([], {}, id="built-in database, test model"),
        pytest.param(OWN_DATABASE, {}, id="own database"),
        pytest.param([*OWN_DATABASE, "--db-mode", "dba"], {}, id="scripts for the DBA"),
        pytest.param([*OWN_DATABASE, *OWN_MODEL], {}, id="own database and model"),
        pytest.param([*OWN_DATABASE, *OWN_MODEL], {"COMPOSE_PROFILES": "converter"}, id="the converter turned on"),
    ],
)
def test_build_makes_every_image_the_install_starts(machine: Machine, args: list[str], env: dict[str, str]) -> None:
    (machine.clone / "key.txt").write_text("provider-key\n")
    run = machine.install("--build", "--yes", "--version", "1.2.3", *args, **env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "Ops AI 1.2.3 is running" in run.stdout
    assert "ops-ai-local/runner:1.2.3" in machine.images("started")
    assert ("ops-ai-local/converter:1.2.3" in machine.images("started")) == bool(env)


def test_a_sign_in_larger_than_a_pipe_holds_is_read_to_its_end(machine: Machine) -> None:
    """A stand-in that ends before it has read the sign-in fails the install: always when the sign-in is this long."""
    (machine.clone / "password.txt").write_text("p" * 100_000 + "\n")
    run = machine.install("--build", "--yes", "--version", "1.2.3", "--admin-password-file", "password.txt")
    assert run.returncode == 0, (run.stdout + run.stderr)[-2000:]
    assert "signs in" in run.stdout


def test_build_makes_the_image_of_a_service_added_to_the_compose_file(machine: Machine) -> None:
    app = machine.clone / "deploy/compose/app.yaml"
    extra = "\nservices:\n  extra: { image: '${OPS_IMAGE_PREFIX:-ops-ai}/extra:${OPS_IMAGE_TAG:-dev}' }\n"
    app.write_text(app.read_text().replace("\nservices:\n", extra, 1))
    dockerfile = machine.clone / "deploy/fly/Dockerfile"
    dockerfile.write_text(dockerfile.read_text() + "\nFROM scratch AS extra\n")
    machine.commit()
    run = machine.install("--build", "--yes", "--version", "1.2.3")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "ops-ai-local/extra:1.2.3" in machine.images("started")


def test_an_offline_file_without_an_image_is_named_before_anything_starts(machine: Machine, tmp_path: Path) -> None:
    images = tmp_path / "images.tar.gz"
    images.write_text("".join(f"ops-ai/{t}:1.2.3\n" for t in release_images() if t != "runner"))
    run = machine.install("--offline", str(images), "--yes")
    assert run.returncode != 0
    assert "ops-ai/runner:1.2.3" in run.stderr
    assert machine.images("started") == set()


@pytest.mark.parametrize("way", ["--build", "--offline"])
@pytest.mark.parametrize("answer", ["yaml: line 3: could not read the file", ""], ids=["an error", "an empty list"])
def test_an_install_that_cannot_list_its_images_starts_nothing(
    machine: Machine, tmp_path: Path, way: str, answer: str
) -> None:
    images = tmp_path / "images.tar.gz"
    images.write_text("".join(f"ops-ai/{t}:1.2.3\n" for t in release_images()))
    source = ["--build", "--version", "1.2.3"] if way == "--build" else ["--offline", str(images)]
    run = machine.install(*source, "--yes", FAKE_LIST=answer)
    assert run.returncode != 0
    assert "docker compose could not list the images" in run.stderr
    assert machine.images("started") == set()
    assert way == "--offline" or machine.images("present") == set()


def test_a_rerun_starts_a_runner_that_is_down(machine: Machine) -> None:
    assert machine.install("--build", "--yes", "--version", "1.2.3").returncode == 0
    assert "nothing changed" in machine.install("--yes").stdout
    assert "nothing changed" not in machine.install("--yes", FAKE_DOWN="runner").stdout


def test_an_upgrade_builds_the_new_version(machine: Machine) -> None:
    assert machine.install("--build", "--yes", "--version", "1.2.3").returncode == 0
    run = machine.install("upgrade", "--version", "1.2.4", "--build")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "ops-ai-local/runner:1.2.4" in machine.images("started")


def test_an_upgrade_to_a_version_nobody_can_pull_stops_before_it_changes_the_install(machine: Machine) -> None:
    machine.publish("1.2.3")
    first = machine.install("--yes", "--version", "1.2.3")
    assert first.returncode == 0, first.stdout + first.stderr
    settings = (machine.clone / "ops-ai.env").read_text()
    run = machine.install("upgrade", "--version", "9.9.9")
    assert run.returncode != 0
    assert "pulling ghcr.io/chanl-ai/ops-ai/*:9.9.9 failed" in run.stderr
    assert "Rollback" not in run.stdout
    assert (machine.clone / "ops-ai.env").read_text() == settings


def test_the_release_list_holds_every_image_the_compose_files_name() -> None:
    named: set[str] = set()
    for f in (ROOT / "deploy/compose").glob("*.yaml"):
        named |= set(re.findall(r"\$\{OPS_IMAGE_PREFIX[^}]*\}/([a-z-]+):", f.read_text()))
    assert named == set(release_images()) - {"db-scripts"}


def test_the_lists_written_by_hand_match_the_release_list() -> None:
    """A workflow's settings and a guide cannot ask images.sh, so each copy is compared with it."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-images.yml").read_text())
    assert workflow["jobs"]["images"]["env"]["TARGETS"].split() == release_images()
    guide = (ROOT / "docs/deploy/security-scanning.md").read_text()
    sentence = re.search(r"`<image>` with one of ([a-z,\s-]+)\.", guide)
    assert sentence
    assert set(re.split(r",\s+|\s+or\s+", sentence[1])) == set(release_images())
    build = yaml.safe_load((ROOT / "deploy/compose/build.yaml").read_text())["services"]
    assert {s["build"]["target"] for s in build.values()} == set(release_images()) - {"db-scripts"}
