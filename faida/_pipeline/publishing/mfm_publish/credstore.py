"""Per-user DPAPI store for OAuth *application* credentials.

Environment variables stay the primary source (nothing here overrides them).
This store exists so a downloaded Google client-secret file can be imported
once and then be deleted, without leaving a plaintext secret on disk or in
the repository.

Layout: %LOCALAPPDATA%\\MFM\\publishing\\credentials\\<platform>.json
Content: Windows DPAPI blob (current user only), separate entropy from tokens.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import dpapi
from .util import atomic_write_json

ENTROPY = b"mfm-publishing-credentials-v1"
SCHEMA = "mfm-credential-v1"
FIELDS = ("client_id", "client_secret", "redirect_uri")


def store_dir() -> Path:
    override = os.environ.get("MFM_CREDENTIAL_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("USERPROFILE") or "."
    return Path(base) / "MFM" / "publishing" / "credentials"


def store_path(platform: str) -> Path:
    return store_dir() / f"{platform}.json"


def load(platform: str) -> dict[str, Any]:
    path = store_path(platform)
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    blob = str(doc.get("protected") or "")
    if not blob:
        return {}
    try:
        return json.loads(dpapi.unprotect(blob, ENTROPY).decode("utf-8"))
    except Exception:
        return {}


def save(platform: str, payload: dict[str, Any]) -> Path:
    clean = {k: str(payload.get(k) or "") for k in FIELDS if str(payload.get(k) or "").strip()}
    for extra in ("project_id", "source", "imported_at"):
        if payload.get(extra):
            clean[extra] = payload[extra]
    blob = dpapi.protect(json.dumps(clean, ensure_ascii=False).encode("utf-8"), ENTROPY)
    path = store_path(platform)
    atomic_write_json(path, {
        "schema": SCHEMA,
        "protected": blob,
        "updated": payload.get("imported_at") or "",
        "hint": "Windows DPAPI, current user. Secrets are never stored in plaintext.",
    })
    return path


def get(platform: str, field: str) -> str:
    return str(load(platform).get(field) or "").strip()


def present(platform: str, field: str) -> bool:
    return bool(get(platform, field))
