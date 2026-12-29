#!/usr/bin/env bash
# Sourced by commit-paths.sh and commit-patch.sh. One repository-wide lock around read HEAD -> hooks -> update-ref, so
# builders sharing a tree queue and each lands on its first run instead of losing the compare-and-swap on HEAD.
# The lock is commit.lock/pid under the common git dir (every worktree shares it; macOS has no flock) and holds the
# owner's pid. The shell itself creates that file and refuses one that exists (noclobber, O_EXCL): the mkdir command of
# some systems (uutils coreutils) can tell two callers at once that each made the folder.
# A waiter removes a lock whose owner is dead, then takes its turn like the others, and gives up after
# COMMIT_LOCK_TIMEOUT seconds (default 1800). A folder with no pid counts as a dead owner's once it is over a minute old.
# An owner that is paused for that long before it has written its pid loses the lock too, and goes on beside the next.
# A dead owner's folder that holds anything but the pid is left as it is, and the commit stops and names it.
# The compare-and-swap in the callers stays: someone may still commit with plain git, which does not take this lock.
commit_lock_dir=""

# Whether $1, the lock's folder or a waiter's guard file, was left by a dead process; says which, `?` when it wrote no
# pid. The pid is read again once its process is known to be gone: an owner that ends right after the first read has
# given the lock back, and it may be another's by now.
commit_lock_left() {
  local owner file=$1
  [ ! -d "$1" ] || file=$1/pid
  owner=$(cat "$file" 2>/dev/null || true)
  if [ -z "$owner" ]; then
    commit_lock_old "$1" && echo '?'
  else
    ! kill -0 "$owner" 2>/dev/null && [ "$(cat "$file" 2>/dev/null || true)" = "$owner" ] && echo "$owner"
  fi
}
commit_lock_old() { [ -n "$(find "$1" -maxdepth 0 -mmin +1 2>/dev/null)" ]; }

# Removes a dead owner's lock, one waiter at a time (<lock>.takeover) and after a second look: a waiter that saw the dead
# owner a moment ago must not remove the lock another one has made since. The guard holds the waiter's pid, so that of a
# waiter which is only paused stays, and that of a dead one goes; a guard with no pid goes once it is over a minute old.
# A guard is removed with no guard of its own, which leaves two windows in which two can clear at once: of two waiters
# that find the same dead guard, the later removes the one the earlier has made between its last look and its rm; and a
# waiter that is paused for over a minute before it has written its pid loses its guard. Fails when it removed nothing,
# with 2 when the folder holds more than the pid.
commit_lock_clear() {
  local dir=$1 tag=$2 guard=$1.takeover owner more gone=1
  if (set -C; echo $$ >"$guard") 2>/dev/null; then
    if owner=$(commit_lock_left "$dir"); then
      more=$(find "$dir" -mindepth 1 -maxdepth 1 ! -name pid -exec basename {} \; | tr '\n' ' ')
      if [ -n "$more" ]; then
        echo "$tag: the commit lock $dir of dead process $owner holds more than its pid: ${more% }. Move that out or delete the folder, then commit again" >&2
        gone=2
      else
        rm -f "$dir/pid"
        if rmdir "$dir" 2>/dev/null; then gone=0; echo "$tag: took over the commit lock of dead process $owner" >&2; fi
      fi
    fi
    rm -f "$guard"
  elif commit_lock_left "$guard" >/dev/null; then
    rm -f "$guard"
  fi
  return "$gone"
}

commit_lock_acquire() {
  local tag=$1 common timeout=${COMMIT_LOCK_TIMEOUT:-1800} poll=${COMMIT_LOCK_POLL:-1}
  local waited=0 announced="" owner cleared
  common=$(cd "$(git rev-parse --git-common-dir)" && pwd)
  local dir="$common/commit.lock"
  until mkdir "$dir" 2>/dev/null && (set -C; echo $$ > "$dir/pid") 2>/dev/null; do
    if commit_lock_left "$dir" >/dev/null; then
      cleared=0
      commit_lock_clear "$dir" "$tag" || cleared=$?
      case $cleared in 0) continue ;; 2) return 1 ;; esac
    fi
    owner=$(cat "$dir/pid" 2>/dev/null || true)
    if [ -z "$announced" ]; then
      echo "$tag: waiting for the commit lock held by process ${owner:-?}; commits here run one at a time" >&2
      announced=1
    fi
    if [ "$waited" -ge "$timeout" ]; then
      echo "$tag: gave up after ${timeout}s waiting for the commit lock held by process ${owner:-?}; if it is stuck, kill it or remove $dir" >&2
      return 1
    fi
    sleep "$poll"
    waited=$((waited + poll))
  done
  commit_lock_dir=$dir
}

commit_lock_release() {
  [ -n "$commit_lock_dir" ] || return 0
  if [ "$(cat "$commit_lock_dir/pid" 2>/dev/null || true)" = "$$" ]; then
    # The file goes alone: rm -rf on the folder could take the file the next holder makes in it meanwhile.
    rm -f "$commit_lock_dir/pid"
    rmdir "$commit_lock_dir" 2>/dev/null || true
  fi
  commit_lock_dir=""
}
