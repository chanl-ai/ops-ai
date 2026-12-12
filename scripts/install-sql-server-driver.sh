#!/usr/bin/env bash
# Installs the ODBC Driver 18 for SQL Server the store opens its connections with.
# packages.microsoft.com answers apt with 429 under load and with 403 for minutes at a time (2026-12-11, three times:
# the InRelease file, then the .deb). apt update and install are retried through retry-network.sh, 6 tries over 5
# minutes of waiting, each try stopped after 40 s, so an outage of that length does not fail the job and a stalled
# apt does not hold it; the last try ends in one ::error:: line naming the status. The sum of the three retried steps
# of store-mssql against its 20 minute limit is in the header of retry-network.sh.
set -euo pipefail

# The runner image already lists Microsoft's repository (microsoft-prod.gpg); a second entry for the
# same source with another key file makes apt refuse to read its sources (exit 100), so ours is added
# only when the image lacks one.
if ! grep -rqs "packages.microsoft.com/ubuntu/24.04/prod" /etc/apt/sources.list /etc/apt/sources.list.d; then
  curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 https://packages.microsoft.com/keys/microsoft.asc \
    | sudo gpg --dearmor --yes -o /usr/share/keyrings/microsoft.gpg
  echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/ubuntu/24.04/prod noble main" \
    | sudo tee /etc/apt/sources.list.d/mssql-release.list >/dev/null
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
exec "$here/retry-network.sh" -n 6 -s 20 -t 40 -l "SQL Server driver install" -- bash -c '
  sudo apt-get -o Acquire::Retries=5 update -q \
    && sudo ACCEPT_EULA=Y apt-get -o Acquire::Retries=5 install -y msodbcsql18 unixodbc'
