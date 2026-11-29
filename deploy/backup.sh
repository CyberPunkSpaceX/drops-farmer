#!/bin/sh
# Nightly backup of the drops-farmer data volume (saved logins + logs) to Gluster.
# Installed as /usr/local/sbin/drops-farmer-backup.sh by install-backup.sh; runs as root.
set -eu
DEST=/mnt/gluster/backups/drops-farmer
VOLUME=dropsfarmer_data
IMAGE=${DF_BACKUP_IMAGE:-ghcr.io/cyberpunkspacex/drops-farmer:latest}
KEEP_DAYS=30
STAMP=$(date -u +%Y%m%d-%H%M%S)

docker volume inspect "$VOLUME" >/dev/null
mkdir -p "$DEST"
chmod 700 "$DEST"
docker run --rm --user 0 --entrypoint tar -v "$VOLUME":/data:ro -v "$DEST":/backup \
  "$IMAGE" czf "/backup/dropsfarmer-data-$STAMP.tgz" -C /data .
chmod 600 "$DEST/dropsfarmer-data-$STAMP.tgz"
# sanity check: the archive must list and contain something
COUNT=$(tar tzf "$DEST/dropsfarmer-data-$STAMP.tgz" | wc -l)
[ "$COUNT" -gt 0 ]
find "$DEST" -name 'dropsfarmer-data-*.tgz' -mtime +"$KEEP_DAYS" -delete
echo "drops-farmer backup ok: $DEST/dropsfarmer-data-$STAMP.tgz ($COUNT entries)"
