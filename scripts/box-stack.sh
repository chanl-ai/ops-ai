#!/usr/bin/env bash
# Runs inside a cloud box: the one place that decides whether the box's `make up` stack in ~/ops-ai is up, and starts it.
# scripts/sprite-lane.sh sends it on stdin: in front of box-setup.sh, which calls `box_stack_up start`, and on its own
# with `ensure` before a use-case run, which starts the stack only when it is down.
#
#   bash -s ensure <box-stack.sh   start the stack if it is not up, else leave it running
#   bash -s start  <box-stack.sh   start it whatever its state (setup, after an install or a reset)

# Up means every row of `make health` that has a port answers ok, the app answers 200, and the worker's process is
# running (its row has no port: `worker - - running`). `make health` itself also fails on a background loop whose first
# tick met a database the migrations were still building; the loops tick again within seconds, so those rows do not
# count against the stack.
box_stack_healthy() {
  make -s health >"$HOME/box/health.log" 2>&1
  local bad
  bad=$(grep -E '^ +[a-z]+ +[0-9]+ ' "$HOME/box/health.log" | grep -vc ' ok (' || true)
  [ "$bad" = 0 ] && grep -q ' ok (200)' "$HOME/box/health.log" &&
    grep -Eq '^ +worker +- +- +running' "$HOME/box/health.log"
}

# start: run `make up`; ensure: only when the stack is not up. Prints "stack: up", or the end of the start's log and
# fails. Called from ~/ops-ai.
box_stack_up() {
  if [ "${1:-start}" = ensure ]; then
    if box_stack_healthy; then echo "stack: up"; return 0; fi
    echo "stack: down, starting it"
  fi
  if ! make -s up AUTH=platform DEMO_MODEL=fake >"$HOME/box/up.log" 2>&1; then
    sleep "${BOX_STACK_SETTLE:-30}"
    if ! box_stack_healthy; then
      tail -25 "$HOME/box/up.log" >&2
      return 1
    fi
    printf '[box] warning: background loops still report an error; every service answers (log %s)\n' \
      "$HOME/box/health.log" >&2
  fi
  echo "stack: up"
}

# Sent on its own (not in front of box-setup.sh): act on the mode given.
if [ -n "${1:-}" ]; then
  cd ~/ops-ai || exit 1
  export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_INFRA=external
  box_stack_up "$1"
  exit $?
fi
