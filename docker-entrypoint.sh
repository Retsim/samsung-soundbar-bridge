#!/bin/sh
# Drop from container root to the unprivileged appuser while keeping only the
# NET_RAW capability needed to open an RFCOMM socket.  Docker's default
# capability set contains NET_RAW; no privileged mode, no NET_ADMIN.
set -eu

# Docker CMD passes only arguments (--config ...): run the bridge CLI by default.
case "${1:-}" in
    ""|-*) set -- samsung-soundbar-bridge "$@" ;;
esac

if [ "$(id -u)" = "0" ] && [ "${SSB_DROP_PRIVILEGES:-true}" = "true" ]; then
    # Give appuser access to the mounted host D-Bus socket automatically, without
    # requiring a .env / group_add setting: join the socket's owning group.
    GROUPS="appuser"
    if [ -S /run/dbus/system_bus_socket ]; then
        SOCK_GID="$(stat -c '%g' /run/dbus/system_bus_socket 2>/dev/null || true)"
        if [ -n "$SOCK_GID" ]; then
            GROUPS="$GROUPS,$SOCK_GID"
        fi
    fi
    exec setpriv \
        --reuid=appuser \
        --regid=appuser \
        --groups "$GROUPS" \
        --inh-caps=+net_raw \
        --ambient-caps=+net_raw \
        -- "$@"
fi

exec "$@"
