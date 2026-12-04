#!/usr/bin/env bash
# Gives one cloud box its own read-only token for the secrets config its approved real-call runs read
# (`make box-secrets-token NAME=ops-ai-box-1`). The token is named after the box, so revoking it in the secrets manager
# cuts off only that box. Nothing here names a vendor: as OPS_SECRETS_CMD does for `make env-pull`, your environment
# says how ({name}, {project} and {config} are filled in):
#   OPS_BOX_TOKEN_CMD         mints a read-only token for {project}/{config} named {name}; prints only the token
#   OPS_BOX_TOKEN_REVOKE_CMD  revokes every token of {project}/{config} named {name}
#   OPS_BOX_SECRETS_RUN       the body of ~/box/secrets-run: runs "$@" with the config's secrets, reading the token
#                             from ~/box/secrets-token
#   OPS_BOX_SECRETS_INSTALL   optional, run on the box first: installs the manager's command line in ~/box/bin
# The box's earlier tokens are revoked before a new one is minted, since a base-checkpoint restore drops the file but
# not the token. A new token the box could not store is revoked again, so a failed run leaves no live token behind.
# The token reaches the box on stdin: never printed, never on a command line, never in a script or log.
set -euo pipefail
name=${1:?usage: box-secrets-token.sh <box name>}
project=${SECRETS_PROJECT:-ops-ai} config=${SECRETS_CONFIG:-dev}
for v in OPS_BOX_TOKEN_CMD OPS_BOX_TOKEN_REVOKE_CMD OPS_BOX_SECRETS_RUN; do
  [ -n "${!v:-}" ] || { echo "box-secrets-token: set $v (see the top of scripts/box-secrets-token.sh)" >&2; exit 2; }
done
lane="$(dirname "$0")/sprite-lane.sh"
box() { bash "$lane" exec "$name" -- "$@"; }
fill() { local t=${1//\{name\}/$name}; t=${t//\{project\}/$project}; printf '%s' "${t//\{config\}/$config}"; }
revoke() { bash -c "$(fill "$OPS_BOX_TOKEN_REVOKE_CMD")" >/dev/null; }

box true || { echo "box-secrets-token: $name is not reachable; nothing minted" >&2; exit 1; }
[ -z "${OPS_BOX_SECRETS_INSTALL:-}" ] || box bash -c "$OPS_BOX_SECRETS_INSTALL"
printf '#!/usr/bin/env bash\nset -e\nexport PATH="$HOME/box/bin:$PATH"\n%s\n' "$OPS_BOX_SECRETS_RUN" | box bash -c \
  'cat >"$HOME/box/secrets-run.part" && chmod 755 "$HOME/box/secrets-run.part" && mv "$HOME/box/secrets-run.part" "$HOME/box/secrets-run"'

revoke
stored=
trap '[ -n "$stored" ] || { revoke || true; echo "box-secrets-token: the token did not reach $name and is revoked" >&2; }' EXIT
token=$(bash -c "$(fill "$OPS_BOX_TOKEN_CMD")")
[ -n "$token" ] || { echo "box-secrets-token: OPS_BOX_TOKEN_CMD printed no token" >&2; exit 1; }
printf '%s\n' "$token" | box bash -c \
  'umask 077 && cat >"$HOME/box/secrets-token.part" && mv "$HOME/box/secrets-token.part" "$HOME/box/secrets-token"'
stored=1
unset token
echo "$name: read-only token for $project/$config in ~/box/secrets-token; approved real-call runs go through ~/box/secrets-run"
