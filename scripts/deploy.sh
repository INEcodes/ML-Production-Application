#!/usr/bin/env bash
# Deploy an image tag to the OCI Always Free VM (used by CI; also works by hand).
#
#   VM_HOST=<ip-or-dns> VM_USER=ubuntu IMAGE_TAG=<tag> [IMAGE=ghcr.io/<owner>/ml-serving] \
#     [SSH_KEY_FILE=~/.ssh/id_ed25519] scripts/deploy.sh
#
# Copies serving/docker-compose.yml to $APP_DIR on the VM, sets IMAGE_TAG (and IMAGE, when
# given - CI always passes it, so the registry is owned by CI, not hand-edited on the VM)
# in the VM's .env so reboots/systemd use the same image, pulls, restarts, and waits for
# every service's Docker healthcheck. If the pull fails, .env is restored and the running
# containers are left alone. If they don't turn healthy, it rolls back to the previous
# IMAGE/IMAGE_TAG and exits non-zero.
#
# One-time VM prerequisites (scripts/vm/setup.sh + docs/DEPLOYMENT.md): Docker + compose,
# $APP_DIR/.env filled in, and - only if the GHCR package is private -
# `docker login ghcr.io` done as $VM_USER.
set -euo pipefail

: "${VM_HOST:?set VM_HOST}"
: "${VM_USER:?set VM_USER}"
: "${IMAGE_TAG:?set IMAGE_TAG}"
APP_DIR="${APP_DIR:-/opt/ml-app}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-300}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15)
if [ -n "${SSH_KEY_FILE:-}" ]; then
  SSH_OPTS+=(-i "$SSH_KEY_FILE")
fi
if [ -s "$HOME/.ssh/known_hosts" ]; then
  SSH_OPTS+=(-o StrictHostKeyChecking=yes)
else
  echo "warning: no known_hosts - trusting the VM's host key on first use" >&2
  SSH_OPTS+=(-o StrictHostKeyChecking=accept-new)
fi
TARGET="$VM_USER@$VM_HOST"

echo "==> copying docker-compose.yml to $TARGET:$APP_DIR"
scp "${SSH_OPTS[@]}" "$REPO_ROOT/serving/docker-compose.yml" "$TARGET:$APP_DIR/docker-compose.yml"

echo "==> deploying ${IMAGE:-<IMAGE from VM .env>}:$IMAGE_TAG"
# shellcheck disable=SC2087  # expand these vars locally, everything else remotely
ssh "${SSH_OPTS[@]}" "$TARGET" \
  APP_DIR="$APP_DIR" NEW_TAG="$IMAGE_TAG" NEW_IMAGE="${IMAGE:-}" \
  HEALTH_TIMEOUT="$HEALTH_TIMEOUT" bash -s <<'REMOTE'
set -euo pipefail
cd "$APP_DIR"
[ -f .env ] || { echo "error: $APP_DIR/.env missing - copy serving/.env.example and fill it in" >&2; exit 1; }

set_var() {  # set_var KEY VALUE - replace or append KEY=VALUE in .env
  if grep -q "^$1=" .env; then
    sed -i "s|^$1=.*|$1=$2|" .env
  else
    echo "$1=$2" >> .env
  fi
}

set_image() {  # set_image IMAGE TAG (empty IMAGE = keep what .env has)
  if [ -n "$1" ]; then set_var IMAGE "$1"; fi
  set_var IMAGE_TAG "$2"
}

wait_healthy() {
  local deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
  if [ -z "$(docker compose ps -q)" ]; then
    echo "no services running - is COMPOSE_PROFILES set in .env?" >&2
    return 1
  fi
  while [ "$(date +%s)" -lt "$deadline" ]; do
    local pending=0
    for id in $(docker compose ps -q); do
      local status
      status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")
      case "$status" in
        healthy) ;;
        unhealthy) echo "container $id is unhealthy" >&2; return 1 ;;
        *) pending=1 ;;
      esac
    done
    [ "$pending" -eq 0 ] && return 0
    sleep 5
  done
  echo "timed out after ${HEALTH_TIMEOUT}s waiting for healthy containers" >&2
  return 1
}

PREV_TAG=$(grep -E '^IMAGE_TAG=' .env | cut -d= -f2- || true)
PREV_IMAGE=$(grep -E '^IMAGE=' .env | cut -d= -f2- || true)
NEW_REF="${NEW_IMAGE:-$PREV_IMAGE}:$NEW_TAG"
PREV_REF="$PREV_IMAGE:$PREV_TAG"
set_image "$NEW_IMAGE" "$NEW_TAG"

# Pull before touching the running containers. On failure put .env back, so a reboot
# (systemd unit) doesn't try to start an image that can't be pulled.
if ! docker compose pull; then
  echo "pull of $NEW_REF failed - restored .env to $PREV_REF; running containers untouched" >&2
  if [ -n "$PREV_TAG" ]; then set_image "$PREV_IMAGE" "$PREV_TAG"; fi
  exit 1
fi
docker compose up -d --remove-orphans

if wait_healthy; then
  docker compose ps
  docker image prune -f >/dev/null
  echo "deployed $NEW_REF (previous: $PREV_REF)"
  exit 0
fi

docker compose logs --tail=50 >&2
if [ -n "$PREV_TAG" ] && [ "$PREV_REF" != "$NEW_REF" ]; then
  echo "rolling back to $PREV_REF" >&2
  set_image "$PREV_IMAGE" "$PREV_TAG"
  docker compose up -d --remove-orphans
  wait_healthy || echo "rollback is not healthy either - investigate on the VM" >&2
fi
exit 1
REMOTE
