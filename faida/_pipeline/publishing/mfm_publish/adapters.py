from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import media, oauth
from .util import (TIKTOK_MAX_CHUNK, Transport, backoff, chunk_plan, is_retryable,
                   parse_content_range)


class PublishError(RuntimeError):
    pass


class NeedsPublicUrl(PublishError):
    pass


@dataclass
class PublishResult:
    platform: str
    ok: bool
    post_id: str = ""
    url: str = ""
    state: str = ""
    detail: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _bearer(token: dict[str, Any]) -> str:
    value = str(token.get("access_token") or "")
    if not value:
        raise PublishError("token has no access_token")
    return value


def _page_bearer(token: dict[str, Any]) -> str:
    """Page endpoints need the Page token, not the Facebook user token."""
    value = str(token.get("page_token") or token.get("access_token") or "")
    if not value:
        raise PublishError("token has no page_token/access_token")
    return value


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise PublishError(f"missing environment variable {name}")
    return value


def _chunks(size: int, chunk: int) -> list[tuple[int, int]]:
    spans, offset = [], 0
    while offset < size:
        end = min(offset + chunk, size)
        spans.append((offset, end))
        offset = end
    return spans


class YouTubeAdapter:
    """Resumable upload (single or chunked) with 308 resume and retry."""

    name = "youtube"

    def __init__(self, cfg: dict[str, Any], transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 workspace: Path | None = None) -> None:
        self.cfg = cfg
        self.transport = transport or Transport()
        self.sleep = sleep
        self.workspace = workspace

    def _session(self, payload: dict[str, Any], token: dict[str, Any], size: int) -> str:
        title = str(payload["title"])[: int(self.cfg.get("max_title_chars", 100))]
        description = str(payload.get("description") or "")[: int(self.cfg.get("max_description_chars", 5000))]
        tags = [t.lstrip("#") for t in str(payload.get("hashtags") or "").split() if t.strip()][:15]
        meta = {
            "snippet": {"title": title, "description": description, "tags": tags,
                        "categoryId": str(self.cfg.get("category_id", "27"))},
            "status": {"privacyStatus": str(self.cfg.get("privacy_status", "private")),
                       "selfDeclaredMadeForKids": False},
        }
        url = f"{self.cfg['upload_endpoint']}?uploadType=resumable&part=snippet,status"
        status, headers, raw = self.transport.request_raw(
            "POST", url,
            headers={"Authorization": f"Bearer {_bearer(token)}",
                     "X-Upload-Content-Length": str(size),
                     "X-Upload-Content-Type": "video/mp4"},
            body=meta,
        )
        if status >= 400:
            raise PublishError(f"youtube init failed: http={status} {raw[:300]!r}")
        location = headers.get("location") or ""
        if not location:
            raise PublishError("youtube init returned no upload Location")
        return location

    def publish(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult:
        video = Path(payload["video_path"])
        if not video.exists():
            raise PublishError(f"video missing: {video}")
        size = video.stat().st_size
        data = video.read_bytes()
        chunk_size = int(self.cfg.get("chunk_size_bytes", 8 * 1024 * 1024))
        spans = _chunks(size, chunk_size)
        location = self._session(payload, token, size)
        uploaded: dict[str, Any] = {}
        index = 0
        attempt = 0
        restarts = 0
        while index < len(spans):
            start, end = spans[index]
            attempt += 1
            try:
                status, body, headers = self.transport.put_bytes(
                    location, data[start:end],
                    headers={"Authorization": f"Bearer {_bearer(token)}",
                             "Content-Type": "video/mp4",
                             "Content-Length": str(end - start),
                             "Content-Range": f"bytes {start}-{end - 1}/{size}"},
                    timeout=600,
                )
            except Exception:
                if attempt < 4:
                    self.sleep(backoff(attempt, base=2, cap=30))
                    continue
                raise
            if status in (200, 201):
                try:
                    uploaded = json.loads(body) if body else {}
                except ValueError:
                    uploaded = {}
                break
            if status == 308:
                nxt = parse_content_range(headers.get("range", ""))
                if nxt < 0:
                    nxt = end
                # Move to the chunk that starts at the confirmed offset.
                index = next((i for i, (s, e) in enumerate(spans) if s <= nxt < e), len(spans))
                attempt = 0
                continue
            if status in (404, 410) and restarts < 2:
                location = self._session(payload, token, size)
                index = 0
                attempt = 0
                restarts += 1
                continue
            if is_retryable(status) and attempt < 4:
                self.sleep(backoff(attempt, base=2, cap=30))
                continue
            raise PublishError(f"youtube upload failed: http={status} {body[:300]}")
        video_id = str(uploaded.get("id") or "")
        if not video_id:
            raise PublishError("youtube upload returned no video id")
        ok, state, detail = self.verify(video_id, token)
        return PublishResult(self.name, ok, video_id, f"https://youtube.com/shorts/{video_id}",
                             state, detail, uploaded)

    def verify(self, post_id: str, token: dict[str, Any]) -> tuple[bool, str, str]:
        url = f"{self.cfg['verify_endpoint']}?part=status,processingDetails&id={post_id}"
        status, data = self.transport.request_json(
            "GET", url, headers={"Authorization": f"Bearer {_bearer(token)}"})
        if status >= 400:
            return False, "verify_http_error", f"http={status}"
        items = data.get("items") or []
        if not items:
            return False, "not_found", "no item returned"
        item = items[0]
        upload = str((item.get("status") or {}).get("uploadStatus") or "")
        processing = str((item.get("processingDetails") or {}).get("processingStatus") or "")
        ok = upload in {"uploaded", "processed"} and processing not in {"failed", "terminated"}
        return ok, f"upload={upload} processing={processing}", ""

    def verify_only(self, post_id: str, token: dict[str, Any]) -> PublishResult:
        ok, state, detail = self.verify(post_id, token)
        return PublishResult(self.name, ok, post_id, f"https://youtube.com/shorts/{post_id}", state, detail)

    def recover(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult | None:
        """Find a completed upload for this exact title when a crash lost the id."""
        endpoint = str(self.cfg.get("search_endpoint") or "")
        if not endpoint:
            return None
        video = Path(payload["video_path"])
        after = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0, video.stat().st_mtime - 86400)))
        query = {
            "part": "id,snippet,status", "forMine": "true", "type": "video",
            "q": str(payload.get("title") or ""), "publishedAfter": after, "maxResults": "10",
        }
        status, data = self.transport.request_json(
            "GET", endpoint + "?" + "&".join(f"{k}={v}" for k, v in query.items()),
            headers={"Authorization": f"Bearer {_bearer(token)}"})
        if status >= 400:
            return None
        for item in data.get("items") or []:
            title = str(((item.get("snippet") or {}).get("title")) or "")
            if title.strip() != str(payload.get("title") or "").strip():
                continue
            vid = str(item.get("id") or "")
            if not vid:
                continue
            return PublishResult(self.name, True, vid, f"https://youtube.com/shorts/{vid}",
                                 "recovered", "recovered by title search")
        return None


class InstagramAdapter:
    """Reels via Graph API, with public HTTPS media hosting and status polling."""

    name = "instagram"

    def __init__(self, cfg: dict[str, Any], transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 workspace: Path | None = None) -> None:
        self.cfg = cfg
        self.transport = transport or Transport()
        self.sleep = sleep
        self.workspace = workspace

    def _public_url(self, payload: dict[str, Any]) -> str:
        url = str(payload.get("public_video_url") or "").strip()
        if url:
            return url
        if self.workspace is not None:
            try:
                info = media.publish_media(
                    self.workspace,
                    {"media_host": self.cfg.get("media_host") or {},
                     "allow_insecure_media_host": bool(self.cfg.get("allow_insecure_media_host", False))},
                    str(payload["video_path"]), str(payload["sha256"]),
                    transport=self.transport)
                return str(info["url"])
            except media.MediaHostError as exc:
                raise NeedsPublicUrl(str(exc))
        raise NeedsPublicUrl(
            "Instagram publishing requires a public HTTPS video URL. "
            "Set MFM_PUBLIC_VIDEO_URL or configure media_host."
        )

    def _resumable(self, payload: dict[str, Any]) -> bool:
        """Upload the file straight from this laptop (rupload) unless a public URL is given.

        Meta's resumable Reels upload works with Facebook Login tokens, which is
        what this pipeline uses, so no public media host is needed.
        """
        mode = str(self.cfg.get("upload_mode") or "auto").lower()
        if mode == "resumable":
            return True
        if mode == "url":
            return False
        return not str(payload.get("public_video_url") or "").strip()

    def _upload_local(self, upload_uri: str, payload: dict[str, Any], token: dict[str, Any]) -> None:
        video = Path(payload["video_path"])
        if not video.exists():
            raise PublishError(f"video missing: {video}")
        size = video.stat().st_size
        blob = video.read_bytes()
        offset = 0
        attempt = 0
        self.sleep(float(self.cfg.get("container_settle_seconds", 10)))
        while True:
            attempt += 1
            try:
                status, resp, _ = self.transport.send_bytes(
                    "POST", upload_uri, blob[offset:],
                    # rupload for IG accepts the Facebook *user* token; the Page token
                    # is rejected with ProcessingFailedError (verified 2026-12-18).
                    headers={"Authorization": f"OAuth {_bearer(token)}",
                             "offset": str(offset), "file_size": str(size)},
                    timeout=600)
            except Exception:
                if attempt < 6:
                    self.sleep(backoff(attempt, base=2, cap=30))
                    continue
                raise
            if status in (200, 201) and resp.get("success") is not False:
                return
            debug = resp.get("debug_info") or {}
            # A freshly created container often rejects the first upload with
            # ProcessingFailedError (retriable=false) and accepts the same bytes
            # seconds later (verified 2026-12-18), so retry that case too.
            if (debug.get("retriable") or is_retryable(status)
                    or debug.get("type") == "ProcessingFailedError") and attempt < 6:
                self.sleep(backoff(attempt, base=4, cap=30))
                continue
            raise PublishError(f"instagram upload failed: http={status} "
                               f"{str(debug.get('message') or resp)[:300]}")

    def publish(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult:
        ig_user_id = (str(self.cfg.get("ig_user_id") or "")
                      or str(token.get("ig_user_id") or "")
                      or _require_env("MFM_IG_USER_ID"))
        resumable = self._resumable(payload)
        caption = str(payload.get("caption") or "")[: int(self.cfg.get("max_caption_chars", 2200))]
        base = self.cfg["graph_base"]
        headers = {"Authorization": f"Bearer {_page_bearer(token)}"}
        body = {"media_type": "REELS", "caption": caption, "share_to_feed": "true"}
        if resumable:
            body["upload_type"] = "resumable"
        else:
            body["video_url"] = self._public_url(payload)
        if self.cfg.get("ai_disclosure", True):
            body["is_ai_generated"] = "true"
        url = f"{base}/{ig_user_id}/media" + ("?upload_type=resumable" if resumable else "")
        status, data = self.transport.request_json(
            "POST", url, headers=headers, form=True, body=body,
        )
        if status >= 400 or not data.get("id"):
            raise PublishError(f"instagram container failed: http={status} {str(data)[:300]}")
        creation_id = str(data["id"])
        if resumable:
            upload_uri = str(data.get("uri") or "")
            if not upload_uri:
                version = base.rstrip("/").rsplit("/", 1)[-1]
                upload_uri = f"https://rupload.facebook.com/ig-api-upload/{version}/{creation_id}"
            self._upload_local(upload_uri, payload, token)
        state = ""
        for _ in range(int(self.cfg.get("container_polls", 30))):
            st, check = self.transport.request_json(
                "GET", f"{base}/{creation_id}?fields=status_code,status", headers=headers)
            state = str(check.get("status_code") or "")
            if state == "FINISHED":
                break
            if state in {"ERROR", "EXPIRED"}:
                raise PublishError(f"instagram container {state}: {check.get('status') or ''}")
            self.sleep(float(self.cfg.get("poll_seconds", 10)))
        else:
            raise PublishError("instagram container did not finish in time")
        status, data = self.transport.request_json(
            "POST", f"{base}/{ig_user_id}/media_publish", headers=headers, form=True,
            body={"creation_id": creation_id},
        )
        if status >= 400 or not data.get("id"):
            raise PublishError(f"instagram publish failed: http={status} {str(data)[:300]}")
        media_id = str(data["id"])
        ok, state, detail = self.verify(media_id, token)
        url = detail if detail.startswith("http") else ""
        return PublishResult(self.name, ok, media_id, url, state, "" if url else detail, data)

    def verify(self, post_id: str, token: dict[str, Any]) -> tuple[bool, str, str]:
        base = self.cfg["graph_base"]
        status, data = self.transport.request_json(
            "GET", f"{base}/{post_id}?fields=id,permalink,media_type",
            headers={"Authorization": f"Bearer {_page_bearer(token)}"})
        if status >= 400:
            return False, "verify_http_error", f"http={status}"
        # a published IG Media object has no status_code (that field is only on
        # containers); a permalink means the reel is live.
        permalink = str(data.get("permalink") or "")
        return bool(permalink), ("PUBLISHED" if permalink else "NO_PERMALINK"), permalink

    def verify_only(self, post_id: str, token: dict[str, Any]) -> PublishResult:
        ok, state, url = self.verify(post_id, token)
        return PublishResult(self.name, ok, post_id, url, state)


class FacebookAdapter:
    """Page Reels: form-encoded start/finish + rupload binary PUT with offsets."""

    name = "facebook"

    def __init__(self, cfg: dict[str, Any], transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 workspace: Path | None = None) -> None:
        self.cfg = cfg
        self.transport = transport or Transport()
        self.sleep = sleep
        self.workspace = workspace

    def _page(self, token: dict[str, Any] | None = None) -> str:
        env_name = str(self.cfg.get("page_id_env", "MFM_FB_PAGE_ID"))
        # the connect flow stores the chosen Page id in the token file
        return (str(self.cfg.get("page_id") or "") or str((token or {}).get("page_id") or "")
                or _require_env(env_name))

    def publish(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult:
        page_id = self._page(token)
        video = Path(payload["video_path"])
        if not video.exists():
            raise PublishError(f"video missing: {video}")
        size = video.stat().st_size
        blob = video.read_bytes()
        base = self.cfg["graph_base"]
        headers = {"Authorization": f"Bearer {_page_bearer(token)}"}
        status, data = self.transport.request_json(
            "POST", f"{base}/{page_id}/video_reels", headers=headers, form=True,
            body={"upload_phase": "start", "file_size": size},
        )
        if status >= 400 or not data.get("video_id"):
            raise PublishError(f"facebook start failed: http={status} {str(data)[:300]}")
        video_id = str(data["video_id"])
        upload_url = str(data.get("upload_url") or f"{self.cfg['upload_base']}/{video_id}")
        offset = 0
        attempt = 0
        while offset < size:
            attempt += 1
            try:
                status, resp, _ = self.transport.send_bytes(
                    "POST", upload_url, blob[offset:],
                    headers={"Authorization": f"OAuth {_page_bearer(token)}",
                             "offset": str(offset), "file_size": str(size),
                             "Content-Type": "application/octet-stream"},
                    timeout=600,
                )
            except Exception:
                if attempt < 4:
                    self.sleep(backoff(attempt, base=2, cap=30))
                    continue
                raise
            if status in (200, 201) and (resp.get("success") is not False):
                offset = size
                break
            if status in (200, 201) and resp.get("success") is False:
                debug = (resp.get("debug_info") or {}).get("message") or str(resp)[:200]
                new_offset = int(resp.get("offset") or 0)
                if 0 <= new_offset < size and attempt < 4:
                    offset = new_offset
                    continue
                raise PublishError(f"facebook upload rejected: {debug}")
            if is_retryable(status) and attempt < 4:
                self.sleep(backoff(attempt, base=2, cap=30))
                continue
            raise PublishError(f"facebook upload failed: http={status} {str(resp)[:300]}")
        description = str(payload.get("description") or "")[: int(self.cfg.get("max_description_chars", 5000))]
        finish = {"upload_phase": "finish", "video_id": video_id,
                  "video_state": "PUBLISHED", "description": description}
        if self.cfg.get("ai_disclosure", True):
            finish["is_ai_generated"] = "true"
        status, data = self.transport.request_json(
            "POST", f"{base}/{page_id}/video_reels", headers=headers, form=True,
            body=finish,
        )
        if status >= 400:
            raise PublishError(f"facebook finish failed: http={status} {str(data)[:300]}")
        # A reel reports "processing" for a few minutes after finish.
        ok, state, detail = self.verify(video_id, token)
        for _ in range(int(self.cfg.get("status_polls", 30))):
            if ok or state not in {"processing", "upload_complete", ""}:
                break
            self.sleep(float(self.cfg.get("poll_seconds", 10)))
            ok, state, detail = self.verify(video_id, token)
        url = detail if detail.startswith("http") else ""
        return PublishResult(self.name, ok, video_id, url, state, "" if url else detail, data)

    def verify(self, post_id: str, token: dict[str, Any]) -> tuple[bool, str, str]:
        base = self.cfg["graph_base"]
        status, data = self.transport.request_json(
            "GET", f"{base}/{post_id}?fields=status,permalink_url",
            headers={"Authorization": f"Bearer {_page_bearer(token)}"})
        if status >= 400:
            return False, "verify_http_error", f"http={status}"
        raw_status = data.get("status")
        state = str((raw_status or {}).get("video_status") if isinstance(raw_status, dict) else raw_status or "")
        permalink = str(data.get("permalink_url") or "")
        if permalink.startswith("/"):
            permalink = "https://www.facebook.com" + permalink
        return state in {"ready", "published"}, state, permalink

    def verify_only(self, post_id: str, token: dict[str, Any]) -> PublishResult:
        ok, state, url = self.verify(post_id, token)
        return PublishResult(self.name, ok, post_id, url, state)


class TikTokAdapter:
    """Content Posting API v2: chunked upload, URL refresh and status polling."""

    name = "tiktok"

    def __init__(self, cfg: dict[str, Any], transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 workspace: Path | None = None) -> None:
        self.cfg = cfg
        self.transport = transport or Transport()
        self.sleep = sleep
        self.workspace = workspace

    def _init(self, payload: dict[str, Any], token: dict[str, Any], size: int,
              spans: list[tuple[int, int]]) -> tuple[str, str]:
        title = str(payload.get("title") or "")[: int(self.cfg.get("max_title_chars", 2200))]
        chunk = spans[0][1] - spans[0][0] if spans else size
        body = {
            "post_info": {
                "title": title,
                "privacy_level": str(self.cfg.get("privacy_level", "SELF_ONLY")),
                "disable_comment": False,
                "disable_duet": False,
                "disable_stitch": False,
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": len(spans),
            },
        }
        status, data = self.transport.request_json(
            "POST", self.cfg["init_endpoint"],
            headers={"Authorization": f"Bearer {_bearer(token)}"}, body=body)
        if status >= 400:
            raise PublishError(f"tiktok init failed: http={status} {str(data)[:300]}")
        inner = data.get("data") or {}
        publish_id = str(inner.get("publish_id") or "")
        upload_url = str(inner.get("upload_url") or "")
        if not publish_id or not upload_url:
            raise PublishError(f"tiktok init missing publish_id/upload_url: {str(data)[:300]}")
        return publish_id, upload_url

    def _creator_check(self, token: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        """Direct Post requires a creator-info query before the upload starts."""
        endpoint = str(self.cfg.get("creator_info_endpoint") or "")
        if not endpoint:
            init = str(self.cfg.get("init_endpoint") or "")
            if "/video/init/" in init:
                endpoint = init.replace("/video/init/", "/creator_info/query/")
        info = oauth.fetch_creator_info(token, self.transport, endpoint=endpoint)
        configured = str(self.cfg.get("privacy_level", "SELF_ONLY"))
        options = [str(x) for x in (info.get("privacy_level_options") or [])]
        if options and configured not in options:
            raise PublishError(
                f"tiktok privacy_level {configured} is not allowed for this creator; "
                f"allowed: {', '.join(options)}")
        limit = info.get("max_video_post_duration_sec")
        try:
            duration = float(payload.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        if limit and duration and duration > float(limit):
            raise PublishError(
                f"tiktok video is {duration:.0f}s but this creator allows {limit}s")
        return info

    def publish(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult:
        video = Path(payload["video_path"])
        if not video.exists():
            raise PublishError(f"video missing: {video}")
        size = video.stat().st_size
        if size > TIKTOK_MAX_CHUNK * 40:
            raise PublishError("tiktok file exceeds the 4 GB upload limit")
        self._creator_check(token, payload)
        blob = video.read_bytes()
        spans = chunk_plan(size)
        publish_id, upload_url = self._init(payload, token, size, spans)
        confirmed = 0
        refreshes = 0
        attempt = 0
        while confirmed < size:
            start, end = next((s, e) for s, e in spans if s <= confirmed < e)
            attempt += 1
            try:
                status, resp, _ = self.transport.put_bytes(
                    upload_url, blob[start:end],
                    headers={"Content-Type": "video/mp4",
                             "Content-Length": str(end - start),
                             "Content-Range": f"bytes {start}-{end - 1}/{size}"},
                    timeout=600,
                )
            except Exception:
                if attempt < 4:
                    self.sleep(backoff(attempt, base=2, cap=30))
                    continue
                raise
            if status in (200, 201, 206):
                confirmed = end
                attempt = 0
                continue
            if status in (403, 404, 410) and refreshes < 3:
                # The presigned chunk URL expired; re-init and continue.
                publish_id, upload_url = self._init(payload, token, size, spans)
                refreshes += 1
                attempt = 0
                continue
            if is_retryable(status) and attempt < 4:
                self.sleep(backoff(attempt, base=2, cap=30))
                continue
            raise PublishError(f"tiktok upload failed: http={status} {resp[:300]}")
        ok, state, detail, raw = self._poll(publish_id, token)
        return PublishResult(self.name, ok, publish_id, self._url(raw, token), state, detail, raw)

    def _poll(self, publish_id: str, token: dict[str, Any]) -> tuple[bool, str, str, dict[str, Any]]:
        state = ""
        raw: dict[str, Any] = {}
        for _ in range(int(self.cfg.get("status_polls", 60))):
            status, data = self.transport.request_json(
                "POST", self.cfg["status_endpoint"],
                headers={"Authorization": f"Bearer {_bearer(token)}"},
                body={"publish_id": publish_id})
            if status >= 400:
                return False, "verify_http_error", f"http={status}", data
            raw = data
            inner = data.get("data") or {}
            state = str(inner.get("status") or "")
            if state == "PUBLISH_COMPLETE":
                return True, state, "", raw
            if state in {"FAILED", "PUBLISH_FAILED"}:
                reason = inner.get("fail_reason") or data.get("error") or ""
                return False, state, str(reason)[:300], raw
            self.sleep(float(self.cfg.get("poll_seconds", 10)))
        return False, state or "timeout", "tiktok publish did not finish in time", raw

    def _url(self, raw: dict[str, Any], token: dict[str, Any] | None = None) -> str:
        inner = raw.get("data") or {}
        ids = inner.get("publicaly_available_post_id") or inner.get("publicly_available_post_id") or []
        username = str(self.cfg.get("username") or (token or {}).get("creator_username") or "")
        if ids and username:
            return f"https://www.tiktok.com/@{username}/video/{ids[0]}"
        return ""

    def verify(self, post_id: str, token: dict[str, Any]) -> tuple[bool, str, str]:
        ok, state, detail, _ = self._poll(post_id, token)
        return ok, state, detail

    def verify_only(self, post_id: str, token: dict[str, Any]) -> PublishResult:
        ok, state, detail, raw = self._poll(post_id, token)
        return PublishResult(self.name, ok, post_id, self._url(raw, token), state, detail, raw)


class LinkedInAdapter:
    """Member video post: Videos API (initialize -> part PUTs -> finalize) + Posts API.

    Needs the self-serve products "Share on LinkedIn" (w_member_social) and
    "Sign In with LinkedIn using OpenID Connect" (openid profile) for the URN.
    """

    name = "linkedin"

    def __init__(self, cfg: dict[str, Any], transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 workspace: Path | None = None) -> None:
        self.cfg = cfg
        self.transport = transport or Transport()
        self.sleep = sleep
        self.workspace = workspace

    def _base(self) -> str:
        return str(self.cfg.get("api_base") or "https://api.linkedin.com/rest").rstrip("/")

    def _headers(self, token: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {_bearer(token)}",
                "LinkedIn-Version": str(self.cfg.get("api_version") or "202609"),
                "X-Restli-Protocol-Version": "2.0.0"}

    @staticmethod
    def _owner(token: dict[str, Any]) -> str:
        urn = str(token.get("person_urn") or "")
        if not urn.startswith("urn:li:"):
            raise PublishError("linkedin token has no member URN; rerun connect")
        return urn

    def upload_video(self, payload: dict[str, Any], token: dict[str, Any]) -> str:
        """Upload only (no post). Used by publish() and by the private upload test."""
        import urllib.parse

        video = Path(payload["video_path"])
        if not video.exists():
            raise PublishError(f"video missing: {video}")
        size = video.stat().st_size
        blob = video.read_bytes()
        base = self._base()
        hdrs = self._headers(token)
        status, data = self.transport.request_json(
            "POST", f"{base}/videos?action=initializeUpload", headers=hdrs,
            body={"initializeUploadRequest": {"owner": self._owner(token), "fileSizeBytes": size,
                                              "uploadCaptions": False, "uploadThumbnail": False}})
        value = data.get("value") or {}
        video_urn = str(value.get("video") or "")
        parts = value.get("uploadInstructions") or []
        if status >= 400 or not video_urn or not parts:
            raise PublishError(f"linkedin initializeUpload failed: http={status} {str(data)[:300]}")
        etags: list[str] = []
        for part in parts:
            first, last = int(part.get("firstByte", 0)), int(part.get("lastByte", size - 1))
            attempt = 0
            while True:
                attempt += 1
                try:
                    st, body, rh = self.transport.put_bytes(
                        str(part["uploadUrl"]), blob[first:last + 1],
                        headers={"Content-Type": "application/octet-stream"}, timeout=600)
                except Exception:
                    if attempt < 4:
                        self.sleep(backoff(attempt, base=2, cap=30))
                        continue
                    raise
                if st in (200, 201):
                    etag = rh.get("etag") or ""
                    if not etag:
                        raise PublishError("linkedin part upload returned no ETag")
                    etags.append(etag)
                    break
                if is_retryable(st) and attempt < 4:
                    self.sleep(backoff(attempt, base=2, cap=30))
                    continue
                raise PublishError(f"linkedin part upload failed: http={st} {body[:300]}")
        status, data = self.transport.request_json(
            "POST", f"{base}/videos?action=finalizeUpload", headers=hdrs,
            body={"finalizeUploadRequest": {"video": video_urn,
                                            "uploadToken": str(value.get("uploadToken") or ""),
                                            "uploadedPartIds": etags}})
        if status >= 400:
            raise PublishError(f"linkedin finalizeUpload failed: http={status} {str(data)[:300]}")
        enc = urllib.parse.quote(video_urn, safe="")
        state = ""
        for _ in range(int(self.cfg.get("status_polls", 60))):
            st, info = self.transport.request_json("GET", f"{base}/videos/{enc}", headers=hdrs)
            state = str(info.get("status") or "")
            if state == "AVAILABLE":
                return video_urn
            if state in {"PROCESSING_FAILED", "FAILED"}:
                raise PublishError(f"linkedin video processing failed: {str(info)[:300]}")
            self.sleep(float(self.cfg.get("poll_seconds", 10)))
        raise PublishError(f"linkedin video not available in time (last status {state or 'unknown'})")

    def publish(self, payload: dict[str, Any], token: dict[str, Any]) -> PublishResult:
        video_urn = self.upload_video(payload, token)
        text = str(payload.get("description") or payload.get("caption") or "")
        text = text[: int(self.cfg.get("max_commentary_chars", 3000))]
        body = {
            "author": self._owner(token),
            "commentary": text,
            "visibility": str(self.cfg.get("visibility") or "PUBLIC"),
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                             "thirdPartyDistributionChannels": []},
            "content": {"media": {"title": str(payload.get("title") or "")[:200], "id": video_urn}},
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        status, headers, raw = self.transport.request_raw(
            "POST", f"{self._base()}/posts", headers=self._headers(token), body=body)
        post_urn = headers.get("x-restli-id") or headers.get("x-linkedin-id") or ""
        if status >= 400 or not post_urn:
            raise PublishError(f"linkedin post failed: http={status} {raw[:300]!r}")
        ok, state, detail = self.verify(post_urn, token)
        return PublishResult(self.name, ok, post_urn, self._url(post_urn), state, detail,
                             {"video": video_urn})

    @staticmethod
    def _url(post_urn: str) -> str:
        return f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else ""

    def verify(self, post_id: str, token: dict[str, Any]) -> tuple[bool, str, str]:
        import urllib.parse

        status, data = self.transport.request_json(
            "GET", f"{self._base()}/posts/{urllib.parse.quote(post_id, safe='')}",
            headers=self._headers(token))
        if status == 403 and str(post_id).startswith(("urn:li:share:", "urn:li:ugcPost:")):
            # w_member_social may create posts but not read them back; the post
            # URN came from LinkedIn's 201 response, which only exists for a
            # created post.
            return True, "CREATED", "post urn returned by LinkedIn (read-back needs r_member_social)"
        if status >= 400:
            return False, "verify_http_error", f"http={status}"
        state = str(data.get("lifecycleState") or "")
        return state == "PUBLISHED", state, ""

    def verify_only(self, post_id: str, token: dict[str, Any]) -> PublishResult:
        ok, state, detail = self.verify(post_id, token)
        return PublishResult(self.name, ok, post_id, self._url(post_id), state, detail)


ADAPTERS = {
    "youtube": YouTubeAdapter,
    "instagram": InstagramAdapter,
    "facebook": FacebookAdapter,
    "tiktok": TikTokAdapter,
    "linkedin": LinkedInAdapter,
}
