from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .catalog import catalog_path, load_catalog, refresh_queue_pack_status
from .research import load_dossier, source_labels
from .util import normalized, now_iso, read_json, sha256_text, slugify, word_count, write_json_atomic

ALLOWED_SCENES = {
    "bigtext", "person", "brain", "thermometer", "lungs", "eye",
    "bed", "dog", "group", "flow", "warning", "organ",
    # Faida Funda PK facts categories (space, history, tech, animals, mystery, knowledge)
    "planet", "globe", "scroll", "chip", "paw", "question", "book", "atom",
    "clock", "calendar",
}
ALLOWED_CUES = {
    "whoosh", "slide", "pop", "plop", "gulp", "boing", "bubbles", "sizzle",
    "sparkle", "thud", "slam", "tock", "zip", "alarm", "inhale", "heartbeat",
    "ding", "chirp", "chug", "stamp",
}
ALLOWED_TONES = {"warm", "cool", "danger", "night", "calm", "pink"}


def _emphasis_word(word: str) -> str:
    return re.sub(r"[^\w\u0600-\u06FF]", "", word)


def make_captions(text: str, emphasis: str = "", chunk_words: int = 3) -> str:
    """Build the renderer's caption markup: chunks separated by |.

    Exactly one chunk carries a single *highlighted word, matching the style of
    the reviewed P1/P2 packs. This avoids the "every chunk is highlighted" look
    that makes long Urdu captions hard to read.
    """
    clean = normalized(text)
    words = clean.split(" ")
    if not words:
        return ""
    emphasis_clean = _emphasis_word(emphasis).lower()
    groups = [words[start:start + chunk_words] for start in range(0, len(words), chunk_words)]
    target = None
    if emphasis_clean:
        for gi, group in enumerate(groups):
            if any(_emphasis_word(w).lower() == emphasis_clean for w in group):
                target = gi
                break
    if target is None:
        target = max(0, min(len(groups) - 1, len(groups) // 2))
    group = groups[target]
    candidates = [w for w in group if len(_emphasis_word(w)) > 2]
    pick = max(candidates, key=lambda w: len(_emphasis_word(w)), default=group[-1])
    out_chunks: list[str] = []
    marked = False
    for gi, group in enumerate(groups):
        out = []
        for w in group:
            if gi == target and not marked and _emphasis_word(w).lower() == _emphasis_word(pick).lower():
                out.append("*" + w)
                marked = True
            else:
                out.append(w)
        out_chunks.append(" ".join(out))
    return " | ".join(out_chunks)


def normalize_scene(scene: dict[str, Any], index: int, beat: dict[str, Any]) -> dict[str, Any]:
    sc = dict(scene or {})
    t = str(sc.get("type") or "bigtext").lower()
    if t not in ALLOWED_SCENES:
        t = "bigtext"
        sc["text"] = str(beat.get("label") or beat.get("text") or "")[:42]
    sc["type"] = t
    if str(sc.get("cue") or "") not in ALLOWED_CUES:
        sc["cue"] = "pop" if index % 2 == 0 else "tock"
    if str(sc.get("tone") or "") not in ALLOWED_TONES:
        sc["tone"] = "warm"
    sc.setdefault("note", str(beat.get("intent") or f"scene {index + 1}"))
    if t == "bigtext":
        sc.setdefault("text", str(beat.get("label") or "")[:42])
        if not sc.get("text"):
            sc["text"] = f"منظر {index + 1}"
        sc.setdefault("size", 112 if len(str(sc["text"])) > 12 else 132)
    if t == "flow":
        sc.setdefault("a", "پہلا قدم")
        sc.setdefault("b", "دوسرا قدم")
    if t == "warning":
        sc.setdefault("text", "دھیان دیں")
    if t == "organ":
        sc.setdefault("organ", "stomach")
    if t == "group":
        sc.setdefault("n", 2)
    return sc


def compose_pack(topic: dict[str, Any], dossier: dict[str, Any] | None = None) -> dict[str, Any]:
    blueprint = topic.get("blueprint") or {}
    beats = blueprint.get("beats") or []
    visuals = blueprint.get("visuals") or []
    if len(beats) != 18:
        raise ValueError(f"blueprint must contain exactly 18 beats, found {len(beats)}")
    if len(visuals) != 18:
        raise ValueError(f"blueprint must contain exactly 18 visuals, found {len(visuals)}")
    if not topic.get("sources"):
        raise ValueError("topic has no sources")
    if dossier and not dossier.get("source_validation", {}).get("ok", False):
        raise ValueError("research dossier has not passed source validation")

    slug = slugify(str(topic.get("slug") or blueprint.get("slug") or topic.get("topic_key") or ""))
    if not re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", slug):
        raise ValueError(f"invalid slug: {slug!r}")

    lines: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    for i, beat in enumerate(beats):
        text = normalized(str(beat.get("text") or ""))
        if not text:
            raise ValueError(f"beat {i + 1} is empty")
        ref = beat.get("fact_ref")
        line: dict[str, Any] = {
            "text": text,
            "caps": make_captions(text, str(beat.get("emphasis") or "")),
        }
        if isinstance(ref, int):
            line["fact_ref"] = ref
        lines.append(line)
        scenes.append(normalize_scene(visuals[i], i, beat))

    title = str(blueprint.get("title") or topic.get("title_ur") or "").strip()
    if not title:
        raise ValueError("blueprint.title is required")
    voice = str(blueprint.get("edge_voice") or "ur-PK-AsadNeural")
    speed = float(blueprint.get("speed") or 1.12)
    sources = source_labels(topic)
    post = blueprint.get("post") or {}
    pack: dict[str, Any] = {
        "title": title,
        "lang": "ur",
        "rtl": True,
        "voice": str(blueprint.get("voice") or "am_michael"),
        "edge_voice": voice,
        "speed": speed,
        "lead": float(blueprint.get("lead") or 0.3),
        "outro": float(blueprint.get("outro") or 0.6),
        "gap": float(blueprint.get("gap") or 0.18),
        "music": str(blueprint.get("music") or "bed"),
        "music_db": int(blueprint.get("music_db") or -26),
        "topic": {
            "slug": slug,
            "topic_key": str(topic.get("topic_key") or blueprint.get("topic_key") or slug),
            "title_ur": title,
            "keywords": list(topic.get("keywords") or []),
        },
        "sources": sources,
        "post": {
            "caption": list(post.get("caption") or []),
            "hashtags": str(post.get("hashtags") or "#shorts #urdu #سائنس"),
            "pinned": str(post.get("pinned") or ""),
        },
        "lines": lines,
        "scenes": scenes,
        "authoring": {
            "provider": "offline-blueprint-v1",
            "generated_at": now_iso(),
            "engine_version": "1.0.0",
            "blueprint_sha256": sha256_text(str(blueprint)),
            "research_dossier": str(dossier.get("slug")) if dossier else None,
            "review_status": "auto_validated_offline",
        },
    }
    return pack


def persist_pack(workspace: Path, pack: dict[str, Any], validation: dict[str, Any],
                 force: bool = False, write: bool = True) -> dict[str, Any]:
    """Write a validated pack and refresh catalog/queue state.

    The same writer is used by the offline composer and the optional provider
    adapter, so both paths share the existing safety rules.
    """
    out_dir = workspace / "_pipeline" / "packs" / pack["topic"]["slug"]
    script_path = out_dir / "script.json"
    meta_path = out_dir / "pack-meta.json"
    pack_sha = sha256_text(str(pack))
    if script_path.exists() and not force:
        existing = read_json(script_path, {}) or {}
        return {
            "ok": True, "status": "exists", "pack": str(script_path),
            "pack_sha256": sha256_text(str(existing)),
            "note": "existing pack left untouched; use --force only for an unpublished new pack",
        }
    if write:
        write_json_atomic(script_path, pack)
        write_json_atomic(meta_path, {
            "schema": "mfm-pack-meta-v1",
            "slug": pack["topic"]["slug"],
            "generated_at": pack["authoring"]["generated_at"],
            "provider": pack["authoring"]["provider"],
            "model": pack["authoring"].get("model"),
            "blueprint_sha256": pack["authoring"].get("blueprint_sha256"),
            "research_dossier": pack["authoring"].get("research_dossier"),
            "validation": validation,
        })
        catalog = load_catalog(workspace)
        for topic in catalog.get("topics", []):
            if str(topic.get("slug", "")).lower() == pack["topic"]["slug"].lower():
                topic["status"] = "authored"
                topic["authored_at"] = now_iso()
                topic["pack"] = f"_pipeline\\packs\\{pack['topic']['slug']}"
                break
        write_json_atomic(catalog_path(workspace), catalog)
        refresh_queue_pack_status(workspace, pack["topic"]["slug"])
    return {
        "ok": True,
        "status": "authored" if write else "validated",
        "pack": str(script_path),
        "pack_sha256": pack_sha,
    }


def author_topic(workspace: Path, slug: str, force: bool = False, write: bool = True) -> dict[str, Any]:
    catalog = load_catalog(workspace)
    topic = None
    for t in catalog.get("topics", []):
        if str(t.get("slug", "")).lower() == slug.lower():
            topic = t
            break
    if topic is None:
        return {"ok": False, "status": "blocked", "reason": f"topic not in research catalog: {slug}"}
    dossier = load_dossier(workspace, slug)
    if not dossier:
        return {"ok": False, "status": "blocked", "reason": "research dossier missing; run research first"}
    try:
        pack = compose_pack(topic, dossier)
    except ValueError as exc:
        return {"ok": False, "status": "blocked", "reason": str(exc)}

    from .validate import validate_pack
    validation = validate_pack(pack)
    if not validation["ok"]:
        return {"ok": False, "status": "blocked", "reason": "pack validation failed", "validation": validation}

    persisted = persist_pack(workspace, pack, validation, force=force, write=write)
    if persisted["status"] == "exists":
        return {
            "ok": True, "status": "exists", "pack": persisted["pack"],
            "pack_sha256": persisted["pack_sha256"], "validation": validation,
            "note": persisted["note"],
        }
    pack_sha = persisted["pack_sha256"]
    return {
        "ok": True,
        "status": persisted["status"],
        "pack": persisted["pack"],
        "pack_sha256": pack_sha,
        "lines": len(pack["lines"]),
        "scenes": len(pack["scenes"]),
        "words": sum(word_count(line["text"]) for line in pack["lines"]),
        "validation": validation,
    }
