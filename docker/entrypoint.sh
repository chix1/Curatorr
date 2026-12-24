#!/bin/sh
set -e
umask "${UMASK:-002}"
if [ "$(id -u)" = 0 ]; then
  mkdir -p /config
  chown "$PUID:$PGID" /config
  find /config ! -user "$PUID" -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
  export HOME=/config
  exec gosu "$PUID:$PGID" "$@"
fi
exec "$@"
