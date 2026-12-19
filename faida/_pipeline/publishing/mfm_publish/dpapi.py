from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import os
from pathlib import Path

CRYPTPROTECT_UI_FORBIDDEN = 0x01


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> DATA_BLOB:
    buf = ctypes.create_string_buffer(data)
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _bytes(blob: DATA_BLOB) -> bytes:
    return ctypes.string_at(blob.pbData, blob.cbData)


def available() -> bool:
    return os.name == "nt"


def protect(data: bytes, entropy: bytes = b"mfm-publishing-v1") -> str:
    if not available():
        raise RuntimeError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    out = DATA_BLOB()
    ent = _blob(entropy)
    if not crypt32.CryptProtectData(ctypes.byref(_blob(data)), None, ctypes.byref(ent),
                                    None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return base64.b64encode(_bytes(out)).decode("ascii")
    finally:
        kernel32.LocalFree(out.pbData)


def unprotect(token: str, entropy: bytes = b"mfm-publishing-v1") -> bytes:
    if not available():
        raise RuntimeError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    raw = base64.b64decode(token.encode("ascii"))
    out = DATA_BLOB()
    ent = _blob(entropy)
    if not crypt32.CryptUnprotectData(ctypes.byref(_blob(raw)), None, ctypes.byref(ent),
                                      None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return _bytes(out)
    finally:
        kernel32.LocalFree(out.pbData)


def save_token(path: Path, payload: dict) -> None:
    import json

    from .util import atomic_write_json, now_iso

    blob = protect(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    atomic_write_json(path, {
        "schema": "mfm-token-v1",
        "protected": blob,
        "updated": now_iso(),
        "hint": "Windows DPAPI, current user. Never copy this file to another machine.",
    })


def load_token(path: Path) -> dict | None:
    import json

    from .util import read_json

    doc = read_json(path)
    if not doc or not doc.get("protected"):
        return None
    try:
        return json.loads(unprotect(doc["protected"]).decode("utf-8"))
    except Exception:
        return None
