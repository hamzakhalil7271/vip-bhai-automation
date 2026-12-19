"""Make the VIP workspace's Facebook/Instagram token point at the 'VIP Bhai' Page.
usage: <faida python> pick_page.py "D:\Documents\Stickman Comedy" [name-part]"""
import sys, json, urllib.parse, urllib.request
from pathlib import Path
sys.path.insert(0, r"D:\Documents\1 min Codex videos\_pipeline\publishing")
from mfm_publish import oauth
ws = Path(sys.argv[1]); want = (sys.argv[2] if len(sys.argv) > 2 else 'VIP').lower()
cfg = json.loads((ws / '_state' / 'publishing.json').read_text(encoding='utf-8'))
for plat in ('facebook', 'instagram'):
    tok = oauth.load(ws, cfg['tokens'], plat)
    if not tok: print(plat, 'NOT CONNECTED'); continue
    access = tok.get('access_token', ''); _, secret, _ = oauth.credentials(plat)
    q = urllib.parse.urlencode({'fields': 'id,name,instagram_business_account{id,username}', 'limit': 100,
                                'appsecret_proof': oauth.appsecret_proof(secret, access), 'access_token': access})
    pages = json.load(urllib.request.urlopen(f'{oauth.GRAPH_BASE}/me/accounts?{q}', timeout=60)).get('data', [])
    names = [p.get('name') for p in pages]
    match = next((p for p in pages if want in str(p.get('name', '')).lower()), None)
    if not match: print(plat, 'no page matching', want, 'in', names); continue
    tok.update(oauth.fetch_page_token(plat, tok, prefer_page_id=str(match['id'])))
    oauth.save(ws, cfg['tokens'], plat, tok)
    print(plat, 'OK page=', tok.get('page_name'), 'ig=', tok.get('ig_username') or '-')
