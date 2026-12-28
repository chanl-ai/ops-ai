"""A box installed Caddy once, at a version box-setup.sh held itself, and kept it after the image's pin had moved."""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "scripts" / "box-setup.sh"
PIN = "FROM ${IMAGE_REGISTRY}caddy:9.8.7@sha256:abc123 AS caddy-image\nFROM caddy-image AS proxy\n"


def program(version: str) -> str:
    return f"#!/usr/bin/env bash\necho 'v{version} h1:made-up'\n"


def install(case: Path, *, have: str | None, dockerfile: str = PIN, good_sum: bool = True) -> tuple[int, str, str]:
    """Runs box-setup.sh's install_caddy with a made-up release. Returns the exit code, what it said and the version
    of the program on the box afterwards."""
    body = re.search(r"^install_caddy\(\) \{\n(.*?)^\}\n", SETUP.read_text(), re.S | re.M)
    assert body, "box-setup.sh defines no install_caddy"
    release, box, repo, tools = case / "release", case / "box", case / "repo", case / "tools"
    for folder in (release, box / "bin", repo / "deploy/fly", tools):
        folder.mkdir(parents=True)
    (repo / "deploy/fly/Dockerfile").write_text(dockerfile)
    if have:
        (box / "bin/caddy").write_text(program(have))
        (box / "bin/caddy").chmod(0o755)

    name = "caddy_9.8.7_linux_amd64.tar.gz"
    new = program("9.8.7").encode()
    with tarfile.open(release / name, "w:gz") as archive:
        info = tarfile.TarInfo("caddy")
        info.size, info.mode = len(new), 0o755
        archive.addfile(info, io.BytesIO(new))
    digest = hashlib.sha512((release / name).read_bytes()).hexdigest() if good_sum else "0" * 128
    (release / "caddy_9.8.7_checksums.txt").write_text(f"{'1' * 128}  {name}.sbom\n{digest}  {name}\n")

    # curl -fsSL <url> -o <file>, served from the made-up release.
    (tools / "curl").write_text(f'#!/usr/bin/env bash\necho "$2" >> {case}/asked\ncp "{release}/${{2##*/}}" "$4"\n')
    (tools / "curl").chmod(0o755)
    script = case / "run.sh"
    script.write_text(
        f'set -euo pipefail\nBOX={box}\nBIN={box}/bin\ndie() {{ echo "$*" >&2; exit 1; }}\ncd {repo}\n'
        f"install_caddy() {{\n{body.group(1)}}}\ninstall_caddy\n"
    )
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"}
    out = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, check=False)
    on_box = box / "bin/caddy"
    version = subprocess.run([str(on_box)], capture_output=True, text=True, check=True).stdout.split()[0]
    assert [p.name for p in box.iterdir()] == ["bin"], "nothing is left beside the program"
    return out.returncode, out.stderr, version


def test_a_box_takes_the_caddy_the_image_pins_and_only_a_checked_one(tmp_path: Path) -> None:
    for case, have in (("older", "9.8.6"), ("longer", "9.8.70"), ("missing", None)):
        code, said, version = install(tmp_path / case, have=have)
        assert (code, version) == (0, "v9.8.7"), (case, said)

    code, said, version = install(tmp_path / "same", have="9.8.7")
    assert (code, version) == (0, "v9.8.7") and not (tmp_path / "same/asked").exists(), said

    code, said, version = install(tmp_path / "tampered", have="9.8.6", good_sum=False)
    assert code != 0 and version == "v9.8.6" and "checksum" in said, (code, said, version)

    code, said, version = install(tmp_path / "unpinned", have="9.8.6", dockerfile="FROM scratch\n")
    assert code != 0 and version == "v9.8.6" and "names no caddy-image" in said, (code, said)


def test_the_real_dockerfile_is_read_and_the_proxies_restart_on_a_new_version() -> None:
    text = SETUP.read_text()
    pattern = re.search(r"sed -n '([^']*)' deploy/fly/Dockerfile", text)
    assert pattern, "box-setup.sh reads no version from deploy/fly/Dockerfile"
    out = subprocess.run(
        ["sed", "-n", pattern.group(1), "deploy/fly/Dockerfile"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert re.fullmatch(r"\d+\.\d+\.\d+\n", out.stdout), out.stdout
    # The step runs: after the checkout it reads the pin from, before the proxies that name the version.
    order = r"git checkout -q.*?^install_caddy$.*?^define_service console-proxy "
    assert re.search(order, text, re.S | re.M), "box-setup.sh does not run install_caddy between them"
    # define_service restarts a service only when its script changes, so both proxies' scripts name the version.
    for service in ("console-proxy", "proxy"):
        assert re.search(rf'define_service {service} "[^"]*# caddy \$CADDY_VERSION', text), service
