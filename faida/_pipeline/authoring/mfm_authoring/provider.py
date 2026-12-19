from __future__ import annotations

"""Optional AI-provider adapter for the authoring engine.

The offline blueprint composer remains the default. This module can ask an
already-authenticated OpenCode CLI model to turn a verified research dossier
into the 18-beat Urdu script + 18-scene storyboard. It is deliberately strict:

  * disabled unless _state/authoring-provider.json says enabled = true
  * refuses a dossier that has fewer than two verified sources
  * retries a bounded number of times with a hard per-attempt deadline
  * quarantines every invalid response instead of writing a bad pack
  * never writes the pack when called with write=False
  * never prints or stores credentials; the CLI owns authentication
"""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .compose import ALLOWED_CUES, ALLOWED_SCENES, ALLOWED_TONES, compose_pack, persist_pack
from .research import load_dossier, source_labels
from .util import (
    is_urdu_majority,
    normalized,
    now_iso,
    read_json,
    sha256_text,
    slugify,
    word_count,
    write_json_atomic,
)

PROVIDER_CONFIG_NAME = "authoring-provider.json"
DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "mfm-authoring-provider-v1",
    "enabled": False,
    "mode": "opencode-cli",
    "model": DEFAULT_MODEL,
    "binary": "",
    "argv_prefix": [],
    "max_attempts": 3,
    "attempt_timeout_seconds": 240,
    "base_backoff_seconds": 2,
    "require_two_sources": True,
    "edge_voice": "ur-PK-AsadNeural",
    "speed": 1.12,
    "quarantine_dir": "_state/authoring/quarantine",
    "work_dir": "_state/authoring/provider-work",
    "last_run": None,
    "notes": (
        "Uses an already-authenticated OpenCode CLI. No key is stored here. "
        "Keep enabled=false until a dry provider test has passed."
    ),
}


def config_path(workspace: Path) -> Path:
    return workspace / "_state" / PROVIDER_CONFIG_NAME


def load_provider_config(workspace: Path) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    stored = read_json(config_path(workspace), {}) or {}
    if isinstance(stored, dict):
        cfg.update({k: v for k, v in stored.items() if v is not None})
    # Environment override is for isolated rehearsals only.
    env_bin = os.environ.get("MFM_OPENCODE_CLI")
    if env_bin:
        cfg["binary"] = env_bin
    return cfg


def resolve_binary(cfg: dict[str, Any]) -> str | None:
    configured = str(cfg.get("binary") or "").strip()
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("opencode") or shutil.which("opencode-cli")
    if found:
        return found
    appdata = os.environ.get("APPDATA") or ""
    if appdata:
        base = Path(appdata) / "ai.opencode.desktop" / "cli"
        if base.exists():
            candidates = sorted(base.glob("*/opencode-cli.exe"))
            if candidates:
                return str(candidates[-1])
    return None


def _cli_version(binary: str, timeout: int = 30) -> str:
    try:
        proc = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
        return (proc.stdout or proc.stderr or "").strip().splitlines()[0] if (proc.stdout or proc.stderr) else ""
    except Exception:
        return ""


def _auth_stored(binary: str, timeout: int = 45) -> bool:
    try:
        proc = subprocess.run(
            [binary, "auth", "list"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
        return proc.returncode == 0 and "stored" in (proc.stdout or "").lower()
    except Exception:
        return False


def provider_status(workspace: Path, check_auth: bool = True) -> dict[str, Any]:
    cfg = load_provider_config(workspace)
    binary = resolve_binary(cfg)
    out: dict[str, Any] = {
        "ok": True,
        "enabled": bool(cfg.get("enabled")),
        "mode": cfg.get("mode"),
        "model": cfg.get("model"),
        "config": str(config_path(workspace)),
        "binary": binary,
        "binary_present": bool(binary),
        "binary_version": _cli_version(binary) if binary else "",
        # the free opencode/* models need no login; the cloud runner sets MFM_OPENCODE_SKIP_AUTH=1
        "auth_stored": _auth_stored(binary) if (binary and check_auth and not os.environ.get("MFM_OPENCODE_SKIP_AUTH")) else None,
        "max_attempts": int(cfg.get("max_attempts") or 3),
        "attempt_timeout_seconds": int(cfg.get("attempt_timeout_seconds") or 240),
        "require_two_sources": bool(cfg.get("require_two_sources")),
        "last_run": cfg.get("last_run"),
        "ready": False,
        "reasons": [],
    }
    reasons = out["reasons"]
    if not out["enabled"]:
        reasons.append("provider adapter disabled (enabled=false)")
    if not binary:
        reasons.append("OpenCode CLI binary not found")
    if binary and out["auth_stored"] is False:
        reasons.append("OpenCode CLI has no stored authentication")
    out["ready"] = bool(binary) and bool(cfg.get("enabled")) and (out["auth_stored"] is not False)
    if out["ready"]:
        reasons.append("ready")
    return out


CATEGORY_STRUCTURE: dict[str, str] = {
    "human_body": (
        "- Exactly 18 beats. Beat 1 is a hook. Beats 2-4 explain the mechanism.\n"
        "- Beats 5-9 give the everyday experience or triggers. Beats 10-14 explain course,\n"
        "  remedy or prevention. Beats 15-16 give the safety/red-flag boundary. Beat 17 is\n"
        "  reassurance or context. Beat 18 is a clear takeaway."
    ),
    "_default": (
        "- Exactly 18 beats. Beat 1 is a surprising hook (question or striking fact).\n"
        "- Beats 2-4 give the context. Beats 5-13 deliver the verified facts one by one,\n"
        "  each beat tied to a source with fact_ref. Beats 14-16 explain why it matters or\n"
        "  add the most surprising detail. Beat 17 says honestly what is uncertain or still\n"
        "  debated (or, if nothing is, one more verified detail). Beat 18 is a memorable\n"
        "  one-line takeaway."
    ),
}
CATEGORY_VISUALS: dict[str, str] = {
    "space": "Prefer planet, atom, question, bigtext, flow, globe for this category.",
    "history": "Prefer scroll, calendar, globe, clock, bigtext, flow, group for this category.",
    "technology": "Prefer chip, atom, flow, clock, bigtext, question, globe for this category.",
    "animals": "Prefer paw, dog, globe, flow, bigtext, eye, question for this category.",
    "mystery": "Prefer question, globe, scroll, planet, bigtext, flow, warning for this category.",
    "science": "Prefer atom, thermometer, flow, globe, bigtext, brain, question for this category.",
    "amazing": "Prefer question, globe, atom, bigtext, flow, planet, paw for this category.",
    "islamic_gk": ("Prefer book, scroll, calendar, globe, bigtext, flow, clock. Never draw or describe "
                   "any prophet, companion or sacred person; use book/scroll/bigtext instead."),
}
CATEGORY_RULES: dict[str, str] = {
    "islamic_gk": (
        "- Islamic content: only state what the cited sources say (Quran verse or hadith reference,\n"
        "  or a reputable reference work). Give the reference (surah:ayah or collection/number)\n"
        "  when the source does. No fatwa, no rulings, no sectarian claims, no weak or unsourced\n"
        "  narrations. After the name of the Prophet Muhammad write (صلی اللہ علیہ وسلم)."
    ),
    "mystery": (
        "- Mystery content: clearly separate established facts from theories. Say 'scientists\n"
        "  believe' or 'it is not proven' where the sources do. Never present speculation as fact."
    ),
}


def _schema_text() -> str:
    return """{
  "title": "اردو عنوان",
  "beats": [
    {"text": "اردو جملہ", "emphasis": "ایک لفظ", "fact_ref": 0, "intent": "hook"}
  ],
  "visuals": [
    {"type": "bigtext", "text": "مختصر اردو", "sub": "ذیلی متن", "cue": "pop", "tone": "warm", "note": "shot note"}
  ],
  "post": {
    "caption": ["پہلا اردو پیراگراف", "دوسرا اردو پیراگراف", "تیسرا اردو پیراگراف"],
    "hashtags": "#shorts #urdu",
    "pinned": "اردو تبصرہ"
  }
}"""


def build_prompt(topic: dict[str, Any], dossier: dict[str, Any]) -> str:
    sources = dossier.get("sources") or []
    source_lines: list[str] = []
    for i, src in enumerate(sources):
        facts = src.get("facts") or []
        source_lines.append(
            "SOURCE %d: %s | %s | %s" % (
                i,
                str(src.get("title") or ""),
                str(src.get("publisher") or ""),
                str(src.get("url") or ""),
            )
        )
        for fact in facts:
            source_lines.append("  FACT: " + str(fact))
    notes = [str(x) for x in (dossier.get("fact_notes") or []) if str(x).strip()]
    safety = [str(x) for x in (dossier.get("safety_notes") or []) if str(x).strip()]
    allowed = ", ".join(sorted(ALLOWED_SCENES))
    cues = ", ".join(sorted(ALLOWED_CUES))
    tones = ", ".join(sorted(ALLOWED_TONES))
    slug = slugify(str(topic.get("slug") or dossier.get("slug") or ""))
    title_hint = str(topic.get("title_ur") or "")
    category = str(topic.get("category") or "human_body")
    structure = CATEGORY_STRUCTURE.get(category, CATEGORY_STRUCTURE["_default"])
    visual_hint = CATEGORY_VISUALS.get(category, "")
    extra_rules = CATEGORY_RULES.get(category, "")
    return f"""You are writing a 60-second Urdu facts short for the "Faida Funda PK" channel (faceless vertical video).
Return ONE JSON object only. No markdown fence, no commentary, no tool calls, no file writes.

CATEGORY: {category}
TOPIC SLUG: {slug}
WORKING TITLE (you may improve it, keep it Urdu): {title_hint}
ANGLE: {topic.get("angle") or ""}

VERIFIED SOURCES (use ONLY these facts; fact_ref is the zero-based source index):
{chr(10).join(source_lines)}

FACT NOTES:
{chr(10).join("- " + n for n in notes)}

SAFETY NOTES (must be respected):
{chr(10).join("- " + s for s in safety)}

STRUCTURE
{structure}
{extra_rules}
- Exactly 18 visuals, one for each beat, in the same order.
- Spoken text must be natural, conversational Urdu (Urdu script only). No English
  sentences, no Roman Urdu. Numbers may be digits.
- Every beat text: 4 to 24 words. Total spoken words across 18 beats: 150 to 170
  (hard limit 120-230).
- Every beat has exactly one emphasis word copied from that same beat text.
- Every beat has an integer fact_ref pointing at a source above.
- Do not invent facts, statistics, cures or brand names. If a fact is not in the
  sources, do not say it. Never recommend holding the breath as a cure.

VISUALS
Allowed type values: {allowed}
Allowed cue values: {cues}
Allowed tone values: {tones}
Use at least 7 distinct visual types. Required fields by type:
- bigtext: text, optional sub
- person: optional xray/arm/label
- flow: a, b
- warning: text, optional label
- organ: organ = "heart" or "stomach"
- brain/lungs/eye/bed/dog/group/thermometer: optional label/value/n
- planet/globe/scroll/chip/paw/question/book/atom/clock: optional label
- calendar: optional big (short number/year text) and small (short text)
{visual_hint}
Every visual needs a short Urdu "note" describing the shot and a cue/tone.
For non-bigtext types include a short Urdu "label" where it helps.

POST
- caption: exactly 3 Urdu paragraphs (hook, explanation, safety/takeaway).
- hashtags: one string with 6-10 Urdu/English hashtags.
- pinned: one short Urdu pinned comment.

JSON SHAPE (same keys, arrays must have 18 items):
{_schema_text()}

Write the final JSON now."""


def extract_json_object(text: str) -> Any:
    """Return the first JSON object in a model response, tolerating fences."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("empty model response")
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.I | re.S)
    candidates: list[str] = []
    if fence:
        candidates.append(fence.group(1))
    start = raw.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escape = False
        for i in range(start, len(raw)):
            ch = raw[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(raw[start:i + 1])
                    break
        start = raw.find("{", start + 1)
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            continue
    raise ValueError("no parseable JSON object in model response")


def parse_cli_json(stdout: str) -> dict[str, Any]:
    """Extract final text + usage from `opencode run --format json` JSONL."""
    texts: list[str] = []
    errors: list[str] = []
    session_id = ""
    tokens: dict[str, Any] = {}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = session_id or str(event.get("sessionID") or "")
        part = event.get("part") or {}
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "")
        if ptype == "text" and part.get("text"):
            texts.append(str(part["text"]))
        elif ptype in {"error", "tool_error"}:
            state = part.get("state") or {}
            errors.append(str(state.get("error") or part.get("text") or "provider error"))
        elif ptype in {"step_finish", "step-finish"}:
            tok = part.get("tokens")
            if isinstance(tok, dict):
                tokens = {
                    "input": tok.get("input"),
                    "output": tok.get("output"),
                    "reasoning": tok.get("reasoning"),
                }
            cost = part.get("cost")
            if cost is not None:
                tokens["cost"] = cost
        elif str(event.get("type") or "") == "error":
            errors.append(str(event.get("error") or event))
    return {
        "text": "\n".join(texts).strip(),
        "session_id": session_id,
        "tokens": tokens,
        "errors": errors,
    }


def _run_cli(binary: str, model: str, prompt: str, cwd: Path, timeout: int,
             argv_prefix: list[str] | None = None) -> dict[str, Any]:
    """Run one bounded attempt and kill the whole process tree on timeout."""
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    argv = [binary] + [str(x) for x in (argv_prefix or [])] + [
        "run", "-m", model, "--archived", "--format", "json",
        "--title", "MFM authoring provider test", prompt, str(cwd),
    ]
    started = time.monotonic()
    proc = subprocess.Popen(
        argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, text=True, timeout=30,
            )
        except Exception:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=15)
        except Exception:
            stdout, stderr = "", ""
    latency = round(time.monotonic() - started, 2)
    code = 124 if timed_out else int(proc.returncode or 0)
    parsed = parse_cli_json(stdout or "")
    return {
        "ok": code == 0 and bool(parsed["text"]) and not parsed["errors"],
        "code": code,
        "timed_out": timed_out,
        "latency_seconds": latency,
        "stdout_bytes": len((stdout or "").encode("utf-8")),
        "stderr_tail": (stderr or "")[-800:],
        "text": parsed["text"],
        "session_id": parsed["session_id"],
        "tokens": parsed["tokens"],
        "errors": parsed["errors"],
        "argv_model": model,
    }


def validate_generated(obj: Any, source_count: int) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(obj, dict):
        return {"ok": False, "errors": ["response is not a JSON object"], "warnings": []}
    title = normalized(str(obj.get("title") or ""))
    if not (5 <= len(title) <= 90):
        errors.append(f"title length {len(title)} outside 5-90")
    if not is_urdu_majority(title):
        errors.append("title is not predominantly Urdu")
    beats = obj.get("beats")
    visuals = obj.get("visuals")
    if not isinstance(beats, list) or len(beats) != 18:
        errors.append(f"beats must be an array of exactly 18, got {len(beats) if isinstance(beats, list) else type(beats).__name__}")
        beats = beats if isinstance(beats, list) else []
    if not isinstance(visuals, list) or len(visuals) != 18:
        errors.append(f"visuals must be an array of exactly 18, got {len(visuals) if isinstance(visuals, list) else type(visuals).__name__}")
        visuals = visuals if isinstance(visuals, list) else []

    total_words = 0
    fact_refs = 0
    seen: set[str] = set()
    for i, beat in enumerate(beats):
        if not isinstance(beat, dict):
            errors.append(f"beat {i + 1}: not an object")
            continue
        text = normalized(str(beat.get("text") or ""))
        wc = word_count(text)
        total_words += wc
        if not (4 <= wc <= 24):
            errors.append(f"beat {i + 1}: {wc} words (need 4-24)")
        if not is_urdu_majority(text):
            errors.append(f"beat {i + 1}: not predominantly Urdu")
        if text.lower() in seen:
            errors.append(f"beat {i + 1}: duplicate text")
        seen.add(text.lower())
        emphasis = normalized(str(beat.get("emphasis") or ""))
        if not emphasis:
            errors.append(f"beat {i + 1}: missing emphasis word")
        elif emphasis not in text:
            errors.append(f"beat {i + 1}: emphasis {emphasis!r} not found in text")
        ref = beat.get("fact_ref")
        if not isinstance(ref, int) or isinstance(ref, bool):
            errors.append(f"beat {i + 1}: fact_ref must be an integer")
        elif ref < 0 or ref >= source_count:
            errors.append(f"beat {i + 1}: fact_ref {ref} outside 0-{source_count - 1}")
        else:
            fact_refs += 1
    if not (120 <= total_words <= 230):
        errors.append(f"total spoken words {total_words} outside 120-230")
    elif not (150 <= total_words <= 170):
        warnings.append(f"total spoken words {total_words} outside preferred 150-170")
    if fact_refs < 6:
        errors.append(f"only {fact_refs} valid fact_refs (need at least 6)")

    types: list[str] = []
    for i, scene in enumerate(visuals):
        if not isinstance(scene, dict):
            errors.append(f"scene {i + 1}: not an object")
            continue
        t = str(scene.get("type") or "").lower()
        types.append(t)
        if t not in ALLOWED_SCENES:
            errors.append(f"scene {i + 1}: unsupported type {t!r}")
        if str(scene.get("cue") or "pop") not in ALLOWED_CUES:
            errors.append(f"scene {i + 1}: unsupported cue {scene.get('cue')!r}")
        if str(scene.get("tone") or "warm") not in ALLOWED_TONES:
            errors.append(f"scene {i + 1}: unsupported tone {scene.get('tone')!r}")
        if not str(scene.get("note") or "").strip():
            warnings.append(f"scene {i + 1}: missing shot note")
        if t == "bigtext" and not str(scene.get("text") or "").strip():
            errors.append(f"scene {i + 1}: bigtext has no text")
        if t == "flow" and (not str(scene.get("a") or "").strip() or not str(scene.get("b") or "").strip()):
            errors.append(f"scene {i + 1}: flow needs a and b")
        if t == "warning" and not str(scene.get("text") or "").strip():
            errors.append(f"scene {i + 1}: warning has no text")
        if t == "organ" and str(scene.get("organ") or "") not in {"heart", "stomach"}:
            errors.append(f"scene {i + 1}: organ must be heart or stomach")
    if types and len(set(types)) < 5:
        errors.append(f"only {len(set(types))} distinct scene types (need at least 5)")
    elif types and len(set(types)) < 7:
        warnings.append(f"only {len(set(types))} distinct scene types (prefer 7+)")

    post = obj.get("post")
    if not isinstance(post, dict):
        errors.append("post must be an object")
    else:
        caption = post.get("caption")
        if not isinstance(caption, list) or len(caption) < 1:
            errors.append("post.caption must be a non-empty array")
        else:
            for i, para in enumerate(caption):
                if not is_urdu_majority(str(para)):
                    errors.append(f"post.caption[{i}] is not Urdu")
        if not str(post.get("hashtags") or "").strip():
            errors.append("post.hashtags is empty")
    return {
        "ok": not errors,
        "errors": list(dict.fromkeys(errors)),
        "warnings": list(dict.fromkeys(warnings)),
        "stats": {
            "beats": len(beats), "visuals": len(visuals), "words": total_words,
            "fact_refs": fact_refs, "distinct_scene_types": len(set(types)),
        },
    }


def _quarantine(workspace: Path, cfg: dict[str, Any], slug: str, attempt: int,
                response: dict[str, Any], errors: list[str], prompt_sha: str) -> str:
    base = workspace / str(cfg.get("quarantine_dir") or DEFAULT_CONFIG["quarantine_dir"]) / slug
    stamp = now_iso().replace(":", "").replace("+", "_")
    path = base / f"{stamp}-attempt{attempt}.json"
    write_json_atomic(path, {
        "schema": "mfm-provider-quarantine-v1",
        "slug": slug,
        "attempt": attempt,
        "created": now_iso(),
        "model": cfg.get("model"),
        "prompt_sha256": prompt_sha,
        "errors": errors,
        "exit_code": response.get("code"),
        "timed_out": response.get("timed_out"),
        "latency_seconds": response.get("latency_seconds"),
        "session_id": response.get("session_id"),
        "response_text": response.get("text") or "",
    })
    return str(path)


def author_with_provider(workspace: Path, slug: str, force: bool = False,
                         write: bool = True, attempts: int | None = None) -> dict[str, Any]:
    cfg = load_provider_config(workspace)
    if not cfg.get("enabled"):
        return {"ok": False, "status": "blocked", "reason": "provider adapter disabled; set enabled=true in _state/authoring-provider.json"}

    catalog = read_json(workspace / "_state" / "research-catalog.json", {}) or {}
    topic = None
    for t in catalog.get("topics", []) or []:
        if str(t.get("slug", "")).lower() == slug.lower():
            topic = t
            break
    if topic is None:
        return {"ok": False, "status": "blocked", "reason": f"topic not in research catalog: {slug}"}

    dossier = load_dossier(workspace, slug)
    if not dossier:
        return {"ok": False, "status": "blocked", "reason": "research dossier missing; run research first"}
    validation = dossier.get("source_validation") or {}
    sources = dossier.get("sources") or []
    if not validation.get("ok"):
        return {"ok": False, "status": "blocked", "reason": "dossier has not passed source validation", "source_validation": validation}
    if bool(cfg.get("require_two_sources", True)) and len(sources) < 2:
        return {"ok": False, "status": "blocked", "reason": f"need at least 2 independent sources, found {len(sources)}"}

    binary = resolve_binary(cfg)
    if not binary:
        return {"ok": False, "status": "blocked", "reason": "OpenCode CLI binary not found; set binary or MFM_OPENCODE_CLI"}

    model = str(cfg.get("model") or DEFAULT_MODEL)
    max_attempts = int(attempts if attempts is not None else (cfg.get("max_attempts") or 3))
    max_attempts = max(1, min(5, max_attempts))
    timeout = int(cfg.get("attempt_timeout_seconds") or 240)
    backoff = float(cfg.get("base_backoff_seconds") or 2)
    prompt = build_prompt(topic, dossier)
    prompt_sha = sha256_text(prompt)
    work_dir = workspace / str(cfg.get("work_dir") or DEFAULT_CONFIG["work_dir"]) / slug
    work_dir.mkdir(parents=True, exist_ok=True)

    attempt_log: list[dict[str, Any]] = []
    quarantined: list[str] = []
    last_errors: list[str] = []
    last_response: dict[str, Any] = {}
    for attempt in range(1, max_attempts + 1):
        res = _run_cli(binary, model, prompt, work_dir, timeout,
                       argv_prefix=list(cfg.get("argv_prefix") or []))
        last_response = res
        errors: list[str] = []
        if not res["ok"]:
            if res.get("timed_out"):
                errors.append(f"provider timed out after {timeout}s")
            elif res.get("errors"):
                errors.extend([f"provider error: {e}" for e in res["errors"]])
            else:
                errors.append(f"provider exit={res.get('code')}")
        generated = None
        if not errors:
            try:
                generated = extract_json_object(res["text"])
            except ValueError as exc:
                errors.append(str(exc))
        if generated is not None:
            check = validate_generated(generated, len(sources))
            errors.extend(check["errors"])
            if not check["ok"]:
                last_errors = check["errors"]
        else:
            check = {"ok": False, "errors": [], "warnings": [], "stats": {}}
            last_errors = errors
        record = {
            "attempt": attempt,
            "ok": not errors,
            "exit_code": res.get("code"),
            "timed_out": res.get("timed_out"),
            "latency_seconds": res.get("latency_seconds"),
            "session_id": res.get("session_id"),
            "tokens": res.get("tokens"),
            "errors": errors[:12],
        }
        attempt_log.append(record)
        if errors:
            quarantined.append(_quarantine(workspace, cfg, slug, attempt, res, errors, prompt_sha))
            if attempt < max_attempts:
                time.sleep(backoff * attempt)
            continue

        blueprint = {
            "title": normalized(str(generated.get("title") or "")),
            "edge_voice": str(cfg.get("edge_voice") or DEFAULT_CONFIG["edge_voice"]),
            "speed": float(cfg.get("speed") or DEFAULT_CONFIG["speed"]),
            "beats": [
                {
                    "text": normalized(str(b.get("text") or "")),
                    "emphasis": normalized(str(b.get("emphasis") or "")),
                    "fact_ref": int(b.get("fact_ref")),
                    "intent": normalized(str(b.get("intent") or "")),
                }
                for b in generated.get("beats") or []
            ],
            "visuals": generated.get("visuals") or [],
            "post": generated.get("post") or {},
        }
        topic_copy = dict(topic)
        topic_copy["blueprint"] = blueprint
        if not topic_copy.get("sources"):
            topic_copy["sources"] = sources
        try:
            pack = compose_pack(topic_copy, dossier)
        except ValueError as exc:
            last_errors = [f"composer rejected generated blueprint: {exc}"]
            quarantined.append(_quarantine(workspace, cfg, slug, attempt, res, last_errors, prompt_sha))
            if attempt < max_attempts:
                time.sleep(backoff * attempt)
            continue

        pack["authoring"] = {
            "provider": "opencode-cli",
            "model": model,
            "generated_at": now_iso(),
            "engine_version": "1.1.0",
            "prompt_sha256": prompt_sha,
            "response_sha256": sha256_text(str(res.get("text") or "")),
            "research_dossier": slug,
            "review_status": "auto_validated_provider" if write else "provider_dry_run",
            "attempt": attempt,
            "attempts_total": len(attempt_log),
            "quarantined_attempts": len(quarantined),
            "latency_seconds": res.get("latency_seconds"),
            "session_id": res.get("session_id"),
            "tokens": res.get("tokens") or {},
            "source_count": len(sources),
        }

        from .validate import validate_pack
        final_check = validate_pack(pack)
        if not final_check["ok"]:
            last_errors = final_check["errors"]
            quarantined.append(_quarantine(workspace, cfg, slug, attempt, res, last_errors, prompt_sha))
            if attempt < max_attempts:
                time.sleep(backoff * attempt)
            continue

        persisted = persist_pack(workspace, pack, final_check, force=force, write=write)
        result = {
            "ok": True,
            "status": persisted["status"],
            "pack": persisted["pack"],
            "pack_sha256": persisted["pack_sha256"],
            "lines": len(pack["lines"]),
            "scenes": len(pack["scenes"]),
            "words": sum(word_count(line["text"]) for line in pack["lines"]),
            "model": model,
            "attempts": attempt_log,
            "quarantined": quarantined,
            "validation": final_check,
            "preview": {
                "title": pack["title"],
                "lines": [line["text"] for line in pack["lines"][:3]],
                "scene_types": [scene["type"] for scene in pack["scenes"]],
                "post": pack["post"],
            },
            "elapsed_seconds": round(sum(float(a.get("latency_seconds") or 0) for a in attempt_log), 1),
        }
        cfg["last_run"] = {
            "at": now_iso(), "slug": slug, "ok": True, "attempts": len(attempt_log),
            "model": model, "status": persisted["status"],
        }
        write_json_atomic(config_path(workspace), cfg)
        return result

    cfg["last_run"] = {
        "at": now_iso(), "slug": slug, "ok": False, "attempts": len(attempt_log),
        "model": model, "errors": last_errors[:6],
    }
    write_json_atomic(config_path(workspace), cfg)
    return {
        "ok": False,
        "status": "quarantined",
        "reason": last_errors[0] if last_errors else "provider did not produce a valid pack",
        "errors": last_errors,
        "attempts": attempt_log,
        "quarantined": quarantined,
        "model": model,
        "elapsed_seconds": round(sum(float(a.get("latency_seconds") or 0) for a in attempt_log), 1),
        "last_response_text": (last_response.get("text") or "")[:2000],
    }
