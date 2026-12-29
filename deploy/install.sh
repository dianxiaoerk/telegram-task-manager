#!/bin/sh
# Run from the reviewed repository root on the existing Phoenix host.
set -eu
cd "$(dirname "$0")/.."
root=/opt/tgm-v3-test
ops=$root/ops
units=/etc/systemd/system
install -d "$ops/deploy" "$ops/scripts" "$units/tgm-v3-live-backup.service.d"
install -m 644 deploy/live.py deploy/release.py deploy/source.py "$ops/deploy/"
install -m 644 scripts/backup_v3_live_restic.py "$ops/scripts/"
install -m 644 deploy/systemd/tgm-v3-pull.* "$units/"
install -m 644 deploy/systemd/tgm-v3-live-backup.service.d/lock.conf "$units/tgm-v3-live-backup.service.d/"
touch /var/lock/tg-ops.lock
systemctl daemon-reload
if [ ! -L "$root/app" ]; then
    mkdir -p "$root/versions"
    test ! -e "$root/versions/initial"
    mv "$root/app" "$root/versions/initial"
    ln -s "$root/versions/initial" "$root/app"
fi
