#!/bin/sh
# Seed private container files once, then run the delivered image unchanged.
set -eu
umask 077
# A new restored runtime must bootstrap against its fresh database before a
# workflow can apply its final credentials. Restart keeps the applied values.
if [ "${WCS_RUNTIME_INSTANCE:-}" != "" ] && [ "$(cat /run/wcs-runtime-instance 2>/dev/null || true)" != "$WCS_RUNTIME_INSTANCE" ]; then
    rm -f /run/secrets/hivekit/model.json /run/secrets/hivekit/database-password
    printf '%s' "$WCS_RUNTIME_INSTANCE" > /run/wcs-runtime-instance
fi
seed() {
    if [ ! -f "$2" ]; then
        install -D -m "$3" "/opt/wcs/defaults/$1" "$2"
    fi
}
case "$1" in
    agent)
        mkdir -p /run/secrets/hivekit
        chmod 700 /run/secrets/hivekit
        seed model.json /run/secrets/hivekit/model.json 400
        seed database-password /run/secrets/hivekit/database-password 400
        seed proxy-ca.crt /usr/local/share/ca-certificates/hivekit-proxy.crt 644
        update-ca-certificates >/dev/null
        exec hivekit-agent idle
        ;;
    postgres)
        mkdir -p /run/secrets/hivekit
        chmod 700 /run/secrets/hivekit
        seed administrator-password /run/secrets/hivekit/administrator-password 400
        seed database-password /run/secrets/hivekit/application-password 400
        exec hivekit-postgres postgres
        ;;
    proxy)
        mkdir -p /run/secrets/hivekit-proxy
        chmod 700 /run/secrets/hivekit-proxy
        seed proxy-ca.key /run/secrets/hivekit-proxy/ca-key 400
        seed proxy-ca.crt /run/secrets/hivekit-proxy/ca-cert 644
        exec python3 /opt/wcs/start-proxy.py
        ;;
esac
