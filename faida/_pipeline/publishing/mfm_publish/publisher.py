from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import metadata, oauth
from .adapters import ADAPTERS, NeedsPublicUrl, PublishError, PublishResult
from .util import (Transport, atomic_write_json, file_lock, now_iso, read_json,
                   redact, safe_int)


class GateError(RuntimeError):
    pass


def _ws(workspace: Path, rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else workspace / p


def load_config(workspace: Path) -> dict[str, Any]:
    cfg = read_json(workspace / "_state" / "publishing.json", None)
    if not cfg:
        raise GateError("_state/publishing.json missing")
    cfg.setdefault("live", False)
    cfg.setdefault("dry_run", True)
    cfg.setdefault("max_attempts", 3)
    cfg.setdefault("backoff_seconds", [15, 60, 300])
    cfg.setdefault("tokens", "_state\\publishing\\tokens")
    cfg.setdefault("outbox", "_state\\publishing\\outbox")
    cfg.setdefault("ledger", "_state\\publishing\\ledger.json")
    cfg.setdefault("lock", "_state\\locks\\publishing.lock")
    cfg.setdefault("stale_in_flight_minutes", 45)
    cfg.setdefault("require_verified_post_id", True)
    cfg.setdefault("stagger_seconds", 0)
    return cfg


def load_pipeline(workspace: Path) -> dict[str, Any]:
    cfg = read_json(workspace / "_state" / "pipeline.json", None)
    if not cfg:
        raise GateError("_state/pipeline.json missing")
    return cfg


def gate_reasons(workspace: Path, confirm_live: bool) -> list[str]:
    reasons: list[str] = []
    pipeline = load_pipeline(workspace)
    pub = load_config(workspace)
    if not (pipeline.get("publishing") or {}).get("live") is True:
        reasons.append("pipeline.publishing.live is not true")
    if (pipeline.get("publish") or {}).get("dry_run") is not False:
        reasons.append("pipeline.publish.dry_run is not false")
    if pub.get("live") is not True:
        reasons.append("publishing.json live is not true")
    if pub.get("dry_run") is not False:
        reasons.append("publishing.json dry_run is not false")
    if not confirm_live:
        reasons.append("--confirm-live was not supplied")
    return reasons


def marker_path(workspace: Path, date: str, slot: str) -> Path:
    return workspace / "_state" / "runs" / f"{date}-{slot}.json"


def load_marker(workspace: Path, date: str, slot: str) -> dict[str, Any]:
    marker = read_json(marker_path(workspace, date, slot), None)
    if not marker:
        raise GateError(f"build marker missing: {marker_path(workspace, date, slot)}")
    if marker.get("state") != "built" or not (marker.get("video") or {}).get("sha256"):
        raise GateError("build marker is not in a built state with a video hash")
    return marker


def marker_slug(marker: dict[str, Any]) -> str:
    out = str(marker.get("output_dir") or "")
    name = Path(out).name if out else ""
    m = re.match(r"^\d{4}-\d{2}-\d{2}-\d{4}-(.+)$", name)
    if m:
        return m.group(1)
    return str(marker.get("slug") or name or "unknown")


def build_payload(workspace: Path, marker: dict[str, Any], public_video_url: str = "") -> dict[str, Any]:
    slug = marker_slug(marker)
    payloads = metadata.build_platform_payloads(workspace, marker, slug, public_video_url=public_video_url)
    payload = dict(payloads.get("youtube") or {})
    payload["source"] = "build-marker"
    payload["platform_payloads"] = payloads
    return payload


def ledger_path(workspace: Path, cfg: dict[str, Any]) -> Path:
    return _ws(workspace, str(cfg.get("ledger")))


def load_ledger(workspace: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    doc = read_json(ledger_path(workspace, cfg), None) or {}
    doc.setdefault("schema", "mfm-publish-ledger-v2")
    doc.setdefault("entries", {})
    return doc


def save_ledger(workspace: Path, cfg: dict[str, Any], ledger: dict[str, Any]) -> None:
    atomic_write_json(ledger_path(workspace, cfg), ledger)


def entry_key(sha: str, platform: str) -> str:
    return f"{sha}|{platform}"


def posts_path(workspace: Path, date: str, slot: str) -> Path:
    return workspace / "_state" / "publishing" / "posts" / f"{date}-{slot}.json"


def write_outbox(workspace: Path, cfg: dict[str, Any], date: str, slot: str,
                 platform: str, payload: dict[str, Any]) -> Path:
    out = _ws(workspace, str(cfg.get("outbox"))) / f"{date}-{slot}" / f"{platform}.json"
    atomic_write_json(out, {
        "schema": "mfm-publish-payload-v1",
        "created": now_iso(),
        "mode": "dry_run",
        "platform": platform,
        "payload": payload,
        "note": "dry-run only: no network call, no upload, no post id",
    })
    return out


def _age_minutes(iso: str) -> float:
    try:
        then = datetime.fromisoformat(str(iso))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - then.astimezone(timezone.utc)).total_seconds() / 60.0
    except (TypeError, ValueError):
        return 1e9


def _adapter(workspace: Path, cfg: dict[str, Any], platform: str,
             transport: Transport | None, sleep: Callable[[float], None]):
    plat = dict(cfg["platforms"][platform])
    if not plat.get("media_host"):
        plat["media_host"] = cfg.get("media_host") or {}
    plat.setdefault("allow_insecure_media_host", cfg.get("allow_insecure_media_host", False))
    plat.setdefault("ai_disclosure", cfg.get("ai_disclosure", True))
    return ADAPTERS[platform](plat, transport=transport, sleep=sleep, workspace=workspace)


def _token(workspace: Path, cfg: dict[str, Any], platform: str,
           transport: Transport | None) -> dict[str, Any]:
    token = oauth.load(workspace, str(cfg["tokens"]), platform)
    if not token:
        raise PublishError(f"{platform}: no DPAPI token; run the authorize command")
    exp = float(token.get("expires_at_epoch") or 0)
    skew = int(cfg.get("token_refresh_skew_seconds", 300))
    if exp and time.time() + skew >= exp:
        if not token.get("refresh_token"):
            raise PublishError(f"{platform}: access token expired and cannot be refreshed")
        token = oauth.refresh_token(platform, token, transport)
        oauth.save(workspace, str(cfg["tokens"]), platform, token)
    return token


def _published_today(ledger: dict[str, Any], date: str, exclude_slot: str = "") -> int:
    """Videos (date/slot pairs) already published on this date, on any platform.

    One video posted to four platforms is one video, and finishing the current
    slot on a missing platform is not a new video."""
    slots = {str(e.get("slot", "")) for e in ledger["entries"].values()
             if e.get("status") == "published" and str(e.get("date", "")) == date}
    slots.discard(exclude_slot)
    return len(slots)


def run(workspace: Path, date: str, slot: str, platforms: list[str] | None = None,
        live: bool = False, confirm_live: bool = False,
        transport: Transport | None = None, sleep: Callable[[float], None] = time.sleep,
        verify_only: bool = False, two_phase: bool = True) -> dict[str, Any]:
    """Publish one built video.

    two_phase=True reserves each platform in the ledger before any network call
    so a crash can be detected and recovered without blind duplicate uploads.
    """
    workspace = Path(workspace)
    cfg = load_config(workspace)
    marker = load_marker(workspace, date, slot)
    slug = marker_slug(marker)
    import os
    public_url = os.environ.get("MFM_PUBLIC_VIDEO_URL", "").strip()
    payloads = metadata.build_platform_payloads(workspace, marker, slug,
                                                public_video_url=public_url)
    base_payload = build_payload(workspace, marker, public_video_url=public_url)
    if platforms is None:
        platforms = [p for p, c in (cfg.get("platforms") or {}).items() if c.get("enabled", True)]
    unknown = [p for p in platforms if p not in ADAPTERS]
    if unknown:
        raise GateError(f"unknown platform(s): {', '.join(unknown)}")

    if live:
        reasons = gate_reasons(workspace, confirm_live)
        if reasons:
            raise GateError("live publishing blocked: " + "; ".join(reasons))

    summary: dict[str, Any] = {
        "ok": True, "mode": "live" if live else "dry_run", "date": date, "slot": slot,
        "slug": slug, "sha256": str(base_payload.get("sha256") or ""),
        "platforms": platforms, "results": [], "skipped_duplicates": 0,
        "in_progress": 0, "errors": [], "uploads": 0, "verified_post_ids": 0,
    }

    lock = _ws(workspace, str(cfg.get("lock")))
    with file_lock(lock, timeout=60):
        ledger = load_ledger(workspace, cfg)
        entries = ledger["entries"]

        if live and not verify_only:
            max_day = int(cfg.get("max_per_day", 0) or 0)
            if max_day and _published_today(ledger, date, exclude_slot=slot) >= max_day:
                raise GateError(f"max_per_day reached for {date} ({max_day})")

        for index, platform in enumerate(platforms):
            key = entry_key(str(base_payload.get("sha256") or ""), platform)
            prior = entries.get(key) or {}
            status = str(prior.get("status") or "")

            if status == "published":
                if verify_only:
                    res = _verify_prior(workspace, cfg, platform, prior, transport, sleep)
                    if res is not None:
                        _record(entries, key, base_payload, platform, res,
                                safe_int(prior.get("attempts"), 0), date, slot)
                        save_ledger(workspace, cfg, ledger)
                        summary["results"].append(_result_dict(res))
                        if res.ok:
                            summary["verified_post_ids"] += 1
                        else:
                            summary["ok"] = False
                        continue
                summary["skipped_duplicates"] += 1
                summary["results"].append({"platform": platform, "status": "duplicate_skipped",
                                           "post_id": prior.get("post_id"), "url": prior.get("url")})
                continue

            if status == "in_flight" and _age_minutes(prior.get("started_at", "")) < float(
                    cfg.get("stale_in_flight_minutes", 45)):
                summary["in_progress"] += 1
                summary["results"].append({"platform": platform, "status": "in_progress"})
                continue

            if verify_only:
                res = _verify_prior(workspace, cfg, platform, prior, transport, sleep)
                if res is None:
                    summary["results"].append({"platform": platform, "status": "no_prior_post"})
                    continue
                _record(entries, key, base_payload, platform, res, safe_int(prior.get("attempts"), 0),
                        date, slot)
                save_ledger(workspace, cfg, ledger)
                summary["results"].append(_result_dict(res))
                if res.ok:
                    summary["verified_post_ids"] += 1
                else:
                    summary["ok"] = False
                continue

            if not live:
                out = write_outbox(workspace, cfg, date, slot, platform, payloads.get(platform, base_payload))
                entries[key] = {
                    "status": "dry_run", "platform": platform, "date": date, "slot": slot,
                    "sha256": base_payload.get("sha256"), "slug": slug,
                    "payload_path": str(out), "attempts": 0, "updated": now_iso(),
                    "post_id": "", "url": "",
                }
                save_ledger(workspace, cfg, ledger)
                summary["results"].append({"platform": platform, "status": "dry_run", "payload": str(out)})
                continue

            if prior.get("post_id") and status not in {"dry_run", ""}:
                # The platform already returned a post id for this video (only the
                # read-back failed). Never upload it a second time: re-verify only.
                res = _verify_prior(workspace, cfg, platform, prior, transport, sleep)
                if res is not None:
                    _record(entries, key, base_payload, platform, res,
                            safe_int(prior.get("attempts"), 0), date, slot)
                    save_ledger(workspace, cfg, ledger)
                    if res.ok:
                        summary["verified_post_ids"] += 1
                        d = _result_dict(res)
                        summary["results"].append(d)
                    else:
                        summary["ok"] = False
                        summary["errors"].append(
                            f"{platform}: earlier post {prior.get('post_id')} could not be verified; "
                            "not uploading again to avoid a duplicate")
                        summary["results"].append(_result_dict(res))
                    continue

            if index and int(cfg.get("stagger_seconds", 0) or 0) > 0:
                sleep(float(cfg["stagger_seconds"]))

            attempts = safe_int(prior.get("attempts"), 0)
            if str(prior.get("phase") or "") == "config":
                # A missing/expired credential is not an upload attempt; fix the
                # credential and the next run must be allowed to try again.
                attempts = 0
            max_attempts = int(cfg.get("max_attempts", 3))
            payload = payloads.get(platform, base_payload)

            if attempts >= max_attempts:
                summary["ok"] = False
                summary["errors"].append(
                    f"{platform}: retry budget exhausted ({attempts}/{max_attempts}); see ledger")
                summary["results"].append({
                    "platform": platform, "status": "retry_exhausted",
                    "detail": str(prior.get("detail") or "")[:300],
                })
                continue

            try:
                token = _token(workspace, cfg, platform, transport)
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"[:500]
                entries[key] = {"status": "failed", "phase": "config", "platform": platform,
                                "date": date, "slot": slot,
                                "sha256": base_payload.get("sha256"), "slug": slug,
                                "attempts": 0, "updated": now_iso(),
                                "post_id": "", "url": "", "detail": detail}
                save_ledger(workspace, cfg, ledger)
                summary["ok"] = False
                summary["errors"].append(f"{platform}: {detail}")
                summary["results"].append({"platform": platform, "status": "failed",
                                           "phase": "config", "detail": detail})
                continue

            while attempts < max_attempts:
                attempts += 1
                entries[key] = {
                    "status": "in_flight", "platform": platform, "date": date, "slot": slot,
                    "sha256": base_payload.get("sha256"), "slug": slug,
                    "attempts": attempts, "started_at": now_iso(), "updated": now_iso(),
                    "post_id": "", "url": "", "detail": "reserved before upload",
                }
                save_ledger(workspace, cfg, ledger)
                try:
                    adapter = _adapter(workspace, cfg, platform, transport, sleep)
                    res = adapter.publish(payload, token)
                except NeedsPublicUrl as exc:
                    entries[key] = {"status": "needs_public_url", "phase": "config", "platform": platform,
                                    "date": date, "slot": slot,
                                    "sha256": base_payload.get("sha256"), "slug": slug,
                                    "attempts": 0, "updated": now_iso(), "detail": str(exc)}
                    save_ledger(workspace, cfg, ledger)
                    summary["ok"] = False
                    summary["errors"].append(f"{platform}: {exc}")
                    summary["results"].append({"platform": platform, "status": "needs_public_url"})
                    break
                except Exception as exc:
                    detail = f"{type(exc).__name__}: {exc}"[:500]
                    # a missing setting fails before any upload: not an attempt,
                    # and retrying it in a loop cannot help.
                    is_config = "missing environment variable" in detail
                    if attempts < max_attempts and not is_config:
                        delays = list(cfg.get("backoff_seconds") or [15, 60, 300])
                        sleep(float(delays[min(attempts - 1, len(delays) - 1)]))
                        continue
                    entries[key] = {"status": "failed", "phase": "config" if is_config else "upload",
                                    "platform": platform,
                                    "date": date, "slot": slot,
                                    "sha256": base_payload.get("sha256"), "slug": slug,
                                    "attempts": 0 if is_config else attempts, "updated": now_iso(),
                                    "post_id": "", "url": "", "detail": detail}
                    save_ledger(workspace, cfg, ledger)
                    summary["ok"] = False
                    summary["errors"].append(f"{platform}: {detail}")
                    summary["results"].append({"platform": platform, "status": "failed", "detail": detail})
                    break

                require_id = bool(cfg.get("require_verified_post_id", True))
                verified = res.ok and (bool(res.post_id) or not require_id)
                if not verified:
                    res = PublishResult(res.platform, False, res.post_id, res.url, res.state,
                                        res.detail or "publish result was not verified", res.raw)
                _record(entries, key, base_payload, platform, res, attempts, date, slot)
                save_ledger(workspace, cfg, ledger)
                summary["results"].append(_result_dict(res))
                if verified:
                    summary["uploads"] += 1
                    summary["verified_post_ids"] += 1
                else:
                    summary["ok"] = False
                break

        # Persist a compact post-id file for reports and downstream tools.
        posts = {
            "schema": "mfm-posts-v1", "generated": now_iso(), "date": date, "slot": slot,
            "slug": slug, "sha256": base_payload.get("sha256"),
            "platforms": {
                p: {
                    "status": entries.get(entry_key(str(base_payload.get("sha256") or ""), p), {}).get("status"),
                    "post_id": entries.get(entry_key(str(base_payload.get("sha256") or ""), p), {}).get("post_id", ""),
                    "url": entries.get(entry_key(str(base_payload.get("sha256") or ""), p), {}).get("url", ""),
                }
                for p in platforms
            },
        }
        atomic_write_json(posts_path(workspace, date, slot), posts)
        summary["posts"] = str(posts_path(workspace, date, slot))

    summary["ledger"] = str(ledger_path(workspace, cfg))
    return summary


def _verify_prior(workspace: Path, cfg: dict[str, Any], platform: str,
                  prior: dict[str, Any], transport: Transport | None,
                  sleep: Callable[[float], None]) -> PublishResult | None:
    post_id = str(prior.get("post_id") or "")
    if not post_id:
        return None
    try:
        token = _token(workspace, cfg, platform, transport)
        adapter = _adapter(workspace, cfg, platform, transport, sleep)
        return adapter.verify_only(post_id, token)
    except Exception as exc:
        return PublishResult(platform, False, post_id, prior.get("url", ""), "verify_error", str(exc)[:300])


def recover(workspace: Path, transport: Transport | None = None,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Close stale in-flight reservations without uploading anything new."""
    workspace = Path(workspace)
    cfg = load_config(workspace)
    ledger = load_ledger(workspace, cfg)
    stale_minutes = float(cfg.get("stale_in_flight_minutes", 45))
    results: list[dict[str, Any]] = []
    with file_lock(_ws(workspace, str(cfg.get("lock"))), timeout=60):
        for key, entry in list(ledger["entries"].items()):
            if str(entry.get("status") or "") != "in_flight":
                continue
            if _age_minutes(entry.get("started_at") or entry.get("updated") or "") < stale_minutes:
                results.append({"key": key, "action": "leave_fresh"})
                continue
            platform = str(entry.get("platform") or key.split("|")[-1])
            resolved: PublishResult | None = None
            try:
                token = _token(workspace, cfg, platform, transport)
                adapter = _adapter(workspace, cfg, platform, transport, sleep)
                if entry.get("post_id"):
                    resolved = adapter.verify_only(str(entry["post_id"]), token)
                else:
                    marker = read_json(marker_path(workspace, str(entry.get("date")),
                                                   str(entry.get("slot"))), {}) or {}
                    payloads = metadata.build_platform_payloads(
                        workspace, marker, str(entry.get("slug") or marker_slug(marker)))
                    finder = getattr(adapter, "recover", None)
                    if callable(finder):
                        resolved = finder(payloads.get(platform, {}), token)
            except Exception as exc:
                entry["detail"] = f"recovery failed: {type(exc).__name__}: {exc}"[:300]
            if resolved is not None and resolved.ok:
                entry.update({
                    "status": "published", "post_id": resolved.post_id, "url": resolved.url,
                    "state": resolved.state, "detail": "recovered: " + (resolved.detail or ""),
                    "updated": now_iso(),
                })
                results.append({"key": key, "action": "recovered", "post_id": resolved.post_id})
            else:
                entry.update({
                    "status": "failed",
                    "detail": (entry.get("detail") or "stale in-flight upload could not be verified; "
                                                      "check the platform before retrying"),
                    "updated": now_iso(),
                })
                results.append({"key": key, "action": "marked_failed"})
        save_ledger(workspace, cfg, ledger)
    return {
        "ok": True, "stale_minutes": stale_minutes, "results": results,
        "recovered": sum(1 for r in results if r["action"] == "recovered"),
        "failed": sum(1 for r in results if r["action"] == "marked_failed"),
        "left": sum(1 for r in results if r["action"] == "leave_fresh"),
    }


def _record(entries: dict[str, Any], key: str, payload: dict[str, Any], platform: str,
            res: PublishResult, attempts: int, date: str = "", slot: str = "") -> None:
    entries[key] = {
        "status": "published" if res.ok else "failed",
        "platform": platform,
        "date": date or entries.get(key, {}).get("date", ""),
        "slot": slot or entries.get(key, {}).get("slot", ""),
        "sha256": payload["sha256"],
        "slug": payload["slug"],
        "post_id": res.post_id,
        "url": res.url,
        "state": res.state,
        "detail": res.detail[:500],
        "attempts": attempts,
        "updated": now_iso(),
        "raw": redact(res.raw),
    }


def _result_dict(res: PublishResult) -> dict[str, Any]:
    return {"platform": res.platform, "status": "published" if res.ok else "failed",
            "post_id": res.post_id, "url": res.url, "state": res.state,
            "detail": res.detail[:300]}


def status(workspace: Path) -> dict[str, Any]:
    workspace = Path(workspace)
    cfg = load_config(workspace)
    ledger = load_ledger(workspace, cfg)
    entries = list(ledger["entries"].values())
    return {
        "ok": True,
        "live": cfg.get("live") is True,
        "dry_run": cfg.get("dry_run") is not False,
        "gate_reasons": gate_reasons(workspace, False),
        "tokens": {p: oauth.status(workspace, str(cfg["tokens"]), p)
                   for p in (cfg.get("platforms") or {})},
        "ledger": {
            "published": sum(1 for e in entries if e.get("status") == "published"),
            "dry_run": sum(1 for e in entries if e.get("status") == "dry_run"),
            "failed": sum(1 for e in entries if e.get("status") == "failed"),
            "in_flight": sum(1 for e in entries if e.get("status") == "in_flight"),
            "needs_public_url": sum(1 for e in entries if e.get("status") == "needs_public_url"),
        },
        "platforms": {p: {"enabled": bool(c.get("enabled", True)), "api": c.get("api")}
                      for p, c in (cfg.get("platforms") or {}).items()},
    }
