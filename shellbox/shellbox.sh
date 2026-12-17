#!/usr/bin/env bash
# shellbox — a disposable sandbox for agents.
# Usage:  ./shellbox.sh [name]     (work dir: ~/vllm-sr-stack/shellbox/work/<name>)
#
# Guarantees:
#   - the agent sees only its own work directory (mounted at /work)
#   - network reaches ONLY the router (host.containers.internal:8899)
#   - no capabilities, read-only root, no new privileges
#   - limited RAM/CPU/PIDs
set -euo pipefail

NAME="${1:-default}"
WORK="$HOME/vllm-sr-stack/shellbox/work/$NAME"
IMAGE="shellbox:latest"
RUNTIME="${CONTAINER_RUNTIME:-podman}"

mkdir -p "$WORK"

if ! "$RUNTIME" image exists "$IMAGE"; then
    "$RUNTIME" build -t "$IMAGE" "$(dirname "$0")"
fi

# Network: a dedicated internal network with no outbound route. The router
# container joins it as router.local — the only host the agent can reach.
"$RUNTIME" network inspect shellbox-net >/dev/null 2>&1 || \
    "$RUNTIME" network create --internal shellbox-net
"$RUNTIME" network connect --alias router.local shellbox-net \
    vllm-sr-router-container 2>/dev/null || true

exec "$RUNTIME" run --rm -it \
    --name "shellbox-$NAME" \
    --network shellbox-net \
    --add-host router.local:host-gateway \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,size=256m \
    --memory 2g --cpus 2 --pids-limit 256 \
    -v "$WORK:/work:rw" \
    -e OPENAI_BASE_URL=http://router.local:8899/v1 \
    -e ANTHROPIC_BASE_URL=http://router.local:8899 \
    -e OPENAI_API_KEY=shellbox \
    -e ANTHROPIC_AUTH_TOKEN=shellbox \
    "$IMAGE"
