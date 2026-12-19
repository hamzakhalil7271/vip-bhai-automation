from __future__ import annotations

import argparse
import html
import json
import re
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import date as _date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import media, metadata, oauth, publisher
from .util import atomic_write_json, now_iso, read_json

DEFAULT_WORKSPACE = Path(r"D:\Documents\1 min Codex videos")


def emit(obj, code: int = 0) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    return code


def _platforms(cfg: dict, raw: str) -> list[str]:
    if raw:
        return [p.strip() for p in raw.split(",") if p.strip()]
    return [p for p, c in (cfg.get("platforms") or {}).items() if c.get("enabled", True)]


def cmd_status(args) -> int:
    return emit(publisher.status(args.workspace))


def cmd_dry_run(args) -> int:
    cfg = publisher.load_config(args.workspace)
    res = publisher.run(args.workspace, args.date, args.slot, _platforms(cfg, args.platforms), live=False)
    return emit(res, 0 if res.get("ok") else 1)


def cmd_live(args) -> int:
    cfg = publisher.load_config(args.workspace)
    try:
        res = publisher.run(args.workspace, args.date, args.slot, _platforms(cfg, args.platforms),
                            live=True, confirm_live=args.confirm_live)
    except publisher.GateError as exc:
        return emit({"ok": False, "blocked": True, "reason": str(exc)}, 3)
    return emit(res, 0 if res.get("ok") else 1)


def cmd_verify(args) -> int:
    cfg = publisher.load_config(args.workspace)
    res = publisher.run(args.workspace, args.date, args.slot, _platforms(cfg, args.platforms),
                        live=True, confirm_live=True, verify_only=True)
    return emit(res, 0 if res.get("ok") else 1)


def cmd_recover(args) -> int:
    res = publisher.recover(args.workspace)
    return emit(res, 0 if res.get("ok") else 1)


def cmd_posts(args) -> int:
    path = publisher.posts_path(args.workspace, args.date, args.slot)
    doc = read_json(path, None)
    if not doc:
        return emit({"ok": False, "reason": "no posts file", "path": str(path)}, 2)
    return emit({"ok": True, "path": str(path), "posts": doc})


def cmd_metadata(args) -> int:
    marker = publisher.load_marker(args.workspace, args.date, args.slot)
    slug = publisher.marker_slug(marker)
    payloads = metadata.build_platform_payloads(args.workspace, marker, slug)
    return emit({"ok": True, "slug": slug, "platforms": metadata.summary(payloads),
                 "payloads": payloads})


def cmd_media_check(args) -> int:
    cfg = publisher.load_config(args.workspace)
    try:
        info = media.publish_media(args.workspace, cfg, args.video, args.sha256 or "")
        return emit({"ok": True, **info})
    except media.MediaHostError as exc:
        return emit({"ok": False, "reason": str(exc)}, 2)


def _present(name: str) -> bool:
    import os

    return bool(os.environ.get(name, "").strip())


def _norm_scopes(raw) -> list[str]:
    if isinstance(raw, list):
        items = [str(x) for x in raw]
    else:
        items = re.split(r"[,\s]+", str(raw or ""))
    return [x for x in (i.strip() for i in items) if x]


def _media_readiness(cfg: dict) -> dict:
    import os

    host = cfg.get("media_host") or {}
    backend = str(host.get("backend") or "explicit").lower()
    missing: list[str] = []
    if backend == "s3":
        for name in ("MFM_S3_ENDPOINT", "MFM_S3_ACCESS_KEY", "MFM_S3_SECRET_KEY"):
            if not _present(name):
                missing.append(name)
        for key in ("bucket", "public_base"):
            if not str(host.get(key) or "").strip():
                missing.append(f"media_host.{key}")
        automatable = not missing
    elif backend == "http":
        if not (_present("MFM_MEDIA_UPLOAD_URL") or str(host.get("upload_url") or "").strip()):
            missing.append("MFM_MEDIA_UPLOAD_URL")
        automatable = not missing
    elif backend == "static":
        if not str(host.get("public_base") or "").strip():
            missing.append("media_host.public_base")
        automatable = not missing
    else:
        automatable = False
        if not _present("MFM_PUBLIC_VIDEO_URL"):
            missing.append("MFM_PUBLIC_VIDEO_URL")
    return {
        "backend": backend,
        "automatable": automatable,
        "single_video_url": backend == "explicit",
        "missing": missing,
        "note": ("explicit MFM_PUBLIC_VIDEO_URL points at one file only; daily "
                 "automation needs an upload backend (s3/http/static)"
                 if backend == "explicit" else ""),
    }


def doctor(workspace: Path) -> dict:
    """Per-platform readiness without ever printing a secret value."""
    cfg = publisher.load_config(workspace)
    media_info = _media_readiness(cfg)
    out: dict[str, dict] = {}
    for platform, plat in (cfg.get("platforms") or {}).items():
        auth = oauth.platform_auth(platform)
        required = _norm_scopes(plat.get("scopes") or [])
        checks: dict[str, object] = {
            "client_id_env": auth["client_id_env"],
            "client_secret_env": auth["client_secret_env"],
            "client_id_present": oauth.credential_present(platform, "client_id"),
            "client_secret_present": oauth.credential_present(platform, "client_secret"),
            "client_id_source": oauth.credential_source(platform, "client_id"),
            "client_secret_source": oauth.credential_source(platform, "client_secret"),
            "redirect_uri": oauth.effective_redirect(platform),
            "required_scopes": required,
        }
        reasons: list[str] = []
        status = ""
        if not (checks["client_id_present"] and checks["client_secret_present"]):
            status = "BLOCKED"
            reasons.append("developer app client id/secret not in the environment or DPAPI store")
        token = oauth.load(workspace, str(cfg["tokens"]), platform)
        checks["token_present"] = bool(token)
        granted = _norm_scopes((token or {}).get("scope"))
        checks["granted_scopes"] = granted
        missing_scopes = [s for s in required if s not in granted] if token else required
        checks["missing_scopes"] = missing_scopes
        checks["refreshable"] = (bool((token or {}).get("refresh_token"))
                                 or platform in {"facebook", "instagram"})
        if token:
            exp = float(token.get("expires_at_epoch") or 0)
            checks["expired"] = bool(exp and time.time() >= exp)
        if status != "BLOCKED":
            if not token:
                status = "NEEDS_MY_LOGIN"
                reasons.append("no DPAPI token yet: run the connect flow")
            elif checks.get("expired") and not checks["refreshable"]:
                status = "NEEDS_MY_LOGIN"
                reasons.append("token expired and cannot be refreshed: reconnect")
            elif missing_scopes:
                status = "NEEDS_APP_APPROVAL"
                reasons.append("app has not been approved for: " + ", ".join(missing_scopes))
            else:
                status = "READY"
        if platform in {"facebook", "instagram"} and token:
            checks["page_id"] = str(token.get("page_id") or "")
            checks["page_name"] = str(token.get("page_name") or "")
            checks["page_token_present"] = bool(token.get("page_token"))
            if status == "READY" and not checks["page_token_present"]:
                status = "NEEDS_MY_LOGIN"
                reasons.append("Page access token missing: rerun connect so /me/accounts is exchanged")
        if platform == "instagram":
            checks["ig_user_id"] = str((token or {}).get("ig_user_id") or "")
            checks["ig_username"] = str((token or {}).get("ig_username") or "")
            checks["media_host"] = media_info
            upload_mode = str(plat.get("upload_mode") or "auto").lower()
            checks["upload_mode"] = upload_mode
            if token and not checks["ig_user_id"]:
                status = "NEEDS_MY_LOGIN"
                reasons.append("no Instagram professional account linked to the Page")
            # resumable mode uploads from this laptop: no public host needed
            if status == "READY" and upload_mode == "url" and not media_info["automatable"]:
                status = "BLOCKED"
                reasons.append("public HTTPS media host not configured for daily uploads")
        if platform == "tiktok" and token:
            checks["privacy_level_options"] = (token or {}).get("privacy_level_options") or []
            checks["creator_username"] = str((token or {}).get("creator_username") or "")
            configured = str(plat.get("privacy_level") or "SELF_ONLY")
            if status == "READY" and checks["privacy_level_options"] and \
                    configured not in checks["privacy_level_options"]:
                status = "BLOCKED"
                reasons.append(f"privacy_level {configured} is not allowed for this creator")
        # Google OAuth apps left in "Testing" lose their refresh token 7 days after login.
        max_days = float(plat.get("refresh_token_max_days") or 0)
        if token and max_days:
            since = float(token.get("authorized_at_epoch") or 0)
            if since:
                left = max_days - (time.time() - since) / 86400
                checks["days_until_reconnect"] = round(left, 1)
                if left <= 0:
                    status = "NEEDS_MY_LOGIN"
                    reasons.append("login is older than 7 days (Google app in Testing): run connect again")
                elif left < 2:
                    reasons.append(f"login expires in {left:.1f} days (Google app in Testing): run connect again")
        if platform == "linkedin" and token:
            checks["person_urn_present"] = bool(token.get("person_urn"))
            checks["member_name"] = str(token.get("member_name") or "")
            if status == "READY" and not checks["person_urn_present"]:
                status = "NEEDS_MY_LOGIN"
                reasons.append("member id missing: add 'Sign In with LinkedIn using OpenID Connect' and reconnect")
            if token and float(token.get("expires_at_epoch") or 0):
                days = (float(token["expires_at_epoch"]) - time.time()) / 86400
                checks["days_until_reconnect"] = round(days, 1)
                if 0 < days < 7:
                    reasons.append(f"LinkedIn login expires in {days:.0f} days: run connect again")
        out[platform] = {
            "status": status,
            "enabled": bool(plat.get("enabled", True)),
            "reasons": reasons,
            "checks": checks,
        }
    gates = publisher.gate_reasons(workspace, False)
    return {"ok": True, "live": cfg.get("live") is True,
            "dry_run": cfg.get("dry_run") is not False,
            "gates_closed_because": gates,
            "media_host": media_info,
            "platforms": out}


def _finish_exchange(workspace: Path, cfg: dict, platform: str, code: str,
                     verifier: str | None) -> dict:
    token = oauth.exchange_code(platform, code, code_verifier=verifier)
    token["authorized_at"] = now_iso()
    token["authorized_at_epoch"] = time.time()
    oauth.save(workspace, str(cfg["tokens"]), platform, token)
    try:
        token = oauth.enrich_token(platform, token)
        path = oauth.save(workspace, str(cfg["tokens"]), platform, token)
    except Exception as exc:
        return {
            "ok": False, "partial": True, "platform": platform, "token_saved": True,
            "reason": f"{type(exc).__name__}: {exc}",
            "next": ("the login succeeded but the account still needs a Page token or "
                     "creator info; fix the account/app issue and rerun connect"),
        }
    return {
        "ok": True, "platform": platform, "token_file": str(path),
        "scopes": token.get("scope"),
        "expires_in": token.get("expires_in"),
        "refreshable": bool(token.get("refresh_token")),
        "page_id": token.get("page_id", ""),
        "page_name": token.get("page_name", ""),
        "ig_user_id": token.get("ig_user_id", ""),
        "creator_username": token.get("creator_username", ""),
        "privacy_level_options": token.get("privacy_level_options", []),
        "note": "token is DPAPI-protected for the current Windows user",
    }


def _wait_for_code(auth_url: str, redirect_uri: str, state: str,
                   timeout: float = 300.0, open_browser: bool = True) -> dict:
    parsed = urllib.parse.urlsplit(redirect_uri)
    bind_host = "127.0.0.1"
    port = parsed.port or 80
    path = parsed.path or "/"
    box: dict[str, str] = {"code": "", "error": ""}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # keep the console clean
            return

        def do_GET(self) -> None:
            parts = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parts.query)
            is_callback = parts.path == path and bool(
                query.get("code") or query.get("error") or query.get("state"))
            if parts.path == "/" and not is_callback:
                # Friendly entry point: the long Google URL stays clickable and
                # the user never has to copy it out of the console.
                link = html.escape(auth_url, quote=True)
                body = ("<!doctype html><html><head><meta charset='utf-8'>"
                        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                        f"<meta http-equiv='refresh' content='1;url={link}'>"
                        "<title>Faida Funda PK - account connect</title>"
                        "<style>body{font:15px/1.5 'Segoe UI',system-ui,sans-serif;"
                        "max-width:640px;margin:48px auto;padding:0 20px;color:#1b1f24}"
                        "a{display:inline-block;background:#1a73e8;color:#fff;"
                        "padding:10px 18px;border-radius:8px;text-decoration:none}</style>"
                        "</head><body><h2>Faida Funda PK - account connect</h2>"
                        "<p>Login page automatically khul raha hai. "
                        "Agar na khule to neeche wala button dabayein.</p>"
                        f"<p><a href='{link}'>Continue to login</a></p>"
                        "<p style='color:#5f6368;font-size:13px'>Yeh page sirf is machine "
                        "par (127.0.0.1) chalta hai.</p></body></html>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parts.path != path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"not found")
                return
            if query.get("error"):
                box["error"] = str(query["error"][0])
            elif not query.get("code"):
                box["error"] = "callback had no code"
            elif str(query.get("state", [""])[0]) != state:
                box["error"] = "state mismatch (possible CSRF); retry the connect flow"
            else:
                box["code"] = str(query["code"][0])
            ok = bool(box["code"])
            body = ("<html><body style='font-family:Segoe UI,sans-serif'>"
                    "<h2>Faida Funda PK</h2><p>" +
                    ("Authorization received. You can close this window." if ok
                     else "Authorization failed. Check the terminal for the exact reason.") +
                    "</p></body></html>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

    try:
        httpd = ThreadingHTTPServer((bind_host, port), Handler)
    except OSError as exc:
        return {"code": "", "error": f"cannot bind {bind_host}:{port}: {exc}"}
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        if open_browser:
            webbrowser.open(auth_url)
        done.wait(timeout)
    finally:
        httpd.shutdown()
        httpd.server_close()
    if not box["code"] and not box["error"]:
        box["error"] = f"timed out after {int(timeout)}s waiting for the browser callback"
    return box


def cmd_doctor(args) -> int:
    return emit(doctor(args.workspace))


def cmd_connect(args) -> int:
    cfg = publisher.load_config(args.workspace)
    platform = args.platform
    plat_cfg = cfg["platforms"].get(platform) or {}
    # optional scopes (e.g. business_management for Business-owned Pages) are
    # requested at login but never required by the doctor.
    scopes = list(plat_cfg.get("scopes") or []) + [s for s in (plat_cfg.get("optional_scopes") or []) if s not in (plat_cfg.get("scopes") or [])]
    verifier = challenge = None
    if oauth.platform_auth(platform)["pkce"]:
        verifier, challenge = oauth.pkce_pair()
    info = oauth.authorization_url(platform, scopes, code_challenge=challenge)
    if verifier:
        pending = args.workspace / "_state" / "publishing" / "oauth-pending" / f"{platform}.json"
        from . import dpapi
        dpapi.save_token(pending, {"verifier": verifier, "state": info["state"],
                                   "created": now_iso()})
    # The URL is public (client_id + scopes); it lets the UI open the exact
    # pending flow without printing any secret or starting a second flow.
    atomic_write_json(
        args.workspace / "_state" / "publishing" / "oauth-pending" / f"{platform}-connect.json",
        {"platform": platform, "authorization_url": info["url"],
         "redirect_uri": info["redirect_uri"], "state": info["state"],
         "created": now_iso()})
    box = _wait_for_code(info["url"], info["redirect_uri"], info["state"],
                         timeout=float(args.timeout), open_browser=not args.no_browser)
    if not box["code"]:
        return emit({"ok": False, "blocked": True, "platform": platform,
                     "reason": box["error"],
                     "authorization_url": info["url"]}, 2)
    res = _finish_exchange(args.workspace, cfg, platform, box["code"], verifier)
    return emit(res, 0 if res.get("ok") else 2)


def cmd_authorize(args) -> int:
    cfg = publisher.load_config(args.workspace)
    platform = args.platform
    plat_cfg = cfg["platforms"].get(platform) or {}
    # optional scopes (e.g. business_management for Business-owned Pages) are
    # requested at login but never required by the doctor.
    scopes = list(plat_cfg.get("scopes") or []) + [s for s in (plat_cfg.get("optional_scopes") or []) if s not in (plat_cfg.get("scopes") or [])]
    verifier = challenge = None
    if oauth.platform_auth(platform)["pkce"]:
        verifier, challenge = oauth.pkce_pair()
    info = oauth.authorization_url(platform, scopes, code_challenge=challenge)
    if verifier:
        pending = args.workspace / "_state" / "publishing" / "oauth-pending" / f"{platform}.json"
        from . import dpapi
        dpapi.save_token(pending, {"verifier": verifier, "state": info["state"], "created": now_iso()})
    return emit({
        "ok": True,
        "platform": platform,
        "authorization_url": info["url"],
        "redirect_uri": info["redirect_uri"],
        "scopes": scopes,
        "next": f"open the URL, approve, then run: publish.ps1 exchange -Platform {platform} -Code <code>",
        "note": "client secrets are read from environment variables and are never stored in this repo",
    })


def cmd_exchange(args) -> int:
    cfg = publisher.load_config(args.workspace)
    platform = args.platform
    pending_path = args.workspace / "_state" / "publishing" / "oauth-pending" / f"{platform}.json"
    from . import dpapi
    pending = dpapi.load_token(pending_path) or {}
    verifier = pending.get("verifier") if oauth.platform_auth(platform)["pkce"] else None
    res = _finish_exchange(args.workspace, cfg, platform, args.code, verifier)
    return emit(res, 0 if res.get("ok") else 2)


def cmd_refresh(args) -> int:
    cfg = publisher.load_config(args.workspace)
    platform = args.platform
    token = oauth.load(args.workspace, str(cfg["tokens"]), platform)
    if not token:
        return emit({"ok": False, "reason": "no token"}, 2)
    fresh = oauth.refresh_token(platform, token)
    path = oauth.save(args.workspace, str(cfg["tokens"]), platform, fresh)
    return emit({"ok": True, "platform": platform, "token_file": str(path),
                 "expires_in": fresh.get("expires_in")})


def cmd_tokens(args) -> int:
    cfg = publisher.load_config(args.workspace)
    return emit({"ok": True, "tokens": {
        p: oauth.status(args.workspace, str(cfg["tokens"]), p) for p in (cfg.get("platforms") or {})
    }})


def _loopback_redirect(platform: str, uris: list[str]) -> str:
    """Pick the redirect to import.

    A registered loopback URI with an explicit port wins. Google's Desktop
    clients otherwise accept any loopback port, so fall back to 127.0.0.1 on
    the port this pipeline already uses (avoids localhost/IPv6 surprises).
    """
    for uri in uris:
        if not isinstance(uri, str):
            continue
        try:
            parts = urllib.parse.urlsplit(uri.strip())
            if parts.scheme == "http" and parts.port and parts.hostname in ("localhost", "127.0.0.1", "::1"):
                return uri.strip()
        except ValueError:
            continue
    default = oauth.platform_auth(platform)["default_redirect"]
    try:
        port = urllib.parse.urlsplit(default).port or 8765
    except ValueError:
        port = 8765
    return f"http://127.0.0.1:{port}/"


def cmd_import_credentials(args) -> int:
    """Import a Google client-secret JSON into the DPAPI store.

    Accepts only the documented key fields, never echoes the secret, and
    leaves the source file untouched.
    """
    from . import credstore

    platform = args.platform
    src = Path(args.file).expanduser()
    if not src.is_file():
        return emit({"ok": False, "blocked": True,
                     "reason": f"credential file not found: {src}"}, 2)
    doc = read_json(src, None)
    if not isinstance(doc, dict):
        return emit({"ok": False, "blocked": True,
                     "reason": "credential file is not valid JSON"}, 2)
    node = doc.get("installed") or doc.get("web") or {}
    if not isinstance(node, dict):
        node = {}
    if not node and ("client_id" in doc or "client_secret" in doc):
        node = doc
    cid = str(node.get("client_id") or "").strip()
    secret = str(node.get("client_secret") or "").strip()
    if not cid or not secret:
        return emit({"ok": False, "blocked": True,
                     "reason": "JSON has no client_id/client_secret (expected an "
                               "'installed' Desktop client file)"}, 2)
    redirect = _loopback_redirect(platform, list(node.get("redirect_uris") or []))
    path = credstore.save(platform, {
        "client_id": cid,
        "client_secret": secret,
        "redirect_uri": redirect,
        "project_id": str(node.get("project_id") or ""),
        "source": "google-client-secret-json",
        "imported_at": now_iso(),
    })
    return emit({
        "ok": True,
        "platform": platform,
        "auth_type": "installed" if doc.get("installed") else (
            "web" if doc.get("web") else "flat"),
        "project_id": str(node.get("project_id") or ""),
        "client_id_prefix": cid.split("-")[0][:16],
        "redirect_uri": redirect,
        "store": str(path),
        "protection": "Windows DPAPI (current user)",
        "secret_printed": False,
        "note": "the downloaded JSON can be deleted once the token connects",
    })


META_PLATFORMS = ("facebook", "instagram")


def cmd_set_app_keys(args) -> int:
    """Store an app's client id/secret in the DPAPI store.

    The values come from MFM_SETKEY_CLIENT_ID / MFM_SETKEY_CLIENT_SECRET, which
    set-app-keys.ps1 fills from a masked prompt for this one process only.
    Nothing is printed except which platforms were stored.
    """
    import os

    from . import credstore

    cid = os.environ.get("MFM_SETKEY_CLIENT_ID", "").strip()
    secret = os.environ.get("MFM_SETKEY_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        return emit({"ok": False, "blocked": True, "reason": "client id or secret was empty"}, 2)
    targets = list(META_PLATFORMS) if args.platform in ("meta",) + META_PLATFORMS else [args.platform]
    for platform in targets:
        oauth.platform_auth(platform)
        credstore.save(platform, {"client_id": cid, "client_secret": secret,
                                  "redirect_uri": oauth.platform_auth(platform)["default_redirect"],
                                  "source": "set-app-keys", "imported_at": now_iso()})
    return emit({"ok": True, "stored_for": targets, "secret_printed": False,
                 "redirect_uri_to_register": oauth.platform_auth(targets[0])["default_redirect"]})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MFM publishing layer (dry-run by default)")
    p.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--date", default=_date.today().isoformat())
        sp.add_argument("--slot", choices=["morning", "evening"], default="morning")
        sp.add_argument("--platforms", default="")

    sp = sub.add_parser("status"); sp.set_defaults(func=cmd_status)
    sp = sub.add_parser("dry-run"); common(sp); sp.set_defaults(func=cmd_dry_run)
    sp = sub.add_parser("live"); common(sp); sp.add_argument("--confirm-live", action="store_true"); sp.set_defaults(func=cmd_live)
    sp = sub.add_parser("verify"); common(sp); sp.set_defaults(func=cmd_verify)
    sp = sub.add_parser("recover"); sp.set_defaults(func=cmd_recover)
    sp = sub.add_parser("posts"); common(sp); sp.set_defaults(func=cmd_posts)
    sp = sub.add_parser("metadata"); common(sp); sp.set_defaults(func=cmd_metadata)
    sp = sub.add_parser("media-check"); sp.add_argument("--video", required=True); sp.add_argument("--sha256", default=""); sp.set_defaults(func=cmd_media_check)
    sp = sub.add_parser("authorize"); sp.add_argument("--platform", required=True); sp.set_defaults(func=cmd_authorize)
    sp = sub.add_parser("connect"); sp.add_argument("--platform", required=True); sp.add_argument("--timeout", type=int, default=300); sp.add_argument("--no-browser", action="store_true"); sp.set_defaults(func=cmd_connect)
    sp = sub.add_parser("doctor"); sp.set_defaults(func=cmd_doctor)
    sp = sub.add_parser("exchange"); sp.add_argument("--platform", required=True); sp.add_argument("--code", required=True); sp.set_defaults(func=cmd_exchange)
    sp = sub.add_parser("refresh"); sp.add_argument("--platform", required=True); sp.set_defaults(func=cmd_refresh)
    sp = sub.add_parser("tokens"); sp.set_defaults(func=cmd_tokens)
    sp = sub.add_parser("import-credentials"); sp.add_argument("--platform", required=True); sp.add_argument("--file", required=True); sp.set_defaults(func=cmd_import_credentials)
    sp = sub.add_parser("set-app-keys"); sp.add_argument("--platform", required=True); sp.set_defaults(func=cmd_set_app_keys)
    return p


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    args.workspace = args.workspace.resolve()
    try:
        return int(args.func(args))
    except oauth.MissingCredentials as exc:
        return emit({"ok": False, "blocked": True, "reason": str(exc)}, 2)
    except Exception as exc:
        return emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 99)


if __name__ == "__main__":
    sys.exit(main())
