#!/usr/bin/env bash
# `make lane LANE=l BRANCH=x`: the one tree of lane l, at ops-ai-worktrees/<lane> beside the main checkout, on branch x. A
# lane has one tree for all its slices: a later slice switches branch in that tree, after the previous slice is pushed and
# the tree is clean. This script is the only way a lane tree is made (the machine guard refuses a raw `git worktree add`).
# A new branch starts from origin/develop. The main checkout's .venv and node_modules are linked in (a second install costs minutes and
# gigabytes), and the lane is written to <git common dir>/lanes.tsv (time, branch, path), which `git worktree list` cannot
# tell apart from a review or throwaway tree.
#   lane.sh <lane> <branch>  create the lane's tree on a new branch, or switch the existing tree to the branch
#   lane.sh --card <id> <lane> <branch>  the same, and link the branch to its card; --set-card <branch> <id> links an existing branch
#   lane.sh --link <dir>    link the main checkout's environments into an existing worktree (verify-staged.sh calls
#                           this when a worktree has no .venv)
#   lane.sh --self-test     both, in a throwaway repository
# The linked .venv's editable installs import the main checkout's sources: a test of a changed package reads the lane's
# code only with PYTHONPATH set to it (the commit hook does this), or after `uv sync` in the lane.
# Each node_modules folder is the lane's own: one link per package into the main checkout's folder, except a workspace
# package (a relative link that leaves node_modules, such as @ops-ai/usecase-runner or @chanl-ai/ops-ai), which keeps
# its relative target and so resolves to the lane's own copy. Dot entries (.pnpm, .modules.yaml) are not linked, and
# .bin is copied, so a pnpm install in a lane writes only the lane's folders and never the main checkout's.
set -euo pipefail
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
MODULES="node_modules apps/console/node_modules apps/embed/node_modules packages/usecase-runner/node_modules sdk/typescript/node_modules"

main_checkout() { git -C "$1" worktree list --porcelain | sed -n '1s/^worktree //p'; }

# One entry of a main node_modules folder ($1) as a link at $2: a relative link that leaves the folder for a source
# folder of the repository is a workspace package and keeps its target; anything else links to the main checkout's.
link_entry() {
  local target
  target=$(readlink "$1" || true)
  case "$target" in
    ../*node_modules/.pnpm/* | ../*/node_modules/*) ln -s "$1" "$2" ;;
    ../*) ln -s "$target" "$2" ;;
    *) ln -s "$1" "$2" ;;
  esac
}

# A lane's own node_modules folder ($2) built from the main checkout's ($1).
link_modules() {
  local src=$1 dst=$2 dep sub
  mkdir "$dst"
  [ ! -d "$src/.bin" ] || cp -RP "$src/.bin" "$dst/.bin"
  for dep in "$src"/*; do
    [ -e "$dep" ] || [ -L "$dep" ] || continue
    if [ "${dep##*/}" != "${dep##*/@}" ] && [ -d "$dep" ] && [ ! -L "$dep" ]; then
      mkdir "$dst/${dep##*/}"
      for sub in "$dep"/*; do
        [ -e "$sub" ] || [ -L "$sub" ] || continue
        link_entry "$sub" "$dst/${dep##*/}/${sub##*/}"
      done
    else
      link_entry "$dep" "$dst/${dep##*/}"
    fi
  done
}

link_envs() {
  local dir=$1 main dep
  main=$(main_checkout "$dir")
  [ "$main" != "$(cd "$dir" && pwd -P)" ] || return 0
  if [ -e "$main/.venv" ] && [ ! -e "$dir/.venv" ]; then
    ln -s "$main/.venv" "$dir/.venv"
    echo "lane: linked .venv from $main"
  fi
  for dep in $MODULES; do
    if [ -d "$main/$dep" ] && [ ! -e "$dir/$dep" ] && [ -d "$dir/$(dirname "$dep")" ]; then
      link_modules "$main/$dep" "$dir/$dep"
      echo "lane: $dep links into $main, workspace packages to this lane's"
    fi
  done
}

# The most trees allowed under ops-ai-worktrees; the machine guard's cap is the same number.
LANE_CAP=${LANE_CAP:-25}

# Lane names are the "epic lane <name>" notes of the planning checkout's config/pm/lanes.tsv, parsed by its lane-gate.py (one
# parse for the gate and for this check). That checkout is named by LANE_PLATFORM or by `git config ops.planning` in this
# clone; no path is built in, so nothing here names it.
known_lanes() {
  local plat=${LANE_PLATFORM:-$(git -C "$1" config --get ops.planning || true)} out err
  [ -n "$plat" ] || { echo "lane: cannot check the lane name: set LANE_PLATFORM, or run git config ops.planning <path> once, to the planning checkout" >&2; return 1; }
  [ -f "$plat/scripts/pm/lane-gate.py" ] || { echo "lane: cannot check the lane name: $plat/scripts/pm/lane-gate.py not found (LANE_PLATFORM or ops.planning must name the planning checkout)" >&2; return 1; }
  err=$(mktemp)
  if ! out=$(python3 "$plat/scripts/pm/lane-gate.py" --names 2>"$err"); then
    if grep -q "no lane '--names'" "$err"; then echo "lane: the gate in $plat is too old: it has no --names; update that checkout" >&2
    else echo "lane: cannot read the lanes list in $plat/config/pm/lanes.tsv: $(tail -1 "$err")" >&2; fi
    rm -f "$err"; return 1
  fi
  rm -f "$err"
  [ -n "$out" ] || { echo "lane: the lanes list in $plat/config/pm/lanes.tsv has no lanes (no 'epic lane <name>' rows)" >&2; return 1; }
  echo "$out"
}

create() {
  local lane=$1 branch=$2 main dir base n cur phys names
  main=$(main_checkout .)
  names=$(known_lanes "$main") || exit 2
  echo "$names" | grep -qxF -- "$lane" || { echo "lane: '$lane' is not a known lane; known lanes: $(echo "$names" | paste -sd, - | sed 's/,/, /g'). A new lane starts with a row 'epic lane $lane' in the planning checkout's config/pm/lanes.tsv" >&2; exit 2; }
  dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${lane//\//-}"
  base=${LANE_BASE:-origin/develop}
  [ -n "${LANE_BASE:-}" ] || git -C "$main" fetch -q origin develop
  if [ -e "$dir/.git" ]; then
    # A later slice of the lane: the tree is reused so the count follows the lanes, not the open pull requests.
    [ -z "$(git -C "$dir" status --porcelain)" ] || { echo "lane: $dir has uncommitted changes; commit or drop them before the next slice"; exit 2; }
    cur=$(git -C "$dir" branch --show-current)
    if [ "$cur" = "$branch" ]; then echo "lane: $dir is already on $branch"; return 0; fi
    # Pushed means the slice's head is on origin under its own name, or already in develop; switching away from anything
    # else leaves commits that only a branch name in this clone points at.
    if ! git -C "$dir" merge-base --is-ancestor HEAD origin/develop 2>/dev/null; then
      [ -n "${LANE_BASE:-}" ] || { [ -z "$cur" ] || git -C "$main" fetch -q origin "$cur" 2>/dev/null || true; }
      [ -n "$cur" ] && git -C "$dir" merge-base --is-ancestor HEAD "origin/$cur" 2>/dev/null \
        || { echo "lane: ${cur:-detached HEAD} in $dir has commits that are not pushed; push the previous slice first"; exit 2; }
    fi
    if git -C "$dir" show-ref -q --verify "refs/heads/$branch"; then
      git -C "$dir" switch -q "$branch"
    else
      git -C "$dir" switch -q --no-track -c "$branch" "$base"
    fi
  else
    [ ! -e "$dir" ] || { echo "lane: $dir exists and is not a worktree"; exit 2; }
    # git prints physical paths, so the folder is resolved the same way before matching.
    n=0; phys=$(cd "${dir%/*}" 2>/dev/null && pwd -P) || phys=
    [ -z "$phys" ] || n=$(git -C "$main" worktree list --porcelain | grep -c "^worktree $phys/" || true)
    [ "$n" -lt "$LANE_CAP" ] || { echo "lane: $n trees under ${dir%/*} (limit $LANE_CAP); finish a lane or run scripts/pm/worktree-cleanup.sh --apply"; exit 2; }
    # --no-track: the branch's upstream is its own name on origin once pushed, never develop.
    git -C "$main" worktree add -q --no-track -b "$branch" "$dir" "$base"
    link_envs "$dir"
  fi
  printf '%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$branch" "$dir" >> "$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)/lanes.tsv"
  echo "lane: $lane is on $branch at $(git -C "$dir" rev-parse --short HEAD) in $dir"
}

self_test() {
  local tmp fail=0
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' RETURN
  git init -q "$tmp/main"
  git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m a
  local m="$tmp/main"
  mkdir -p "$m/.venv/bin" "$m/node_modules/@ops-ai" "$m/node_modules/.pnpm/left-pad@1/node_modules/left-pad" "$m/node_modules/.bin" \
    "$m/packages/usecase-runner" "$m/sdk/typescript" "$m/apps/console/node_modules/@chanl-ai"
  : > "$m/.venv/bin/python"; : > "$m/packages/usecase-runner/package.json"; : > "$m/sdk/typescript/package.json"
  : > "$m/apps/console/package.json"; printf '.venv\nnode_modules\n' > "$m/.git/info/exclude"
  echo main > "$m/node_modules/.modules.yaml"; : > "$m/node_modules/.bin/tsc"
  ln -s .pnpm/left-pad@1/node_modules/left-pad "$m/node_modules/left-pad"
  ln -s ../../packages/usecase-runner "$m/node_modules/@ops-ai/usecase-runner"
  ln -s ../../../../sdk/typescript "$m/apps/console/node_modules/@chanl-ai/ops-ai"
  git -C "$m" add packages sdk apps/console/package.json && git -C "$m" -c user.name=t -c user.email=t@t commit -q -m packages
  export LANE_PLATFORM="$tmp/plat"
  mkdir -p "$tmp/plat/scripts/pm"; printf 'console\nmodels\n' > "$tmp/plat/names.txt"
  # Stand-in for the planning checkout's gate: one lane name per line, as `lane-gate.py --names` prints; PLAT_MODE sets a failure.
  printf 'import os, sys\nif sys.argv[1:] != ["--names"]: sys.exit(2)\nif os.environ.get("PLAT_MODE") == "old": print("lane-gate: no lane \x27--names\x27 in lanes.tsv", file=sys.stderr); sys.exit(2)\nsys.stdout.write(open(os.environ.get("PLAT_NAMES", os.path.dirname(__file__) + "/../../names.txt")).read())\n' > "$tmp/plat/scripts/pm/lane-gate.py"
  (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" console fix/console-thing >/dev/null)
  local dir="$tmp/wt/console"
  check() { if ! eval "$2"; then echo "lane self-test FAILED: $1"; fail=1; fi; }
  check "the worktree is on the new branch" '[ "$(git -C "$dir" branch --show-current)" = fix/console-thing ]'
  check "the branch has no upstream, so a push cannot go to develop" '! git -C "$dir" rev-parse -q --verify "@{upstream}" >/dev/null 2>&1'
  check ".venv is linked to the main checkout's" '[ -L "$dir/.venv" ] && [ -e "$dir/.venv/bin/python" ]'
  check "node_modules is the lane's own folder of links" '[ -d "$dir/node_modules" ] && [ ! -L "$dir/node_modules" ] && [ -L "$dir/node_modules/left-pad" ] && [ -e "$dir/node_modules/left-pad" ]'
  check "the workspace package resolves to the lane's copy" '[ "$(cd "$dir/node_modules/@ops-ai/usecase-runner" && pwd -P)" = "$(cd "$dir/packages/usecase-runner" && pwd -P)" ]'
  check "a nested workspace link (the console's SDK) resolves to the lane's copy" '[ "$(cd "$dir/apps/console/node_modules/@chanl-ai/ops-ai" && pwd -P)" = "$(cd "$dir/sdk/typescript" && pwd -P)" ]'
  check "pnpm's own files are not shared" '[ ! -e "$dir/node_modules/.pnpm" ] && [ ! -e "$dir/node_modules/.modules.yaml" ] && [ -f "$dir/node_modules/.bin/tsc" ] && [ ! -L "$dir/node_modules/.bin" ]'
  echo lane > "$dir/node_modules/.modules.yaml"; echo lane > "$dir/node_modules/.bin/tsc"
  check "a write in the lane leaves the main checkout's files alone" '[ "$(cat "$m/node_modules/.modules.yaml")" = main ] && [ ! -s "$m/node_modules/.bin/tsc" ]'
  check "the links are not seen as changes" '[ -z "$(git -C "$dir" status --porcelain)" ]'
  check "the lane is written down" 'grep -q "fix/console-thing	$dir\$" "$tmp/main/.git/lanes.tsv"'
  rm "$dir/.venv"; bash "$self" --link "$dir" >/dev/null
  check "--link restores a missing .venv" '[ -L "$dir/.venv" ]'
  local cap='' run='(cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" env $cap bash "$self"'
  git -C "$dir" -c user.name=t -c user.email=t@t commit -q --allow-empty -m slice1
  check "a second slice is refused while the first is not pushed" '! eval "$run console fix/console-next >/dev/null 2>&1)"'
  git init -q --bare "$tmp/origin"; git -C "$m" remote add origin "$tmp/origin"; git -C "$dir" push -q origin fix/console-thing
  echo dirt > "$dir/stray.txt"
  check "a dirty tree is refused" '! eval "$run console fix/console-next >/dev/null 2>&1)"'
  rm "$dir/stray.txt"
  check "the next slice switches branch in the same tree" 'eval "$run console fix/console-next >/dev/null)" && [ "$(git -C "$dir" branch --show-current)" = fix/console-next ] && [ ! -e "$tmp/wt/fix-console-next" ]'
  check "the lane has one tree" '[ "$(git -C "$m" worktree list | wc -l | tr -d " ")" = 2 ]'
  check "a full folder refuses a new lane" 'cap=LANE_CAP=1; ! eval "$run models fix/models-x >/dev/null 2>&1)"'
  for i in $(seq 1 12); do git -C "$tmp/main" worktree add -q --detach "$tmp/wtcap/fill$i" HEAD; done
  check "the default limit lets a thirteenth tree in" 'env -u LANE_CAP bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wtcap\" bash \"$self\" console fix/console-cap >/dev/null 2>&1" && [ -d "$tmp/wtcap/console" ]'
  check "an unlisted lane name is refused and the known lanes are named" 'out=$(cd "$tmp/main" && LANE_PLATFORM="$tmp/plat" LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" nosuch fix/x-y 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "console, models" && [ ! -e "$tmp/wt/nosuch" ]'
  check "a missing lanes list refuses" '! (cd "$tmp/main" && LANE_PLATFORM="$tmp/none" LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" console fix/x-z >/dev/null 2>&1)'
  git -C "$tmp/main" config ops.planning "$tmp/plat"
  check "the planning checkout is found through git config ops.planning" 'env -u LANE_PLATFORM bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wt\" bash \"$self\" models fix/models-cfg >/dev/null 2>&1" && [ -d "$tmp/wt/models" ]'
  git -C "$tmp/main" config --unset ops.planning
  check "with neither LANE_PLATFORM nor ops.planning set the lane is refused and both are named" 'out=$(env -u LANE_PLATFORM bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wt2\" bash \"$self\" console fix/x-q 2>&1"); [ $? -ne 0 ] && echo "$out" | grep -q LANE_PLATFORM && echo "$out" | grep -q ops.planning && [ ! -e "$tmp/wt2" ]'
  : > "$tmp/none-names"
  check "a list with no lanes says so" 'out=$(cd "$tmp/main" && PLAT_NAMES="$tmp/none-names" LANE_BASE=HEAD LANE_DIR="$tmp/wt2" bash "$self" console fix/x-e 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "has no lanes"'
  check "a gate without --names says it is too old" 'out=$(cd "$tmp/main" && PLAT_MODE=old LANE_BASE=HEAD LANE_DIR="$tmp/wt2" bash "$self" console fix/x-o 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "too old"'
  [ "$fail" -eq 0 ] && echo "lane self-test: 23 cases passed"
  return "$fail"
}

case "${1:-}" in
  --self-test) self_test ;;
  --link) link_envs "${2:?usage: lane.sh --link <worktree>}" ;;
  # The card behind a branch (git config branch.<branch>.card, in the clone only): scripts/push_gate.py reads it, so a
  # push needs the card's approved plan and review and no card id reaches a branch name or a pull request.
  --set-card) git config "branch.${2:?usage: lane.sh --set-card <branch> <card id>}.card" "${3:?usage: lane.sh --set-card <branch> <card id>}" ;;
  --card)
    card=${2:?usage: lane.sh --card <card id> <lane> <branch>}
    create "${3:?usage: lane.sh --card <card id> <lane> <branch>}" "${4:?usage: lane.sh --card <card id> <lane> <branch>}"
    git config "branch.$4.card" "$card"
    ;;
  "" | -*) echo "usage: lane.sh [--card <id>] <lane> <branch> | --set-card <branch> <id> | --link <worktree> | --self-test"; exit 2 ;;
  *) create "$1" "${2:?usage: lane.sh <lane> <branch>}" ;;
esac
