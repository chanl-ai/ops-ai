#!/bin/sh
# `make stg-prototype-up NAME=<short>` and `make stg-prototype-down NAME=<short>` (runbook docs/deploy/fly-staging.md,
# "A throwaway app for a risky change"): a risky staging change is tried on its own Fly app, <STG_APP_PREFIX>-proto-<NAME>,
# before it reaches the staging app. The prototype is deployed by stg_deploy.sh (the one deploy path), shares staging's
# database, and is destroyed when `up` ends unless PROTO_KEEP=1; every prototype also records an expiry two hours out.
#
#   up    ends every prototype past its expiry first, refuses a branch with a migration develop lacks (the database is shared), reads staging's files with
#         OPS_SECRETS_CMD into a private folder removed at exit, creates the app in STG_FLY_ORG, imports the secrets over
#         stdin, runs stg_deploy.sh with STG_APP set to the prototype, then checks the expiry is on the machine.
#   down  destroys NAME's app, or with EXPIRED=1 every <prefix>-proto-* app whose expiry has passed. An app that is
#         already gone is fine, so it can be repeated, and an app with no readable expiry is only listed.
#
# Inputs: NAME, SECRETS_PROJECT (the secrets project to read staging's files from; never defaulted), OPS_SECRETS_CMD
# (the command env-pull uses), OPENAI_API_KEY in the environment (the provider key staging holds only as a Fly secret),
# STG_FLY_ORG (staging.env), REF (default HEAD), SKIP_WALK (default 1: a prototype skips the click walk and the smoke
# check), PROTO_KEEP=1, DRY=1 (or any value but 0: prints every step, runs none). No secret value is printed, put on a command line or kept.
# The variable is not KEEP: make/python.mk defines KEEP (the keep-going wrapper), and make then hands a recipe that file's
# value in place of one given in the environment (scripts/tests/test_stg_prototype.py runs the target to hold this).
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
self=$root/deploy/fly/stg_prototype.sh
mode=${1:-}
case "${DRY:-0}" in 0) dry=0 ;; *) dry=1 ;; esac
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
prefix=$STG_APP_PREFIX-proto-

say() { printf 'stg-prototype: %s\n' "$*"; }
refuse() { printf 'stg-prototype: %s\n' "$*" >&2; exit 2; }
# One command: shown, then run unless it is a dry run. Nothing passed here carries a secret value.
run() { printf '+ %s\n' "$*"; [ "$dry" = 1 ] || "$@"; }

valid_name() {
  case "$1" in '' | *[!a-z0-9-]* | -* | *-) return 1 ;; esac
  [ "${#1}" -le 20 ]
}
need_name() {
  valid_name "${NAME:-}" || refuse "NAME is the prototype's short name: lowercase letters, digits and dashes, at most 20"
}

# The names of the apps this Fly login holds, one per line.
app_names() {
  listed=$(fly apps list --json) || { echo "stg-prototype: fly apps list failed" >&2; return 1; }
  printf '%s' "$listed" | python3 -c 'import json,sys; [print(a.get("Name") or a.get("name") or "") for a in json.load(sys.stdin)]'
}
# The expiry (epoch seconds) a prototype's machine carries, or nothing.
expiry_of() {
  machines=$(fly machine list -a "$1" --json) || return 1
  printf '%s' "$machines" | python3 -c 'import json,sys
for m in json.load(sys.stdin):
    v = ((m.get("config") or {}).get("metadata") or {}).get("proto_expires")
    if v:
        print(v)
        break'
}

destroy_one() {
  case "$1" in "$prefix"?*) ;; *) refuse "$1 is not a prototype app: only $prefix* apps are destroyed" ;; esac
  { [ "$1" != "$STG_APP" ] && [ "$1" != "$STG_DB_APP" ]; } || refuse "$1 is a staging app"
  if [ "$dry" = 1 ]; then run fly apps destroy "$1" --yes; return 0; fi
  names=$(app_names)
  if printf '%s\n' "$names" | grep -qxF "$1"; then
    run fly apps destroy "$1" --yes
    say "$1 destroyed"
  else
    say "$1 not found: nothing to destroy"
  fi
}

sweep() {
  if [ "$dry" = 1 ]; then
    run fly apps list --json
    say "then, for each $prefix* app: fly machine list --json, and destroy it when its proto_expires has passed"
    return 0
  fi
  now=$(date +%s)
  names=$(app_names)
  for n in $names; do
    case "$n" in "$prefix"?*) ;; *) continue ;; esac
    { [ "$n" != "$STG_APP" ] && [ "$n" != "$STG_DB_APP" ]; } || continue
    exp=$(expiry_of "$n") || exp=""
    case "$exp" in
      '' | *[!0-9]*) say "$n: no expiry recorded, left alone (make stg-prototype-down NAME=${n#"$prefix"} ends it)"; continue ;;
    esac
    if [ "$exp" -le "$now" ]; then
      run fly apps destroy "$n" --yes
      say "$n destroyed (expired)"
    else
      say "$n: expires in $(( (exp - now) / 60 )) min, kept"
    fi
  done
}

down() {
  if [ "${EXPIRED:-0}" = 1 ]; then sweep; return 0; fi
  need_name
  destroy_one "$prefix$NAME"
}

up() {
  [ "${STG_ALLOW_NEW_MIGRATIONS:-0}" != 1 ] \
    || refuse "STG_ALLOW_NEW_MIGRATIONS is not honoured: a prototype shares staging's database, so a migration reaches develop first"
  need_name
  [ -n "${SECRETS_PROJECT:-}" ] || refuse "name the project that holds staging's files: SECRETS_PROJECT=<project> (never defaulted)"
  case "$SECRETS_PROJECT" in *[!A-Za-z0-9._-]*) refuse "SECRETS_PROJECT is a plain project name" ;; esac
  [ -n "${OPS_SECRETS_CMD:-}" ] \
    || refuse "OPS_SECRETS_CMD is not set: the command, with {project} and {config}, that prints a config's secrets as JSON (make env-pull)"
  [ -n "${OPENAI_API_KEY:-}" ] \
    || refuse "OPENAI_API_KEY is not in the environment: staging holds it only as a Fly secret, and stg_deploy.sh refuses an app without it"
  org=${STG_FLY_ORG:-}
  [ -n "$org" ] || refuse "STG_FLY_ORG is not set (staging.env, deploy/fly/staging.env.example): the org the prototype is created in"
  app=$prefix$NAME
  { [ "$app" != "$STG_APP" ] && [ "$app" != "$STG_DB_APP" ]; } || refuse "$app is a staging app"
  ref=${REF:-HEAD}
  sha=$(git -C "$root" rev-parse --short=8 "$ref") || refuse "REF $ref is not a commit"
  extra=$(stg_new_migrations "$sha") || refuse "origin/develop not found to compare migrations with; run git fetch origin"
  [ -z "$extra" ] || refuse "$sha has a migration that develop, main and release/* lack, and a prototype shares staging's database: merge it to develop first"
  if [ -n "${STG_PROTO_PYTHON:-}" ]; then py=$STG_PROTO_PYTHON; else py="uv run --quiet --project $root python"; fi
  expires=$(( $(date +%s) + 7200 ))
  # Nothing sweeps on a schedule, so each new prototype first ends any kept or orphaned one past its expiry.
  sweep

  if [ "$dry" = 1 ]; then
    work=${TMPDIR:-/tmp}/stg-prototype.XXXXXX
    run fly apps list --json
  else
    names=$(app_names)
    ! printf '%s\n' "$names" | grep -qxF "$app" || refuse "$app already exists; use it, or end it with make stg-prototype-down NAME=$NAME"
    umask 077
    work=$(mktemp -d "${TMPDIR:-/tmp}/stg-prototype.XXXXXX")
  fi
  created=0
  # The private folder goes with the run, and so does the app unless PROTO_KEEP=1 and the run succeeded: a failed run has no
  # expiry on its machine, so no sweep would end it. Once the app is created every exit path ends it.
  finish() {
    rc=$?
    trap - EXIT INT TERM
    rm -rf "$work"
    if [ "$created" = 1 ] && { [ "${PROTO_KEEP:-0}" != 1 ] || [ "$rc" != 0 ]; }; then
      NAME=$NAME EXPIRED= DRY= sh "$self" down || say "could not destroy $app: make stg-prototype-down NAME=$NAME"
    fi
    exit "$rc"
  }
  trap finish EXIT
  trap 'exit 130' INT TERM

  conf=$work/conf
  say "$app from $sha, sharing staging's database"
  cmd=$(printf '%s' "$OPS_SECRETS_CMD" | sed -e "s|{project}|$SECRETS_PROJECT|g" -e "s|{config}|stg|g")
  printf '+ %s   (read by scripts/env_pull.py into %s, mode 600; values are never shown)\n' "$cmd" "$conf"
  if [ "$dry" != 1 ]; then
    mkdir "$conf"
    python3 "$root/scripts/env_pull.py" --project "$SECRETS_PROJECT" --config stg --dest "$conf"
    for f in staging-db-url.txt staging-admin.env staging-logins.env staging-models.env staging-keys.env staging-roles.env; do
      [ -s "$conf/$f" ] || refuse "$f is not in the secrets config stg of $SECRETS_PROJECT (FILE_ secret); nothing was created"
    done
    # Names only. The pulled copy names staging's own app, and stg_db.sh refuses a STG_APP other than staging.env's.
    printf 'STG_APP_PREFIX=%s\nSTG_APP=%s\nSTG_DB_APP=%s\nSTG_FLY_ORG=%s\n' "$STG_APP_PREFIX" "$app" "$STG_DB_APP" "$org" > "$conf/staging.env"
  else
    printf '+ write %s/staging.env: the app names only, STG_APP=%s\n' "$conf" "$app"
  fi

  # The app is this run's to end only once it exists. `fly apps create` can make the app and still fail (the reply is
  # lost), so a failed create counts as ours when the listing holds the app, which the check above found absent, or
  # when the listing cannot be read (the destroy looks again before it removes anything). The one failure that is not
  # ours says the name is taken: another run made it, and ending that app would end its deploy.
  if [ "$dry" = 1 ]; then
    run fly apps create "$app" --org "$org" --yes
  else
    printf '+ fly apps create %s --org %s --yes\n' "$app" "$org"
    if made=$(fly apps create "$app" --org "$org" --yes 2>&1); then
      [ -z "$made" ] || printf '%s\n' "$made"
      created=1
    else
      rc=$?
      [ -z "$made" ] || printf '%s\n' "$made" >&2
      case "$made" in
        *"already been taken"* | *"already exists"*) ;;
        *)
          if after=$(app_names); then
            if printf '%s\n' "$after" | grep -qxF "$app"; then created=1; fi
          else
            created=1
          fi
          ;;
      esac
      exit "$rc"
    fi
  fi
  # shellcheck disable=SC2086 # $py is a command and its arguments
  run env OPS_STAGING_CONFIG="$conf" $py "$root/deploy/fly/staging/apps.py" one-secrets \
    --db "$conf/staging-db-url.txt" --admin "$conf/staging-admin.env" --logins "$conf/staging-logins.env" \
    --models "$conf/staging-models.env" --keep "$conf/staging-keys.env" --app "$app"
  if [ "$dry" = 1 ]; then
    printf "+ printf 'OPENAI_API_KEY=<masked>\\\\n' | fly secrets import -a %s\n" "$app"
  else
    printf 'OPENAI_API_KEY=%s\n' "$OPENAI_API_KEY" | fly secrets import -a "$app" > /dev/null
  fi
  run env OPS_STAGING_CONFIG="$conf" STG_APP="$app" STG_PROTO_EXPIRES="$expires" SKIP_WALK="${SKIP_WALK:-1}" REF="$ref" \
    sh "$root/deploy/fly/stg_deploy.sh"

  if [ "$dry" = 1 ]; then
    printf '+ fly machine list -a %s --json   (the proto_expires metadata must be on the machine)\n' "$app"
    printf '+ (on exit, unless PROTO_KEEP=1 and the run succeeded) fly apps destroy %s --yes\n' "$app"
    return 0
  fi
  have=$(expiry_of "$app") || have=""
  [ -n "$have" ] || { echo "stg-prototype: $app has no expiry on its machine, so no sweep could end it; ending it" >&2; exit 1; }
  at=$(date -u -r "$have" +%FT%TZ 2>/dev/null || date -u -d "@$have" +%FT%TZ)
  say "$app is up at https://$app.fly.dev and expires $at"
  if [ "${PROTO_KEEP:-0}" = 1 ]; then
    say "kept (PROTO_KEEP=1): point a command at it with STG_APP=$app; end it with make stg-prototype-down NAME=$NAME"
    say "make stg-prototype-down EXPIRED=1 ends every prototype past its expiry"
  else
    say "ending $app now; PROTO_KEEP=1 keeps it for testing"
  fi
}

case "$mode" in
  up) up ;;
  down) down ;;
  *) refuse "usage: stg_prototype.sh up|down (make stg-prototype-up, make stg-prototype-down)" ;;
esac
