from __future__ import annotations

import hashlib
import hmac
import os
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .util import atomic_write_json, now_iso, read_json


class MediaHostError(RuntimeError):
    pass


def _env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _content_type(path: Path) -> str:
    return {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }.get(path.suffix.lower(), "application/octet-stream")


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_headers(method: str, url: str, body: bytes, region: str,
                access_key: str, secret_key: str, session_token: str = "") -> dict[str, str]:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc
    canonical_uri = parsed.path or "/"
    canonical_query = parsed.query
    amz_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers["x-amz-security-token"] = session_token
    signed_names = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed_names)
    signed_headers = ";".join(signed_names)
    canonical_request = "\n".join([
        method.upper(), canonical_uri, canonical_query,
        canonical_headers, signed_headers, payload_hash,
    ])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = _sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, "s3")
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    out = {
        "Authorization": authorization,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    if session_token:
        out["x-amz-security-token"] = session_token
    return out


def _object_key(cfg: dict[str, Any], workspace_name: str, sha: str, suffix: str) -> str:
    prefix = str(cfg.get("key_prefix") or "mfm").strip("/")
    return f"{prefix}/{workspace_name}/{sha[:16]}{suffix}.mp4"


def _cache_path(workspace: Path) -> Path:
    return Path(workspace) / "_state" / "publishing" / "media-cache.json"


def _load_cache(workspace: Path) -> dict[str, Any]:
    return read_json(_cache_path(workspace), {}) or {}


def _validate_url(url: str, transport, allow_insecure_localhost: bool = False) -> tuple[bool, str]:
    if allow_insecure_localhost and re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?/", url):
        pass
    elif not url.startswith("https://"):
        return False, "public URL must use https"
    try:
        status, headers = transport.head(url, timeout=20)
        if status in (200, 206):
            return True, ""
        if status in (403, 405):
            # Some object stores reject HEAD; a ranged GET is the fallback.
            status, _ = transport.get_bytes(url, headers={"Range": "bytes=0-0"}, timeout=20)
            if status in (200, 206):
                return True, ""
        return False, f"HTTP {status} from media host"
    except Exception as exc:  # network failure is a real failure here
        return False, f"{type(exc).__name__}: {exc}"


def publish_media(workspace: Path, cfg: dict[str, Any], video_path: str, sha256: str,
                  transport=None) -> dict[str, Any]:
    """Make the MP4 publicly reachable over HTTPS and return its URL.

    Backends
      explicit  payload/environment URL is already public
      s3        AWS SigV4 PUT (AWS S3, Cloudflare R2, MinIO, Backblaze B2 S3)
      http      authenticated PUT to a hosting endpoint that returns {"url": ...}
      static    file is expected to be served from public_base + key
    """
    from .util import Transport

    transport = transport or Transport()
    video = Path(video_path)
    if not video.exists():
        raise MediaHostError(f"video missing: {video}")
    host_cfg = (cfg.get("media_host") or {}) if isinstance(cfg, dict) else {}
    backend = str(host_cfg.get("backend") or "explicit").lower()

    allow_insecure = bool(cfg.get("allow_insecure_media_host", False)) if isinstance(cfg, dict) else False
    explicit = _env("MFM_PUBLIC_VIDEO_URL")
    if explicit:
        ok, reason = _validate_url(explicit, transport, allow_insecure)
        if not ok:
            raise MediaHostError(f"MFM_PUBLIC_VIDEO_URL is not usable: {reason}")
        return {"url": explicit, "backend": "explicit", "cached": False}

    cache = _load_cache(workspace)
    hit = cache.get(sha256)
    if hit and str(hit.get("url", "")).startswith("https://"):
        ok, _ = _validate_url(str(hit["url"]), transport, allow_insecure)
        if ok:
            return {"url": hit["url"], "backend": hit.get("backend", backend), "cached": True}

    if backend == "explicit":
        raise MediaHostError(
            "Instagram needs a public HTTPS URL. Set MFM_PUBLIC_VIDEO_URL or configure "
            "publishing.json media_host.backend (s3/http/static)."
        )

    body = video.read_bytes()
    url = ""
    if backend == "s3":
        endpoint = _env("MFM_S3_ENDPOINT").rstrip("/")
        bucket = str(host_cfg.get("bucket") or "")
        region = str(host_cfg.get("region") or "auto")
        access_key = _env("MFM_S3_ACCESS_KEY")
        secret_key = _env("MFM_S3_SECRET_KEY")
        token = _env("MFM_S3_SESSION_TOKEN")
        public_base = str(host_cfg.get("public_base") or "").rstrip("/")
        if not (endpoint and bucket and access_key and secret_key and public_base):
            raise MediaHostError(
                "s3 media host requires MFM_S3_ENDPOINT, MFM_S3_ACCESS_KEY, MFM_S3_SECRET_KEY "
                "and media_host.bucket/public_base"
            )
        key = _object_key(host_cfg, Path(workspace).name, sha256, "")
        path_style = bool(host_cfg.get("path_style", True))
        if path_style:
            target = f"{endpoint}/{bucket}/{urllib.parse.quote(key)}"
        else:
            parsed = urllib.parse.urlsplit(endpoint)
            target = f"{parsed.scheme}://{bucket}.{parsed.netloc}/{urllib.parse.quote(key)}"
        headers = _s3_headers("PUT", target, body, region, access_key, secret_key, token)
        headers["Content-Type"] = _content_type(video)
        status, _, _ = transport.send_bytes("PUT", target, body, headers=headers, timeout=600)
        if status not in (200, 201):
            raise MediaHostError(f"s3 upload failed: HTTP {status}")
        url = f"{public_base}/{urllib.parse.quote(key)}"
    elif backend == "http":
        upload_url = _env("MFM_MEDIA_UPLOAD_URL") or str(host_cfg.get("upload_url") or "")
        token = _env("MFM_MEDIA_TOKEN")
        if not upload_url:
            raise MediaHostError("http media host requires MFM_MEDIA_UPLOAD_URL or media_host.upload_url")
        headers = {"Content-Type": _content_type(video)}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        status, doc, _ = transport.send_bytes("PUT", upload_url, body, headers=headers, timeout=600)
        if status >= 400 or not doc.get("url"):
            raise MediaHostError(f"media upload failed: HTTP {status} {str(doc)[:200]}")
        url = str(doc["url"])
    elif backend == "static":
        public_base = str(host_cfg.get("public_base") or "").rstrip("/")
        if not public_base:
            raise MediaHostError("static media host requires media_host.public_base")
        key = _object_key(host_cfg, Path(workspace).name, sha256, "")
        url = f"{public_base}/{urllib.parse.quote(key)}"
    else:
        raise MediaHostError(f"unknown media_host backend: {backend}")

    ok, reason = _validate_url(url, transport, allow_insecure)
    if not ok:
        raise MediaHostError(f"uploaded media is not publicly reachable: {reason}")
    cache[sha256] = {"url": url, "backend": backend, "updated": now_iso()}
    atomic_write_json(_cache_path(workspace), cache)
    return {"url": url, "backend": backend, "cached": False}
