from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .util import is_urdu_majority, normalized, read_json, sha256_text, word_count
from .compose import ALLOWED_CUES, ALLOWED_SCENES, ALLOWED_TONES

REQUIRED_PACK_KEYS = ["title", "lang", "rtl", "edge_voice", "speed", "lines", "scenes", "sources", "topic", "post"]


def _add(checks: list[dict[str, Any]], name: str, ok: bool, detail: str = "", required: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "required": required, "detail": detail})


def validate_pack(pack: dict[str, Any], expected_lines: int = 18) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(pack, dict):
        return {"ok": False, "checks": [], "errors": ["pack is not an object"], "warnings": []}

    for key in REQUIRED_PACK_KEYS:
        _add(checks, f"has_{key}", key in pack, key)

    lines = pack.get("lines") or []
    scenes = pack.get("scenes") or []
    sources = pack.get("sources") or []
    topic = pack.get("topic") or {}
    title = normalized(str(pack.get("title") or ""))
    _add(checks, "line_count_18", len(lines) == expected_lines, f"lines={len(lines)}")
    _add(checks, "scene_count_18", len(scenes) == expected_lines, f"scenes={len(scenes)}")
    _add(checks, "line_scene_match", len(lines) == len(scenes), f"{len(lines)}/{len(scenes)}")
    _add(checks, "rtl", pack.get("rtl") is True, f"rtl={pack.get('rtl')}")
    _add(checks, "lang_ur", str(pack.get("lang", "")).lower() == "ur", str(pack.get("lang")))
    voice = str(pack.get("edge_voice") or "")
    _add(checks, "urdu_voice", voice.startswith("ur-PK-"), voice)
    try:
        speed = float(pack.get("speed") or 0)
    except (TypeError, ValueError):
        speed = 0
    # Legacy P1/P2 packs used 0.88 and let build.ps1 auto-tune the final rate.
    # Generated packs must stay inside the reviewed creative range.
    generated = bool(pack.get("authoring"))
    min_speed = 0.90 if generated else 0.70
    _add(checks, "speed_range", min_speed <= speed <= 1.30, f"speed={speed} min={min_speed}")
    _add(checks, "title_length", 5 <= len(title) <= 90, f"chars={len(title)}")
    _add(checks, "title_urdu", is_urdu_majority(title), title[:40])

    total_words = 0
    line_texts: list[str] = []
    for i, line in enumerate(lines):
        text = normalized(str((line or {}).get("text") or ""))
        caps = str((line or {}).get("caps") or "")
        total_words += word_count(text)
        line_texts.append(text)
        if not (4 <= word_count(text) <= 24):
            errors.append(f"line {i + 1}: expected 4-24 words, got {word_count(text)}")
        if not is_urdu_majority(text):
            errors.append(f"line {i + 1}: not predominantly Urdu")
        if not caps:
            errors.append(f"line {i + 1}: missing caption markup")
        if "|" not in caps and word_count(text) > 4:
            warnings.append(f"line {i + 1}: caption has no chunk separator")
        if "*" not in caps:
            warnings.append(f"line {i + 1}: caption has no emphasis word")
        if "?" in text and "؟" not in text:
            warnings.append(f"line {i + 1}: uses ASCII question mark in Urdu")
    _add(checks, "spoken_words_120_230", 120 <= total_words <= 230, f"words={total_words} (target 150-170)")
    if 150 <= total_words <= 170:
        warnings.append("word count is inside the preferred 150-170 range")
    _add(checks, "all_lines_urdu", all(is_urdu_majority(t) for t in line_texts), "each line checked")
    _add(checks, "lines_unique", len({t.lower() for t in line_texts}) == len(line_texts), "duplicate line text")

    scene_types: list[str] = []
    for i, scene in enumerate(scenes):
        sc = scene or {}
        t = str(sc.get("type") or "")
        scene_types.append(t)
        if t not in ALLOWED_SCENES:
            errors.append(f"scene {i + 1}: unsupported type {t!r}")
        if str(sc.get("cue") or "pop") not in ALLOWED_CUES:
            errors.append(f"scene {i + 1}: unsupported cue {sc.get('cue')!r}")
        if str(sc.get("tone") or "warm") not in ALLOWED_TONES:
            errors.append(f"scene {i + 1}: unsupported tone {sc.get('tone')!r}")
        if t == "bigtext" and not str(sc.get("text") or "").strip():
            errors.append(f"scene {i + 1}: bigtext has no text")
        if t == "flow" and (not str(sc.get("a") or "").strip() or not str(sc.get("b") or "").strip()):
            errors.append(f"scene {i + 1}: flow needs a and b")
        if t == "warning" and not str(sc.get("text") or "").strip():
            errors.append(f"scene {i + 1}: warning has no text")
        if t == "organ" and str(sc.get("organ") or "") not in {"heart", "stomach"}:
            errors.append(f"scene {i + 1}: organ must be heart or stomach")
        if not str(sc.get("note") or "").strip():
            warnings.append(f"scene {i + 1}: missing shot note")
    _add(checks, "scene_types_valid", all(t in ALLOWED_SCENES for t in scene_types), ", ".join(scene_types))
    _add(checks, "scene_type_variety", len(set(scene_types)) >= 5, f"distinct={len(set(scene_types))}")
    if len(set(scene_types)) < 7:
        warnings.append("storyboard uses fewer than 7 distinct visual forms")

    _add(checks, "source_count_2plus", len(sources) >= 2, f"sources={len(sources)}")
    _add(checks, "topic_slug", bool(re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", str(topic.get("slug") or ""))), str(topic.get("slug")))
    _add(checks, "topic_key", bool(str(topic.get("topic_key") or "").strip()), str(topic.get("topic_key")))
    _add(checks, "hashtags", bool(str((pack.get("post") or {}).get("hashtags") or "").strip()), "post.hashtags")
    _add(checks, "caption_text", len((pack.get("post") or {}).get("caption") or []) >= 1, "post.caption")

    if pack.get("authoring"):
        auth = pack["authoring"]
        _add(checks, "authoring_provider", bool(str(auth.get("provider") or "").strip()), str(auth.get("provider")))
        fact_refs = [line.get("fact_ref") for line in lines if isinstance((line or {}).get("fact_ref"), int)]
        _add(checks, "generated_fact_refs_6plus", len(fact_refs) >= 6, f"fact_refs={len(fact_refs)}")
        if len(sources) and fact_refs:
            bad_refs = [r for r in fact_refs if r < 0 or r >= len(sources)]
            _add(checks, "fact_refs_in_range", not bad_refs, f"bad={bad_refs}")

    failed = [c for c in checks if c["required"] and not c["ok"]]
    errors.extend([f"{c['name']}: {c['detail']}" for c in failed])
    # de-duplicate while keeping order
    errors = list(dict.fromkeys(errors))
    warnings = list(dict.fromkeys(warnings))
    return {
        "ok": not errors,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "lines": len(lines), "scenes": len(scenes), "sources": len(sources),
            "words": total_words, "distinct_scene_types": len(set(scene_types)),
            "title": title,
        },
        "sha256": sha256_text(str(pack)),
    }


def validate_pack_file(path: Path, expected_lines: int = 18) -> dict[str, Any]:
    try:
        pack = read_json(path, None)
    except ValueError as exc:
        return {"ok": False, "checks": [], "errors": [str(exc)], "warnings": []}
    if pack is None:
        return {"ok": False, "checks": [], "errors": [f"missing pack: {path}"], "warnings": []}
    result = validate_pack(pack, expected_lines)
    result["path"] = str(path)
    return result
