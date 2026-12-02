#!/usr/bin/env bash
# Runs inside a box before anything that serves a use-case stand-in (scripts/sprite-lane.sh: up and usecases).
# Use cases serve their fake bank and other outside systems on the machine's private address (private_address() in
# docs/usecases/lib/fake_bank_https.py: the source address of a route to 10.255.255.255), because tools-service refuses
# loopback. On a sprite that address is its spr0 interface, which does not loop a connection back to the same box, so
# the bank answers nobody ("api.bank.test could not be reached (ConnectError)"). A second address on lo, made the route's
# source, keeps the traffic local. The address outlives a sleep and wake, but a checkpoint restore rebuilds the box's
# network; both lines are no-ops when already set, so every up and every use-case run sets them again.
set -euo pipefail
STANDIN_IP=10.254.0.1
ip -4 addr show dev lo | grep -qF "inet $STANDIN_IP/" || sudo ip addr add "$STANDIN_IP/32" dev lo
ip route show 10.255.255.255 | grep -qF "src $STANDIN_IP" || sudo ip route replace 10.255.255.255/32 dev lo src "$STANDIN_IP"
