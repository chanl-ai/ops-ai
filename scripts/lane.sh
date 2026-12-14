#!/usr/bin/env bash
# `make lane LANE=l BRANCH=x`: the one tree of lane l, at ops-ai-worktrees/<lane> beside the main checkout, on branch x. A
# lane has one tree for all its slices: a later slice switches branch in that tree, after the previous slice is pushed and
# the tree is clean. This script is the only way a lane tree is made (the machine guard refuses a raw `git worktree add`).
# A new branch starts from origin/develop. Each tree gets its own Python environment: `uv sync --frozen` run in the tree with
# UV_PROJECT_ENVIRONMENT set to <tree>/.venv (uv links from its cache, so it takes seconds and little disk). The lane is
# written to <git common dir>/lanes.tsv (time, branch, path), which `git worktree list` cannot tell apart from a review or
# throwaway tree.
#   lane.sh <lane> <branch>  create the lane's tree on a new branch, or switch the existing tree to the branch
#   lane.sh --card <id> <lane> <branch>  the same, and link the branch to its card; --set-card <branch> <id> links an existing branch
#   lane.sh venv <lane>     give an existing lane its own .venv: a lane made before this has a link to the main checkout's,
#                           and a `uv sync` or `uv run` in it re-points every editable install of that shared .venv at the lane
#   lane.sh brief [lane-or-branch]  one screen for a helper starting in a tree (default: the current one): branch and path,
#                           ahead and behind origin/develop, last 5 commits, diff stat, uncommitted files, PR and failing
#                           checks, the review verdict for the head, the card's acceptance lines, the test files touched
#   lane.sh --link <dir>    link the main checkout's .venv into a worktree that has none and is not a lane (verify-staged.sh
#                           calls this); it installs nothing, because a pnpm install in a commit hook rewrites the shared git
#                           hooks while the hook runs
#   lane.sh --self-test     all of it, in a throwaway repository
# uv and make find a lane's environment as <tree>/.venv. A shell that exports UV_PROJECT_ENVIRONMENT must point it at the tree's
# own .venv (export UV_PROJECT_ENVIRONMENT=<tree>/.venv), or uv uses that environment instead.
# node_modules are the tree's own pnpm install, never links into another checkout: a next that resolves outside the tree
# fails Turbopack's root check, so the embed dev server cannot compile, and an install through such a link would write into
# the other checkout. A new tree and each later slice run `pnpm install --frozen-lockfile --prefer-offline` unless the tree
# is installed: a stamp (lane-install in the tree's git folder, written only after pnpm exits 0 and holding the lockfile it
# installed) matches the current pnpm-lock.yaml, and every app that depends on next reaches a next inside the tree. next
# alone proves nothing, since pnpm links it before the steps that can still fail; a failed install leaves no stamp, so the
# next run installs again, and so does a branch with another lockfile. pnpm links the packages from its per-user store,
# which takes seconds on a warm one. The links of an older tree that lead out of it are dropped (only the links, never what
# they point at) before the install, and the install is refused, naming what runs, while a process other than this
# command's parents and its own process group has its working directory in the tree or a service of a stack started from
# it is alive.
set -euo pipefail
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

main_checkout() { git -C "$1" worktree list --porcelain | sed -n '1s/^worktree //p'; }

# True when tree $1 is a lane's: `make lane` marked its git folder (lane-created), it sits under the lanes folder, or lanes.tsv lists it.
is_lane() {
  local phys main root common
  phys=$(cd -P "$1" && pwd -P)
  main=$(main_checkout "$1")
  [ ! -e "$(git -C "$1" rev-parse --absolute-git-dir)/lane-created" ] || return 0
  root=$(cd -P "${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}" 2>/dev/null && pwd -P) || root=
  if [ -n "$root" ]; then case "$phys/" in "$root"/*) return 0 ;; esac; fi
  common=$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)
  awk -F'\t' -v a="$1" -v b="$phys" '$3 == a || $3 == b { f = 1 } END { exit !f }' "$common/lanes.tsv" 2>/dev/null
}

# Writes the lane's row (time, branch, path) to lanes.tsv unless the branch and path are there already.
note_lane() { # main checkout, branch, tree
  local f
  f="$(git -C "$1" rev-parse --path-format=absolute --git-common-dir)/lanes.tsv"
  awk -F'\t' -v b="$2" -v d="$3" '$2 == b && $3 == d { f = 1 } END { exit !f }' "$f" 2>/dev/null \
    || printf '%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" "$3" >> "$f"
}

# Puts tree $1's .venv back as it was before a sync: a folder the sync made ($3 set) is removed, and the link it replaced ($2) is restored.
undo_venv() {
  [ -z "$3" ] || rm -rf "$1/.venv"
  [ -z "$2" ] || ln -s "$2" "$1/.venv"
}

link_envs() {
  local dir=$1 main
  main=$(main_checkout "$dir")
  [ "$main" != "$(cd "$dir" && pwd -P)" ] || return 0
  # A lane that shared the main checkout's .venv would have its editable installs moved by every uv run in any tree.
  if is_lane "$dir"; then echo "lane: $dir is a lane's tree and has its own .venv, never a link to the main checkout's: use scripts/lane.sh venv <lane>" >&2; return 2; fi
  if [ -e "$main/.venv" ] && [ ! -e "$dir/.venv" ]; then
    ln -s "$main/.venv" "$dir/.venv"
    echo "lane: linked .venv from $main"
  fi
}

# The tree's own Python environment: `uv sync --frozen` run inside the tree with UV_PROJECT_ENVIRONMENT set to <tree>/.venv (uv
# links from its cache, so it is quick and small). One .venv linked into several trees is re-pointed at whichever tree last ran
# `uv sync` or `uv run`, because its editable installs name that tree's sources, so every other tree's tests then import the
# wrong code. A .venv that is a link (a lane made before this) is replaced by the build; when the sync fails the link is put
# back, and a half-built folder is removed so the next make lane builds it again.
sync_venv() {
  local dir old fresh= busy
  dir=$(cd -P "$1" && pwd -P)
  command -v uv >/dev/null || { echo "lane: uv is not installed; install it, then run make lane for this lane again" >&2; return 1; }
  # A tree that has a .venv keeps it while something runs in it (a stack started from the tree runs <tree>/.venv/bin/python, and
  # the folder is half built for the seconds a sync takes); running_in is the check install_modules makes before it installs.
  if [ -e "$dir/.venv" ] || [ -L "$dir/.venv" ]; then
    busy=$(running_in "$dir") || true
    if [ -n "$busy" ]; then
      { echo "lane: not building $dir/.venv, because this runs in it:"; echo "$busy" | sed 's/^/  /'; echo "lane: stop it, then run scripts/lane.sh venv for this lane"; } >&2
      return 1
    fi
  fi
  old=$(readlink "$dir/.venv" || true)
  { [ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ]; } || fresh=1
  [ ! -L "$dir/.venv" ] || rm "$dir/.venv"
  # An interrupt leaves no half-built folder and no lane without its link: the old state comes back, then the command ends.
  trap 'undo_venv "$dir" "$old" "$fresh"; trap - INT TERM; exit 130' INT TERM
  echo "lane: uv sync --frozen in $dir, into its own .venv"
  SECONDS=0
  if (cd "$dir" && UV_PROJECT_ENVIRONMENT="$dir/.venv" uv sync --frozen); then
    trap - INT TERM
    echo "lane: $dir/.venv is built (${SECONDS}s); uv and make in the tree use it; a shell that exports UV_PROJECT_ENVIRONMENT must point it there"
  else
    trap - INT TERM
    undo_venv "$dir" "$old" "$fresh"
    echo "lane: uv sync failed in $dir; run make lane for this lane again once uv works" >&2
    return 1
  fi
}

# `lane.sh venv <lane>`: the lane's tree gets its own .venv in place of the link an older lane has, or a fresh sync of its own.
venv_cmd() {
  local lane=${1:?usage: lane.sh venv <lane>} main dir
  main=$(main_checkout .)
  dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${lane//\//-}"
  [ -e "$dir/.git" ] || { echo "lane: no tree for lane '$lane' at $dir; make lane LANE=$lane BRANCH=<branch> makes it" >&2; exit 2; }
  sync_venv "$dir"
}

# The links under tree $1's node_modules folders whose targets lie outside the tree, one per line.
leaving() {
  local root dir l t
  root=$(cd -P "$1" && pwd -P)
  for dir in "$1/node_modules" "$1"/apps/*/node_modules "$1"/packages/*/node_modules "$1"/sdk/*/node_modules; do
    [ -d "$dir" ] || continue
    find "$dir" -maxdepth 2 -type l | while IFS= read -r l; do
      t=$(cd -P "$l" 2>/dev/null && pwd -P) || continue # a link to a file, or a dangling one, has no folder to compare
      case "$t/" in "$root"/*) ;; *) echo "$l" ;; esac
    done
  done
}

# True when every app of tree $1 that depends on next reaches a next inside the tree; a link into another checkout, a
# dangling one and no link at all are not.
own_next() {
  local root pkg real
  root=$(cd -P "$1" && pwd -P)
  for pkg in "$1"/apps/*/package.json; do
    [ -f "$pkg" ] && grep -q '"next"' "$pkg" || continue
    real=$(cd -P "${pkg%/package.json}/node_modules/next" 2>/dev/null && pwd -P) || return 1
    case "$real/" in "$root"/*) ;; *) return 1 ;; esac
  done
  return 0
}

# The stamp of a successful install is a file in the tree's own git folder: pnpm never touches it, a status of the tree never
# shows it, and git removes it with the tree. It holds the id of the lockfile that was installed.
stamp_file() { echo "$(git -C "$1" rev-parse --absolute-git-dir)/lane-install"; }
lock_id() { git -C "$1" hash-object "$1/pnpm-lock.yaml" 2>/dev/null || echo none; }

# True when tree $1 was installed by a pnpm that exited 0 for the lockfile it has now, and its next is its own.
installed() { [ "$(cat "$(stamp_file "$1")" 2>/dev/null)" = "$(lock_id "$1")" ] && own_next "$1"; }

# What runs in tree $1, one line each: a process other than this command's parents and its own process group with its
# working directory in the tree (the scan builder-watch.sh reads too), and a live service of a stack started from it (the <svc>.pid and <svc>.rev files
# scripts/stack.sh keeps in the main checkout's .run, and in .run/offset-N for a preview).
running_in() {
  local root skip p pg c run rev svc from rest pid
  root=$(cd -P "$1" && pwd -P)
  skip=" "; p=$$
  while [ "${p:-0}" -gt 1 ]; do skip="$skip$p "; p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ' || true); done
  pg=$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ' || true)
  # Scanned from /, so the scan's own processes have no folder of the tree to show.
  (cd / && bash "$(dirname "$self")/process-dirs.sh") | awk -F'\t' -v root="$root" -v skip="$skip" '
    ($2 == root || index($2, root "/") == 1) && index(skip, " " $1 " ") == 0 { print $1 }' |
    while read -r c; do
      # This command's own process group (its pipeline, such as a tail, and its forks) does not run in the tree, and neither does a process that has gone.
      ps -p "$c" >/dev/null 2>&1 || continue
      [ "$(ps -o pgid= -p "$c" 2>/dev/null | tr -d ' ')" != "$pg" ] || continue
      echo "pid $c $(ps -o command= -p "$c" 2>/dev/null | cut -c1-70)"
    done
  for run in "$(main_checkout "$1")/.run" "$(main_checkout "$1")"/.run/offset-*; do
    for rev in "$run"/*.rev; do
      [ -f "$rev" ] || continue
      svc=$(basename "$rev" .rev); from=; read -r from rest < "$rev" || true
      [ -n "$from" ] && [ "$(cd -P "$from" 2>/dev/null && pwd -P)" = "$root" ] || continue
      pid=$(cat "$run/$svc.pid" 2>/dev/null) || continue
      ! kill -0 "$pid" 2>/dev/null || echo "the $svc service of a stack started from this tree (pid $pid)"
    done
  done
}

# Gives tree $1 its own install unless it has one already, and stamps it only once pnpm has exited 0.
install_modules() {
  local dir=$1 l busy
  ! installed "$dir" || return 0
  busy=$(running_in "$dir") || true
  if [ -n "$busy" ]; then
    { echo "lane: not installing in $dir, because this runs in it:"; echo "$busy" | sed 's/^/  /'; echo "lane: stop it, then run make lane for this lane again"; } >&2
    return 2
  fi
  leaving "$dir" | while IFS= read -r l; do rm -f "$l"; done
  rm -f "$(stamp_file "$dir")"
  echo "lane: pnpm install --frozen-lockfile in $dir"
  (cd "$dir" && pnpm install --frozen-lockfile --prefer-offline) \
    || { echo "lane: pnpm install failed in $dir; the tree is there, run make lane for it again once pnpm works" >&2; return 1; }
  lock_id "$dir" > "$(stamp_file "$dir")"
}

# The most working copies of this repo, wherever they sit (owner decision 2026-12-08). The main checkout and throwaway
# copies (a path with /.cl/tmp/ or /scratchpad/) do not count. The machine guard's own cap (25) is a looser backstop.
LANE_CAP=${LANE_CAP:-6}

LANE_CAP_SINCE=${LANE_CAP_SINCE:-2026-12-08}

# `make lane` marks each copy it creates with lane-created (UTC time) in the copy's git folder. A copy counts only if the
# marker exists and is dated on or after LANE_CAP_SINCE; older copies and unmarked ones never count. Folder mtimes are not
# used: any git operation in the admin folder moves them.
copy_paths() {
  local p admin made
  git -C "$1" worktree list --porcelain | awk '/^worktree /{n++; if (n > 1) print substr($0, 10)}' | grep -v -e '/\.cl/tmp/' -e '/scratchpad/' | while IFS= read -r p; do
    admin=$(git -C "$p" rev-parse --absolute-git-dir 2>/dev/null) || continue
    made=$(head -c 10 "$admin/lane-created" 2>/dev/null) || continue
    [ -n "$made" ] && [ "$made" \> "$LANE_CAP_SINCE" -o "$made" = "$LANE_CAP_SINCE" ] && printf '%s\n' "$p"
  done || true
}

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
    # The tree is clean here, and the slice check below proves it is pushed, so an older lane's link to the shared .venv is converted
    # now; a sync that fails keeps the link and only warns. A first sync that failed left no .venv: this run builds it.
    if [ -L "$dir/.venv" ]; then
      sync_venv "$dir" || echo "lane: $dir/.venv stays linked to the shared one; run scripts/lane.sh venv <lane> once uv works and nothing runs in the tree" >&2
    elif [ ! -e "$dir/.venv" ]; then
      sync_venv "$dir"
    fi
    cur=$(git -C "$dir" branch --show-current)
    if [ "$cur" = "$branch" ]; then echo "lane: $dir is already on $branch"; install_modules "$dir"; return 0; fi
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
    copies=$(copy_paths "$main"); n=$(printf '%s' "$copies" | grep -c . || true)
    if [ "$n" -ge "$LANE_CAP" ]; then
      echo "lane: $n working copies of this repo (limit $LANE_CAP, decided 2026-12-08):"; printf '%s\n' "$copies" | sed 's/^/  /'
      echo "lane: free one: finish its pull request and run scripts/pm/worktree-cleanup.sh --sweep --apply in the planning checkout (removes only merged or idle, clean, pushed copies), or git worktree remove a copy of yours"
      exit 2
    fi
    # --no-track: the branch's upstream is its own name on origin once pushed, never develop.
    git -C "$main" worktree add -q --no-track -b "$branch" "$dir" "$base"
    date -u +%Y-%m-%dT%H:%M:%SZ > "$(git -C "$dir" rev-parse --absolute-git-dir)/lane-created"
    # The row is written before the sync, so a lane whose sync fails is still recorded.
    note_lane "$main" "$branch" "$dir"
    sync_venv "$dir"
  fi
  note_lane "$main" "$branch" "$dir"
  install_modules "$dir"
  echo "lane: $lane is on $branch at $(git -C "$dir" rev-parse --short HEAD) in $dir"
}

# `lane.sh brief [lane-or-branch]`: what a helper agent needs before its first edit, in one call in place of the separate git log,
# git diff, git status, git fetch, gh pr view and card read each helper started with. It defaults to the current tree and prints
# one section per question. A section is at most 10 lines with its header (a longer one ends "(+N more)"), and a missing PR,
# card or develop prints "none" and does not fail, since a new branch has neither.
brief_head() { printf '== %s ==\n' "$1"; }

brief_cap() {
  awk -v max=9 '{ b[NR] = $0 } END { if (NR == 0) print "none"; else if (NR <= max) for (i = 1; i <= NR; i++) print b[i]; else { for (i = 1; i < max; i++) print b[i]; print "(+" NR - max + 1 " more)" } }'
}

# PR number, state, head, failing checks by name, and the review verdict for the head, read by `pr_flow.py head-verdict` (the
# queue's reader: first line of a comment only), so the two never disagree about what counts as a verdict.
brief_pr() { # tree, branch
  local json
  [ -n "$2" ] || { echo none; return 0; }
  json=$(cd "$1" && gh pr view "$2" --json number,state,headRefOid,statusCheckRollup,comments 2>/dev/null) || { echo none; return 0; }
  printf '%s' "$json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
head = d.get("headRefOid") or ""
bad = {"FAILURE", "TIMED_OUT", "CANCELLED", "ERROR", "ACTION_REQUIRED", "STARTUP_FAILURE"}
fails = [c.get("name") or c.get("context") or "?" for c in d.get("statusCheckRollup") or [] if (c.get("conclusion") or c.get("state") or "").upper() in bad]
print("#%s %s head %s" % (d.get("number"), d.get("state"), head[:12]))
print("failing: " + (", ".join(fails) or "none"))
' || { echo none; return 0; }
  echo "code review at head: $(printf '%s' "$json" | python3 "$(dirname "$self")/pr_flow.py" head-verdict 2>/dev/null || echo unreadable)"
}

# The card id the branch is linked to (lane.sh --set-card) and only the acceptance array of `cl story read <id> --json`.
brief_card() { # tree, branch
  local id json
  id=$([ -z "$2" ] || git -C "$1" config --get "branch.$2.card" 2>/dev/null || true)
  [ -n "$id" ] || { echo none; return 0; }
  echo "$id"
  json=$(cd "$1" && cl story read "$id" --json 2>/dev/null) || { echo "acceptance: none (cl story read failed)"; return 0; }
  printf '%s' "$json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
a = d.get("acceptance")
if a is None and isinstance(d.get("story"), dict):
    a = d["story"].get("acceptance")
if isinstance(a, str):
    a = a.splitlines()
items = []
for x in a or []:
    if isinstance(x, dict):
        x = x.get("text") or x.get("criterion") or x.get("title") or next((v for v in x.values() if isinstance(v, str)), "")
    x = " ".join(str(x).split())
    if x:
        items.append("- " + x)
print("\n".join(items) if items else "acceptance: none")
' || echo "acceptance: none"
}

brief_cmd() {
  local arg=${1:-} main dir branch base mb behind ahead
  local re='(^|/)(tests?|__tests__)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$'
  main=$(main_checkout .)
  if [ -z "$arg" ]; then
    dir=$(git rev-parse --show-toplevel)
  else
    dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${arg//\//-}"
    [ -e "$dir/.git" ] || dir=$(git -C "$main" worktree list --porcelain | awk -v b="branch refs/heads/$arg" '/^worktree /{ p = substr($0, 10) } $0 == b { print p; exit }')
    { [ -n "$dir" ] && [ -e "$dir/.git" ]; } || { echo "lane: no tree for lane or branch '$arg'" >&2; exit 2; }
  fi
  dir=$(cd -P "$dir" && pwd -P)
  branch=$(git -C "$dir" branch --show-current)
  base=${LANE_BASE:-origin/develop}
  # One fetch, quiet and allowed to fail: offline, the counts read the develop fetched last.
  [ -n "${LANE_BASE:-}" ] || git -C "$dir" fetch -q origin develop 2>/dev/null || true
  brief_head lane; printf 'branch: %s\ntree: %s\n' "${branch:-(detached HEAD)}" "$dir"
  brief_head develop
  if mb=$(git -C "$dir" merge-base "$base" HEAD 2>/dev/null); then
    read -r behind ahead < <(git -C "$dir" rev-list --left-right --count "$base...HEAD")
    echo "ahead $ahead, behind $behind of $base"
  else
    mb=; echo none
  fi
  brief_head commits; git -C "$dir" log -5 --format='%h %s' | brief_cap
  brief_head diff; if [ -n "$mb" ]; then git -C "$dir" diff --stat "$mb" HEAD | brief_cap; else echo none; fi
  brief_head uncommitted; git -C "$dir" status --porcelain -uall | brief_cap
  brief_head pr; brief_pr "$dir" "$branch" | brief_cap
  brief_head card; brief_card "$dir" "$branch" | brief_cap
  brief_head tests
  if [ -n "$mb" ]; then { git -C "$dir" diff --name-only "$mb"; git -C "$dir" ls-files --others --exclude-standard; } | sort -u | { grep -E "$re" || true; } | brief_cap; else echo none; fi
}

self_test() {
  local tmp fail=0
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' RETURN
  # A stand-in for pnpm, so no test installs anything: it logs where it ran and with what, then leaves what an install
  # leaves (a store folder holding next, and the embed app's relative link to it); PNPM_FAIL=1 makes it fail at once, and PNPM_FAIL=late after it has linked next.
  mkdir "$tmp/bin"; : > "$tmp/pnpm.log"; export PNPM_LOG="$tmp/pnpm.log" PATH="$tmp/bin:$PATH"
  cat > "$tmp/bin/pnpm" <<'EOF'
#!/bin/sh
printf '%s %s\n' "$(pwd -P)" "$*" >> "$PNPM_LOG"
[ "${PNPM_FAIL:-}" != 1 ] || exit 1
mkdir -p node_modules/.pnpm/next@1/node_modules/next apps/embed/node_modules
ln -sfn ../../../node_modules/.pnpm/next@1/node_modules/next apps/embed/node_modules/next
[ "${PNPM_FAIL:-}" != late ] || exit 1
EOF
  chmod +x "$tmp/bin/pnpm"
  # A stand-in for uv: it logs where it ran, with what and with which UV_PROJECT_ENVIRONMENT, then does the part of a sync that
  # matters here: it writes the editable-install file of the environment uv resolves (UV_PROJECT_ENVIRONMENT, else <project>/.venv,
  # followed through a link as uv follows it), naming the folder it ran in. UV_FAIL=1 makes it fail before it writes anything,
  # UV_FAIL=partial after it made the environment's folder (a half-built .venv), and UV_FAIL=hang leaves it waiting there.
  : > "$tmp/uv.log"; export UV_LOG="$tmp/uv.log"
  cat > "$tmp/bin/uv" <<'EOF'
#!/bin/sh
printf '%s %s env=%s\n' "$(pwd -P)" "$*" "${UV_PROJECT_ENVIRONMENT:-}" >> "$UV_LOG"
[ "${UV_FAIL:-}" != 1 ] || exit 1
env=${UV_PROJECT_ENVIRONMENT:-$(pwd -P)/.venv}
mkdir -p "$env/bin" "$env/lib/python3/site-packages"
[ "${UV_FAIL:-}" != partial ] || exit 1
[ "${UV_FAIL:-}" != hang ] || exec sleep 30
: > "$env/bin/python"; pwd -P > "$env/lib/python3/site-packages/_editable_impl_ops_access.pth"
EOF
  chmod +x "$tmp/bin/uv"
  git init -q "$tmp/main"
  git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m a
  local m="$tmp/main"
  # The main checkout's node_modules holds a link (left-pad) that a lane built from it would carry over.
  mkdir -p "$m/.venv/bin" "$m/node_modules/.pnpm/left-pad@1/node_modules/left-pad" "$m/apps/embed"
  : > "$m/.venv/bin/python"; printf '.venv\nnode_modules\n' > "$m/.git/info/exclude"
  # The main checkout's .venv is the shared one: its editable-install file names the main checkout, and a lane must never move it.
  mkdir -p "$m/.venv/lib/python3/site-packages"
  echo "$m/packages/ops_access/src" > "$m/.venv/lib/python3/site-packages/_editable_impl_ops_access.pth"
  cp "$m/.venv/lib/python3/site-packages/_editable_impl_ops_access.pth" "$tmp/pth.main"
  printf '{"dependencies": {"next": "1"}}\n' > "$m/apps/embed/package.json"
  ln -s .pnpm/left-pad@1/node_modules/left-pad "$m/node_modules/left-pad"
  git -C "$m" add apps/embed/package.json && git -C "$m" -c user.name=t -c user.email=t@t commit -q -m embed
  export LANE_PLATFORM="$tmp/plat"
  mkdir -p "$tmp/plat/scripts/pm"; printf 'console\nmodels\n' > "$tmp/plat/names.txt"
  # Stand-in for the planning checkout's gate: one lane name per line, as `lane-gate.py --names` prints; PLAT_MODE sets a failure.
  printf 'import os, sys\nif sys.argv[1:] != ["--names"]: sys.exit(2)\nif os.environ.get("PLAT_MODE") == "old": print("lane-gate: no lane \x27--names\x27 in lanes.tsv", file=sys.stderr); sys.exit(2)\nsys.stdout.write(open(os.environ.get("PLAT_NAMES", os.path.dirname(__file__) + "/../../names.txt")).read())\n' > "$tmp/plat/scripts/pm/lane-gate.py"
  (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" console fix/console-thing >/dev/null)
  local dir="$tmp/wt/console" dp mp
  dp=$(cd -P "$dir" && pwd -P); mp=$(cd -P "$m" && pwd -P)
  local cases=0
  check() { cases=$((cases + 1)); if ! eval "$2"; then echo "lane self-test FAILED: $1"; fail=1; fi; }
  check "the worktree is on the new branch" '[ "$(git -C "$dir" branch --show-current)" = fix/console-thing ]'
  check "the branch has no upstream, so a push cannot go to develop" '! git -C "$dir" rev-parse -q --verify "@{upstream}" >/dev/null 2>&1'
  local pth=lib/python3/site-packages/_editable_impl_ops_access.pth shared
  shared="$m/.venv/$pth"
  check "a new lane has its own .venv: a folder, built by uv sync --frozen inside the lane with UV_PROJECT_ENVIRONMENT set to it" '[ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ] && [ "$(cat "$UV_LOG")" = "$dp sync --frozen env=$dp/.venv" ] && [ "$(cat "$dir/.venv/$pth")" = "$dp" ]'
  (cd "$dir" && uv sync --frozen)
  check "a sync inside the new lane leaves the shared .venv's editable installs as they were" 'cmp -s "$shared" "$tmp/pth.main"'
  check "a new tree has no link into the main checkout in its node_modules folders" '[ -d "$dir/node_modules" ] && [ ! -L "$dir/node_modules" ] && [ -z "$(find "$dir/node_modules" "$dir"/apps/*/node_modules -maxdepth 2 -lname "$mp/*" 2>/dev/null)" ]'
  check "a new tree with no next gets pnpm install --frozen-lockfile inside it, and its next is its own" '[ "$(cat "$PNPM_LOG" 2>/dev/null)" = "$dp install --frozen-lockfile --prefer-offline" ] && [ "$(cd -P "$dir/apps/embed/node_modules/next" && pwd -P)" = "$dp/node_modules/.pnpm/next@1/node_modules/next" ]'
  check "the links are not seen as changes" '[ -z "$(git -C "$dir" status --porcelain)" ]'
  check "the lane is written down" 'grep -q "fix/console-thing	$dir\$" "$tmp/main/.git/lanes.tsv"'
  # --link is for a tree that is not a lane: a lane given the link would have its editable installs moved by every uv run in any tree.
  check "--link refuses a lane's tree, says to use lane.sh venv, and leaves it without a link" 'rm -rf "$dir/.venv"; out=$(bash "$self" --link "$dir" 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "lane.sh venv" && [ ! -e "$dir/.venv" ] && [ ! -L "$dir/.venv" ]'
  git -C "$tmp/main" worktree add -q --detach "$tmp/plain" HEAD
  check "--link links the main checkout's .venv into a tree that is not a lane" 'bash "$self" --link "$tmp/plain" >/dev/null && [ -L "$tmp/plain/.venv" ]'
  git -C "$tmp/main" worktree remove --force "$tmp/plain"
  # A lane made before the change has the link. A sync that fails after it made a folder, or an interrupt, puts the link back; one that
  # works swaps it for the lane's own folder, and the shared .venv keeps its files either way.
  ln -s "$m/.venv" "$dir/.venv"
  check "lane.sh venv with a sync that fails after it made a folder fails, says so, and leaves the older lane's link and no folder" 'out=$(cd "$tmp/main" && UV_FAIL=partial LANE_DIR="$tmp/wt" bash "$self" venv console 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "uv sync failed" && [ -L "$dir/.venv" ] && [ "$(readlink "$dir/.venv")" = "$m/.venv" ]'
  interrupted() {
    local sp i
    # The whole process group gets the signal, as an interrupt from a terminal does: the sync dies and the script's trap restores the link.
    # The subshell's own exit ends the wait before the script has finished that, so the link is waited for.
    set -m; (cd "$tmp/main" && UV_FAIL=hang LANE_DIR="$tmp/wt" bash "$self" venv console >/dev/null 2>&1) & sp=$!; set +m
    for i in $(seq 1 50); do [ ! -L "$dir/.venv" ] && [ -d "$dir/.venv/bin" ] && break; sleep 0.2; done
    kill -TERM -- "-$sp"; { wait "$sp"; } 2>/dev/null || true
    for i in $(seq 1 50); do [ -L "$dir/.venv" ] && break; sleep 0.1; done
    [ -L "$dir/.venv" ] && [ "$(readlink "$dir/.venv")" = "$m/.venv" ]
  }
  check "an interrupt during the sync leaves the older lane's link and no folder" 'interrupted'
  check "lane.sh venv swaps the older lane's link for its own .venv and leaves the shared one's files" '(cd "$tmp/main" && LANE_DIR="$tmp/wt" bash "$self" venv console >/dev/null) && [ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ] && [ "$(cat "$dir/.venv/$pth")" = "$dp" ] && cmp -s "$shared" "$tmp/pth.main" && [ -e "$m/.venv/bin/python" ]'
  check "lane.sh venv for a lane with no tree is refused and says so" 'out=$(cd "$tmp/main" && LANE_DIR="$tmp/wt" bash "$self" venv nosuch 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "no tree"'
  local cap='' run='(cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" env $cap bash "$self"'
  git -C "$dir" -c user.name=t -c user.email=t@t commit -q --allow-empty -m slice1
  check "a second slice is refused while the first is not pushed" '! eval "$run console fix/console-next >/dev/null 2>&1)"'
  git init -q --bare "$tmp/origin"; git -C "$m" remote add origin "$tmp/origin"; git -C "$dir" push -q origin fix/console-thing
  echo dirt > "$dir/stray.txt"
  check "a dirty tree is refused" '! eval "$run console fix/console-next >/dev/null 2>&1)"'
  rm "$dir/stray.txt"
  check "the next slice switches branch in the same tree" 'eval "$run console fix/console-next >/dev/null)" && [ "$(git -C "$dir" branch --show-current)" = fix/console-next ] && [ ! -e "$tmp/wt/fix-console-next" ]'
  check "the next slice leaves a tree that has its own next alone" '[ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = 1 ]'
  check "the next make lane converts an older lane's link; a sync that fails keeps the link and only warns" 'rm -rf "$dir/.venv"; ln -s "$m/.venv" "$dir/.venv"; cap=UV_FAIL=partial; out=$(eval "$run console fix/console-next 2>&1)"); rc=$?; cap=; [ "$rc" -eq 0 ] && echo "$out" | grep -q "stays linked" && [ -L "$dir/.venv" ] && eval "$run console fix/console-next >/dev/null 2>&1)" && [ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ] && cmp -s "$shared" "$tmp/pth.main"'
  check "a lane with no .venv at all gets its own at the next make lane" 'rm -rf "$dir/.venv"; eval "$run console fix/console-next >/dev/null 2>&1)"; [ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ]'
  mkdir -p "$dir/apps/embed/node_modules"; rm -f "$dir/apps/embed/node_modules/next"; ln -s "$mp/node_modules/left-pad" "$dir/apps/embed/node_modules/next"
  eval "$run console fix/console-next >/dev/null 2>&1)"
  check "a tree whose next leads out of it is installed again" '[ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = 2 ] && [ "$(cd -P "$dir/apps/embed/node_modules/next" && pwd -P)" = "$dp/node_modules/.pnpm/next@1/node_modules/next" ]'
  rm -f "$dir/apps/embed/node_modules/next"
  check "a failing install fails the command and says so" 'cap=PNPM_FAIL=1; out=$(eval "$run console fix/console-next 2>&1)"); rc=$?; cap=; [ "$rc" -ne 0 ] && echo "$out" | grep -q "pnpm install failed"'
  # An install that fails after it has linked next, the same command again, then a branch with another lockfile.
  reinstalled() {
    local n
    cap=PNPM_FAIL=late; ! eval "$run console fix/console-next >/dev/null 2>&1)" || return 1; cap=
    n=$(wc -l < "$PNPM_LOG" | tr -d " ")
    eval "$run console fix/console-next >/dev/null 2>&1)" && [ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = $((n + 1)) ] || return 1
    echo 2 > "$dir/pnpm-lock.yaml"; git -C "$dir" add pnpm-lock.yaml; git -C "$dir" -c user.name=t -c user.email=t@t commit -q -m lock
    eval "$run console fix/console-next >/dev/null 2>&1)" && [ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = $((n + 2)) ]
  }
  check "an install that failed after next was linked, and one for another lockfile, are run again by the next command" 'reinstalled'
  # A tree that needs an install with something running in it: first a process whose working directory is the tree, then a
  # live service of a stack started from it. Each refuses the install and says what runs.
  busy_refused() {
    local sp out rc n
    n=$(wc -l < "$PNPM_LOG" | tr -d " "); rm -f "$dir/apps/embed/node_modules/next"
    set -m; (cd "$dir" && exec sleep 60) & sp=$!; set +m; sleep 1
    out=$(eval "$run console fix/console-next 2>&1)"); rc=$?
    kill "$sp"; { wait "$sp"; } 2>/dev/null
    [ "$rc" -ne 0 ] && echo "$out" | grep -q "pid $sp " || return 1
    (cd "$tmp" && exec sleep 60) & sp=$!
    mkdir -p "$m/.run"; echo "$sp" > "$m/.run/console.pid"; echo "$dir abc" > "$m/.run/console.rev"
    out=$(eval "$run console fix/console-next 2>&1)"); rc=$?
    kill "$sp"; { wait "$sp"; } 2>/dev/null; rm -rf "$m/.run"
    [ "$rc" -ne 0 ] && echo "$out" | grep -q "console service" && [ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = "$n" ] || return 1
    # The command run from inside the tree with its output piped (job control on, so the pipeline is its own process group)
    # has a shell above it and a cat beside it in the tree; neither stops it.
    out=$(cd "$dir" && set -m && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" console fix/console-next 2>&1 | cat); rc=$?
    [ "$rc" -eq 0 ] && [ "$(wc -l < "$PNPM_LOG" | tr -d " ")" = $((n + 1)) ]
  }
  check "a process or stack service in a tree refuses its install and is named; the command's own shell and pipeline do not" 'busy_refused'
  # An older lane's link is not swapped under something running in the tree: lane.sh venv refuses and names it, make lane keeps the
  # link and warns, and the shared .venv's files stay as they were. Once the process is gone the conversion goes through.
  busy_link_kept() {
    local sp out rc
    rm -rf "$dir/.venv"; ln -s "$m/.venv" "$dir/.venv"
    set -m; (cd "$dir" && exec sleep 60) & sp=$!; set +m; sleep 1
    out=$(cd "$tmp/main" && LANE_DIR="$tmp/wt" bash "$self" venv console 2>&1); rc=$?
    if [ "$rc" -ne 0 ] && echo "$out" | grep -q "pid $sp " && [ -L "$dir/.venv" ]; then
      out=$(eval "$run console fix/console-next 2>&1)"); rc=$?
      [ "$rc" -eq 0 ] && echo "$out" | grep -q "pid $sp " && echo "$out" | grep -q "stays linked" && [ -L "$dir/.venv" ] || rc=1
    else rc=1; fi
    kill "$sp"; { wait "$sp"; } 2>/dev/null
    [ "$rc" -eq 0 ] && cmp -s "$shared" "$tmp/pth.main" || return 1
    (cd "$tmp/main" && LANE_DIR="$tmp/wt" bash "$self" venv console >/dev/null 2>&1) && [ -d "$dir/.venv" ] && [ ! -L "$dir/.venv" ]
  }
  check "an older lane's link is kept, and the process named, while something runs in the tree; the conversion goes through once it is gone" 'busy_link_kept'
  check "the links that lead out of a tree are dropped before its install, and the main checkout stays as it was" 'rm -rf "$dir/node_modules"; ln -s "$mp/node_modules" "$dir/node_modules"; eval "$run console fix/console-next >/dev/null 2>&1)"; [ ! -L "$dir/node_modules" ] && [ -d "$dir/node_modules/.pnpm/next@1" ] && [ ! -e "$m/node_modules/.pnpm/next@1" ]'
  check "the lane has one tree" '[ "$(git -C "$m" worktree list | wc -l | tr -d " ")" = 2 ]'
  # A first sync that fails after it made a folder: the lane is recorded, no half-built .venv stays, and the next make lane builds it.
  firstfail() {
    local out rc
    out=$(cd "$tmp/main" && UV_FAIL=partial LANE_BASE=HEAD LANE_DIR="$tmp/wtfail" bash "$self" models fix/models-uvfail 2>&1); rc=$?
    [ "$rc" -ne 0 ] && echo "$out" | grep -q "uv sync failed" && [ ! -e "$tmp/wtfail/models/.venv" ] && grep -q "fix/models-uvfail" "$tmp/main/.git/lanes.tsv" || return 1
    (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wtfail" bash "$self" models fix/models-uvfail >/dev/null 2>&1) && [ -d "$tmp/wtfail/models/.venv" ] && [ ! -L "$tmp/wtfail/models/.venv" ]
  }
  check "a first sync that fails leaves the lane recorded and no half-built .venv, and the next make lane builds it" 'firstfail'
  git -C "$tmp/main" worktree remove --force "$tmp/wtfail/models"
  check "a full folder refuses a new lane" 'cap=LANE_CAP=1; ! eval "$run models fix/models-x >/dev/null 2>&1)"'
  # Copies are counted across the whole repo, 6 at most; a throwaway under .cl/tmp or a scratchpad does not count. Five real
  # copies plus one throwaway of each kind: the new lane is the sixth only if both kinds are left out, so dropping either
  # exemption makes it the seventh and it is refused. Only a copy with a creation marker counts, so the copies this test makes
  # by hand are marked as `make lane` marks its own: the file lane-created in the copy's git folder, holding the UTC time of
  # creation (2026-12-08T17:05:09Z); a copy without one counts as made before 2026-12-08.
  mark() { date -u +%Y-%m-%dT%H:%M:%SZ > "$(git -C "$1" rev-parse --absolute-git-dir)/lane-created"; }
  addcopy() { git -C "$tmp/main" worktree add -q --detach "$1" HEAD; [ "${2:-}" = old ] || mark "$1"; }
  nreal=$(( $(git -C "$tmp/main" worktree list --porcelain | grep -c '^worktree ') - 1 ))
  for i in $(seq 1 $((5 - nreal))); do addcopy "$tmp/wtcap/fill$i"; done
  addcopy "$tmp/wtcap/.cl/tmp/throwaway"
  addcopy "$tmp/wtcap/scratchpad/throwaway2"
  check "throwaways under .cl/tmp and a scratchpad do not count: with five real copies a sixth lane still starts" 'env -u LANE_CAP bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wtcap\" bash \"$self\" console fix/console-cap >/dev/null 2>&1" && [ -d "$tmp/wtcap/console" ]'
  addcopy "$tmp/wtcap/fill9"
  check "the default limit refuses a seventh copy, lists the copies and says how to free one" 'out=$(env -u LANE_CAP bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wtcap\" bash \"$self\" models fix/models-cap 2>&1"); [ $? -ne 0 ] && echo "$out" | grep -q "fill9" && echo "$out" | grep -q "worktree-cleanup" && [ ! -e "$tmp/wtcap/models" ]'
  for d in "$tmp"/wtcap/fill* "$tmp/wtcap/console" "$tmp/wtcap/.cl/tmp/throwaway" "$tmp/wtcap/scratchpad/throwaway2"; do git -C "$tmp/main" worktree remove --force "$d" 2>/dev/null || true; done
  # Copies with no marker (made before 2026-12-08) never count: eight of them, over the limit, and a new lane still starts.
  # A commit made inside an old copy leaves it old: with all eight committed in, a new lane still starts. Only marked copies
  # count: with six of them (the first lane's tree, the new lane, four more) the next lane is refused.
  for i in 1 2 3 4 5 6 7 8; do addcopy "$tmp/wtold/old$i" old; done
  lanerun() { env -u LANE_CAP bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wtold\" bash \"$self\" $1 >/dev/null 2>&1"; }
  check "with eight copies that have no creation marker, a new lane still starts" 'lanerun "models fix/models-old" && [ -d "$tmp/wtold/models" ]'
  git -C "$tmp/main" worktree remove --force "$tmp/wtold/models" 2>/dev/null || true
  for i in 1 2 3 4 5 6 7 8; do git -C "$tmp/wtold/old$i" -c user.name=t -c user.email=t@t commit -q --allow-empty -m edit; done
  check "an old copy with a fresh commit in it still does not count" 'lanerun "models fix/models-old2" && [ -d "$tmp/wtold/models" ]'
  for i in 1 2 3 4; do addcopy "$tmp/wtold/new$i"; done
  check "the limit still counts marked copies: six of them refuse the next lane" 'out=$(env -u LANE_CAP bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wtold\" bash \"$self\" console fix/console-old 2>&1"); [ $? -ne 0 ] && echo "$out" | grep -q "worktree-cleanup" && [ ! -e "$tmp/wtold/console" ]'
  for d in "$tmp"/wtold/*; do git -C "$tmp/main" worktree remove --force "$d"; done
  check "an unlisted lane name is refused and the known lanes are named" 'out=$(cd "$tmp/main" && LANE_PLATFORM="$tmp/plat" LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" nosuch fix/x-y 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "console, models" && [ ! -e "$tmp/wt/nosuch" ]'
  check "a missing lanes list refuses" '! (cd "$tmp/main" && LANE_PLATFORM="$tmp/none" LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" console fix/x-z >/dev/null 2>&1)'
  git -C "$tmp/main" config ops.planning "$tmp/plat"
  check "the planning checkout is found through git config ops.planning" 'env -u LANE_PLATFORM bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wt\" bash \"$self\" models fix/models-cfg >/dev/null 2>&1" && [ -d "$tmp/wt/models" ]'
  git -C "$tmp/main" config --unset ops.planning
  check "with neither LANE_PLATFORM nor ops.planning set the lane is refused and both are named" 'out=$(env -u LANE_PLATFORM bash -c "cd \"$tmp/main\" && LANE_BASE=HEAD LANE_DIR=\"$tmp/wt2\" bash \"$self\" console fix/x-q 2>&1"); [ $? -ne 0 ] && echo "$out" | grep -q LANE_PLATFORM && echo "$out" | grep -q ops.planning && [ ! -e "$tmp/wt2" ]'
  : > "$tmp/none-names"
  check "a list with no lanes says so" 'out=$(cd "$tmp/main" && PLAT_NAMES="$tmp/none-names" LANE_BASE=HEAD LANE_DIR="$tmp/wt2" bash "$self" console fix/x-e 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "has no lanes"'
  check "a gate without --names says it is too old" 'out=$(cd "$tmp/main" && PLAT_MODE=old LANE_BASE=HEAD LANE_DIR="$tmp/wt2" bash "$self" console fix/x-o 2>&1); [ $? -ne 0 ] && echo "$out" | grep -q "too old"'
  # brief: the one screen a helper reads before it starts. gh and cl are stand-ins that print the fields brief reads: gh pr view
  # gives a PR with one failed check, one errored status and a review comment for the head (GH_MODE=stale: for another sha,
  # GH_MODE=none: no PR); cl story read --json gives a card with a plan that must not be printed and acceptance lines
  # (CL_MODE=many: fourteen of them).
  cat > "$tmp/bin/gh" <<'EOF'
#!/bin/sh
[ "${GH_MODE:-}" != none ] || { echo "no pull requests found" >&2; exit 1; }
h=$(git rev-parse HEAD); r=$h; [ "${GH_MODE:-}" != stale ] || r=0000000000000000
s=$(echo "$r" | cut -c1-9)
case "${GH_MODE:-}" in
  notfirst) c="Thanks for the change.\\nCode review at $s, level standard: pass" ;;
  changes) c="Code review at $s, level strong: changes" ;;
  malformed) o=",{\"body\":\"Code review at $s, level standard: pass\"}"; c="Code review at $s, level weak: pass" ;;
  *) c="Code review at $s, level standard: pass" ;;
esac
printf '{"number":42,"state":"OPEN","headRefOid":"%s","statusCheckRollup":[{"name":"unit","conclusion":"SUCCESS"},{"name":"lint-ruff","conclusion":"FAILURE"},{"context":"legacy-status","state":"ERROR"}],"comments":[{"body":"thanks"}%s,{"body":"%s"}]}\n' "$h" "$o" "$c"
EOF
  cat > "$tmp/bin/cl" <<'EOF'
#!/bin/sh
[ "$1 $2 $4" = "story read --json" ] || exit 2
[ "${CL_MODE:-}" != none ] || exit 1
n=2; [ "${CL_MODE:-}" != many ] || n=14
printf '{"id":"%s","plan":"PLAN-TEXT-NOT-FOR-THE-BRIEF","acceptance":[' "$3"
i=1; while [ "$i" -le "$n" ]; do [ "$i" -eq 1 ] || printf ','; printf '"criterion %s"' "$i"; i=$((i + 1)); done
printf ']}\n'
EOF
  chmod +x "$tmp/bin/gh" "$tmp/bin/cl"
  # A branch six commits ahead of develop (the first adds a test file and a source file), one behind it, with one file not committed.
  local bt="$tmp/bt" bp out rc
  git -C "$m" worktree add -q --no-track -b fix/brief-x "$bt" HEAD
  git -C "$m" -c user.name=t -c user.email=t@t commit -q --allow-empty -m develop-moves
  git -C "$m" push -q origin HEAD:refs/heads/develop
  mkdir -p "$bt/tests" "$bt/src"; echo 1 > "$bt/tests/test_widget.py"; echo 1 > "$bt/src/widget.py"
  git -C "$bt" add tests src; git -C "$bt" -c user.name=t -c user.email=t@t commit -q -m "add widget"
  for i in 2 3 4 5 6; do git -C "$bt" -c user.name=t -c user.email=t@t commit -q --allow-empty -m "step $i"; done
  echo dirt > "$bt/src/dirty.txt"
  (cd "$bt" && bash "$self" --set-card fix/brief-x c-9)
  bp=$(cd -P "$bt" && pwd -P)
  run_brief() { out=$(cd "$bt" && bash "$self" brief 2>&1) && rc=0 || rc=$?; }
  part() { printf '%s\n' "$out" | awk -v h="== $1 ==" '$0 == h { f = 1; next } /^== / { f = 0 } f'; }
  run_brief
  check "brief, run in a tree, exits 0 and gives the branch, the tree and how far it is ahead of and behind origin/develop" '[ "$rc" -eq 0 ] && part lane | grep -qx "branch: fix/brief-x" && part lane | grep -qxF "tree: $bp" && part develop | grep -q "ahead 6, behind 1"'
  check "brief given a branch name from the main checkout finds the same tree" 'o=$(cd "$m" && bash "$self" brief fix/brief-x 2>&1) && echo "$o" | grep -qxF "tree: $bp"'
  check "brief lists the last 5 commits, one line each, and not the sixth" '[ "$(part commits | wc -l | tr -d " ")" = 5 ] && part commits | grep -q "step 6" && ! part commits | grep -q "add widget"'
  check "brief gives the diff stat, the uncommitted files and only the test files the diff touches" 'part diff | grep -q "src/widget.py" && part uncommitted | grep -q "src/dirty.txt" && [ "$(part tests)" = "tests/test_widget.py" ]'
  check "brief gives the PR number, state and head, the failing checks by name only and a review line for the head" 'part pr | grep -qx "#42 OPEN head $(git -C "$bt" rev-parse HEAD | cut -c1-12)" && part pr | grep -qx "failing: lint-ruff, legacy-status" && part pr | grep -qx "code review at head: pass, level standard"'
  check "a review line for another sha does not count as one for the head" 'GH_MODE=stale run_brief; part pr | grep -qx "code review at head: none"'
  check "a review line that is not the first line of its comment is not a verdict" 'GH_MODE=notfirst run_brief; part pr | grep -qx "code review at head: none"'
  check "a changes verdict for the head is shown as changes, with its level" 'GH_MODE=changes run_brief; part pr | grep -qx "code review at head: changes, level strong"'
  check "a newer malformed verdict line above an older pass is shown as malformed, not as the older pass" 'GH_MODE=malformed run_brief; part pr | grep -qx "code review at head: malformed"'
  check "brief gives the card id and its acceptance lines and no other part of the card" 'run_brief; part card | grep -qx "c-9" && part card | grep -qx -- "- criterion 2" && ! echo "$out" | grep -q PLAN-TEXT'
  check "no section runs past 10 lines with its header, and a longer one says how many it left out" 'CL_MODE=many run_brief; [ "$(printf "%s\n" "$out" | awk "/^== /{ if (n > m) m = n; n = 0 } { n++ } END { if (n > m) m = n; print m }")" -le 10 ] && part card | grep -q "more)"'
  check "a branch with no PR and no card prints none for each and still exits 0" 'git -C "$bt" config --unset branch.fix/brief-x.card; GH_MODE=none run_brief; [ "$rc" -eq 0 ] && [ "$(part pr)" = none ] && [ "$(part card)" = none ]'
  git -C "$m" worktree remove --force "$bt"
  [ "$fail" -eq 0 ] && echo "lane self-test: $cases cases passed"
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
  venv) venv_cmd "${2:-}" ;;
  brief) brief_cmd "${2:-}" ;;
  "" | -*) echo "usage: lane.sh [--card <id>] <lane> <branch> | venv <lane> | brief [lane-or-branch] | --set-card <branch> <id> | --link <worktree> | --self-test"; exit 2 ;;
  *) create "$1" "${2:?usage: lane.sh <lane> <branch>}" ;;
esac
