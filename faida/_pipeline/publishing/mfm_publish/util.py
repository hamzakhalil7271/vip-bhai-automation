from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SECRET_KEY_RE = re.compile(r"(token|secret|authorization|password|api[_-]?key|cookie)", re.I)

# Status codes worth retrying: rate limit, transient server and gateway errors.
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

# TikTok requires whole chunks of at least 5 MB and at most 64 MB.
TIKTOK_MIN_CHUNK = 5 * 1024 * 1024
TIKTOK_MAX_CHUNK = 64 * 1024 * 1024


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def epoch() -> float:
    return time.time()


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def atomic_write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    data = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(data)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def redact(value: Any) -> Any:
    """Return a log-safe copy. Never emit tokens, codes or secrets."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k] = "<redacted>" if SECRET_KEY_RE.search(str(k)) else redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and len(value) > 24 and SECRET_KEY_RE.search(value):
        return "<redacted>"
    return value


def form_encode(body: dict[str, Any]) -> str:
    """Graph API style form body; skips None but keeps falsey values."""
    parts = []
    for key, value in body.items():
        if value is None:
            continue
        parts.append((str(key), str(value)))
    return urllib.parse.urlencode(parts)


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@contextmanager
def file_lock(path: Path, timeout: float = 30.0):
    """Cross-process exclusive lock using an O_EXCL marker file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {now_iso()}".encode("ascii", "replace"))
            break
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                age = 0
            if age > 900:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if time.time() >= deadline:
                raise TimeoutError(f"lock busy: {path}")
            time.sleep(0.25)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
        try:
            path.unlink()
        except OSError:
            pass


def _headers_ci(headers: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not headers:
        return out
    items = headers.items() if hasattr(headers, "items") else headers
    for key, value in items:
        out[str(key).lower()] = str(value)
    return out


class Transport:
    """Minimal HTTP transport. Tests replace this with a fake."""

    def __init__(self, timeout: int = 60) -> None:
        self.timeout = timeout

    def request_raw(self, method: str, url: str, headers: dict[str, str] | None = None,
                    body: dict[str, Any] | None = None, raw_body: bytes | None = None,
                    form: bool = False, timeout: int | None = None) -> tuple[int, dict[str, str], bytes]:
        import urllib.error
        import urllib.request

        hdrs = {"Accept": "application/json", **(headers or {})}
        data = raw_body
        if body is not None:
            if form:
                data = form_encode(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            else:
                data = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.status, _headers_ci(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read() if hasattr(exc, "read") else b""
            return exc.code, _headers_ci(exc.headers) if exc.headers else {}, raw

    def request_json(self, method: str, url: str, headers: dict[str, str] | None = None,
                     body: dict[str, Any] | None = None, form: bool = False,
                     timeout: int | None = None) -> tuple[int, dict[str, Any]]:
        status, _, raw = self.request_raw(method, url, headers=headers, body=body,
                                          form=form, timeout=timeout)
        try:
            return status, (json.loads(raw.decode("utf-8")) if raw else {})
        except ValueError:
            return status, {"error": raw.decode("utf-8", "replace")[:500]}

    def send_bytes(self, method: str, url: str, data: bytes, headers: dict[str, str] | None = None,
                   timeout: int = 300) -> tuple[int, dict[str, Any], dict[str, str]]:
        status, hdrs, raw = self.request_raw(method, url, headers=headers, raw_body=data, timeout=timeout)
        try:
            doc = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            doc = {"raw": raw.decode("utf-8", "replace")[:500]}
        return status, doc, hdrs

    def put_bytes(self, url: str, data: bytes, headers: dict[str, str] | None = None,
                  timeout: int = 300) -> tuple[int, str, dict[str, str]]:
        status, hdrs, raw = self.request_raw("PUT", url, headers=headers, raw_body=data, timeout=timeout)
        return status, raw.decode("utf-8", "replace"), hdrs

    def get_bytes(self, url: str, headers: dict[str, str] | None = None,
                  timeout: int | None = None) -> tuple[int, bytes]:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(url, headers=headers or {}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, (exc.read() if hasattr(exc, "read") else b"")

    def head(self, url: str, headers: dict[str, str] | None = None,
             timeout: int | None = None) -> tuple[int, dict[str, str]]:
        status, hdrs, _ = self.request_raw("HEAD", url, headers=headers, timeout=timeout)
        return status, hdrs


def is_retryable(status: int) -> bool:
    return status in RETRYABLE_STATUS or status >= 500


def backoff(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:
    return min(cap, base * (2 ** max(0, attempt - 1)))


def chunk_plan(size: int, min_chunk: int = TIKTOK_MIN_CHUNK,
               max_chunk: int = TIKTOK_MAX_CHUNK) -> list[tuple[int, int]]:
    """Split a file into equal chunks.

    apart from the final remainder.  A file smaller than ``min_chunk`` is one
    chunk.  The final chunk may be smaller, but it is never empty.
    """
    if size <= 0:
        raise ValueError("empty file")
    if size <= min_chunk:
        return [(0, size)]
    count = (size + max_chunk - 1) // max_chunk
    # Prefer the smallest number of chunks that keeps each one within bounds.
    while True:
        chunk = (size + count - 1) // count
        if chunk <= max_chunk:
            break
        count += 1
    if chunk < min_chunk:
        chunk = min_chunk
    spans: list[tuple[int, int]] = []
    offset = 0
    while offset < size:
        end = min(offset + chunk, size)
        spans.append((offset, end))
        offset = end
    return spans


def human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}GB"


def parse_content_range(value: str) -> int:
    """Return the next byte offset from a Range/Content-Range header value."""
    if not value:
        return -1
    # YouTube answers 308 with ``Range: bytes=0-123``.
    m = re.search(r"bytes[ =](\d+)-(\d+)", value)
    if m:
        return int(m.group(2)) + 1
    return -1
