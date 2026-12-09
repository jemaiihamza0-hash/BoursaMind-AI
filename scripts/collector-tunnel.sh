#!/usr/bin/env sh
# Linux equivalent of collector-tunnel.ps1: keeps a loopback SSH tunnel to the Collector Pro reader
# API alive (ssh-agent credentials; nothing is read or stored here). Not needed when the services
# share a private network (COLLECTOR_INTERNAL_HTTP=1).
set -eu
TARGET="${1:?usage: collector-tunnel.sh user@host [port]}"
PORT="${2:-18481}"
while true; do
    ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
        -o ServerAliveCountMax=3 -L "127.0.0.1:$PORT:127.0.0.1:$PORT" "$TARGET" || true
    echo "$(date -Is) tunnel interrompu, nouvelle tentative dans 10 s" >&2
    sleep 10
done
