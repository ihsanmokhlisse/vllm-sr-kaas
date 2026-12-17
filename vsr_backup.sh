#!/bin/bash
# vsr-backup: timestamped backup of the stack's crown jewels.
# Usage: vsr-backup  (daily cron line: 30 3 * * * bash ~/vllm-sr-stack/vsr_backup.sh)
set -u
STACK="$HOME/vllm-sr-stack"
DEST="$STACK/backups"
KEEP=14
TS="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"

tar -czf "$DEST/config-$TS.tar.gz" \
    -C "$STACK" \
    config.yaml TICKETS.md README.md \
    minimax_shim.py claude_front_shim.py \
    vsr_watch.py vsr_statusline.py vsr_failhook.py \
    vsr_warm.sh vsr_review.sh vsr_backup.sh claude_router_live.sh \
    vsr_smoke.sh vsr_learn.sh vsr_bench.sh vsr_admin.py vsr_secrets_scan.py \
    knowledge.yaml \
    --exclude='shellbox/work' \
    shellbox 2>/dev/null

chmod 600 "$DEST/config-$TS.tar.gz" "$DEST/router-replay-$TS.jsonl" 2>/dev/null || true

export DOCKER_HOST="unix://$HOME/.local/share/containers/podman/machine/podman.sock"
if podman ps --format '{{.Names}}' | grep -q '^vllm-sr-qdrant$'; then
    podman exec vllm-sr-qdrant tar -czf - /qdrant/storage > "$DEST/qdrant-$TS.tar.gz" 2>/dev/null \
        || echo "qdrant backup skipped (container busy)"
fi

# Router replay: the learning record (contains prompts — stays local, owner-only).
[ -f "$STACK/.vllm-sr/router-replay.jsonl" ] && \
    cp "$STACK/.vllm-sr/router-replay.jsonl" "$DEST/router-replay-$TS.jsonl"

# Retention: keep the newest $KEEP of each family.
for fam in config qdrant router-replay; do
    ls -1t "$DEST/$fam"-* 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -I{} rm -f {}
done
echo "backup $TS -> $DEST ($(ls -1 "$DEST" | wc -l | tr -d ' ') files total)"
