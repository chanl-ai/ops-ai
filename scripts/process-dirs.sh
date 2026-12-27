#!/usr/bin/env bash
# One line per running process: its pid, a tab, and its working directory (/proc on Linux, lsof on macOS). The one scan of
# which process runs where: builder-watch.sh counts the processes in each worktree from it, and lane.sh refuses to install
# in a tree that has one. A process another user owns is not listed on macOS.
if [ -d /proc/self ]; then
  for p in /proc/[0-9]*; do
    d=$(readlink "$p/cwd" 2>/dev/null) && printf '%s\t%s\n' "${p#/proc/}" "$d"
  done
else
  lsof -a -d cwd -Fpn 2>/dev/null | awk '/^p/ { pid = substr($0, 2) } /^n/ { printf "%s\t%s\n", pid, substr($0, 2) }'
fi
exit 0
