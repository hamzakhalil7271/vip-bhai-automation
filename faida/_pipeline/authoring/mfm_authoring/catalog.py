from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .util import now_iso, normalized, read_json, sha256_text, slugify, write_json_atomic


def catalog_path(workspace: Path) -> Path:
    return workspace / "_state" / "research-catalog.json"


def queue_path(workspace: Path) -> Path:
    return workspace / "_state" / "topics-queue.json"


def used_path(workspace: Path) -> Path:
    return workspace / "_state" / "topics-used.json"


def load_catalog(workspace: Path) -> dict[str, Any]:
    data = read_json(catalog_path(workspace), {})
    if not isinstance(data, dict):
        raise ValueError("research-catalog.json must contain an object")
    data.setdefault("version", 1)
    data.setdefault("topics", [])
    return data


def load_queue(workspace: Path) -> dict[str, Any]:
    data = read_json(queue_path(workspace), {})
    if not isinstance(data, dict):
        raise ValueError("topics-queue.json must contain an object")
    data.setdefault("version", 1)
    data.setdefault("candidates", [])
    return data


def load_used(workspace: Path) -> dict[str, Any]:
    data = read_json(used_path(workspace), {})
    if not isinstance(data, dict):
        raise ValueError("topics-used.json must contain an object")
    data.setdefault("topics", [])
    return data


def topic_words(topic: dict[str, Any]) -> set[str]:
    parts: list[str] = []
    for key in ("slug", "topic_key", "title_ur", "title", "angle"):
        val = topic.get(key)
        if val:
            parts.append(str(val))
    for val in topic.get("keywords", []) or []:
        parts.append(str(val))
    text = " ".join(parts).lower()
    words = set(re.findall(r"[a-z0-9\u0600-\u06FF]+", text))
    # very short/common words do not identify a topic
    return {w for w in words if len(w) > 2}


def overlap_score(a: dict[str, Any], b: dict[str, Any]) -> float:
    aw, bw = topic_words(a), topic_words(b)
    if not aw or not bw:
        return 0.0
    return len(aw & bw) / max(1, len(aw | bw))


def find_duplicate(topic: dict[str, Any], others: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, float]:
    slug = normalized(str(topic.get("slug", ""))).lower()
    key = normalized(str(topic.get("topic_key", ""))).lower()
    best: tuple[dict[str, Any] | None, float] = (None, 0.0)
    for other in others:
        if normalized(str(other.get("slug", ""))).lower() == slug:
            return other, 1.0
        if key and normalized(str(other.get("topic_key", ""))).lower() == key:
            return other, 1.0
        score = overlap_score(topic, other)
        if score > best[1]:
            best = (other, score)
    return best


def queue_entry(topic: dict[str, Any], workspace: Path | None = None) -> dict[str, Any]:
    slug = slugify(str(topic.get("slug") or topic.get("topic_key") or "topic"))
    pack = topic.get("pack")
    if not pack and workspace is not None:
        candidate = workspace / "_pipeline" / "packs" / slug / "script.json"
        if candidate.exists():
            pack = f"_pipeline\\packs\\{slug}"
    status = str(topic.get("status") or "discovered")
    if pack and status in {"needs_pack", "discovered", "researched", "authored"}:
        status = "ready"
    return {
        "slug": slug,
        "topic_key": str(topic.get("topic_key") or slug),
        "title_ur": str(topic.get("title_ur") or topic.get("title") or slug),
        "keywords": list(topic.get("keywords") or []),
        "angle": str(topic.get("angle") or ""),
        "sources": list(topic.get("source_labels") or topic.get("sources") or []),
        "pack": pack,
        "status": status,
        "category": str(topic.get("category") or "human_body"),
    }


def discover(workspace: Path) -> dict[str, Any]:
    """Add catalog topics that are not already queued or used.

    This is intentionally offline and deterministic. A live feed/LLM provider
    can produce the same catalog schema later; discovery never invents facts.

    Every newly discovered topic must satisfy the two-independent-source rule.
    A topic that fails validation is quarantined (recorded, never queued) so a
    bad research row can never reach the script stage.
    """
    from .research import validate_sources  # local import avoids a cycle

    catalog = load_catalog(workspace)
    queue = load_queue(workspace)
    used = load_used(workspace)
    existing = list(queue.get("candidates", []))
    used_topics = list(used.get("topics", []))
    added: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    quarantined: list[dict[str, Any]] = []

    for topic in catalog.get("topics", []):
        if not isinstance(topic, dict):
            continue
        if str(topic.get("status", "")).lower() == "rejected":
            continue
        candidate = queue_entry(topic, workspace)
        # Only structured research rows (dict sources) carry evidence to audit.
        structured = bool(topic.get("sources")) and all(
            isinstance(s, dict) for s in topic.get("sources") or [])
        if structured:
            verdict = validate_sources(topic)
            if not verdict["ok"]:
                quarantined.append({
                    "slug": candidate["slug"],
                    "at": now_iso(),
                    "errors": verdict["errors"],
                    "source_count": len(verdict["sources"]),
                    "reason": "fewer than two independent, factual sources",
                })
                continue
            candidate["sources_verified"] = True
            candidate["source_count"] = len(verdict["sources"])
            candidate["fact_count"] = verdict["fact_count"]
        dup, score = find_duplicate(candidate, existing + used_topics)
        if dup is not None:
            if score >= 0.60:
                skipped.append({"slug": candidate["slug"], "reason": f"duplicate of {dup.get('slug')} (score {score:.2f})"})
                continue
        if any(str(c.get("slug", "")).lower() == candidate["slug"].lower() for c in existing):
            skipped.append({"slug": candidate["slug"], "reason": "already queued"})
            continue
        existing.append(candidate)
        added.append(candidate)

    # A pack copied into place without a queue row is still discoverable.
    packs = workspace / "_pipeline" / "packs"
    if packs.exists():
        for d in sorted(packs.iterdir()):
            if not d.is_dir() or not (d / "script.json").exists():
                continue
            if any(str(c.get("slug", "")).lower() == d.name.lower() for c in existing):
                continue
            cand = {
                "slug": d.name,
                "topic_key": d.name,
                "title_ur": d.name,
                "keywords": [d.name],
                "angle": "pack present on disk",
                "sources": [],
                "pack": f"_pipeline\\packs\\{d.name}",
                "status": "ready",
            }
            existing.append(cand)
            added.append(cand)

    if quarantined:
        qpath = workspace / "_state" / "discovery-quarantine.json"
        ledger = read_json(qpath, {}) or {}
        rows = {str(r.get("slug")): r for r in ledger.get("quarantined", []) if isinstance(r, dict)}
        for row in quarantined:
            rows[row["slug"]] = row
        ledger.update({"schema": "mfm-discovery-quarantine-v1", "updated": now_iso(),
                       "quarantined": list(rows.values())})
        write_json_atomic(qpath, ledger)

    if added:
        queue["candidates"] = existing
        queue["updated"] = now_iso()
        write_json_atomic(queue_path(workspace), queue)
    return {
        "ok": True,
        "added": added,
        "skipped": skipped,
        "quarantined": quarantined,
        "quarantine_count": len(quarantined),
        "queue_count": len(existing),
        "catalog_count": len(catalog.get("topics", [])),
        "queue_sha256": sha256_text(str(existing)),
    }


def refresh_queue_pack_status(workspace: Path, slug: str | None = None) -> dict[str, Any]:
    """Mark queued topics as ready when a valid pack exists; never delete rows."""
    queue = load_queue(workspace)
    changed: list[str] = []
    for cand in queue.get("candidates", []):
        if slug and str(cand.get("slug", "")).lower() != slug.lower():
            continue
        s = str(cand.get("slug", ""))
        pack = workspace / "_pipeline" / "packs" / s / "script.json"
        if pack.exists():
            if cand.get("pack") != f"_pipeline\\packs\\{s}" or cand.get("status") in {"needs_pack", "discovered", "researched", "authored"}:
                cand["pack"] = f"_pipeline\\packs\\{s}"
                cand["status"] = "ready"
                changed.append(s)
    if changed:
        queue["updated"] = now_iso()
        write_json_atomic(queue_path(workspace), queue)
    return {"ok": True, "changed": changed}
