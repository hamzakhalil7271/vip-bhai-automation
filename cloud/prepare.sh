#!/usr/bin/env bash
# VIP Bhai - prepare a GitHub Actions Linux runner. Works on copies in $RUNNER_TEMP
# so runner-only config never lands in the repo.
set -euo pipefail
echo "local time now: $(date '+%Y-%m-%d %H:%M %Z')"
sudo apt-get update -qq
sudo apt-get install -y -qq ffmpeg libegl1 libgl1 >/dev/null
rm -rf "$VIP_WS" "$VIP_FAIDA_DIR"
cp -r "$GITHUB_WORKSPACE/workspace" "$VIP_WS"
cp -r "$GITHUB_WORKSPACE/faida" "$VIP_FAIDA_DIR"
cp "$GITHUB_WORKSPACE/cloud/dpapi_linux.py" "$VIP_FAIDA_DIR/_pipeline/publishing/mfm_publish/dpapi.py"
mkdir -p "$VIP_WS/_logs" "$VIP_WS/_state/locks" "$MFM_CREDENTIAL_DIR"
python -m pip install --quiet --disable-pip-version-check skia-python numpy pillow edge-tts
python -c "import skia, numpy, PIL, edge_tts; print('python ok', skia.__version__)"
PY="$(command -v python)"
# runner-only config: python + ffmpeg paths, forward-slash state paths
python - "$PY" <<'PYEOF'
import json, os, sys
ws = os.environ['VIP_WS']
p = f'{ws}/_state/pipeline.json'; c = json.load(open(p, encoding='utf-8'))
c['runtime'].update(python=sys.argv[1], render_python=sys.argv[1], ffmpeg_dir='/usr/bin')
json.dump(c, open(p, 'w', encoding='utf-8'), indent=1)
p = f'{ws}/_state/publishing.json'; c = json.load(open(p, encoding='utf-8'))
for k in ('tokens', 'outbox', 'ledger', 'lock'):
    if isinstance(c.get(k), str): c[k] = c[k].replace('\\', '/')
json.dump(c, open(p, 'w', encoding='utf-8'), indent=2)
print('config ok')
PYEOF
echo "opencode: $(command -v opencode || echo missing)"
python "$GITHUB_WORKSPACE/cloud/bootstrap.py" || { [ "${VIP_MODE:-slot}" = dryrun ] && echo "no logins: ok for a dry-run"; }
# the npm opencode CLI has no --archived flag (the laptop's desktop CLI does): drop it on this runner only
sed -i 's/"run", "-m", model, "--archived", /"run", "-m", model, /' "$VIP_FAIDA_DIR/_pipeline/authoring/mfm_authoring/provider.py"
grep -c -- '--archived' "$VIP_FAIDA_DIR/_pipeline/authoring/mfm_authoring/provider.py" || true
opencode run --help 2>&1 | grep -E -- '--(format|title|model)' | head -5 || true
