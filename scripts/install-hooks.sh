#!/bin/sh
# Installs the repo's git hooks (package.json prepare) into the common git dir, which every worktree shares.
# A hook already there that is not ours is kept as <hook>.local, which ours runs first, so it is never lost.
# What is installed is a launcher, not a copy: a copy kept running whatever the hook was at the last install, so a
# fixed hook did not run on the branch that fixed it. pre-commit and commit-msg launch the checkout's own
# .githooks/<hook>. pre-push launches origin/develop's copy instead: a branch cut before a check was added to the hook,
# or one that edits its own hook, would otherwise run a hook without that check. The branch's own pre-push runs only
# while develop has never had one (the push that adds it); an unreadable origin/develop refuses the push.
# Limit: every worktree shares one launcher, and a tree that still carries an earlier install-hooks.sh puts the earlier
# launcher back (it runs the branch's own pre-push) the next time it runs pnpm install, so until a branch has merged
# develop's copy of this file the launcher can flip back during ordinary work, with no message.
d=$(git rev-parse --git-common-dir 2>/dev/null) || exit 0
mkdir -p "$d/hooks"
for hook in pre-commit commit-msg pre-push; do
  if [ -f "$d/hooks/$hook" ] && ! grep -qE 'ops-ai (hook|changelog gate|push check)|scripts/verify-staged' "$d/hooks/$hook" && [ ! -e "$d/hooks/$hook.local" ]; then
    mv "$d/hooks/$hook" "$d/hooks/$hook.local"
  fi
  if [ "$hook" = pre-push ]; then
    cat > "$d/hooks/$hook" <<'EOF'
#!/bin/sh
# ops-ai hook launcher (scripts/install-hooks.sh): runs origin/develop's .githooks/pre-push, not this checkout's copy.
dev=refs/remotes/origin/develop
path=.githooks/pre-push
refuse() {
  echo "ops-ai pre-push: $1; the push checks cannot run. git fetch origin develop, then push again" >&2
  exit 1
}
git rev-parse --verify -q "$dev^{commit}" >/dev/null 2>&1 || refuse "origin/develop is missing or names no commit, so its $path cannot be read"
listed=$(git ls-tree --full-tree --name-only "$dev" -- "$path" 2>/dev/null) || refuse "git could not read the tree of origin/develop"
if [ -z "$listed" ]; then
  # Absent at develop's tip. Only a develop that never had the hook lets the branch's own copy run: one that lost it
  # (or a history that cannot be read) is refused.
  past=$(git log -n 1 --format=%H "$dev" -- "$path" 2>/dev/null) || refuse "git could not read the history of $path on origin/develop"
  [ -z "$past" ] || refuse "origin/develop no longer has $path"
  own="$(git rev-parse --show-toplevel)/$path"
  if [ ! -f "$own" ]; then
    echo "ops-ai pre-push: neither origin/develop nor this checkout has $path, so its checks cannot run. Rebase onto a branch that has it." >&2
    exit 1
  fi
  exec sh "$own" "$@"
fi
tmp=$(mktemp "${TMPDIR:-/tmp}/ops-pre-push-hook.XXXXXX") || exit 1
trap 'rm -f "$tmp"' EXIT
git show "$dev:$path" >"$tmp" 2>/dev/null && [ -s "$tmp" ] || refuse "git show origin/develop:$path failed or printed nothing"
sh "$tmp" "$@"
exit $?
EOF
  else
    cat > "$d/hooks/$hook" <<EOF
#!/bin/sh
# ops-ai hook launcher (scripts/install-hooks.sh): runs this checkout's own .githooks/$hook.
hook="\$(git rev-parse --show-toplevel)/.githooks/$hook"
if [ ! -f "\$hook" ]; then
  echo "ops-ai $hook: this checkout has no .githooks/$hook, so its checks cannot run. Rebase onto a branch that has it." >&2
  exit 1
fi
exec sh "\$hook" "\$@"
EOF
  fi
  chmod +x "$d/hooks/$hook"
done
