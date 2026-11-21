#!/usr/bin/env bash
# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
# =============================================================================
# Root oneshot (complynex-instance-config.service, started by its .path unit): applies the platform owner's
# per-instance module switches (admin/instances.py writes <app>/instance_config/<name>.json) to each secondary
# instance listed in /etc/complynex/instances.list.
# Root NEVER writes inside an instance-owned directory: the value goes to the root-owned
# /etc/complynex/instances.d/<name>.env, loaded by a drop-in of complynex-<name>.service after the instance's .env.
set -euo pipefail
APP=${APP:-/var/www/complynex}
LIST=/etc/complynex/instances.list
CFG=${CFG:-$APP/instance_config}
OUT=/etc/complynex/instances.d
[ -f "$LIST" ] || exit 0
[ "$(stat -c %U "$LIST")" = root ] || { echo "instances list not root-owned" >&2; exit 1; }
install -d -o root -g root -m 755 "$OUT"
while read -r NAME _; do
  [[ "$NAME" =~ ^[a-z][a-z0-9]{1,30}$ ]] || continue
  F="$CFG/$NAME.json"
  [ -f "$F" ] && [ ! -L "$F" ] || continue
  VAL=$(python3 -I -c '
import json, re, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        d = json.loads(fh.read(200000))
except Exception:
    sys.exit(2)
ks = [k for k in d.get("disabled", []) if isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_*]+)*", k)]
print(",".join(sorted(set(ks))[:500]))' "$F") || { echo "bad config for $NAME" >&2; continue; }
  DEST="$OUT/$NAME.env"
  CUR=$(grep -E '^CX_INSTANCE_DISABLED=' "$DEST" 2>/dev/null | head -1 | cut -d= -f2- || true)
  [ -f "$DEST" ] && [ "$CUR" = "$VAL" ] && continue
  TMP=$(mktemp "$OUT/.$NAME.XXXX")
  printf 'CX_INSTANCE_DISABLED=%s\n' "$VAL" > "$TMP"
  chmod 644 "$TMP"; mv -f "$TMP" "$DEST"
  systemctl restart "complynex-$NAME" && echo "instance $NAME: applied ($VAL)"
done < "$LIST"

