"""Local publishing dashboard (loopback only).

Shows real readiness per platform and can start the OAuth connect flow. It
never prints a secret: only env-var names, booleans and scope names are exposed.
"""
from __future__ import annotations

import argparse
import json
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import cli, oauth, publisher

CONNECT: dict[str, dict[str, Any]] = {}
CONNECT_LOCK = threading.Lock()

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Faida Funda PK - publishing dashboard</title>
<style>
:root{color-scheme:dark}
body{margin:0;font:15px/1.5 "Segoe UI",system-ui,sans-serif;background:#0f1115;color:#e7e9ee}
header{padding:18px 24px;border-bottom:1px solid #232733;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0;font-weight:600}
.banner{font-size:13px;padding:4px 10px;border-radius:999px;background:#1b2430;border:1px solid #2b3a4a}
main{padding:24px;display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:18px;max-width:1400px;margin:0 auto}
.card{background:#151922;border:1px solid #232733;border-radius:14px;padding:18px;display:flex;flex-direction:column;gap:12px}
.row{display:flex;justify-content:space-between;gap:12px;align-items:center}
.name{font-size:17px;font-weight:600;text-transform:capitalize}
.api{color:#8b93a7;font-size:12px}
.badge{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;letter-spacing:.03em}
.READY{background:#10351f;color:#5ee08a;border:1px solid #1d6b3a}
.NEEDS_MY_LOGIN{background:#3a2c0d;color:#ffc857;border:1px solid #7a5a12}
.NEEDS_APP_APPROVAL{background:#241a3d;color:#b79cff;border:1px solid #4a3585}
.BLOCKED{background:#3a1218;color:#ff7b8a;border:1px solid #7a2430}
ul{margin:0;padding-left:18px;color:#c3c8d4;font-size:13px}
.checks{font-size:12px;color:#8b93a7;display:grid;grid-template-columns:1fr auto;gap:2px 10px}
.ok{color:#5ee08a}.no{color:#ff7b8a}
button{cursor:pointer;border-radius:9px;border:1px solid #2f6fed;background:#2f6fed;color:#fff;padding:8px 14px;font-weight:600}
button:disabled{opacity:.4;cursor:not-allowed}
button.ghost{background:transparent;border-color:#2b3a4a;color:#c3c8d4;font-weight:500}
.note{font-size:12px;color:#8b93a7;word-break:break-word}
.err{color:#ff7b8a;font-size:12px;white-space:pre-wrap}
code{background:#0b0e14;padding:1px 5px;border-radius:5px;font-size:12px}
</style></head><body>
<header><h1>Faida Funda PK - publishing dashboard</h1><span id="gates" class="banner">loading</span>
<span id="media" class="banner">media host: ?</span>
<button class="ghost" onclick="load()">Refresh</button></header>
<main id="cards"></main>
<script>
function el(tag, cls, text){const n=document.createElement(tag); if(cls)n.className=cls; if(text!==undefined)n.textContent=text; return n;}
function check(k,v){const row=el('div','checks');row.appendChild(el('span',null,k));
  const s=el('span', v?'ok':'no', v?'yes':'no');row.appendChild(s);return row;}
async function load(){
  const r=await fetch('/api/doctor',{cache:'no-store'}); const d=await r.json();
  document.getElementById('gates').textContent =
    'dry_run=' + d.dry_run + ' · live=' + d.live + ' · gates closed';
  const m=d.media_host||{};
  document.getElementById('media').textContent =
    'media host: ' + m.backend + (m.automatable?' (automatable)':' (not automatable)');
  const cards=document.getElementById('cards'); cards.textContent='';
  for(const [name,p] of Object.entries(d.platforms)){
    const c=el('div','card');
    const head=el('div','row');
    const left=el('div'); left.appendChild(el('div','name',name)); left.appendChild(el('div','api',p.checks.required_scopes.join('  ')));
    head.appendChild(left); head.appendChild(el('span','badge '+p.status,p.status.replaceAll('_',' ')));
    c.appendChild(head);
    if(p.reasons && p.reasons.length){const ul=el('ul'); p.reasons.forEach(x=>ul.appendChild(el('li',null,x))); c.appendChild(ul);}
    const ch=el('div');
    ch.appendChild(check('client id ('+p.checks.client_id_env+')',p.checks.client_id_present));
    ch.appendChild(check('client secret ('+p.checks.client_secret_env+')',p.checks.client_secret_present));
    ch.appendChild(check('DPAPI token',p.checks.token_present));
    ch.appendChild(check('refreshable',p.checks.refreshable));
    if(name==='facebook'||name==='instagram') ch.appendChild(check('page token',!!p.checks.page_token_present));
    if(name==='instagram'){ch.appendChild(check('linked IG account',!!p.checks.ig_user_id));}
    if(name==='tiktok'){ch.appendChild(check('creator info',!!(p.checks.privacy_level_options||[]).length));}
    c.appendChild(ch);
    const actions=el('div','row');
    const btn=el('button',null,'Connect');
    btn.disabled=!p.checks.client_id_present||!p.checks.client_secret_present;
    btn.onclick=()=>connect(name);
    actions.appendChild(btn);
    const st=el('div','note',''); st.id='st-'+name; actions.appendChild(st);
    c.appendChild(actions);
    const status=el('div','note',''); status.id='status-'+name; c.appendChild(status);
    cards.appendChild(c);
  }
}
async function connect(platform){
  const st=document.getElementById('st-'+platform); st.textContent='starting…';
  const r=await fetch('/api/connect/'+platform,{method:'POST'}); const d=await r.json();
  if(!d.ok){st.className='err';st.textContent=d.reason||'cannot start';return;}
  if(d.url) window.open(d.url,'_blank');
  poll(platform);
}
async function poll(platform){
  const st=document.getElementById('st-'+platform);
  const r=await fetch('/api/connect/'+platform,{cache:'no-store'}); const d=await r.json();
  st.className='note'; st.textContent=d.phase+(d.detail?' · '+d.detail:'');
  if(d.phase==='WAITING'&&d.url){window.open(d.url,'_blank');}
  if(d.phase==='DONE'){st.className='ok'; load(); return;}
  if(d.phase==='ERROR'){st.className='err'; return;}
  setTimeout(()=>poll(platform),2000);
}
load();
</script></body></html>"""


def _host_ok(handler: BaseHTTPRequestHandler) -> bool:
    host = (handler.headers.get("Host") or "").split(":")[0].lower()
    return host in {"127.0.0.1", "localhost", "[::1]", "::1"}


def _json(handler: BaseHTTPRequestHandler, obj: Any, code: int = 200) -> None:
    body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _connect_worker(workspace: Path, platform: str, timeout: float) -> None:
    state = CONNECT[platform]
    try:
        cfg = publisher.load_config(workspace)
        scopes = list((cfg["platforms"].get(platform) or {}).get("scopes") or [])
        verifier = challenge = None
        if oauth.platform_auth(platform)["pkce"]:
            verifier, challenge = oauth.pkce_pair()
        info = oauth.authorization_url(platform, scopes, code_challenge=challenge)
        state.update(phase="WAITING", url=info["url"], redirect_uri=info["redirect_uri"],
                     detail="approve in the browser tab")
        box = cli._wait_for_code(info["url"], info["redirect_uri"], info["state"],
                                 timeout=timeout, open_browser=False)
        if not box["code"]:
            state.update(phase="ERROR", detail=box["error"] or "no code")
            return
        state.update(phase="EXCHANGING", detail="reading page/creator info")
        res = cli._finish_exchange(workspace, cfg, platform, box["code"], verifier)
        if res.get("ok"):
            state.update(phase="DONE", detail="token stored with DPAPI",
                         result={k: v for k, v in res.items() if k != "token_file"})
        else:
            state.update(phase="ERROR", detail=str(res.get("reason") or "exchange failed"))
    except Exception as exc:  # report, never crash the server
        state.update(phase="ERROR", detail=f"{type(exc).__name__}: {exc}")


def make_handler(workspace: Path, timeout: float):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MFM-Dashboard/1"

        def log_message(self, *args) -> None:
            return

        def _guard(self) -> bool:
            if not _host_ok(self):
                _json(self, {"ok": False, "reason": "loopback only"}, 403)
                return False
            origin = self.headers.get("Origin")
            if origin and self.command == "POST":
                port = self.server.server_address[1]
                allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
                if origin not in allowed:
                    _json(self, {"ok": False, "reason": "cross-origin POST rejected"}, 403)
                    return False
            return True

        def do_GET(self) -> None:
            if not self._guard():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path in {"/", "/index.html"}:
                body = PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/doctor":
                try:
                    _json(self, cli.doctor(workspace))
                except Exception as exc:
                    _json(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
                return
            if path == "/api/status":
                try:
                    _json(self, publisher.status(workspace))
                except Exception as exc:
                    _json(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
                return
            if path.startswith("/api/connect/"):
                platform = path.rsplit("/", 1)[-1]
                state = CONNECT.get(platform)
                if not state:
                    _json(self, {"ok": True, "phase": "IDLE", "detail": ""})
                else:
                    _json(self, {"ok": True, **{k: v for k, v in state.items() if k != "url"},
                                 "url": state.get("url", "")})
                return
            _json(self, {"ok": False, "reason": "not found"}, 404)

        def do_POST(self) -> None:
            if not self._guard():
                return
            path = urllib.parse.urlsplit(self.path).path
            if not path.startswith("/api/connect/"):
                _json(self, {"ok": False, "reason": "not found"}, 404)
                return
            platform = path.rsplit("/", 1)[-1]
            if platform not in oauth.AUTH:
                _json(self, {"ok": False, "reason": "unknown platform"}, 400)
                return
            cfg = publisher.load_config(workspace)
            plat = cfg["platforms"].get(platform) or {}
            auth = oauth.platform_auth(platform)
            if not (oauth.credential_present(platform, "client_id")
                    and oauth.credential_present(platform, "client_secret")):
                _json(self, {"ok": False, "reason": f"configure or import the client "
                                                   f"credentials for {platform} first"}, 400)
                return
            with CONNECT_LOCK:
                current = CONNECT.get(platform)
                if current and current.get("phase") in {"WAITING", "EXCHANGING"}:
                    _json(self, {"ok": True, "phase": current["phase"],
                                 "detail": "already running", "url": current.get("url", "")})
                    return
                CONNECT[platform] = {"phase": "STARTING", "detail": "", "url": ""}
            thread = threading.Thread(target=_connect_worker,
                                      args=(workspace, platform, timeout), daemon=True)
            thread.start()
            _json(self, {"ok": True, "phase": "STARTING", "detail": "starting",
                         "url": ""}, 202)

    return Handler


def serve(workspace: Path, host: str = "127.0.0.1", port: int = 8766,
          open_browser: bool = True) -> int:
    workspace = Path(workspace).resolve()
    httpd = ThreadingHTTPServer((host, port), make_handler(workspace, 300.0))
    httpd.daemon_threads = True
    url = f"http://{host}:{port}/"
    print(f"Faida Funda PK publishing dashboard: {url}")
    print("loopback only; press Ctrl+C to stop")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Faida Funda PK publishing dashboard")
    parser.add_argument("--workspace", type=Path, default=cli.DEFAULT_WORKSPACE)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    return serve(args.workspace, args.host, args.port, not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
