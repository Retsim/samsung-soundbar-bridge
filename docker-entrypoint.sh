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
    exec setpriv \
        --reuid=appuser \
        --regid=appuser \
        --keep-groups \
        --inh-caps=+net_raw \
        --ambient-caps=+net_raw \
        -- "$@"
fi

exec "$@"
