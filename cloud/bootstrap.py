"""VIP Bhai cloud bootstrap (GitHub Actions Linux runner).

Reads the secret VIP_CLOUD_BUNDLE (JSON: {"tokens": {platform: token},
"apps": {platform: {...}}}) and writes it where the publisher expects it on
this runner. Prints platform names only.
"""
import json, os, sys
from pathlib import Path

WS = Path(os.environ["VIP_WS"]); FA = Path(os.environ["VIP_FAIDA_DIR"])
sys.path.insert(0, str(FA / "_pipeline" / "publishing"))
from mfm_publish import credstore, dpapi, publisher  # noqa: E402


def main() -> int:
    raw = os.environ.get("VIP_CLOUD_BUNDLE", "").strip()
    if not raw:
        print("VIP_CLOUD_BUNDLE secret is empty"); return 2
    bundle = json.loads(raw)
    cfg = publisher.load_config(WS)
    tdir = WS / str(cfg["tokens"]); tdir.mkdir(parents=True, exist_ok=True)
    for platform, token in (bundle.get("tokens") or {}).items():
        dpapi.save_token(tdir / f"{platform}.json", token)
    for platform, app in (bundle.get("apps") or {}).items():
        credstore.save(platform, app)
    print("tokens:", ",".join(sorted(bundle.get("tokens") or {})), "| apps:", ",".join(sorted(bundle.get("apps") or {})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
