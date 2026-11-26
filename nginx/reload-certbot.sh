#!/bin/sh
set -eu

if [ "${RENEWED_LINEAGE:-}" = "/etc/letsencrypt/live/rahrnet.duckdns.org" ]; then
    /usr/sbin/nginx -t
    /bin/systemctl reload nginx
fi
