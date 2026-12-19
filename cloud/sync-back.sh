#!/usr/bin/env bash
# Copy the run's state back into the repo. Logins, runner-only config and locks are never copied.
set -uo pipefail
cd "$GITHUB_WORKSPACE"
rsync -a --exclude 'tokens/' --exclude 'locks/' --exclude 'oauth-pending/' --exclude 'writer-work/' \
  --exclude 'pipeline.json' --exclude 'publishing.json' --exclude 'PAUSED' --exclude 'tick.lock' --exclude '*.tmp' \
  "$VIP_WS/_state/" workspace/_state/
mkdir -p workspace/_pipeline/packs && rsync -a "$VIP_WS/_pipeline/packs/" workspace/_pipeline/packs/ 2>/dev/null || true
git config user.name 'vip-bhai-bot'; git config user.email 'vip-bhai-bot@users.noreply.github.com'
git add -A workspace
if ! git diff --cached --quiet; then
  git commit -q -m "state after $(date '+%F %H:%M') run"
  for i in 1 2 3 4; do git pull --rebase -q && git push -q && break; sleep $((5 * i)); done
fi
exit 0
