"""Cloud (Linux runner) stand-in for mfm_publish.dpapi.

Windows DPAPI does not exist on Linux. On the throw-away GitHub runner the
logins come from an encrypted GitHub secret and live only in the runner's temp
folder for the length of one job, so they are stored as plain base64 there.
Same API as the Windows module. Never used on the laptop.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path


def available() -> bool:
    return True


def protect(data: bytes, entropy: bytes = b"") -> str:
    return base64.b64encode(data).decode("ascii")


def unprotect(token: str, entropy: bytes = b"") -> bytes:
    return base64.b64decode(token.encode("ascii"))


def save_token(path: Path, payload: dict) -> None:
    from .util import atomic_write_json, now_iso
    atomic_write_json(path, {"schema": "mfm-token-v1", "protected": protect(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                             "updated": now_iso(), "hint": "cloud runner only (temp)"})


def load_token(path: Path) -> dict | None:
    from .util import read_json
    doc = read_json(path)
    if not doc or not doc.get("protected"):
        return None
    try:
        return json.loads(unprotect(doc["protected"]).decode("utf-8"))
    except Exception:
        return None
