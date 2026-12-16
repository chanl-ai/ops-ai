#!/usr/bin/env bash
# Installs the ODBC Driver 18 for SQL Server the store opens its connections with.
# packages.microsoft.com answers apt with 429 under load and with 403 for minutes at a time (2026-12-11, three times:
# the InRelease file, then the .deb; 2026-12-16 for more than five minutes, which dropped a PR from the merge queue).
# apt update and install are retried through retry-network.sh, 6 tries over 5 minutes of waiting, each try stopped
# after 40 s, so an outage of that length does not fail the job and a stalled apt does not hold it; the last try ends
# in one ::error:: line naming the status. The sum of the three retried steps of store-mssql against its 30 minute
# limit is in the header of retry-network.sh.
#
# OPS_MSSQL_DEB_CACHE (set by the setup action's mssql_driver input) names a folder CI saves between runs, keyed on
# this file, so the pinned version below is part of the key. When it holds this version's packages they are installed
# with dpkg and no download is made; when they will not install (a newer runner image can need a package the copy
# lacks) or the folder is empty, apt downloads into it, and the cache step saves what it downloaded.
set -euo pipefail

MSODBCSQL_VERSION=18.7.2.1-1
cache=${OPS_MSSQL_DEB_CACHE:-}

# A runner image that already ships msodbcsql18 keeps it: a newer one makes the pinned install a downgrade, which
# apt -y refuses, and any 18.x opens the store's connections.
if installed=$(dpkg-query -W -f='${Status} ${Version}' msodbcsql18 2>/dev/null) \
  && [[ $installed == "install ok installed "* ]]; then
  echo "SQL Server driver ${installed##* } is already on the runner image; kept"
  exit 0
fi

if [ -n "$cache" ] && compgen -G "$cache/msodbcsql18_${MSODBCSQL_VERSION}_*.deb" >/dev/null; then
  if sudo ACCEPT_EULA=Y dpkg -i "$cache"/*.deb; then
    echo "SQL Server driver $MSODBCSQL_VERSION installed from the saved copy"
    exit 0
  fi
  echo "::warning::the saved copy of SQL Server driver $MSODBCSQL_VERSION did not install; downloading it"
fi

# The runner image already lists Microsoft's repository (microsoft-prod.gpg); a second entry for the
# same source with another key file makes apt refuse to read its sources (exit 100), so ours is added
# only when the image lacks one.
if ! grep -rqs "packages.microsoft.com/ubuntu/24.04/prod" /etc/apt/sources.list /etc/apt/sources.list.d; then
  curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 https://packages.microsoft.com/keys/microsoft.asc \
    | sudo gpg --dearmor --yes -o /usr/share/keyrings/microsoft.gpg
  echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/ubuntu/24.04/prod noble main" \
    | sudo tee /etc/apt/sources.list.d/mssql-release.list >/dev/null
fi

archives=()
if [ -n "$cache" ]; then
  # apt keeps what it downloads in its archives folder; pointed at the cache folder, that is the copy CI saves.
  mkdir -p "$cache/partial"
  archives=(-o "Dir::Cache::archives=$cache")
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
"$here/retry-network.sh" -n 6 -s 20 -t 40 -l "SQL Server driver install" -- bash -c '
  sudo apt-get -o Acquire::Retries=5 update -q \
    && sudo ACCEPT_EULA=Y apt-get -o Acquire::Retries=5 "$@" install -y msodbcsql18='"$MSODBCSQL_VERSION"' unixodbc' \
  _ ${archives[@]+"${archives[@]}"}

if [ -n "$cache" ]; then
  # apt ran as root; the cache step reads the folder as the runner user, and apt's lock and partial downloads are
  # not part of the copy.
  sudo rm -rf "$cache/partial" "$cache/lock"
  sudo chown -R "$(id -u):$(id -g)" "$cache"
fi
