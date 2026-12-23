#!/bin/sh
# Copy only a separately reviewed checkout. Never invoked by pull or by released code.
set -eu
cd "$(dirname "$0")/.."
prefix=${DESTDIR:-}
if [ -z "$prefix" ]; then
    test "$(id -u)" = 0
    id tgm-deploy >/dev/null
    id tgm-build >/dev/null
    id tgm-v3-live >/dev/null
    getent group oci-app-deploy >/dev/null || groupadd --system oci-app-deploy
    usermod -aG oci-app-deploy tgm-deploy
fi
base="$prefix/usr/local/lib/tgm-v3"
for path in deploy scripts task_manager/accounts; do
    install -d -m 0755 "$base/$path"
done
for path in deploy/*.py scripts/backup_v3_live_restic.py task_manager/__init__.py \
            task_manager/config.py task_manager/database.py task_manager/backup.py \
            task_manager/accounts/__init__.py task_manager/accounts/sessions.py; do
    install -m 0644 "$path" "$base/$path"
done
units="$prefix/etc/systemd/system"
install -d -m 0755 "$units/tgm-v3-live.service.d" "$prefix/etc/tmpfiles.d"
install -m 0644 deploy/systemd/*.service deploy/systemd/*.timer "$units/"
install -m 0644 deploy/systemd/tgm-v3-live.service.d/bot.conf "$units/tgm-v3-live.service.d/"
install -m 0644 deploy/oci-app-deploy.conf "$prefix/etc/tmpfiles.d/"
mkdir -p "$prefix/etc/polkit-1/rules.d"
install -m 0644 deploy/tgm.rules "$prefix/etc/polkit-1/rules.d/49-tgm.rules"
if [ -z "$prefix" ]; then
    install -d -m 0755 -o tgm-deploy -g tgm-deploy /opt/tgm-v3 /opt/tgm-v3/releases
    install -d -m 0750 -o root -g tgm-deploy /etc/tgm-deploy
    systemd-tmpfiles --create /etc/tmpfiles.d/oci-app-deploy.conf
    systemctl daemon-reload
fi
