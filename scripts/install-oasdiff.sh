#!/usr/bin/env bash
# Installs oasdiff (Apache-2.0), which `make checks` compares the API documents with (scripts/api_break.py): the one
# pinned version, checked against its checksum, in the person's cache folder. Developers and CI only; nothing of it ships.
# Does nothing when that version is already there. `--where` prints the path of the program.
set -euo pipefail
VERSION=1.46.0

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) platform=linux_amd64 sum=f426537c8798109d096d2b72e63b02bfcc1de03f3b732c215032b872f76b39c9 ;;
  Linux-aarch64 | Linux-arm64) platform=linux_arm64 sum=10b4eaab5e1f43021a9963b9087710b0603c430cb14b24c5897568cffce275a9 ;;
  Darwin-*) platform=darwin_all sum=a3e21a4d715f4b53ab2cef7cc5c8ec3da5916eefb60c318bf34a829ec0ab05ec ;;
  *) echo "install-oasdiff: no pinned oasdiff for $(uname -s) $(uname -m)" >&2; exit 1 ;;
esac
folder=${OPS_TOOLS_DIR:-$HOME/.cache/ops-ai}/oasdiff-$VERSION
[ "${1:-}" != --where ] || { printf '%s\n' "$folder/oasdiff"; exit 0; }
# A file that cannot run (half written, or another machine's) is not installed.
[ "$("$folder/oasdiff" --version 2>/dev/null | awk '{print $NF}')" != "$VERSION" ] || exit 0

tar=oasdiff_${VERSION}_$platform.tar.gz
mkdir -p "$folder"
# Each run downloads into a folder of its own, so two at once do not write over each other.
new=$(mktemp -d "$folder/download.XXXXXX")
trap 'rm -rf "$new"' EXIT
"$(dirname "$0")/retry-network.sh" -t 60 -l "oasdiff download" -- \
  curl -fsSL "https://github.com/oasdiff/oasdiff/releases/download/v$VERSION/$tar" -o "$new/$tar"
if ! printf '%s  %s\n' "$sum" "$new/$tar" | shasum -a 256 -c --status -; then
  echo "install-oasdiff: $tar does not match its pinned checksum; nothing was installed" >&2
  exit 1
fi
tar -xzf "$new/$tar" -C "$new" oasdiff
mv "$new/oasdiff" "$folder/oasdiff"
echo "install-oasdiff: oasdiff $VERSION in $folder"
