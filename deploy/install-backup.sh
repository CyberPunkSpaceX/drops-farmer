#!/bin/sh
# Install the nightly drops-farmer backup timer. Run on the node that owns the volume:
#   sudo sh install-backup.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
install -m 755 "$HERE/backup.sh" /usr/local/sbin/drops-farmer-backup.sh
install -m 644 "$HERE/drops-farmer-backup.service" /etc/systemd/system/drops-farmer-backup.service
install -m 644 "$HERE/drops-farmer-backup.timer" /etc/systemd/system/drops-farmer-backup.timer
systemctl daemon-reload
systemctl enable --now drops-farmer-backup.timer
systemctl start drops-farmer-backup.service
systemctl list-timers drops-farmer-backup.timer --no-pager
