#!/usr/bin/env bash
# Runs on the VPS as user "deploy".
#   ~/deploy.sh <git-sha>   deploy that version (CI calls this)
#   ~/deploy.sh <old-sha>   manual rollback
# New container -> /health for up to 30 s -> keep it, or roll back to the last good SHA.
set -euo pipefail

SHA="${1:?usage: deploy.sh <git-sha>}"
IMAGE="${IMAGE:?set IMAGE, e.g. ghcr.io/owner/realestate-whatsapp-bot}"
NAME="bot"
LAST_GOOD_FILE="$HOME/.bot_last_good"

run_version() {
  docker run -d --name "$NAME" --restart unless-stopped \
    --env-file "$HOME/bot.env" -v bot-data:/data \
    -p 127.0.0.1:8000:8000 "$IMAGE:$1" >/dev/null
}

healthy() {
  for _ in $(seq 1 15); do
    curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

docker pull "$IMAGE:$SHA"
PREVIOUS="$(cat "$LAST_GOOD_FILE" 2>/dev/null || true)"

docker rm -f "$NAME" >/dev/null 2>&1 || true   # stop the old container, free port 8000
run_version "$SHA"

if healthy; then
  echo "$SHA" > "$LAST_GOOD_FILE"
  echo "deployed $SHA"
  exit 0
fi

echo "health check failed for $SHA" >&2
docker logs --tail 50 "$NAME" >&2 || true
docker rm -f "$NAME" >/dev/null 2>&1 || true

if [ -n "$PREVIOUS" ]; then
  run_version "$PREVIOUS"
  if healthy; then
    echo "rolled back to $PREVIOUS" >&2
  else
    echo "rollback to $PREVIOUS also unhealthy" >&2
  fi
fi
exit 1
