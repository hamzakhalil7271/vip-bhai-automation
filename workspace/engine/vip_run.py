"""VIP Bhai - fully automatic comedy shorts.

Commands (run with the Stickman venv python):
  python vip_run.py build  --date 2026-12-20 --slot morning   # script -> voices -> video -> pack + marker
  python vip_run.py publish --date ... --slot ...             # hands the built video to the Faida Funda publisher
  python vip_run.py tick                                      # called every 10 min by the Windows task
  python vip_run.py write                                     # author one new episode with the free AI model (test)
  python vip_run.py status

Rules: never deletes anything, never posts unless _state/pipeline.json has every live gate open.
"""
import sys, os, json, time, hashlib, subprocess, asyncio, re, random, traceback
from datetime import datetime, timedelta
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parent
STATE = ROOT / '_state'
LOGS = ROOT / '_logs'
FAIDA = Path(os.environ.get('VIP_FAIDA_DIR') or r'D:\Documents\1 min Codex videos')
SLOTS = {'morning': '17:00', 'evening': '21:00'}     # PKT publish times
BUILD_LEAD_MIN = 90
RETRY_UNTIL_MIN = 120

def now(): return datetime.now()
def log(msg):
    LOGS.mkdir(parents=True, exist_ok=True)
    line = f"{now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOGS / f"vip-{now():%Y-%m-%d}.log", 'a', encoding='utf-8') as f: f.write(line + '\n')

def rj(p, d=None):
    try: return json.loads(Path(p).read_text(encoding='utf-8'))
    except Exception: return d

def wj(p, obj):
    p = Path(p); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + '.tmp'); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding='utf-8'); os.replace(tmp, p)

def cfg(): return rj(STATE / 'pipeline.json', {})

def ffmpeg_env():
    ff = (cfg().get('runtime') or {}).get('ffmpeg_dir') or ''
    if ff and ff not in os.environ.get('PATH', ''): os.environ['PATH'] = ff + os.pathsep + os.environ.get('PATH', '')

# ---------------- episode vocabulary / validation ----------------
POSES = ['idle', 'hands_hips', 'point', 'hold_up', 'hold', 'offer', 'shrug', 'glasses', 'cheeks', 'arms_up', 'scratch', 'hands_up', 'shake_box', 'cross', 'belly', 'think']
EYES = ['normal', 'wide', 'angry', 'sus', 'happy', 'shockhands']
EXPR = ['smile', 'smug', 'grin', 'open', 'shout', 'frown', 'nervous', 'laugh']
FX = ['jump', 'shake', 'laugh', 'shakebox', 'sweat', 'anger', 'tremble']
CAMS = ['wide', 'speaker', 'punch']
VOICES = ['cool', 'shout', 'panic', 'laugh']
ITEMS = ['box', 'cover', 'phone', 'chai', 'money', 'paper', 'gift', 'rose', 'burger']
SFX = ['pop', 'whoosh', 'boing', 'chime', 'trombone', 'thud', 'dundun', 'scratch', 'rimshot']

def _pick(v, allowed, default):
    return v if v in allowed else default

def sanitize(ep):
    """Make any episode (hand-written or AI-written) safe for the renderer."""
    out = {'id': str(ep.get('id') or ''), 'title': str(ep.get('title') or 'VIP Bhai')[:70], 'beats': []}
    beats = ep.get('beats') or []
    if not beats or not beats[0].get('walk_in'): out['beats'].append({'walk_in': 'vip', 'dur': 1.6, 'cam': 'wide'})
    holding = {'vip': None, 'girl': None}; n = 0
    for b in beats:
        if b.get('walk_in'): out['beats'].append({'walk_in': 'vip', 'dur': 1.6, 'cam': 'wide'}); continue
        if b.get('gag') in ('chappal', 'lightsout'):
            g = {'gag': b['gag'], 'dur': 1.9 if b['gag'] == 'chappal' else 2.2, 'text': str(b.get('text') or '')[:24].upper(),
                 'who': 'girl', 'pose': 'cheeks' if b['gag'] == 'chappal' else 'idle', 'eyes': 'shockhands' if b['gag'] == 'chappal' else 'wide',
                 'expr': 'open', 'cam': 'wide', 'listener': {} if b['gag'] == 'chappal' else {'eyes': 'wide'},
                 'sfx': [['whoosh', 0.1], ['thud', 0.65], ['boing', 0.75]] if b['gag'] == 'chappal' else [['thud', 0.12], ['trombone', 0.4]]}
            out['beats'].append(g); continue
        who = b.get('who'); say = str(b.get('say') or '').strip(); ur = str(b.get('ur') or '').strip()
        if who not in ('vip', 'girl') or not say or not ur: continue
        c = {'who': who, 'say': say[:120], 'ur': ur[:200], 'line': n}; n += 1
        c['pose'] = _pick(b.get('pose'), POSES, 'idle'); c['eyes'] = _pick(b.get('eyes'), EYES, 'normal')
        c['expr'] = _pick(b.get('expr'), EXPR, 'smile'); c['cam'] = _pick(b.get('cam'), CAMS, 'wide')
        if who == 'vip': c['glasses'] = 'up' if b.get('glasses') == 'up' or c['eyes'] in ('wide', 'angry') else 'on'
        if b.get('voice') in VOICES: c['voice'] = b['voice']
        c['fx'] = [f for f in (b.get('fx') or []) if f in FX]
        for k in ('dx', 'lean', 'pad'):
            if isinstance(b.get(k), (int, float)): c[k] = max(-140, min(140, b[k])) if k != 'pad' else max(.1, min(1.0, b[k]))
        ls = b.get('listener') or {}
        c['listener'] = {k: v for k, v in (('pose', _pick(ls.get('pose'), POSES, 'idle')), ('eyes', _pick(ls.get('eyes'), EYES, 'normal')),
                                           ('expr', _pick(ls.get('expr'), EXPR, 'smile')))}
        lf = [f for f in (ls.get('fx') or []) if f in FX]
        if lf: c['listener']['fx'] = lf
        if isinstance(ls.get('lean'), (int, float)): c['listener']['lean'] = max(-15, min(15, ls['lean']))
        other = 'girl' if who == 'vip' else 'vip'
        if other == 'vip': c['listener']['glasses'] = 'up' if c['listener']['eyes'] in ('wide', 'angry') else 'on'
        evs = []
        for ev in b.get('events') or []:
            d = ev.get('do'); it = ev.get('item')
            if d == 'appear' and it in ITEMS and ev.get('who') in ('vip', 'girl'): evs.append({'do': 'appear', 'who': ev['who'], 'item': it}); holding[ev['who']] = it
            elif d == 'drop' and ev.get('who') in ('vip', 'girl'): evs.append({'do': 'drop', 'who': ev['who']}); holding[ev['who']] = None
            elif d == 'give' and it in ITEMS and ev.get('from') in ('vip', 'girl') and ev.get('to') in ('vip', 'girl') and ev['from'] != ev['to']:
                evs.append({'do': 'give', 'item': it, 'from': ev['from'], 'to': ev['to'], 'at': float(ev.get('at', .5))}); holding[ev['to']] = it; holding[ev['from']] = None
            elif d == 'reveal' and it in ITEMS and ev.get('from') in ('vip', 'girl'):
                evs.append({'do': 'reveal', 'from': ev['from'], 'to': ev['from'], 'item': it, 'at': 0.0}); holding[ev['from']] = it
        if evs: c['events'] = evs
        sf = []
        for s in b.get('sfx') or []:
            if isinstance(s, str) and s in SFX: sf.append(s)
            elif isinstance(s, list) and len(s) == 2 and s[0] in SFX: sf.append([s[0], float(s[1])])
        if sf: c['sfx'] = sf
        out['beats'].append(c)
    hk = str(ep.get('hook') or '').strip()
    if hk: out['hook'] = hk[:22].upper()
    q = str(ep.get('question') or '').strip()
    if q: out['question'] = q[:120]
    tg = [re.sub(r'[^A-Za-z0-9]', '', str(x)) for x in (ep.get('tags') or [])]
    tg = [x for x in tg if 2 < len(x) < 25][:4]
    if tg: out['tags'] = tg
    lines = [b for b in out['beats'] if 'say' in b]
    if len(lines) < 5: raise ValueError('episode too short')
    if lines[-1]['who'] == 'girl' and lines[-1]['eyes'] == 'happy': lines[-1].setdefault('pad', .6)
    else: lines[-1]['pad'] = .6
    return out

# ---------------- AI writer (free OpenCode model, same as Faida Funda) ----------------
# ---------------- Gemini (free API key in GEMINI_API_KEY) with the OpenCode CLI as fallback ----------------
GEMINI_MODELS = [m.strip() for m in (os.environ.get('VIP_GEMINI_MODELS') or 'gemini-3.8-flash,gemini-3.1-flash-lite,gemini-2.5-flash').split(',') if m.strip()]
_gem_dead = set()

def gemini(prompt, timeout=120):
    """Return text from the first Gemini model that answers, or None. The key goes in a header, never in a URL or a log."""
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not key: return None
    import urllib.request, urllib.error
    body = json.dumps({'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
                       'generationConfig': {'temperature': 1.0, 'responseMimeType': 'application/json'}}).encode()
    for m in GEMINI_MODELS:
        if m in _gem_dead: continue
        req = urllib.request.Request(f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent', data=body,
                                     headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
        for a in range(2):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r: d = json.loads(r.read().decode('utf-8'))
                txt = ''.join(pt.get('text', '') for c in d.get('candidates', [])[:1] for pt in (c.get('content') or {}).get('parts', []))
                if txt.strip(): log(f'gemini {m} ok'); return txt
                log(f'gemini {m}: empty answer'); break
            except urllib.error.HTTPError as e:
                log(f'gemini {m}: http {e.code}')
                if e.code in (400, 403, 404): _gem_dead.add(m); break
                time.sleep(8 * (a + 1))
            except Exception as e:
                log(f'gemini {m}: {type(e).__name__}'); time.sleep(5)
    return None

def ask_llm(pv, binary, model, prompt, work, timeout):
    """Gemini first, then the free OpenCode model. Returns {'ok', 'text', ...} like _run_cli."""
    txt = gemini(prompt)
    if txt: return {'ok': True, 'text': txt, 'via': 'gemini'}
    res = pv._run_cli(binary, model, prompt, work, timeout); res['via'] = 'opencode'; return res

# one story shape per episode, in turn, so the episodes do not all follow the same plot
SHAPES = [
    'BRAG AND FAIL: VIP brags in line 1, the girl gets suspicious, his brag falls apart in front of us, he defends it with proud dumb logic, she closes with a roast.',
    'BAD PLAN: VIP explains a "genius" plan to fix a small home problem. It works for a moment, then goes wrong in a way we can see. The girl had warned him in line 2.',
    'TABLES TURN: The girl is the one who brags or hides something this time. VIP catches her, enjoys it too much, and then his own mistake comes out.',
    'MISUNDERSTANDING: Both talk about the same thing but mean two different things (e.g. he means the biscuit box, she means a gift). The reveal shows what it really was.',
    'COUNTDOWN: Something must be done before Ammi, Abbu or the guests arrive. Every line makes it worse. End exactly when time is over.',
    'CHALLENGE: The girl gives VIP a tiny challenge (one hour without phone, eat one green chilli). He is sure he will win. Show how he cheats and gets caught.',
    'KIND TWIST: VIP hides something and looks guilty. The girl exposes it, and it was something nice he did for her or Ammi. He gets shy, then ruins it with one silly line.',
    'EXPERT ADVICE: VIP teaches a daily-life skill as an "expert" (haggling, making chai, talking to a rishta aunty). The girl follows it word by word and the result is a disaster for him.',
]
# last caption line, chosen by the slug
SHARE = [
    'Jis dost ki yeh aadat hai, usko tag karein! 😂',
    'Agli kahani kis baat par banayein? Comment karein!',
    'Apne ghar walon ko dikhayein aur un ka reaction batayein 😄',
    'Sab se mazay ki line kaun si lagi?',
    'VIP Bhai ko aik mashwara dein 👇',
]

def write_episode(used_titles, shape_no=None, strict=False):
    """strict: only a script that the judge really scored 7 or more is good enough, else an error."""
    sys.path.insert(0, str(FAIDA / '_pipeline' / 'authoring'))
    from mfm_authoring import provider as pv
    fcfg = rj(FAIDA / '_state' / 'pipeline.json', {})
    pcfg = pv.load_provider_config(FAIDA)
    binary = (fcfg.get('runtime') or {}).get('opencode_cli') or pv.resolve_binary(pcfg)
    model = pcfg.get('model') or pv.DEFAULT_MODEL
    ex1 = rj(ENGINE / 'backlog' / 'ep005.json'); ex2 = rj(ENGINE / 'backlog' / 'ep007.json')
    prompt = (ENGINE / 'writer_prompt.txt').read_text(encoding='utf-8')
    prompt = prompt.replace('{{USED}}', '\n'.join('- ' + t for t in used_titles[-60:]) or '- (none)')
    prompt = prompt.replace('{{EX1}}', json.dumps(ex1, ensure_ascii=False)).replace('{{EX2}}', json.dumps(ex2, ensure_ascii=False))
    prompt = prompt.replace('{{SHAPE}}', SHAPES[(len(used_titles) if shape_no is None else shape_no) % len(SHAPES)])
    try:
        import winner; winner.STATE = str(STATE / 'winners.json'); prompt = winner.hint('UCc2UsBNlNAcFsU0CkFYg2Nw', hooks=False) + prompt
    except Exception as e: log(f'winner hint skipped: {e!r}')
    work = STATE / 'writer-work'; work.mkdir(parents=True, exist_ok=True)
    feedback = ''; best = None
    for attempt in range(1, 4):
        res = ask_llm(pv, binary, model, prompt.replace('{{FEEDBACK}}', feedback), work, 300)
        if not res.get('ok'):
            log(f'writer attempt {attempt} failed: code={res.get("code")} {res.get("errors")} stderr={(res.get("stderr_tail") or "")[-300:]!r}'); time.sleep(5); continue
        try:
            ep = sanitize(pv.extract_json_object(res['text']))
            if ep['title'] in used_titles: raise ValueError('duplicate title')
            if sum(1 for b in ep['beats'] if 'line' in b) < 6: raise ValueError('too few lines')
        except Exception as e:
            (work / f'bad-{now():%Y%m%d-%H%M%S}-{attempt}.txt').write_text(res.get('text') or '', encoding='utf-8')
            log(f'writer attempt {attempt} invalid: {e}'); continue
        score, fix = judge_episode(pv, binary, model, ep, work)
        log(f'writer attempt {attempt}: "{ep["title"]}" funny score {score}/10')
        if strict and fix is None: raise RuntimeError('no real judge score')
        if best is None or score > best[0]: best = (score, ep)
        if score >= 7: log(f'writer ok: {ep["title"]}'); return ep
        feedback = ('YOUR LAST SCRIPT WAS REJECTED AS NOT FUNNY ENOUGH (' + str(score) + '/10). Editor notes: ' + fix +
                    '\nWrite a DIFFERENT, funnier episode that fixes this.')
    if best and best[0] >= 6 and not strict: log(f'writer ok (best try {best[0]}/10): {best[1]["title"]}'); return best[1]
    raise RuntimeError('AI writer failed 3 times')

JUDGE = """You are a strict comedy editor for a Pakistani Urdu family comedy Shorts channel (VIP Bhai, a show-off who gets exposed by his smart friend).
Score this 25-35 second script from 1 to 10 for how funny and share-worthy it is for a Pakistani audience. Be harsh: 5 = average, 7 = good enough to post, 9 = viral.
Check: is the situation relatable daily life? Is the twist a visible surprise? Is VIP's excuse funny? Is the last line a short, quotable punchline that fits this story shape? Any boring filler lines? Does it make sense?
Reply with ONLY JSON: {"score": <1-10>, "fix": "<one or two sentences on what would make it funnier>"}

SCRIPT:
"""

def judge_episode(pv, binary, model, ep, work):
    lines = '\n'.join((f"{b['who']}: {b['say']}" if 'line' in b else f"[{b['gag']}: {b.get('text','')}]") for b in ep['beats'] if 'line' in b or 'gag' in b)
    try:
        res = ask_llm(pv, binary, model, JUDGE + 'Title: ' + ep['title'] + '\n' + lines, work, 180)
        j = pv.extract_json_object(res.get('text') or '')
        return max(1, min(10, int(float(j.get('score', 0))))), str(j.get('fix') or '')[:400]
    except Exception as e:
        log(f'judge failed ({e}); accepting the script'); return 7, None

# ---------------- episode selection ----------------
MIX_WRITER_SECONDS = 360     # the writer gets this long while queued episodes are left, so a slow AI never delays a post

def mixed_episode(titles, seconds=None):
    """A fresh AI episode between the queued ones, or None (then the queued episode is used as always)."""
    import threading
    box = {}
    def work():
        try: box['ep'] = write_episode(titles, shape_no=len(titles) // 2, strict=True)
        except BaseException as e: box['err'] = f'{type(e).__name__}: {e}'
    t = threading.Thread(target=work, daemon=True); t.start(); t.join(seconds or MIX_WRITER_SECONDS)
    ep = box.get('ep')
    if ep: ep['id'] = f"ai{now():%Y%m%d%H%M}"; return ep
    log(f"mixed writer gave no episode ({box.get('err') or 'too slow'}); using the queue"); return None

def next_episode():
    used = rj(STATE / 'used.json', {'ids': [], 'titles': []})
    def unused(folder):
        for p in sorted((ENGINE / folder).glob('*.json')):
            ep = rj(p)
            if ep and ep.get('id') and ep['id'] not in used['ids'] and ep.get('title') not in used['titles']:
                return sanitize(ep)
        return None
    if os.environ.get('VIP_USE_RESERVE'):
        ep = unused('reserve')
        if ep: log('using a reserve episode after a failed build'); return ep
    if not os.environ.get('VIP_FORCE_WRITER'):
        ep = unused('backlog')
        if ep: return (mixed_episode(used['titles']) if len(used['titles']) % 2 else None) or ep
    try:
        ep = write_episode(used['titles'])
        ep['id'] = f"ai{now():%Y%m%d%H%M}"
        return ep
    except Exception as e:
        log(f'AI writer failed ({e}); using a reserve episode')
        ep = unused('reserve')
        if ep: return ep
        raise RuntimeError('AI writer failed and no unused reserve episode is left')

def mark_used(ep):
    used = rj(STATE / 'used.json', {'ids': [], 'titles': []})
    used['ids'].append(ep['id']); used['titles'].append(ep['title']); wj(STATE / 'used.json', used)

def slugify(s):
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')[:50] or 'vip-bhai'

# ---------------- voices ----------------
VOICE = {'vip': dict(voice='ur-PK-AsadNeural', pitch='-4Hz', rate='+8%'), 'girl': dict(voice='ur-PK-UzmaNeural', pitch='+6Hz', rate='+10%')}

async def _tts(ep, d):
    import edge_tts
    for b in ep['beats']:
        if 'line' not in b: continue
        p = d / f"raw{b['line']:02d}.mp3"
        if p.exists() and p.stat().st_size > 1000: continue
        for a in range(5):
            try: await edge_tts.Communicate(b['ur'], **VOICE[b['who']]).save(str(p)); break
            except Exception as e: log(f'tts retry {a}: {e}'); await asyncio.sleep(3 * (a + 1))
        if not p.exists(): raise RuntimeError('tts failed for line %d' % b['line'])

def voices(ep, d):
    d.mkdir(parents=True, exist_ok=True); asyncio.run(_tts(ep, d))
    import voicefx
    for b in ep['beats']:
        if 'line' not in b: continue
        i = f"{b['line']:02d}"; p, t = voicefx.MOOD.get(b.get('voice'), voicefx.BASE[b['who']])
        fp = (f"asetrate=24000*{p},aresample=44100,atempo={t/p:.4f},equalizer=f=3000:t=q:w=1:g=3,acompressor=threshold=-18dB:ratio=3,volume=1.4")
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(d / f'raw{i}.mp3'), '-af', fp, str(d / f'l{i}.mp3')], check=True)

# ---------------- build ----------------
def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''): h.update(chunk)
    return h.hexdigest()

def probe_dur(p):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(p)], capture_output=True, text=True)
    try: return round(float(r.stdout.strip()), 2)
    except Exception: return None

def marker_path(date, slot): return STATE / 'runs' / f'{date}-{slot}.json'

def build(date, slot, ep=None):
    ffmpeg_env(); sys.path.insert(0, str(ENGINE))
    mk = rj(marker_path(date, slot), {})
    if mk.get('state') in ('built', 'published'): log(f'build skip {date} {slot}: already {mk["state"]}'); return mk
    ep = ep or next_episode(); slug = slugify(ep['title'])
    out = ROOT / 'videos' / f"{date}-{SLOTS[slot].replace(':', '')}-{slug}"
    out.mkdir(parents=True, exist_ok=True)
    wj(out / 'episode.json', ep)
    log(f'build {date} {slot}: "{ep["title"]}" -> {out.name}')
    wj(marker_path(date, slot), {'state': 'building', 'slug': slug, 'output_dir': str(out), 'started': now().isoformat()})
    voices(ep, out / 'voices')
    import anim
    video = out / f'{slug}.mp4'
    anim.main(str(out / 'episode.json'), str(out / 'voices'), str(video))
    # cover image (first strong frame)
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', '3', '-i', str(video), '-frames:v', '1', '-q:v', '3', str(out / f'{slug}-cover.jpg')])
    # pack for the publisher's metadata builder
    q = ep.get('question') or 'Aap ke saath kabhi aisa hua? Comment mein batayein!'
    caption = [ep['title'] if '😂' in ep['title'] else ep['title'] + ' 😂', q, SHARE[sum(map(ord, slug)) % len(SHARE)]]
    wj(ROOT / '_pipeline' / 'packs' / slug / 'script.json', {'title': ep['title'], 'slug': slug,
        'post': {'caption': caption, 'hashtags': ' '.join(['#VIPBhai', '#Comedy', '#Funny', '#Urdu', '#Pakistan'] + ['#' + x for x in ep.get('tags', [])] + ['#Shorts'])}})
    mk = {'state': 'built', 'slug': slug, 'output_dir': str(out), 'title': ep['title'], 'episode_id': ep['id'], 'built': now().isoformat(),
          'video': {'path': str(video), 'sha256': sha256(video), 'duration': probe_dur(video), 'bytes': video.stat().st_size}}
    wj(marker_path(date, slot), mk); mark_used(ep)
    log(f'built {video.name} {mk["video"]["duration"]}s')
    return mk

# ---------------- publish (Faida Funda publisher, VIP workspace) ----------------
def live_allowed():
    c = cfg(); pub = rj(STATE / 'publishing.json', {})
    return (c.get('publishing') or {}).get('live') is True and (c.get('publish') or {}).get('dry_run') is False \
        and pub.get('live') is True and pub.get('dry_run') is False

def publish(date, slot, force_dry=False):
    c = cfg(); py = (c.get('runtime') or {}).get('python')
    platforms = ','.join((c.get('publish') or {}).get('platforms') or ['youtube', 'instagram', 'facebook'])
    mode = 'live' if (live_allowed() and not force_dry) else 'dry-run'
    args = [py, str(FAIDA / '_pipeline' / 'publishing' / 'publish.py'), '--workspace', str(ROOT), mode, '--date', date, '--slot', slot, '--platforms', platforms]
    if mode == 'live': args.append('--confirm-live')
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    log(f'publish {date} {slot} mode={mode} platforms={platforms}')
    r = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace', env=env, timeout=3600)
    tail = (r.stdout or '')[-1500:]
    (LOGS / f'publish-{date}-{slot}.txt').write_text((r.stdout or '') + '\n--- stderr\n' + (r.stderr or ''), encoding='utf-8')
    log(f'publish exit={r.returncode}')
    if mode == 'live' and r.returncode == 0:
        mk = rj(marker_path(date, slot), {}); mk['state'] = 'published'; mk['published'] = now().isoformat(); wj(marker_path(date, slot), mk)
    elif mode == 'dry-run' and r.returncode == 0:
        mk = rj(marker_path(date, slot), {}); mk['dry_run_ok'] = now().isoformat(); wj(marker_path(date, slot), mk)
    return r.returncode, tail

# ---------------- tick ----------------
def tick():
    if (STATE / 'PAUSED').exists(): log('paused'); return
    lock = STATE / 'tick.lock'
    if lock.exists() and time.time() - lock.stat().st_mtime < 3 * 3600: return
    lock.parent.mkdir(parents=True, exist_ok=True); lock.write_text(str(os.getpid()))
    try:
        t = now(); date = f'{t:%Y-%m-%d}'
        for slot, hhmm in SLOTS.items():
            pub_at = datetime.strptime(f'{date} {hhmm}', '%Y-%m-%d %H:%M')
            mk = rj(marker_path(date, slot), {})
            if mk.get('state') == 'skipped': continue
            if pub_at - timedelta(minutes=BUILD_LEAD_MIN) <= t <= pub_at + timedelta(minutes=RETRY_UNTIL_MIN):
                if mk.get('state') not in ('built', 'published'):
                    tries = mk.get('tries', 0)
                    if tries >= 3: continue
                    try: build(date, slot)
                    except Exception as e:
                        mk = rj(marker_path(date, slot), {}); mk['state'] = 'failed'; mk['tries'] = tries + 1; mk['error'] = str(e)[:300]
                        wj(marker_path(date, slot), mk); log('BUILD FAILED ' + traceback.format_exc()[-800:]); continue
                    mk = rj(marker_path(date, slot), {})
                if mk.get('state') == 'built' and t >= pub_at:
                    if live_allowed():
                        n = mk.get('pub_tries', 0)
                        if n < 3:
                            mk['pub_tries'] = n + 1; wj(marker_path(date, slot), mk)
                            publish(date, slot)
                    elif not mk.get('dry_run_ok'):
                        publish(date, slot, force_dry=True)
    finally:
        try: lock.unlink()
        except Exception: pass

def status():
    out = {'live_allowed': live_allowed(), 'slots': SLOTS, 'today': {}}
    for slot in SLOTS: out['today'][slot] = rj(marker_path(f'{now():%Y-%m-%d}', slot), {}).get('state')
    used = rj(STATE / 'used.json', {'ids': []}); out['backlog_left'] = len([p for p in (ENGINE / 'backlog').glob('ep*.json') if p.stem not in used['ids']])
    print(json.dumps(out, indent=1))

if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(); ap.add_argument('cmd'); ap.add_argument('--date', default=f'{now():%Y-%m-%d}'); ap.add_argument('--slot', default='morning')
    ap.add_argument('--episode', default=''); ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    if a.cmd == 'build': build(a.date, a.slot, sanitize(rj(a.episode)) if a.episode else None)
    elif a.cmd == 'publish': print(publish(a.date, a.slot, force_dry=a.dry))
    elif a.cmd == 'tick': tick()
    elif a.cmd == 'write': ep = write_episode(rj(STATE / 'used.json', {'titles': []})['titles']); wj(STATE / 'writer-test.json', ep); print(ep['title'])
    elif a.cmd == 'status': status()
