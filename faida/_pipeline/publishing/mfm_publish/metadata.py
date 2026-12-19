from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .util import read_json, safe_int

PLATFORM_LIMITS: dict[str, dict[str, int]] = {
    "youtube": {"title": 100, "description": 5000, "hashtags": 12, "caption": 5000},
    "instagram": {"title": 100, "description": 2200, "hashtags": 5, "caption": 2200},
    "facebook": {"title": 255, "description": 5000, "hashtags": 6, "caption": 5000},
    "tiktok": {"title": 2200, "description": 2200, "hashtags": 20, "caption": 2200},
    "linkedin": {"title": 200, "description": 3000, "hashtags": 5, "caption": 3000},
}


def _instagram_upload_mode(workspace: Path) -> str:
    cfg = read_json(Path(workspace) / "_state" / "publishing.json", {}) or {}
    plat = ((cfg.get("platforms") or {}).get("instagram") or {})
    return str(plat.get("upload_mode") or "auto").lower()

HASHTAG_RE = re.compile(r"#[\w\u0600-\u06FF_]+", re.UNICODE)


def _clean(text: Any) -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[ \t]+", " ", value).strip()


def _hashtags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = [str(x) for x in raw]
    else:
        items = HASHTAG_RE.findall(str(raw or ""))
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        tag = item.strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = "#" + tag
        tag = re.sub(r"\s+", "_", tag)
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
    return out


def _join_caption(pack: dict[str, Any], slug: str) -> str:
    post = pack.get("post") or {}
    parts = [_clean(p) for p in (post.get("caption") or []) if _clean(p)]
    if parts:
        return "\n\n".join(parts)
    return _clean(pack.get("title") or slug)


def _viral_caption(pack: dict[str, Any], slug: str, brand: dict[str, Any]) -> str:
    """Hook line, the facts, a comment question, then like/share/follow.

    Every piece comes from the pack or brand.json, so nothing is invented here.
    Turned off with brand.json "viral_caption": false.
    """
    body = _join_caption(pack, slug)
    if brand.get("viral_caption") is False:
        return body
    post = pack.get("post") or {}
    title = _clean(pack.get("title") or "")
    emojis = [str(e) for e in (brand.get("hook_emojis") or []) if str(e).strip()] or ["🤯"]
    pick = sum(ord(c) for c in slug) % len(emojis)
    lines: list[str] = []
    if title and title not in body:
        lines.append(f"{emojis[pick]} {title}")
    lines.append(body)
    question = _clean(post.get("pinned") or "")
    if question:
        lines.append(f"💬 {question} 👇")
    cta = _clean(brand.get("caption_cta_ur") or "")
    if cta:
        lines.append(cta)
    return "\n\n".join(x for x in lines if x)


def _ordered_tags(pack_tags: list[str], brand: dict[str, Any], platform: str) -> list[str]:
    """Topic tags first (what the video is about), then the brand tag, then broad
    discovery tags. YouTube shows the first three above the title."""
    topic = [t for t in pack_tags if t.lower() not in {"#shorts", "#reels", "#shortvideo"}]
    brand_tags = _hashtags(brand.get("hashtags") or [])
    viral = _hashtags(brand.get("viral_hashtags") or [])
    head = topic[:2]
    if platform == "youtube":
        head = ["#Shorts"] + head
    ordered = head + brand_tags[:1] + viral + topic[2:] + brand_tags[1:]
    return _hashtags(ordered)


def load_brand(workspace: Path) -> dict[str, Any]:
    """Public-facing brand (Faida Funda PK). Missing file means no branding."""
    data = read_json(Path(workspace) / "_state" / "brand.json", {}) or {}
    return data if isinstance(data, dict) else {}


def _branded_title(title: str, brand: dict[str, Any], limit: int) -> str:
    suffix = str(brand.get("title_suffix") or "")
    if suffix and brand.get("add_title_suffix_when_fits", True) and suffix.strip() not in title:
        if len(title) + len(suffix) <= limit:
            return title + suffix
    return title


def build_platform_payloads(workspace: Path, marker: dict[str, Any], slug: str,
                            cfg: dict[str, Any] | None = None,
                            public_video_url: str = "") -> dict[str, dict[str, Any]]:
    """Render one payload per platform from the authored pack.

    Titles and descriptions are truncated to the documented platform limits and
    hashtags are de-duplicated.  Nothing here performs a network call.
    Brand text (Faida Funda PK) comes from _state/brand.json.
    """
    cfg = cfg or {}
    brand = load_brand(workspace)
    pack = read_json(Path(workspace) / "_pipeline" / "packs" / slug / "script.json", {}) or {}
    post = pack.get("post") or {}
    title = _clean(pack.get("title") or slug)
    caption = _viral_caption(pack, slug, brand)
    footer = _clean(brand.get("description_footer") or "")
    if footer and footer not in caption:
        caption = f"{caption}\n\n{footer}".strip()
    brand_tags = _hashtags(brand.get("hashtags") or [])
    tags = _hashtags(brand_tags + _hashtags(post.get("hashtags") or "#shorts #urdu"))
    if not any(t.lower() in {"#shorts", "#shortvideo", "#reels"} for t in tags):
        tags.append("#Shorts")
    video = marker.get("video") or {}
    video_path = str(video.get("path") or "")
    cover = ""
    out_dir = str(marker.get("output_dir") or "")
    if out_dir:
        for candidate in (f"{slug}-cover.jpg", f"{slug}-cover.png"):
            if (Path(out_dir) / candidate).exists():
                cover = str(Path(out_dir) / candidate)
                break
        if not cover:
            for f in sorted(Path(out_dir).glob("*-cover.*")):
                cover = str(f)
                break

    base = {
        "slug": slug,
        "title": title,
        "caption": caption,
        "hashtags": " ".join(tags),
        "tags": [t.lstrip("#") for t in tags],
        "video_path": video_path,
        "cover_path": cover,
        "sha256": str(video.get("sha256") or ""),
        "duration": video.get("duration"),
        "public_video_url": public_video_url,
        "brand": str(brand.get("name") or ""),
    }

    out: dict[str, dict[str, Any]] = {}
    for platform, limits in PLATFORM_LIMITS.items():
        max_tags = limits["hashtags"]
        plat_tags = (_ordered_tags(_hashtags(post.get("hashtags") or ""), brand, platform)
                     if brand.get("viral_hashtags") else tags)[:max_tags]
        if platform == "youtube":
            hashtag_block = " ".join(t for t in plat_tags if t.lower() in {"#shorts"} or True)[:500]
        else:
            hashtag_block = " ".join(plat_tags)
        description = f"{caption}\n\n{hashtag_block}".strip()
        payload = dict(base)
        payload.update({
            "platform": platform,
            "title": _branded_title(title, brand, limits["title"])[: limits["title"]].strip(),
            "description": description[: limits["description"]].strip(),
            "caption": caption[: limits["caption"]].strip(),
            "hashtags": hashtag_block,
            "tags": [t.lstrip("#") for t in plat_tags],
        })
        if platform == "instagram":
            # Instagram posts payload["caption"]: give it the hashtags too, or the Reel goes out without any
            payload["caption"] = description[: limits["caption"]].strip()
            mode = _instagram_upload_mode(workspace)
            payload["upload_mode"] = ("resumable" if mode == "resumable" or
                                      (mode == "auto" and not public_video_url) else "url")
        out[platform] = payload
    return out


def validate_payload(platform: str, payload: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    limits = PLATFORM_LIMITS.get(platform, PLATFORM_LIMITS["youtube"])
    if not payload.get("title"):
        issues.append("title is empty")
    if len(str(payload.get("title") or "")) > limits["title"]:
        issues.append(f"title exceeds {limits['title']} characters")
    if len(str(payload.get("description") or "")) > limits["description"]:
        issues.append(f"description exceeds {limits['description']} characters")
    if "<" in str(payload.get("title") or "") or ">" in str(payload.get("title") or ""):
        issues.append("title contains angle brackets (YouTube rejects them)")
    if (platform == "instagram" and payload.get("upload_mode") != "resumable"
            and not str(payload.get("public_video_url") or "").startswith("https://")):
        issues.append("instagram requires a public HTTPS video URL (or upload_mode resumable)")
    return issues


def summary(payloads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        p: {
            "title_chars": len(str(v.get("title") or "")),
            "description_chars": len(str(v.get("description") or "")),
            "hashtags": len(v.get("tags") or []),
            "issues": validate_payload(p, v),
        }
        for p, v in payloads.items()
    }
