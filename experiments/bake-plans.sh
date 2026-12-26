#!/bin/sh
# Copies the documents design pages from the planning repo into experiments/plans/ (ignored by git) so the lab can
# serve them at /risk-lab/plans/. Usage: sh experiments/bake-plans.sh <planning-repo>/docs/plans/ops-ai
# Layout under plans/ mirrors the source, so the pages' ../ links to _kit and mock-kit still resolve.
set -eu
src=${1:?usage: bake-plans.sh <docs/plans/ops-ai folder>}
dest=$(cd "$(dirname "$0")" && pwd)/plans
rm -rf "$dest"
mkdir -p "$dest/mock-kit"
# These name a real bank, so they stay out.
rsync -a --exclude 'research/document-samples/README.md' --exclude 'research/document-parsing/ui-review.html' \
  --exclude 'design/folder-batch-extraction.html' --exclude '.DS_Store' \
  "$src/documents-and-files/" "$dest/documents-and-files/"
cp -R "$src/_kit" "$dest/_kit"
cp "$src/mock-kit/console.css" "$dest/mock-kit/console.css"
du -sh "$dest"
