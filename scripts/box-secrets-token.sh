#!/usr/bin/env bash
# Gives one cloud box its own read-only token for the secrets config its use-case runs read
# (`make box-secrets-token NAME=ops-ai-box-1`), so revoking that token in the secrets manager cuts off only that box.
# Nothing here names a vendor: as OPS_SECRETS_CMD does for `make env-pull`, your environment says how.
#   OPS_BOX_TOKEN_CMD        mints a read-only token for {project}/{config} named {name} and prints only the token
#   OPS_BOX_SECRETS_RUN      the body of ~/box/secrets-run: runs "$@" with the config's secrets, reading the token
#                            from ~/box/secrets-token
#   OPS_BOX_SECRETS_INSTALL  optional, run on the box first: installs the manager's command line in ~/box/bin
# The token reaches the box on stdin, so it is never printed, never on a command line and never in a script or log.
# sprite-lane.sh usecases runs `make usecase-test` through ~/box/secrets-run when the box has it.
set -euo pipefail
name=${1:?usage: box-secrets-token.sh <box name>}
project=${SECRETS_PROJECT:-ops-ai} config=${SECRETS_CONFIG:-dev}
: "${OPS_BOX_TOKEN_CMD:?box-secrets-token: set OPS_BOX_TOKEN_CMD (mints a read-only token and prints only it)}"
: "${OPS_BOX_SECRETS_RUN:?box-secrets-token: set OPS_BOX_SECRETS_RUN (runs its arguments with the secrets)}"
lane="$(dirname "$0")/sprite-lane.sh"
box() { bash "$lane" exec "$name" -- "$@"; }

# A second token would leave the first one live; it has to be revoked in the manager before it is replaced.
if [ -z "${FORCE:-}" ] && box bash -c 'test -e "$HOME/box/secrets-token"'; then
  echo "box-secrets-token: $name already holds a token; revoke it in the secrets manager, then FORCE=1" >&2
  exit 1
fi
[ -z "${OPS_BOX_SECRETS_INSTALL:-}" ] || box bash -c "$OPS_BOX_SECRETS_INSTALL"

mint=${OPS_BOX_TOKEN_CMD//\{name\}/$name}
mint=${mint//\{project\}/$project}
mint=${mint//\{config\}/$config}
token=$(bash -c "$mint")
[ -n "$token" ] || { echo "box-secrets-token: OPS_BOX_TOKEN_CMD printed no token" >&2; exit 1; }
printf '%s\n' "$token" | box bash -c \
  'umask 077 && cat >"$HOME/box/secrets-token.part" && mv "$HOME/box/secrets-token.part" "$HOME/box/secrets-token"'
unset token
printf '#!/usr/bin/env bash\nset -e\nexport PATH="$HOME/box/bin:$PATH"\n%s\n' "$OPS_BOX_SECRETS_RUN" | box bash -c \
  'cat >"$HOME/box/secrets-run.part" && chmod 755 "$HOME/box/secrets-run.part" && mv "$HOME/box/secrets-run.part" "$HOME/box/secrets-run"'
echo "$name: read-only token for $project/$config in ~/box/secrets-token; use-case runs go through ~/box/secrets-run"
