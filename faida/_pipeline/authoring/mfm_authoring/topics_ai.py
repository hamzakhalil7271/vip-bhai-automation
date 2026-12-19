from __future__ import annotations

"""Faida Funda PK - automatic facts-topic research with source verification.

Flow (no human step):
  1. pick the least-covered category (9 Faida Funda PK categories)
  2. ask the already-authenticated OpenCode CLI model for candidate topics with
     2-3 specific source URLs and short factual notes per source
  3. VERIFY every source by fetching the page itself:
       * host must be on the reputable allowlist (or .gov/.edu/.int/.ac.uk)
       * HTTP 200 and readable HTML
       * at least one topic keyword appears on the page
       * a fact is kept only if most of its content words / numbers occur on
         that same page ("grounded"); ungrounded facts are dropped
     a topic is accepted only with >= 2 grounded sources on 2 different sites
     (Islamic topics additionally need quran.com or sunnah.com)
  4. reject near-duplicates of anything in the catalog, queue or used ledger
  5. append accepted topics to _state/research-catalog.json (status discovered)
     and write every rejection to _state/topic-research-log.jsonl
  6. optionally author packs for accepted topics with the provider adapter so
     the slot runs only ever pick topics that already have a valid pack

The model never writes files and nothing here publishes anything.
"""

import html as htmlmod
import json
import re
import ssl
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .catalog import find_duplicate, load_catalog, load_queue, load_used, catalog_path
from .provider import (
    DEFAULT_MODEL,
    _run_cli,
    extract_json_object,
    load_provider_config,
    resolve_binary,
)
from .research import REPUTABLE_HOSTS
from .util import append_jsonl, is_urdu_majority, normalized, now_iso, read_json, sha256_text, slugify, write_json_atomic

CONFIG_NAME = "topic-research.json"
DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "ffpk-topic-research-v1",
    "enabled": False,
    "min_ready_topics": 4,
    "batch_accept_target": 3,
    "candidates_per_call": 4,
    "max_calls_per_refill": 3,
    "author_after_accept": True,
    "fetch_timeout_seconds": 20,
    "research_timeout_seconds": 360,
    "grounding_min_ratio": 0.6,
    "duplicate_threshold": 0.5,
    "notes": "Automatic topic research for Faida Funda PK. No key is stored here; the OpenCode CLI owns auth.",
}

CATEGORIES: dict[str, dict[str, Any]] = {
    "amazing": {"en": "Amazing Facts", "hint": "surprising, little-known but well documented facts about the world"},
    "science": {"en": "Science Facts", "hint": "physics, chemistry, earth science and everyday science"},
    "history": {"en": "History Facts", "hint": "verifiable historical events, inventions and places (prefer South Asian and Islamic-world history too)"},
    "technology": {"en": "Technology Facts", "hint": "how everyday technology works, computing and engineering history"},
    "human_body": {"en": "Human Body Facts", "hint": "how the human body works (no medical advice, no cures)"},
    "space": {"en": "Space and Universe", "hint": "planets, stars, missions and astronomy"},
    "animals": {"en": "Animal Facts", "hint": "animal behaviour, adaptations and records"},
    "mystery": {"en": "Mystery Facts", "hint": "real unexplained or long-debated phenomena, clearly separating evidence from theory"},
    "islamic_gk": {"en": "Islamic and General Knowledge", "hint": "Islamic history, Quranic or hadith facts with exact references, and general knowledge; no rulings, no sectarian topics"},
}

CATEGORY_HOSTS: dict[str, set[str]] = {
    "_common": {
        "britannica.com", "nationalgeographic.com", "smithsonianmag.com", "si.edu",
        "nature.com", "science.org", "scientificamerican.com", "newscientist.com",
        "bbc.com", "bbc.co.uk", "nhm.ac.uk", "amnh.org", "royalsociety.org",
        "unesco.org", "who.int", "nih.gov", "ncbi.nlm.nih.gov", "noaa.gov", "usgs.gov",
    },
    "space": {"nasa.gov", "science.nasa.gov", "esa.int", "jpl.nasa.gov", "space.com", "eso.org", "hubblesite.org", "noirlab.edu"},
    "history": {"history.com", "worldhistory.org", "loc.gov", "nationalarchives.gov.uk", "britishmuseum.org", "metmuseum.org"},
    "technology": {"computerhistory.org", "ieee.org", "spectrum.ieee.org", "nist.gov", "explainthatstuff.com"},
    "animals": {"worldwildlife.org", "iucnredlist.org", "nationalzoo.si.edu", "audubon.org", "oceanservice.noaa.gov", "fws.gov"},
    "human_body": {"mayoclinic.org", "nhs.uk", "my.clevelandclinic.org", "clevelandclinic.org", "health.harvard.edu", "medlineplus.gov", "cdc.gov"},
    "islamic_gk": {"quran.com", "sunnah.com", "islamicity.org", "britannica.com", "metmuseum.org", "unesco.org", "whc.unesco.org"},
}
ISLAMIC_PRIMARY = {"quran.com", "sunnah.com"}

STOP = {
    "this", "that", "with", "from", "have", "were", "they", "their", "there", "which", "about",
    "into", "than", "then", "when", "what", "will", "also", "been", "more", "most", "some", "such",
    "only", "over", "each", "other", "these", "those", "because", "while", "where", "after", "before",
    "very", "much", "many", "does", "used", "using", "make", "made", "can", "could", "would", "should",
}

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36")


def config_path(workspace: Path) -> Path:
    return workspace / "_state" / CONFIG_NAME


def load_config(workspace: Path) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    stored = read_json(config_path(workspace), {}) or {}
    if isinstance(stored, dict):
        cfg.update({k: v for k, v in stored.items() if v is not None})
    return cfg


def log_path(workspace: Path) -> Path:
    return workspace / "_state" / "topic-research-log.jsonl"


# ---------------------------------------------------------------------------
# host / page verification
# ---------------------------------------------------------------------------

def host_of(url: str) -> str:
    return re.sub(r"^https?://", "", url or "", flags=re.I).split("/")[0].split(":")[0].lower()


def site_of(host: str) -> str:
    """Registered site used for the 'two different sites' rule."""
    h = host[4:] if host.startswith("www.") else host
    parts = h.split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "ac", "gov", "org", "com"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def host_allowed(host: str, category: str) -> bool:
    h = host[4:] if host.startswith("www.") else host
    allowed = set(REPUTABLE_HOSTS) | CATEGORY_HOSTS["_common"] | CATEGORY_HOSTS.get(category, set())
    allowed = {a[4:] if a.startswith("www.") else a for a in allowed}
    if h in allowed or any(h.endswith("." + a) for a in allowed):
        return True
    return h.endswith(".gov") or h.endswith(".edu") or h.endswith(".int") or h.endswith(".ac.uk") or h.endswith(".gov.pk")


def page_text(raw_html: str) -> str:
    txt = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw_html)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = htmlmod.unescape(txt)
    return re.sub(r"\s+", " ", txt).lower()


def fetch_page(url: str, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            ctype = str(resp.headers.get("Content-Type") or "")
            raw = resp.read(2_500_000)
            charset = resp.headers.get_content_charset() or "utf-8"
            body = raw.decode(charset, errors="replace")
            final = resp.geturl()
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "error": f"HTTP {exc.code}"}
    except Exception as exc:  # network failures are an expected outcome
        return {"ok": False, "status": None, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if status != 200:
        return {"ok": False, "status": status, "error": f"HTTP {status}"}
    if "html" not in ctype.lower() and "<html" not in body[:2000].lower():
        return {"ok": False, "status": status, "error": f"not an HTML page ({ctype})"}
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    title = htmlmod.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    return {"ok": True, "status": status, "final_url": final, "title": title[:200], "text": page_text(body)}


def content_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z][a-z\-']{3,}|\d+(?:[.,]\d+)?", (text or "").lower())
    out = []
    for w in words:
        w = w.strip("-'")
        if not w or w in STOP:
            continue
        out.append(w.replace(",", ""))
    return list(dict.fromkeys(out))


def _token_on_page(tok: str, page: str) -> bool:
    if tok in page:
        return True
    # tolerate simple plural/singular differences
    if tok.endswith("s") and tok[:-1] in page:
        return True
    return (tok + "s") in page


def grounded(fact: str, page: str, min_ratio: float) -> tuple[bool, float]:
    toks = content_tokens(fact)
    if len(toks) < 2:
        return False, 0.0
    hits = sum(1 for t in toks if _token_on_page(t, page))
    nums = [t for t in toks if t[0].isdigit()]
    nums_ok = all(_token_on_page(n, page) for n in nums)
    ratio = hits / len(toks)
    return (ratio >= min_ratio and nums_ok), round(ratio, 2)


def verify_topic(raw: dict[str, Any], category: str, cfg: dict[str, Any],
                 fetch=fetch_page) -> dict[str, Any]:
    timeout = int(cfg.get("fetch_timeout_seconds") or 20)
    min_ratio = float(cfg.get("grounding_min_ratio") or 0.6)
    keywords = [str(k).lower() for k in (raw.get("keywords") or []) if re.search(r"[a-z]", str(k).lower())]
    sources_out: list[dict[str, Any]] = []
    errors: list[str] = []
    for i, src in enumerate(raw.get("sources") or []):
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "").strip()
        rec: dict[str, Any] = {
            "id": f"s{i + 1}", "title": normalized(str(src.get("title") or ""))[:160],
            "publisher": normalized(str(src.get("publisher") or ""))[:120], "url": url,
            "url_kind": "article", "date": "accessed " + datetime.now().strftime("%Y-%m-%d"),
            "facts": [],
        }
        if not re.match(r"^https://", url, re.I):
            errors.append(f"source {i + 1}: URL must be https")
            continue
        host = host_of(url)
        if not host_allowed(host, category):
            errors.append(f"source {i + 1}: host not on the reputable list: {host}")
            continue
        page = fetch(url, timeout)
        if not page.get("ok"):
            errors.append(f"source {i + 1}: {host} fetch failed: {page.get('error')}")
            continue
        text = page.get("text") or ""
        kw_hits = [k for k in keywords if k in text]
        if keywords and not kw_hits:
            errors.append(f"source {i + 1}: {host} page does not mention the topic keywords")
            continue
        kept, dropped = [], []
        for fact in src.get("facts") or []:
            fact = normalized(str(fact))
            if not fact:
                continue
            ok, ratio = grounded(fact, text, min_ratio)
            (kept if ok else dropped).append({"fact": fact, "ratio": ratio})
        if not kept:
            errors.append(f"source {i + 1}: {host} - no fact could be matched on the page")
            continue
        if len(rec["title"]) < 8:
            rec["title"] = (page.get("title") or rec["title"] or host)[:160]
        rec["facts"] = [k["fact"] for k in kept]
        rec["verification"] = {
            "method": "page_fetch_grounding_v1", "checked_at": now_iso(), "host": host,
            "status": page.get("status"), "page_title": page.get("title"),
            "keyword_hits": kw_hits[:8], "grounded": kept, "dropped": dropped,
        }
        sources_out.append(rec)
    sites = {site_of(host_of(s["url"])) for s in sources_out}
    ok = len(sources_out) >= 2 and len(sites) >= 2
    if not ok:
        errors.append(f"need >= 2 verified sources on different sites, have {len(sources_out)} on {len(sites)} site(s)")
    if category == "islamic_gk" and not any(site_of(host_of(s["url"])) in ISLAMIC_PRIMARY for s in sources_out):
        ok = False
        errors.append("Islamic topic needs a verified quran.com or sunnah.com source")
    return {"ok": ok, "sources": sources_out, "errors": errors}


# ---------------------------------------------------------------------------
# candidate generation
# ---------------------------------------------------------------------------

def build_prompt(category: str, n: int, avoid: list[str]) -> str:
    meta = CATEGORIES[category]
    hosts = sorted(CATEGORY_HOSTS["_common"] | CATEGORY_HOSTS.get(category, set()))
    extra = ""
    if category == "islamic_gk":
        extra = ("- Every Islamic topic MUST include one quran.com verse URL (https://quran.com/<surah>/<ayah>) "
                 "or one sunnah.com hadith URL, plus one reference-work source. No rulings, no sectarian topics.\n")
    return f"""You research topics for "Faida Funda PK", an Urdu one-minute facts channel for Pakistani viewers.
Category: {meta['en']} - {meta['hint']}.

Propose {n} NEW, family-friendly topics that people will WANT to watch and share. Each must be a single clear
fact story that fits 60 seconds. Pick facts with a strong "wait, really?!" hook: surprising, counter-intuitive,
about everyday things Pakistani viewers know (food, body, phones, cricket weather, sky, animals they see), or
record-breaking (biggest, fastest, oldest, deadliest). Prefer evergreen curiosity topics that perform well as
Shorts and Reels worldwide over obscure trivia. The hook must still be 100% true and supported by the sources.
Do NOT propose anything similar to: {', '.join(avoid[:60]) or 'none'}.

For every topic give 2 or 3 sources. Each source must be a SPECIFIC article page (not a home page) on a
reputable site, preferably one of: {', '.join(hosts)} (any .gov / .edu also ok). Use https URLs that you
are confident exist (well-known, long-lived pages). Do NOT use any tools and do not write files; answer directly.
For each source give 1-3 short English facts that are stated on that exact page, using the page's own
wording and numbers, so an automated checker can find them on the page.
{extra}- keywords: 3-6 lowercase English words that will appear on the source pages, then 1-2 Urdu words.
- title_ur: a catchy curiosity-hook Urdu title (Urdu script), max 60 characters, e.g. a question or a
  surprising claim; no clickbait that the video does not deliver.
- slug: short English kebab-case.
- safety_notes: 1-2 English notes (what must not be overstated or claimed).

Return ONE JSON object only, no markdown:
{{"topics": [{{"slug": "...", "title_en": "...", "title_ur": "...", "keywords": ["..."], "angle": "one English sentence",
  "sources": [{{"title": "...", "publisher": "...", "url": "https://...", "facts": ["..."]}}],
  "safety_notes": ["..."]}}]}}"""


def pick_categories(workspace: Path, category: str | None = None) -> list[str]:
    if category:
        if category not in CATEGORIES:
            raise ValueError(f"unknown category {category}; choose one of {', '.join(CATEGORIES)}")
        return [category]
    counts = {k: 0 for k in CATEGORIES}
    for t in load_catalog(workspace).get("topics", []):
        counts[str(t.get("category") or "human_body")] = counts.get(str(t.get("category") or "human_body"), 0) + 1
    # recent rejections push a category back so one failing category cannot starve the rest
    recent_fail: dict[str, int] = {}
    lp = log_path(workspace)
    if lp.exists():
        for line in lp.read_text(encoding="utf-8").splitlines()[-200:]:
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event") == "call" and not row.get("accepted"):
                recent_fail[row.get("category", "")] = recent_fail.get(row.get("category", ""), 0) + 1
    return sorted(CATEGORIES, key=lambda k: (counts.get(k, 0) + 0.5 * recent_fail.get(k, 0), k))


GENERIC_SLUG_WORDS = {"why", "how", "what", "the", "and", "facts", "fact", "again", "really", "amazing",
                      "secret", "truth", "about", "does", "real", "story", "explained", "true", "can",
                      "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                      "hundred", "thousand", "million", "billion", "more", "than", "most", "only", "every"}


def _core_words(row: dict[str, Any]) -> set[str]:
    text = " ".join(str(row.get(k) or "") for k in ("slug", "topic_key", "title_en")).replace("-", " ").lower()
    words = {w for w in re.findall(r"[a-z]{3,}", text) if w not in GENERIC_SLUG_WORDS}
    return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words}


def is_duplicate(candidate: dict[str, Any], others: list[dict[str, Any]], threshold: float) -> tuple[bool, str]:
    """Stricter than catalog.find_duplicate: also catches re-worded slugs/titles."""
    dup, score = find_duplicate(candidate, others)
    if dup is not None and score >= threshold:
        return True, f"duplicate of {dup.get('slug')} (score {score:.2f})"
    core = _core_words(candidate)
    title = normalized(str(candidate.get("title_ur") or ""))
    kw = {k for k in candidate.get("keywords") or [] if re.search(r"[a-z]", str(k))}
    for o in others:
        ocore = _core_words(o)
        if core and ocore:
            small, large = sorted((core, ocore), key=len)
            # one shared word only counts when the other topic is also that narrow
            if small <= large and (len(small) >= 2 or len(large) <= 2):
                return True, f"duplicate of {o.get('slug')} (same core subject)"
        if title and title == normalized(str(o.get("title_ur") or "")):
            return True, f"duplicate of {o.get('slug')} (same Urdu title)"
        okw = {str(k).lower() for k in o.get("keywords") or [] if re.search(r"[a-z]", str(k))}
        if kw and okw and len(kw & okw) / max(1, len(kw | okw)) >= 0.6:
            return True, f"duplicate of {o.get('slug')} (same keywords)"
    return False, ""


def _existing_rows(workspace: Path) -> list[dict[str, Any]]:
    rows = list(load_catalog(workspace).get("topics", []))
    rows += list(load_queue(workspace).get("candidates", []))
    rows += list(load_used(workspace).get("topics", []))
    return [r for r in rows if isinstance(r, dict)]


def research_new_topics(workspace: Path, count: int = 3, category: str | None = None,
                        write: bool = True, runner=None, fetch=fetch_page) -> dict[str, Any]:
    cfg = load_config(workspace)
    pcfg = load_provider_config(workspace)
    binary = resolve_binary(pcfg) if runner is None else "fake"
    if not binary:
        return {"ok": False, "reason": "OpenCode CLI binary not found"}
    model = str(pcfg.get("model") or DEFAULT_MODEL)
    timeout = int(cfg.get("research_timeout_seconds") or 360)
    per_call = max(2, int(cfg.get("candidates_per_call") or 4))
    max_calls = max(1, int(cfg.get("max_calls_per_refill") or 3))
    dup_threshold = float(cfg.get("duplicate_threshold") or 0.5)
    work = workspace / "_state" / "authoring" / "topic-research-work"
    work.mkdir(parents=True, exist_ok=True)

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    existing = _existing_rows(workspace)
    for cat in pick_categories(workspace, category)[:max_calls]:
        if len(accepted) >= count:
            break
        avoid = [str(r.get("title_en") or r.get("slug") or "") for r in existing]
        prompt = build_prompt(cat, per_call, avoid)
        if runner is None:
            res = _run_cli(binary, model, prompt, work, timeout, argv_prefix=list(pcfg.get("argv_prefix") or []))
        else:
            res = runner(prompt)
        call = {"category": cat, "ok": bool(res.get("ok")), "latency_seconds": res.get("latency_seconds"),
                "prompt_sha256": sha256_text(prompt), "accepted": 0}
        try:
            obj = extract_json_object(res.get("text") or "")
            topics = obj.get("topics") if isinstance(obj, dict) else None
            if not isinstance(topics, list):
                raise ValueError("response has no topics array")
        except Exception as exc:
            call["error"] = str(exc)[:200]
            calls.append(call)
            if write:
                append_jsonl(log_path(workspace), {"event": "call", "at": now_iso(), **call})
            continue
        for raw in topics:
            if len(accepted) >= count or not isinstance(raw, dict):
                continue
            slug = slugify(str(raw.get("slug") or raw.get("title_en") or ""))[:60].strip("-")
            title_ur = normalized(str(raw.get("title_ur") or ""))
            row_err: list[str] = []
            if not slug:
                row_err.append("missing slug")
            if not title_ur or not is_urdu_majority(title_ur):
                row_err.append("title_ur is not Urdu")
            kws = [normalized(str(k)).lower() for k in (raw.get("keywords") or []) if normalized(str(k))]
            candidate = {"slug": slug, "topic_key": slug, "title_ur": title_ur, "title_en": raw.get("title_en"),
                         "keywords": kws, "angle": normalized(str(raw.get("angle") or ""))}
            if not row_err:
                is_dup, why = is_duplicate(candidate, existing + accepted, dup_threshold)
                if is_dup:
                    row_err.append(why)
            if not row_err:
                ver = verify_topic(raw, cat, cfg, fetch=fetch)
                if not ver["ok"]:
                    row_err.extend(ver["errors"])
            if row_err:
                rejected.append({"slug": slug, "category": cat, "errors": row_err[:8]})
                if write:
                    append_jsonl(log_path(workspace), {"event": "rejected", "at": now_iso(), "slug": slug,
                                                       "category": cat, "errors": row_err[:8]})
                continue
            facts = [f for s in ver["sources"] for f in s["facts"]]
            # The slot selector treats ANY shared keyword with a used topic as
            # "already used", so keep only keywords that are unique to this topic.
            taken = {str(k).lower() for r in existing for k in (r.get("keywords") or [])}
            unique_kw = [k for k in candidate["keywords"] if k.lower() not in taken]
            if len(unique_kw) < 2:
                rejected.append({"slug": slug, "category": cat, "errors": ["keywords overlap used topics (likely duplicate)"]})
                continue
            candidate["keywords"] = unique_kw
            topic = {
                **candidate,
                "verify_keywords": kws,
                "category": cat,
                "status": "discovered",
                "sources": ver["sources"],
                "fact_notes": facts[:8],
                "safety_notes": [normalized(str(x)) for x in (raw.get("safety_notes") or []) if normalized(str(x))][:3]
                or ["Do not overstate the facts; say clearly what is uncertain."],
                "auto_research": {"by": "topics_ai", "model": model, "at": now_iso(),
                                  "prompt_sha256": call["prompt_sha256"], "verification": "page_fetch_grounding_v1"},
            }
            accepted.append(topic)
            call["accepted"] += 1
        calls.append(call)
        if write:
            append_jsonl(log_path(workspace), {"event": "call", "at": now_iso(), **call})

    if write and accepted:
        catalog = load_catalog(workspace)
        catalog["topics"] = list(catalog.get("topics", [])) + accepted
        catalog["updated"] = now_iso()
        write_json_atomic(catalog_path(workspace), catalog)
        for t in accepted:
            append_jsonl(log_path(workspace), {"event": "accepted", "at": now_iso(), "slug": t["slug"],
                                               "category": t["category"], "sources": [s["url"] for s in t["sources"]]})
    return {
        "ok": True,
        "accepted": [{"slug": t["slug"], "category": t["category"], "title_ur": t["title_ur"],
                      "sources": [s["url"] for s in t["sources"]]} for t in accepted],
        "rejected": rejected,
        "calls": calls,
        "written": bool(write and accepted),
    }


def ready_count(workspace: Path) -> int:
    from .validate import validate_pack_file
    used = {str(t.get("slug", "")).lower() for t in load_used(workspace).get("topics", [])}
    n = 0
    for c in load_queue(workspace).get("candidates", []):
        s = str(c.get("slug", "")).lower()
        if str(c.get("status", "")).lower() in {"built", "published", "used", "rejected", "skipped"} or s in used:
            continue
        pack = workspace / "_pipeline" / "packs" / s / "script.json"
        if pack.exists() and validate_pack_file(pack).get("ok"):
            n += 1
    return n


def maybe_refill(workspace: Path) -> dict[str, Any]:
    cfg = load_config(workspace)
    if not cfg.get("enabled"):
        return {"ok": True, "skipped": "topic research disabled (_state/topic-research.json enabled=false)"}
    ready = ready_count(workspace)
    need = int(cfg.get("min_ready_topics") or 4)
    out: dict[str, Any] = {"ok": True, "ready_before": ready, "min_ready": need}
    if ready >= need:
        out["skipped"] = "enough ready packs"
    else:
        out.update(research_new_topics(workspace, count=int(cfg.get("batch_accept_target") or 3)))
    if cfg.get("author_after_accept", True):
        out["authored"] = author_pending(workspace, limit=max(0, need - ready) or 1)
    out["ready_after"] = ready_count(workspace)
    return out


def author_pending(workspace: Path, limit: int = 2) -> list[dict[str, Any]]:
    """Write packs for verified, auto-researched topics that have none yet."""
    from .catalog import discover
    from .provider import author_with_provider
    from .research import load_dossier, research_topic
    pcfg = load_provider_config(workspace)
    if not pcfg.get("enabled"):
        return [{"ok": False, "reason": "provider adapter disabled"}]
    discover(workspace)
    used = {str(t.get("slug", "")).lower() for t in load_used(workspace).get("topics", [])}
    results: list[dict[str, Any]] = []
    for t in load_catalog(workspace).get("topics", []):
        if len(results) >= limit:
            break
        slug = str(t.get("slug", ""))
        if not t.get("auto_research") or slug.lower() in used:
            continue
        if (workspace / "_pipeline" / "packs" / slug / "script.json").exists():
            continue
        if not load_dossier(workspace, slug):
            rr = research_topic(workspace, slug, allow_network=False)
            if not rr.get("ok"):
                results.append({"slug": slug, "ok": False, "stage": "research", "errors": rr.get("errors")})
                continue
        res = author_with_provider(workspace, slug)
        results.append({"slug": slug, "ok": bool(res.get("ok")), "status": res.get("status"),
                        "reason": res.get("reason"), "elapsed_seconds": res.get("elapsed_seconds")})
    if any(r.get("ok") for r in results):
        from .catalog import refresh_queue_pack_status
        refresh_queue_pack_status(workspace)
    return results
