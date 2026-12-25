#!/usr/bin/env bash
# VIP Bhai - one cloud run.
#   dryrun : build the slot's video, publisher dry-run (nothing posts, no state saved)
#   slot   : build, wait for the slot time, publish (live only if all live gates are on)
set -uo pipefail
MODE="${1:-slot}"; SLOT="${2:-}"
VIP="$VIP_WS/engine/vip_run.py"
if [ -f "$VIP_WS/_state/PAUSED" ]; then echo "PAUSED file present: nothing to do"; exit 0; fi
if [ -z "$SLOT" ]; then if [ "$(date +%H)" -lt 19 ]; then SLOT=morning; else SLOT=evening; fi; fi
DATE="$(date +%F)"; HHMM=$([ "$SLOT" = morning ] && echo 17:00 || echo 21:00)
echo "run: mode=$MODE $DATE $SLOT ($HHMM PKT)"
MARKER="$VIP_WS/_state/runs/$DATE-$SLOT.json"
state() { python -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));print(d.get('state',''), 'dryok' if d.get('dry_run_ok') else '')" "$MARKER" 2>/dev/null; }
if [ -f "$MARKER" ]; then
  S="$(state)"
  case "$S" in published*|skipped*) echo "slot already ${S%% *}: nothing to do"; exit 0;; esac
  # a fresh runner has no video files: forget an earlier build whose file is gone
  V="$(python -c "import json,sys;print((json.load(open(sys.argv[1],encoding='utf-8')).get('video') or {}).get('path',''))" "$MARKER")"
  if [ -n "$V" ] && [ ! -f "$V" ]; then echo "earlier build file is gone: rebuilding"; rm -f "$MARKER"; fi
fi
# build with retries: a voice/render/writer hiccup must not skip the slot; the last try uses a reserve episode
BUILT=0
for i in 1 2 3; do
  if [ "$i" = 3 ]; then export VIP_USE_RESERVE=1; fi
  if python "$VIP" build --date "$DATE" --slot "$SLOT"; then BUILT=1; break; fi
  echo "build attempt $i failed; retrying"; sleep $((30 * i))
done
[ "$BUILT" = 1 ] || { echo "BUILD FAILED"; exit 1; }
# keep the episode script (title + lines) in the repo so it can be reviewed later
OD="$(python -c "import json,sys;print(json.load(open(sys.argv[1],encoding='utf-8')).get('output_dir',''))" "$MARKER" 2>/dev/null)"
if [ -n "$OD" ] && [ -f "$OD/episode.json" ]; then mkdir -p "$VIP_WS/_state/episodes"; cp "$OD/episode.json" "$VIP_WS/_state/episodes/$DATE-$SLOT.json"; fi
if [ "$MODE" = dryrun ]; then
  python "$VIP_FAIDA_DIR/_pipeline/publishing/publish.py" --workspace "$VIP_WS" doctor | python -c "import json,sys;d=json.load(sys.stdin);[print('login', p, v.get('status'), v.get('reasons')) for p,v in (d.get('platforms') or d).items() if p in ('youtube','instagram','facebook')]"
fi
if [ "$MODE" = dryrun ]; then python "$VIP" publish --date "$DATE" --slot "$SLOT" --dry; exit $?; fi
WAIT=$(( $(date -d "$DATE $HHMM" +%s) - $(date +%s) ))
if [ "$WAIT" -gt 0 ]; then echo "waiting ${WAIT}s until $HHMM"; sleep "$WAIT"; fi
for i in 1 2 3; do
  python "$VIP" publish --date "$DATE" --slot "$SLOT"
  S="$(state)"
  case "$S" in published*|*dryok*) echo "publish done ($S)"; exit 0;; esac
  echo "publish attempt $i did not finish; retrying"; sleep $((60 * i))
done
exit 1
