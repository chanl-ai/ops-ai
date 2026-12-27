#!/usr/bin/env bash
# Writes every wheel the `opsai` command needs into one folder, for machines with no package index at all.
# Run it on a machine with internet; copy the folder across; install with `make install-cli WHEELS=<folder>`.
#
#   scripts/wheelhouse.sh [OUT]            OUT defaults to dist/wheelhouse
#   PLATFORMS="macosx_11_0_arm64 manylinux2014_x86_64" PYTHONS="3.11 3.12" scripts/wheelhouse.sh
#
# Each platform and Python version has its own download: pip keeps one wheel per package and call, and pyyaml ships a
# compiled wheel for each pair. The versions are uv.lock's, so every pair gets the same one.
# requirements.txt in the folder pins every file written. Honours PIP_INDEX_URL, PIP_EXTRA_INDEX_URL and the other pip settings.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT=${1:-$ROOT/dist/wheelhouse}
PLATFORMS=${PLATFORMS:-"macosx_11_0_arm64 macosx_10_13_x86_64 manylinux2014_x86_64 manylinux2014_aarch64 win_amd64"}
PYTHONS=${PYTHONS:-"3.11 3.12 3.13 3.14"}
py=${PYTHON:-python3}

mkdir -p "$OUT"
rm -f "$OUT"/*.whl "$OUT"/requirements.txt

# The CLI's own wheel; pip builds it from the checkout, so hatchling comes from the index on this machine only.
"$py" -m pip wheel --no-deps --wheel-dir "$OUT" "$ROOT/sdk/python" >/dev/null

locked=$(mktemp)
trap 'rm -f "$locked"' EXIT
"$py" - "$ROOT/uv.lock" > "$locked" <<'E'
import sys, tomllib
found = {}
for p in tomllib.load(open(sys.argv[1], "rb"))["package"]:
    if "registry" in p["source"]:
        found.setdefault(p["name"], []).append(p["version"])
# A package locked at several versions, one per marker, is left to pip.
print("\n".join(f"{name}=={v[0]}" for name, v in found.items() if len(v) == 1))
E

for v in $PYTHONS; do
  for p in $PLATFORMS; do
    "$py" -m pip download --only-binary=:all: --dest "$OUT" --find-links "$OUT" --constraint "$locked" \
      --python-version "$v" --implementation cp --platform "$p" ops-ai >/dev/null
  done
done

"$py" - "$OUT" <<'E'
import pathlib, sys
out = pathlib.Path(sys.argv[1])
pins = sorted({"==".join(w.name.split("-")[:2]).replace("_", "-") for w in out.glob("*.whl")})
(out / "requirements.txt").write_text("\n".join(pins) + "\n")
print(f"wheelhouse: {len(list(out.glob('*.whl')))} wheels in {out}")
E
