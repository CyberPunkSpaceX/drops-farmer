#!/usr/bin/env bash
# Nightly backup of the drops-farmer data volume (saved logins + logs) to Gluster.
# Keeps 14 days. Runs the tar inside a throwaway container so no sudo is needed.
set -euo pipefail
DEST=/mnt/gluster/backups/drops-farmer
IMAGE=${DF_BACKUP_IMAGE:-python:3.13-slim}
mkdir -p "$DEST"
STAMP=$(date -u +%Y%m%d-%H%M%S)
docker run --rm --user 0 --entrypoint sh \
  -v dropsfarmer_data:/data:ro -v "$DEST":/backup "$IMAGE" -c "
    tar czf /backup/dropsfarmer-data-$STAMP.tgz -C /data . &&
    chmod 600 /backup/dropsfarmer-data-$STAMP.tgz &&
    chown $(id -u):$(id -g) /backup/dropsfarmer-data-$STAMP.tgz &&
    find /backup -name 'dropsfarmer-data-*.tgz' -mtime +14 -delete"
cp -f "$(dirname "$0")/drops-farmer-stack.yml" "$DEST/drops-farmer-stack.yml" 2>/dev/null || true
echo "backup ok: $DEST/dropsfarmer-data-$STAMP.tgz"
