from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .catalog import discover, load_catalog, load_queue, load_used, refresh_queue_pack_status
from .compose import author_topic
from .provider import (
    DEFAULT_CONFIG as PROVIDER_DEFAULT_CONFIG,
    author_with_provider,
    config_path as provider_config_path,
    load_provider_config,
    provider_status,
    resolve_binary,
)
from .qc import qc_output
from .research import load_dossier, research_topic
from .util import now_iso, read_json, sha256_file, write_json_atomic
from .validate import validate_pack_file


def default_workspace() -> Path:
    env = os.environ.get("MFM_WORKSPACE")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3]


def emit(obj: Any, code: int = 0) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return code


def cmd_author_ai(args: argparse.Namespace) -> int:
    # The orchestrator calls author-ai straight after topic selection, so build
    # the research dossier first when it does not exist yet.
    if not load_dossier(args.workspace, args.slug):
        rr = research_topic(args.workspace, args.slug, allow_network=False)
        if not rr.get("ok"):
            return emit({"ok": False, "status": "blocked", "stage": "research", "research": rr}, 2)
    res = author_with_provider(
        args.workspace, args.slug, force=args.force,
        write=not args.validate_only, attempts=args.attempts,
    )
    return emit(res, 0 if res.get("ok") else 2)


def cmd_provider_status(args: argparse.Namespace) -> int:
    return emit(provider_status(args.workspace, check_auth=not args.no_auth), 0)


def cmd_provider_init(args: argparse.Namespace) -> int:
    path = provider_config_path(args.workspace)
    if path.exists() and not args.force:
        return emit({"ok": True, "status": "exists", "config": str(path), "note": "left untouched"}, 0)
    cfg = dict(PROVIDER_DEFAULT_CONFIG)
    cfg["enabled"] = False
    write_json_atomic(path, cfg)
    return emit({"ok": True, "status": "created", "config": str(path), "enabled": False, "binary": resolve_binary(cfg)}, 0)


def cmd_discover(args: argparse.Namespace) -> int:
    res = discover(args.workspace)
    # Faida Funda PK: top the queue up with freshly researched, source-verified
    # topics when it runs low (only when _state/topic-research.json enables it).
    try:
        from .topics_ai import maybe_refill
        res["auto_topics"] = maybe_refill(args.workspace)
        if (res["auto_topics"] or {}).get("accepted"):
            res["after_refill"] = discover(args.workspace)
    except Exception as exc:  # a research failure must never block selection
        res["auto_topics"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return emit(res, 0)


def cmd_auto_topics(args: argparse.Namespace) -> int:
    from .topics_ai import research_new_topics
    res = research_new_topics(args.workspace, count=args.count, category=args.category or None,
                              write=not args.dry)
    if res.get("accepted") and not args.dry:
        res["discover"] = discover(args.workspace)
    return emit(res, 0 if res.get("ok") else 2)


def cmd_research(args: argparse.Namespace) -> int:
    res = research_topic(args.workspace, args.slug, allow_network=args.network)
    return emit(res, 0 if res.get("ok") else 2)


def cmd_author(args: argparse.Namespace) -> int:
    dossier = load_dossier(args.workspace, args.slug)
    if not dossier:
        rr = research_topic(args.workspace, args.slug, allow_network=args.network)
        if not rr.get("ok"):
            return emit({"ok": False, "status": "blocked", "stage": "research", "research": rr}, 2)
        dossier = load_dossier(args.workspace, args.slug)
    res = author_topic(args.workspace, args.slug, force=args.force, write=not args.validate_only)
    return emit(res, 0 if res.get("ok") else 2)


def cmd_validate_pack(args: argparse.Namespace) -> int:
    path = Path(args.pack) if args.pack else args.workspace / "_pipeline" / "packs" / args.slug / "script.json"
    res = validate_pack_file(path)
    res["validated_at"] = now_iso()
    return emit(res, 0 if res.get("ok") else 2)


def cmd_validate_all(args: argparse.Namespace) -> int:
    packs = sorted((args.workspace / "_pipeline" / "packs").glob("*/script.json"))
    results = []
    for p in packs:
        r = validate_pack_file(p)
        results.append({"pack": str(p), "ok": r.get("ok"), "errors": r.get("errors", []), "warnings": r.get("warnings", []), "stats": r.get("stats", {})})
    return emit({"ok": all(x["ok"] for x in results), "count": len(results), "results": results}, 0 if all(x["ok"] for x in results) else 2)


def cmd_qc(args: argparse.Namespace) -> int:
    out = Path(args.output)
    if not out.is_absolute():
        out = args.workspace / out
    res = qc_output(args.workspace, out, write_report=not args.no_report, contact_sheet=not args.no_contact_sheet)
    return emit(res, 0 if res.get("ok") else 4)


def cmd_status(args: argparse.Namespace) -> int:
    catalog = load_catalog(args.workspace)
    queue = load_queue(args.workspace)
    used = load_used(args.workspace)
    packs = sorted(p.parent.name for p in (args.workspace / "_pipeline" / "packs").glob("*/script.json"))
    topics = catalog.get("topics", [])
    by_status: dict[str, int] = {}
    for t in topics:
        s = str(t.get("status") or "unknown")
        by_status[s] = by_status.get(s, 0) + 1
    return emit({
        "ok": True,
        "workspace": str(args.workspace),
        "catalog_topics": len(topics),
        "catalog_status": by_status,
        "queue_candidates": len(queue.get("candidates", [])),
        "used_topics": len(used.get("topics", [])),
        "packs": packs,
        "providers": {
            "offline_blueprint": "available",
            "network_research": "disabled by default; pass --network to opt in",
            "external_llm": provider_status(args.workspace, check_auth=False),
        },
    }, 0)


def cmd_run(args: argparse.Namespace) -> int:
    steps: list[dict[str, Any]] = []
    disc = discover(args.workspace)
    steps.append({"step": "discover", "ok": disc.get("ok"), "added": len(disc.get("added", []))})
    rr = research_topic(args.workspace, args.slug, allow_network=args.network)
    steps.append({"step": "research", "ok": rr.get("ok"), "detail": rr})
    if not rr.get("ok"):
        return emit({"ok": False, "steps": steps}, 2)
    ar = author_topic(args.workspace, args.slug, force=args.force)
    steps.append({"step": "author", "ok": ar.get("ok"), "detail": ar})
    if not ar.get("ok"):
        return emit({"ok": False, "steps": steps}, 2)
    vr = validate_pack_file(args.workspace / "_pipeline" / "packs" / args.slug / "script.json")
    steps.append({"step": "validate", "ok": vr.get("ok"), "errors": vr.get("errors", [])})
    return emit({"ok": all(s.get("ok") for s in steps), "steps": steps}, 0 if all(s.get("ok") for s in steps) else 2)


def cmd_queue_refresh(args: argparse.Namespace) -> int:
    return emit(refresh_queue_pack_status(args.workspace), 0)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MFM offline-first creative engine")
    p.add_argument("--workspace", type=Path, default=default_workspace())
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("discover"); sp.set_defaults(func=cmd_discover)
    sp = sub.add_parser("research"); sp.add_argument("--slug", required=True); sp.add_argument("--network", action="store_true"); sp.set_defaults(func=cmd_research)
    sp = sub.add_parser("author"); sp.add_argument("--slug", required=True); sp.add_argument("--force", action="store_true"); sp.add_argument("--network", action="store_true"); sp.add_argument("--validate-only", action="store_true"); sp.set_defaults(func=cmd_author)
    sp = sub.add_parser("author-ai"); sp.add_argument("--slug", required=True); sp.add_argument("--force", action="store_true"); sp.add_argument("--validate-only", action="store_true"); sp.add_argument("--attempts", type=int, default=None); sp.set_defaults(func=cmd_author_ai)
    sp = sub.add_parser("provider-status"); sp.add_argument("--no-auth", action="store_true"); sp.set_defaults(func=cmd_provider_status)
    sp = sub.add_parser("provider-init"); sp.add_argument("--force", action="store_true"); sp.set_defaults(func=cmd_provider_init)
    sp = sub.add_parser("validate-pack"); g = sp.add_mutually_exclusive_group(required=True); g.add_argument("--slug"); g.add_argument("--pack"); sp.set_defaults(func=cmd_validate_pack)
    sp = sub.add_parser("validate-all"); sp.set_defaults(func=cmd_validate_all)
    sp = sub.add_parser("qc"); sp.add_argument("--output", required=True); sp.add_argument("--no-report", action="store_true"); sp.add_argument("--no-contact-sheet", action="store_true"); sp.set_defaults(func=cmd_qc)
    sp = sub.add_parser("status"); sp.set_defaults(func=cmd_status)
    sp = sub.add_parser("run"); sp.add_argument("--slug", required=True); sp.add_argument("--force", action="store_true"); sp.add_argument("--network", action="store_true"); sp.set_defaults(func=cmd_run)
    sp = sub.add_parser("queue-refresh"); sp.set_defaults(func=cmd_queue_refresh)
    sp = sub.add_parser("auto-topics"); sp.add_argument("--count", type=int, default=3); sp.add_argument("--category", default=""); sp.add_argument("--dry", action="store_true"); sp.set_defaults(func=cmd_auto_topics)
    return p


def main(argv: list[str] | None = None) -> int:
    # Windows consoles often start with a legacy code page. JSON output must stay
    # valid UTF-8 so Urdu titles are not replaced or lost.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.workspace = args.workspace.resolve()
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 99


if __name__ == "__main__":
    sys.exit(main())
