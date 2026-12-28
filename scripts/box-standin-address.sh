#!/usr/bin/env bash
# Runs inside a box at each start (the standin-address service scripts/box-setup.sh registers), before box-setup.sh and
# before every use-case run (scripts/sprite-lane.sh: up and usecases).
# Use cases serve their fake bank and other outside systems on the machine's private address (private_address() in
# docs/usecases/lib/fake_bank_https.py: the source address of a route to 10.255.255.255), because tools-service refuses
# loopback. On a sprite that address is its spr0 interface, which does not loop a connection back to the same box, so
# the bank answers nobody ("api.bank.test could not be reached (ConnectError)"). A second address on lo, made the route's
# source, keeps the traffic local. The address outlives a sleep and wake, but a checkpoint restore rebuilds the box's
# network, and a restart writes a fresh /etc/hosts without the side services' names (the services then exit on
# "socket.gaierror: Name or service not known"). Every line here may run again, and beside itself, so every run sets them.
set -euo pipefail
STANDIN_IP=10.254.0.1
HOSTS_FILE=${HOSTS_FILE:-/etc/hosts}
ip -4 addr show dev lo | grep -qF "inet $STANDIN_IP/" || sudo ip addr replace "$STANDIN_IP/32" dev lo
ip route show 10.255.255.255 | grep -qF "src $STANDIN_IP" || sudo ip route replace 10.255.255.255/32 dev lo src "$STANDIN_IP"

# The box's own start and a command from outside can run this at once; they take turns, on the file itself.
exec 9<"$HOSTS_FILE"
! command -v flock >/dev/null || flock 9

BOX_IP=$(hostname -I | awk '{print $1}')
[ -n "$BOX_IP" ] || { echo "box-standin-address: the box has no address" >&2; exit 1; }
# dev_egress.py refuses loopback, so the mail stand-ins and the fake bank answer at the box's own address.
next=$(mktemp)
{
  grep -v '# ops-ai-box$' "$HOSTS_FILE" || true
  echo "127.0.0.1 postgres opa # ops-ai-box"
  echo "$BOX_IP mailpit greenmail api.bank.test # ops-ai-box"
} >"$next"
cmp -s "$next" "$HOSTS_FILE" || sudo tee "$HOSTS_FILE" <"$next" >/dev/null
rm -f "$next"
