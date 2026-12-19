"""Run on the LAPTOP only: build the VIP_CLOUD_BUNDLE secret from the laptop's
VIP Bhai logins (DPAPI) and pipe it to `gh secret set`. Never prints a secret.

  python export-secret.py --repo OWNER/NAME
"""
import argparse, json, subprocess, sys
from pathlib import Path

WS = Path(r"D:\Documents\Stickman Comedy")
sys.path.insert(0, r"D:\Documents\1 min Codex videos\_pipeline\publishing")
from mfm_publish import credstore, oauth  # noqa: E402

PLATFORMS = ["youtube", "instagram", "facebook"]


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--repo", required=True); ap.add_argument("--gh", default="gh")
    a = ap.parse_args()
    bundle = {"tokens": {}, "apps": {}}
    for p in PLATFORMS:
        tok = oauth.load(WS, "_state\\publishing\\tokens", p)
        if tok: bundle["tokens"][p] = tok
        app = credstore.load(p)
        if app: bundle["apps"][p] = app
    r = subprocess.run([a.gh, "secret", "set", "VIP_CLOUD_BUNDLE", "--repo", a.repo],
                       input=json.dumps(bundle, ensure_ascii=False).encode("utf-8"), capture_output=True)
    print("secret set:", "ok" if r.returncode == 0 else f"failed ({r.returncode})",
          "| tokens:", ",".join(sorted(bundle["tokens"])), "| apps:", ",".join(sorted(bundle["apps"])))
    if r.returncode != 0: print(r.stderr.decode("utf-8", "replace")[:300])
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
