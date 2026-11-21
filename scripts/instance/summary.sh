#!/usr/bin/env bash
# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
# =============================================================================
# Root, read-only: a short summary of each secondary instance (its users) for the platform owner's pages
# (/admin/instances, /admin/client-sites). Each instance has its own database the main app cannot read; this
# writes /etc/complynex/instances.d/<name>.summary.json (root:complynex 640). Run by complynex-instance-summary.timer.
set -euo pipefail
LIST=/etc/complynex/instances.list
OUT=/etc/complynex/instances.d
[ -f "$LIST" ] || exit 0
[ "$(stat -c %U "$LIST")" = root ] || { echo "instances list not root-owned" >&2; exit 1; }
install -d -o root -g root -m 755 "$OUT"
while read -r NAME PORT _ HOST _; do
  [[ "$NAME" =~ ^[a-z][a-z0-9]{1,30}$ ]] || continue
  DB="complynex_$NAME"
  HEALTH=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:${PORT:-0}/health" || echo 000)
  USERS=$(runuser -u postgres -- psql -X -q -At -d "$DB" -v ON_ERROR_STOP=1 -c "
    SELECT COALESCE(json_agg(json_build_object(
      'name', trim(COALESCE(first_name,'') || ' ' || COALESCE(last_name,'')), 'email', email, 'role', role,
      'mode', access_mode, 'active', is_active = 1, 'last_login', to_char(last_login, 'YYYY-MM-DD HH24:MI'))
      ORDER BY id), '[]'::json)
    FROM users WHERE deleted_at IS NULL" 2>/dev/null || echo 'null')
  TMP=$(mktemp "$OUT/.$NAME.sum.XXXX")
  python3 -I -c '
import json, sys, time
users = json.loads(sys.argv[4]) if sys.argv[4] not in ("", "null") else None
json.dump({"name": sys.argv[1], "host": sys.argv[2], "health": sys.argv[3], "users": users,
           "updated": time.strftime("%Y-%m-%d %H:%M")}, sys.stdout)' "$NAME" "${HOST:-}" "$HEALTH" "$USERS" > "$TMP"
  chown root:complynex "$TMP"; chmod 640 "$TMP"; mv -f "$TMP" "$OUT/$NAME.summary.json"
done < "$LIST"

