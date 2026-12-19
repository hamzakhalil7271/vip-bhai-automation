from __future__ import annotations

import re
import urllib.request
from html import unescape
from pathlib import Path
from typing import Any

from .catalog import catalog_path, load_catalog, load_used, find_duplicate
from .util import now_iso, read_json, sha256_text, write_json_atomic

REPUTABLE_HOSTS = {
    "mayoclinic.org", "www.mayoclinic.org", "nhs.uk", "www.nhs.uk",
    "clevelandclinic.org", "my.clevelandclinic.org", "health.harvard.edu",
    "www.health.harvard.edu", "nih.gov", "www.nih.gov", "ncbi.nlm.nih.gov",
    "pubmed.ncbi.nlm.nih.gov", "who.int", "www.who.int", "cdc.gov",
    "www.cdc.gov", "aao.org", "www.aao.org", "bmj.com", "www.bmj.com",
    "nature.com", "www.nature.com", "science.org", "www.science.org",
    "omim.org", "www.omim.org", "ichd-3.org", "www.ichd-3.org",
}


def source_records(topic: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, src in enumerate(topic.get("sources", []) or []):
        if isinstance(src, dict):
            rec = dict(src)
        else:
            rec = {"title": str(src)}
        rec.setdefault("id", f"s{i + 1}")
        rec.setdefault("title", rec.get("publisher") or f"source {i + 1}")
        rec.setdefault("facts", [])
        rec.setdefault("url", "")
        out.append(rec)
    return out


def source_labels(topic: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for src in source_records(topic):
        bits = [str(src.get("title") or "").strip()]
        if src.get("publisher"):
            bits.append(str(src["publisher"]).strip())
        if src.get("date"):
            bits.append(str(src["date"]).strip())
        label = ", ".join(b for b in bits if b)
        if src.get("url"):
            label += f" ({src['url']})"
        if label:
            labels.append(label)
    return labels


def validate_sources(topic: dict[str, Any]) -> dict[str, Any]:
    sources = source_records(topic)
    errors: list[str] = []
    warnings: list[str] = []
    if len(sources) < 2:
        errors.append("at least two independent sources are required")
    seen: set[str] = set()
    for i, src in enumerate(sources):
        title = str(src.get("title") or "").strip()
        if len(title) < 8:
            errors.append(f"source {i + 1}: title too short")
        key = title.lower()
        if key in seen:
            errors.append(f"source {i + 1}: duplicate title")
        seen.add(key)
        if not src.get("url"):
            warnings.append(f"source {i + 1}: no URL stored")
        else:
            url = str(src["url"])
            if not re.match(r"^https?://", url, re.I):
                errors.append(f"source {i + 1}: URL must start with http(s)://")
            host = re.sub(r"^https?://", "", url, flags=re.I).split("/")[0].lower()
            if host not in REPUTABLE_HOSTS and not host.endswith(".gov") and not host.endswith(".edu"):
                warnings.append(f"source {i + 1}: host is not on the curated reputable list: {host}")
        if not src.get("facts"):
            warnings.append(f"source {i + 1}: no extracted factual note")
    facts = []
    for src in sources:
        for fact in src.get("facts", []) or []:
            if str(fact).strip():
                facts.append(str(fact).strip())
    if not facts:
        errors.append("no factual notes were stored; refusing to author unsupported claims")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "sources": sources, "fact_count": len(facts)}


def fetch_source_metadata(url: str, timeout: int = 10) -> dict[str, Any]:
    """Fetch only title/status, never copy article text into a script.

    Network is opt-in. A failure is recorded, not treated as a successful fact.
    """
    if not re.match(r"^https?://", url or "", re.I):
        return {"ok": False, "url": url, "error": "invalid URL"}
    host = re.sub(r"^https?://", "", url, flags=re.I).split("/")[0].lower()
    if host not in REPUTABLE_HOSTS and not host.endswith(".gov") and not host.endswith(".edu"):
        return {"ok": False, "url": url, "error": f"host not allowlisted: {host}"}
    req = urllib.request.Request(url, headers={"User-Agent": "MFM-Research/1.0 (offline-first)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(300_000)
            charset = resp.headers.get_content_charset() or "utf-8"
            html = raw.decode(charset, errors="replace")
            m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
            title = unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
            return {"ok": True, "url": url, "status": getattr(resp, "status", None), "title": title, "fetched": now_iso()}
    except Exception as exc:  # network errors are expected in offline mode
        return {"ok": False, "url": url, "error": f"{type(exc).__name__}: {exc}"}


def research_topic(workspace: Path, slug: str, allow_network: bool = False) -> dict[str, Any]:
    catalog = load_catalog(workspace)
    used = load_used(workspace)
    topic = None
    for t in catalog.get("topics", []):
        if str(t.get("slug", "")).lower() == slug.lower():
            topic = t
            break
    if topic is None:
        return {"ok": False, "status": "blocked", "reason": f"topic not in research catalog: {slug}"}
    if str(topic.get("status", "")).lower() == "rejected":
        return {"ok": False, "status": "blocked", "reason": "topic is rejected"}

    dup, score = find_duplicate(topic, used.get("topics", []))
    if dup is not None and score >= 0.60:
        return {"ok": False, "status": "blocked", "reason": f"duplicate of used topic {dup.get('slug')} (score {score:.2f})"}

    sv = validate_sources(topic)
    metadata: list[dict[str, Any]] = []
    if allow_network:
        for src in sv["sources"]:
            if src.get("url"):
                metadata.append(fetch_source_metadata(str(src["url"])))
    dossier = {
        "schema": "mfm-research-v1",
        "slug": slug,
        "researched_at": now_iso(),
        "verification_mode": "network" if allow_network else "offline_curated",
        "sources": sv["sources"],
        "source_validation": {
            "ok": sv["ok"],
            "errors": sv["errors"],
            "warnings": sv["warnings"],
            "fact_count": sv["fact_count"],
        },
        "network_metadata": metadata,
        "source_labels": source_labels(topic),
        "fact_notes": topic.get("fact_notes", []),
        "safety_notes": topic.get("safety_notes", []),
        "blueprint_sha256": sha256_text(str(topic.get("blueprint", {}))),
        "catalog_topic": topic,
    }
    out = workspace / "_state" / "authoring" / "research" / f"{slug}.json"
    write_json_atomic(out, dossier)

    if sv["ok"]:
        topic["status"] = "researched"
        topic["researched_at"] = dossier["researched_at"]
        topic["research_dossier"] = str(out)
        write_json_atomic(catalog_path(workspace), catalog)
    return {
        "ok": sv["ok"],
        "status": "researched" if sv["ok"] else "blocked",
        "dossier": str(out),
        "errors": sv["errors"],
        "warnings": sv["warnings"],
        "fact_count": sv["fact_count"],
        "source_count": len(sv["sources"]),
    }


def load_dossier(workspace: Path, slug: str) -> dict[str, Any]:
    return read_json(workspace / "_state" / "authoring" / "research" / f"{slug}.json", {}) or {}
