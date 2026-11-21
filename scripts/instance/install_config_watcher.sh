#!/usr/bin/env bash
# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
# =============================================================================
# One-time (idempotent) install, as root, of the watcher that applies the superadmin's
# "Secondary instances" page (admin/instances.py) to each secondary instance:
#   <app>/instance_config/<name>.json  --(path unit)-->  /usr/local/sbin/complynex-apply-instance-config
# The applier is a root-owned COPY, so the app user cannot change what root runs. Re-run after changing it.
set -euo pipefail
APP=${APP:-/var/www/complynex}
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
install -o root -g root -m 755 "$APP/scripts/instance/apply_config.sh" /usr/local/sbin/complynex-apply-instance-config
install -d -o complynex -g complynex -m 750 "$APP/instance_config"
cat > /etc/systemd/system/complynex-instance-config.service <<UNITF
[Unit]
Description=ComplyNex: apply secondary-instance module settings
[Service]
Type=oneshot
Environment=APP=$APP
ExecStart=/usr/local/sbin/complynex-apply-instance-config
UNITF
cat > /etc/systemd/system/complynex-instance-config.path <<UNITF
[Unit]
Description=ComplyNex: watch secondary-instance module settings
[Path]
PathChanged=$APP/instance_config
Unit=complynex-instance-config.service
[Install]
WantedBy=multi-user.target
UNITF
install -d -o root -g root -m 755 /etc/complynex/instances.d
# existing instances: load the owner's switches after their own .env (new ones get it from create_instance.sh)
if [ -f /etc/complynex/instances.list ]; then
  while read -r NAME _; do
    [[ "$NAME" =~ ^[a-z][a-z0-9]{1,30}$ ]] || continue
    [ -f "/etc/systemd/system/complynex-$NAME.service" ] || continue
    grep -q "instances.d/$NAME.env" "/etc/systemd/system/complynex-$NAME.service" && continue
    install -d -m 755 "/etc/systemd/system/complynex-$NAME.service.d"
    printf '[Service]\nEnvironmentFile=-/etc/complynex/instances.d/%s.env\n' "$NAME" > "/etc/systemd/system/complynex-$NAME.service.d/cx-modules.conf"
  done < /etc/complynex/instances.list
fi
install -o root -g root -m 755 "$APP/scripts/instance/summary.sh" /usr/local/sbin/complynex-instance-summary
cat > /etc/systemd/system/complynex-instance-summary.service <<UNITF
[Unit]
Description=ComplyNex: summary of secondary instances for the platform owner
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/complynex-instance-summary
UNITF
cat > /etc/systemd/system/complynex-instance-summary.timer <<UNITF
[Unit]
Description=ComplyNex: refresh the secondary-instance summary every 10 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=10min
[Install]
WantedBy=timers.target
UNITF
systemctl daemon-reload
systemctl enable --now --quiet complynex-instance-config.path complynex-instance-summary.timer
echo "instance-config watcher installed"

