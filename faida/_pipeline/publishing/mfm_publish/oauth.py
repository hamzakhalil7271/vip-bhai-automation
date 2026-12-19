from __future__ import annotations

import base64
import hashlib
import os
import secrets
import urllib.parse
from pathlib import Path
from typing import Any

from . import credstore, dpapi
from .util import Transport, now_iso, read_json

AUTH = {
    "youtube": {
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "client_id_env": "MFM_GOOGLE_CLIENT_ID",
        "client_secret_env": "MFM_GOOGLE_CLIENT_SECRET",
        "redirect_env": "MFM_GOOGLE_REDIRECT_URI",
        "default_redirect": "http://localhost:8765/oauth2callback",
        "pkce": True,
        # Google only returns a refresh token when offline access is requested
        # and consent is forced, otherwise automation dies after one hour.
        "auth_params": {"access_type": "offline", "prompt": "consent",
                        "include_granted_scopes": "true"},
    },
    "facebook": {
        "authorize": "https://www.facebook.com/v21.0/dialog/oauth",
        "token": "https://graph.facebook.com/v21.0/oauth/access_token",
        "client_id_env": "MFM_META_APP_ID",
        "client_secret_env": "MFM_META_APP_SECRET",
        "redirect_env": "MFM_META_REDIRECT_URI",
        "default_redirect": "http://localhost:8765/meta-callback",
        "pkce": False,
        "long_lived": True,
    },
    "instagram": {
        "authorize": "https://www.facebook.com/v21.0/dialog/oauth",
        "token": "https://graph.facebook.com/v21.0/oauth/access_token",
        "client_id_env": "MFM_META_APP_ID",
        "client_secret_env": "MFM_META_APP_SECRET",
        "redirect_env": "MFM_META_REDIRECT_URI",
        "default_redirect": "http://localhost:8765/meta-callback",
        "pkce": False,
        "long_lived": True,
    },
    "tiktok": {
        "authorize": "https://www.tiktok.com/v2/auth/authorize/",
        "token": "https://open.tiktokapis.com/v2/oauth/token/",
        "client_id_env": "MFM_TIKTOK_CLIENT_KEY",
        "client_secret_env": "MFM_TIKTOK_CLIENT_SECRET",
        "redirect_env": "MFM_TIKTOK_REDIRECT_URI",
        "default_redirect": "http://localhost:8765/tiktok-callback",
        "pkce": True,
    },
    # LinkedIn "Share on LinkedIn" + "Sign In with LinkedIn using OpenID Connect"
    # (both self-serve). Token endpoint only accepts form bodies. Standard apps
    # get a 60-day access token and no refresh token.
    "linkedin": {
        "authorize": "https://www.linkedin.com/oauth/v2/authorization",
        "token": "https://www.linkedin.com/oauth/v2/accessToken",
        "client_id_env": "MFM_LINKEDIN_CLIENT_ID",
        "client_secret_env": "MFM_LINKEDIN_CLIENT_SECRET",
        "redirect_env": "MFM_LINKEDIN_REDIRECT_URI",
        "default_redirect": "http://localhost:8765/linkedin-callback",
        "pkce": False,
        "form_token": True,
    },
}

LINKEDIN_USERINFO = "https://api.linkedin.com/v2/userinfo"

GRAPH_BASE = "https://graph.facebook.com/v21.0"
TIKTOK_CREATOR_INFO = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
APP_CREDENTIALS_DIR = "_state/publishing/app-credentials"


class MissingCredentials(RuntimeError):
    pass


def platform_auth(platform: str) -> dict[str, Any]:
    if platform not in AUTH:
        raise KeyError(f"unknown platform: {platform}")
    return AUTH[platform]


def credentials(platform: str) -> tuple[str, str, str]:
    """Client id/secret/redirect for a platform.

    Environment variables win. A DPAPI-encrypted per-user store is the fallback
    so an imported client-secret file can be deleted after setup.
    """
    cfg = platform_auth(platform)
    cid = os.environ.get(cfg["client_id_env"], "").strip() or credstore.get(platform, "client_id")
    secret = os.environ.get(cfg["client_secret_env"], "").strip() or credstore.get(platform, "client_secret")
    redirect = effective_redirect(platform)
    if not cid or not secret:
        raise MissingCredentials(
            f"{platform}: set {cfg['client_id_env']} and {cfg['client_secret_env']} in the environment "
            f"or import the client-secret file into the DPAPI store"
        )
    return cid, secret, redirect


def effective_redirect(platform: str) -> str:
    cfg = platform_auth(platform)
    return (os.environ.get(cfg["redirect_env"], "").strip()
            or credstore.get(platform, "redirect_uri")
            or cfg["default_redirect"])


def credential_source(platform: str, field: str) -> str:
    """Where a credential comes from, for reporting. Never returns the value."""
    env_name = platform_auth(platform)["client_id_env" if field == "client_id" else "client_secret_env"]
    if os.environ.get(env_name, "").strip():
        return "environment"
    if credstore.present(platform, field):
        return "dpapi"
    return ""


def credential_present(platform: str, field: str) -> bool:
    return bool(credential_source(platform, field))


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii").rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


def authorization_url(platform: str, scopes: list[str], state: str | None = None,
                      code_challenge: str | None = None) -> dict[str, Any]:
    cid, _, redirect = credentials(platform)
    cfg = platform_auth(platform)
    state = state or secrets.token_urlsafe(24)
    params = {
        "client_id": cid,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
    }
    for key, value in (cfg.get("auth_params") or {}).items():
        params.setdefault(key, value)
    if platform == "tiktok":
        params["client_key"] = params.pop("client_id")
        params["scope"] = ",".join(scopes)
    if cfg["pkce"] and code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return {"url": cfg["authorize"] + "?" + urllib.parse.urlencode(params), "state": state, "redirect_uri": redirect}


def exchange_code(platform: str, code: str, code_verifier: str | None = None,
                  transport: Transport | None = None) -> dict[str, Any]:
    cid, secret, redirect = credentials(platform)
    cfg = platform_auth(platform)
    transport = transport or Transport()
    body: dict[str, Any] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect,
    }
    if platform == "tiktok":
        body.update({"client_key": cid, "client_secret": secret})
    else:
        body.update({"client_id": cid, "client_secret": secret})
    if cfg["pkce"] and code_verifier:
        body["code_verifier"] = code_verifier
    status, data = transport.request_json("POST", cfg["token"], body=body,
                                          form=bool(cfg.get("form_token")))
    if status >= 400 or "access_token" not in data:
        raise RuntimeError(f"{platform} token exchange failed: http={status} {data.get('error_description') or data.get('error') or ''}")
    data["obtained_at"] = now_iso()
    data["expires_at_epoch"] = _expiry(data)
    return data


def refresh_token(platform: str, token: dict[str, Any], transport: Transport | None = None) -> dict[str, Any]:
    cid, secret, _ = credentials(platform)
    cfg = platform_auth(platform)
    transport = transport or Transport()
    if platform in {"facebook", "instagram"}:
        # Meta has no refresh_token grant: a valid long-lived token is swapped
        # for a fresh 60-day token, then the Page token is re-read.
        fresh = exchange_long_lived(platform, token, transport)
        page = fetch_page_token(platform, fresh, transport)
        fresh.update(page)
        return fresh
    refresh = token.get("refresh_token")
    if not refresh:
        raise RuntimeError(f"{platform}: no refresh_token; re-run authorization")
    body: dict[str, Any] = {"grant_type": "refresh_token", "refresh_token": refresh}
    if platform == "tiktok":
        body.update({"client_key": cid, "client_secret": secret})
    else:
        body.update({"client_id": cid, "client_secret": secret})
    status, data = transport.request_json("POST", cfg["token"], body=body,
                                          form=bool(cfg.get("form_token")))
    if status >= 400 or "access_token" not in data:
        raise RuntimeError(f"{platform} refresh failed: http={status}")
    data["obtained_at"] = now_iso()
    data["expires_at_epoch"] = _expiry(data)
    if "refresh_token" not in data:
        data["refresh_token"] = refresh
    return data


def _expiry(data: dict[str, Any]) -> float:
    import time

    ttl = data.get("expires_in")
    try:
        return time.time() + float(ttl) if ttl else 0.0
    except (TypeError, ValueError):
        return 0.0


def appsecret_proof(secret: str, access_token: str) -> str:
    """Meta requires this HMAC on Graph calls made with a user/page token."""
    import hmac

    return hmac.new(secret.encode("utf-8"), access_token.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def exchange_long_lived(platform: str, token: dict[str, Any],
                        transport: Transport | None = None) -> dict[str, Any]:
    """Swap a short-lived Meta user token (~1-2 h) for a 60-day token."""
    cid, secret, _ = credentials(platform)
    cfg = platform_auth(platform)
    short = str(token.get("access_token") or "")
    if not short:
        raise RuntimeError(f"{platform}: token has no access_token")
    transport = transport or Transport()
    query = urllib.parse.urlencode({
        "grant_type": "fb_exchange_token",
        "client_id": cid,
        "client_secret": secret,
        "fb_exchange_token": short,
    })
    status, data = transport.request_json("GET", f"{cfg['token']}?{query}")
    if status >= 400 or not data.get("access_token"):
        raise RuntimeError(f"{platform} long-lived exchange failed: http={status}")
    merged = dict(token)
    merged.update(data)
    merged["obtained_at"] = now_iso()
    merged["expires_at_epoch"] = _expiry(data)
    if "refresh_token" not in merged:
        merged["refresh_token"] = token.get("refresh_token", "")
    return merged


def fetch_meta_permissions(platform: str, token: dict[str, Any],
                           transport: Transport | None = None) -> list[str]:
    """Granted permissions (Meta's token response carries no scope field)."""
    try:
        _, secret, _ = credentials(platform)
        access = str(token.get("access_token") or "")
        transport = transport or Transport()
        query = urllib.parse.urlencode({"appsecret_proof": appsecret_proof(secret, access)})
        status, data = transport.request_json(
            "GET", f"{GRAPH_BASE}/me/permissions?{query}",
            headers={"Authorization": f"Bearer {access}"})
        if status >= 400:
            return []
        return [str(p.get("permission")) for p in (data.get("data") or [])
                if p.get("status") == "granted" and p.get("permission")]
    except Exception:
        return []


def fetch_page_token(platform: str, token: dict[str, Any],
                     transport: Transport | None = None,
                     prefer_page_id: str = "") -> dict[str, Any]:
    """Turn a Meta user token into the Page token publishing actually needs.

    Returns page_id / page_name / page_token and, for Instagram, the linked
    instagram_business_account id and username.
    """
    cid, secret, _ = credentials(platform)
    access = str(token.get("access_token") or "")
    if not access:
        raise RuntimeError(f"{platform}: token has no access_token")
    transport = transport or Transport()
    query = urllib.parse.urlencode({
        "fields": "id,name,access_token,instagram_business_account{id,username}",
        "limit": 100,
        "appsecret_proof": appsecret_proof(secret, access),
    })
    status, data = transport.request_json("GET", f"{GRAPH_BASE}/me/accounts?{query}",
                                          headers={"Authorization": f"Bearer {access}"})
    if status >= 400:
        err = data.get("error") if isinstance(data, dict) else None
        msg = str(err.get("message") if isinstance(err, dict) else (err or ""))[:200]
        raise RuntimeError(f"{platform} /me/accounts failed: http={status} {msg}")
    pages = [p for p in (data.get("data") or []) if p.get("access_token")]
    if not pages:
        raise RuntimeError(
            f"{platform}: no Facebook Page with a page token was returned. "
            "The account must own or manage a Page and grant pages_show_list."
        )
    chosen = None
    if prefer_page_id:
        chosen = next((p for p in pages if str(p.get("id")) == str(prefer_page_id)), None)
    if chosen is None and platform == "instagram":
        chosen = next((p for p in pages if p.get("instagram_business_account")), None)
    if chosen is None:
        chosen = pages[0]
    ig = chosen.get("instagram_business_account") or {}
    if platform == "instagram" and not ig.get("id"):
        raise RuntimeError(
            "instagram: the selected Page has no linked Instagram professional account. "
            "Link a Creator/Business Instagram account to the Page first."
        )
    return {
        "page_id": str(chosen.get("id") or ""),
        "page_name": str(chosen.get("name") or ""),
        "page_token": str(chosen.get("access_token") or ""),
        "ig_user_id": str(ig.get("id") or ""),
        "ig_username": str(ig.get("username") or ""),
    }


def fetch_creator_info(token: dict[str, Any],
                       transport: Transport | None = None,
                       endpoint: str = "") -> dict[str, Any]:
    """TikTok requires this query before a Direct Post."""
    transport = transport or Transport()
    status, data = transport.request_json(
        "POST", endpoint or TIKTOK_CREATOR_INFO,
        headers={"Authorization": f"Bearer {token.get('access_token', '')}"},
        body={})
    if status >= 400:
        raise RuntimeError(f"tiktok creator_info failed: http={status}")
    inner = data.get("data") or {}
    if not inner:
        raise RuntimeError(f"tiktok creator_info returned no data: {str(data)[:200]}")
    return {
        "creator_username": str(inner.get("creator_username") or ""),
        "creator_nickname": str(inner.get("creator_nickname") or ""),
        "privacy_level_options": list(inner.get("privacy_level_options") or []),
        "max_video_post_duration_sec": inner.get("max_video_post_duration_sec"),
    }


def enrich_token(platform: str, token: dict[str, Any],
                 transport: Transport | None = None,
                 prefer_page_id: str = "") -> dict[str, Any]:
    """Post-exchange enrichment so the stored token can actually publish."""
    import os

    if platform in {"facebook", "instagram"}:
        if platform_auth(platform).get("long_lived"):
            token = exchange_long_lived(platform, token, transport)
        page = fetch_page_token(platform, token, transport,
                                prefer_page_id=prefer_page_id
                                or os.environ.get("MFM_FB_PAGE_ID", "").strip())
        token.update(page)
        if not token.get("scope"):
            granted = fetch_meta_permissions(platform, token, transport)
            if granted:
                token["scope"] = " ".join(granted)
    elif platform == "tiktok":
        token.update(fetch_creator_info(token, transport))
    elif platform == "linkedin":
        token.update(fetch_linkedin_member(token, transport))
    return token


def fetch_linkedin_member(token: dict[str, Any],
                          transport: Transport | None = None) -> dict[str, Any]:
    """OpenID userinfo -> the member URN that owns uploaded videos and posts."""
    transport = transport or Transport()
    status, data = transport.request_json(
        "GET", LINKEDIN_USERINFO,
        headers={"Authorization": f"Bearer {token.get('access_token', '')}"})
    if status >= 400 or not data.get("sub"):
        raise RuntimeError(
            f"linkedin userinfo failed: http={status}. Add the product "
            "'Sign In with LinkedIn using OpenID Connect' to the app and reconnect.")
    return {"person_urn": f"urn:li:person:{data['sub']}",
            "member_name": str(data.get("name") or "")}


def token_path(workspace: Path, tokens_dir: str, platform: str) -> Path:
    return workspace / tokens_dir / f"{platform}.json"


def load(workspace: Path, tokens_dir: str, platform: str) -> dict[str, Any] | None:
    return dpapi.load_token(token_path(workspace, tokens_dir, platform))


def save(workspace: Path, tokens_dir: str, platform: str, token: dict[str, Any]) -> Path:
    path = token_path(workspace, tokens_dir, platform)
    dpapi.save_token(path, token)
    return path


def status(workspace: Path, tokens_dir: str, platform: str) -> dict[str, Any]:
    import time

    token = load(workspace, tokens_dir, platform)
    if not token:
        return {"present": False, "expired": None, "scopes": None}
    exp = float(token.get("expires_at_epoch") or 0)
    return {
        "present": True,
        "expired": bool(exp and time.time() >= exp),
        "expires_in_seconds": int(exp - time.time()) if exp else None,
        "scopes": token.get("scope"),
        "refreshable": bool(token.get("refresh_token")) or platform in {"facebook", "instagram"},
    }
