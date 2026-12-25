"""VIP Bhai comedy shorts: animated puppet renderer.
usage: python anim.py episode.json voices_dir out.mp4
Episode beats use a small action vocabulary so new episodes can be written automatically."""
import sys, os, json, math, subprocess, wave, random
import numpy as np, skia
from PIL import Image, ImageDraw, ImageFont
import music as M
from puppet import Puppet, POSES, LEGS, P, circle, ellipse, curve, BLACK, WHITE

W, H, FPS = 1080, 1920, 60
HERE = os.path.dirname(os.path.abspath(__file__))
FLOOR = 1740
SCALE = 1.5
HOME = {'vip': 290, 'girl': 800}
FACE = {'vip': 1, 'girl': -1}

def font(sz, wt=b'ExtraBold'):
    f = ImageFont.truetype(os.path.join(HERE, 'Baloo2.ttf'), sz)
    try: f.set_variation_by_name(wt)
    except Exception: pass
    return f

def ease(x): x = min(max(x, 0), 1); return x * x * (3 - 2 * x)
def eout(x): x = min(max(x, 0), 1); return 1 - (1 - x) ** 3

# ---------------- background ----------------
def room():
    s = skia.Surface(W, H); c = s.getCanvas()
    sh = skia.GradientShader.MakeLinear([(0, 0), (0, 1380)], [skia.Color(255, 236, 200), skia.Color(250, 200, 150)])
    p = skia.Paint(Shader=sh); c.drawRect(skia.Rect.MakeWH(W, 1400), p)
    for y in range(60, 1380, 100):
        for x in range((y // 100) % 2 * 50, W + 50, 100):
            c.drawCircle(x, y, 6, P(skia.Color(245, 190, 140)))
    # window
    c.drawRoundRect(skia.Rect.MakeLTRB(80, 380, 470, 860), 24, 24, P(skia.Color(130, 205, 250)))
    c.drawCircle(380, 470, 48, P(skia.Color(255, 235, 120)))
    for cx, cy in [(190, 600), (300, 690)]:
        for dx, r in [(0, 45), (50, 35), (-45, 32)]: c.drawCircle(cx + dx, cy, r, P(WHITE))
    c.drawRoundRect(skia.Rect.MakeLTRB(80, 380, 470, 860), 24, 24, P(skia.Color(120, 70, 40), 18))
    c.drawLine(275, 380, 275, 860, P(skia.Color(120, 70, 40), 12)); c.drawLine(80, 620, 470, 620, P(skia.Color(120, 70, 40), 12))
    for x0 in (50, 420):
        path = skia.Path(); path.moveTo(x0, 350); path.lineTo(x0 + 110, 350); path.quadTo(x0 + 70, 600, x0 + 100, 900); path.lineTo(x0 - 10, 900); path.close()
        c.drawPath(path, P(skia.Color(175, 40, 60)))
    c.drawLine(30, 350, 560, 350, P(skia.Color(110, 70, 40), 10))
    # frame + clock
    c.drawRoundRect(skia.Rect.MakeLTRB(640, 420, 980, 690), 12, 12, P(skia.Color(255, 250, 235)))
    path = skia.Path(); path.moveTo(670, 660); path.lineTo(770, 500); path.lineTo(850, 660); path.close(); c.drawPath(path, P(skia.Color(110, 180, 110)))
    path = skia.Path(); path.moveTo(780, 660); path.lineTo(880, 540); path.lineTo(950, 660); path.close(); c.drawPath(path, P(skia.Color(80, 150, 90)))
    c.drawRoundRect(skia.Rect.MakeLTRB(640, 420, 980, 690), 12, 12, P(skia.Color(150, 95, 40), 16))
    c.drawCircle(810, 250, 62, P(WHITE)); c.drawCircle(810, 250, 62, P(skia.Color(60, 40, 30), 8))
    c.drawLine(810, 250, 810, 208, P(skia.Color(60, 40, 30), 7)); c.drawLine(810, 250, 842, 262, P(skia.Color(60, 40, 30), 7))
    # floor
    c.drawRect(skia.Rect.MakeLTRB(0, 1380, W, H), P(skia.Color(196, 130, 82)))
    for i, y in enumerate(range(1380, H, 70)):
        c.drawLine(0, y, W, y, P(skia.Color(160, 100, 60), 4))
        for x in range((i % 2) * 130, W, 260): c.drawLine(x, y, x, y + 70, P(skia.Color(160, 100, 60), 4))
    c.drawRect(skia.Rect.MakeLTRB(0, 1360, W, 1395), P(skia.Color(130, 80, 45)))
    # rug
    c.drawOval(skia.Rect.MakeLTRB(60, 1560, 1020, 1760), P(skia.Color(190, 50, 70)))
    c.drawOval(skia.Rect.MakeLTRB(110, 1585, 970, 1735), P(skia.Color(240, 180, 70), 10))
    return s.makeImageSnapshot()

# ---------------- props ----------------
def draw_box(c, x, y, rot=0, sc=1, lid=0):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-48, -62, 48, 62)
    c.drawRoundRect(r, 14, 14, P(WHITE)); c.drawRoundRect(r, 14, 14, P(BLACK, 5))
    c.drawRoundRect(skia.Rect.MakeLTRB(-24, -36, 24, 22), 10, 10, P(skia.Color(80, 80, 80), 4))
    c.drawCircle(-12, -24, 6, P(skia.Color(80, 80, 80), 3))
    if lid:
        c.save(); c.translate(-48, -62); c.rotate(-110 * lid)
        c.drawRoundRect(skia.Rect.MakeLTRB(0, -14, 96, 4), 6, 6, P(skia.Color(235, 235, 235))); c.drawRoundRect(skia.Rect.MakeLTRB(0, -14, 96, 4), 6, 6, P(BLACK, 4))
        c.restore()
    c.restore()

def draw_cover(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-40, -75, 40, 75)
    c.drawRoundRect(r, 18, 18, P(skia.Color(255, 110, 170))); c.drawRoundRect(r, 18, 18, P(BLACK, 5))
    c.drawRoundRect(skia.Rect.MakeLTRB(-30, -66, 4, -32), 8, 8, P(skia.Color(60, 40, 50)))
    for cx, cy in [(-21, -57), (-8, -57), (-21, -42)]: c.drawCircle(cx, cy, 4.5, P(BLACK))
    c.drawLine(18, -40, 18, 50, P(skia.Color(255, 190, 215), 6))
    c.restore()

def draw_chappal(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-38, -85, 38, 85)
    c.drawOval(r, P(skia.Color(240, 240, 235))); c.drawOval(r, P(BLACK, 5))
    path = skia.Path(); path.moveTo(-34, -10); path.quadTo(0, -70, 34, -10); c.drawPath(path, P(skia.Color(30, 90, 200), 14))
    c.drawLine(0, -48, 0, -70, P(skia.Color(30, 90, 200), 10))
    c.restore()

def draw_glasses(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    for sx in (-1, 1): c.drawRoundRect(skia.Rect.MakeLTRB(sx * 34 - 30, -20, sx * 34 + 30, 20), 12, 12, P(BLACK))
    c.drawLine(-8, -8, 8, -8, P(BLACK, 6)); c.restore()

ITEMS = {'glasses': draw_glasses, 'box': draw_box, 'cover': draw_cover, 'chappal': draw_chappal}

def draw_phone(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-34, -64, 34, 64)
    c.drawRoundRect(r, 14, 14, P(skia.Color(30, 30, 35))); c.drawRoundRect(r, 14, 14, P(BLACK, 5))
    c.drawRoundRect(skia.Rect.MakeLTRB(-27, -54, 27, 54), 8, 8, P(skia.Color(90, 170, 240)))
    c.drawLine(-18, -40, 10, -46, P(skia.Color(200, 230, 255), 4)); c.restore()

def draw_chai(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    path = skia.Path(); path.moveTo(-36, -30); path.lineTo(36, -30); path.lineTo(28, 34); path.lineTo(-28, 34); path.close()
    c.drawPath(path, P(WHITE)); c.drawPath(path, P(BLACK, 5))
    c.drawOval(skia.Rect.MakeLTRB(-34, -38, 34, -22), P(skia.Color(190, 120, 60))); c.drawOval(skia.Rect.MakeLTRB(-34, -38, 34, -22), P(BLACK, 4))
    c.drawArc(skia.Rect.MakeLTRB(26, -16, 56, 18), -90, 180, False, P(BLACK, 6))
    for k in (-14, 6): curve(c, [(k, -48), (k + 10, -66), (k, -84)], skia.Color(160, 160, 160), 4)
    c.restore()

def draw_money(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    for k in range(3):
        r = skia.Rect.MakeLTRB(-60 + k * 6, -30 - k * 8, 60 + k * 6, 30 - k * 8)
        c.drawRoundRect(r, 6, 6, P(skia.Color(110, 190, 110))); c.drawRoundRect(r, 6, 6, P(BLACK, 4))
        c.drawCircle(k * 6, -k * 8, 14, P(skia.Color(70, 140, 70), 4))
    c.restore()

def draw_paper(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-50, -66, 50, 66)
    c.drawRect(r, P(WHITE)); c.drawRect(r, P(BLACK, 5))
    for yy in range(-40, 50, 16): c.drawLine(-38, yy, 20, yy, P(skia.Color(150, 150, 150), 3))
    c.drawCircle(26, -40, 20, P(skia.Color(230, 30, 40), 5))
    c.restore()

def draw_gift(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    r = skia.Rect.MakeLTRB(-50, -40, 50, 50)
    c.drawRect(r, P(skia.Color(230, 60, 90))); c.drawRect(r, P(BLACK, 5))
    c.drawRect(skia.Rect.MakeLTRB(-9, -40, 9, 50), P(skia.Color(255, 215, 60)))
    for sx in (-1, 1): c.drawOval(skia.Rect.MakeLTRB(sx * 28 - 22, -62, sx * 28 + 22, -38), P(skia.Color(255, 215, 60), 8))
    c.restore()

def draw_rose(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    c.drawLine(0, -20, 0, 80, P(skia.Color(40, 140, 60), 8))
    c.drawOval(skia.Rect.MakeLTRB(4, 20, 34, 36), P(skia.Color(60, 170, 80)))
    c.drawCircle(0, -34, 26, P(skia.Color(220, 30, 60))); c.drawCircle(0, -34, 26, P(BLACK, 4))
    curve(c, [(-12, -40), (0, -24), (12, -40)], skia.Color(140, 10, 30), 4)
    c.restore()

def draw_burger(c, x, y, rot=0, sc=1):
    c.save(); c.translate(x, y); c.rotate(rot); c.scale(sc, sc)
    c.drawArc(skia.Rect.MakeLTRB(-56, -50, 56, 30), 180, 180, True, P(skia.Color(230, 160, 70)))
    c.drawRect(skia.Rect.MakeLTRB(-58, -12, 58, 2), P(skia.Color(80, 180, 70)))
    c.drawRoundRect(skia.Rect.MakeLTRB(-54, 0, 54, 18), 8, 8, P(skia.Color(110, 60, 30)))
    c.drawRoundRect(skia.Rect.MakeLTRB(-54, 16, 54, 36), 10, 10, P(skia.Color(230, 160, 70)))
    c.drawRoundRect(skia.Rect.MakeLTRB(-58, -50, 58, 36), 20, 20, P(BLACK, 4))
    c.restore()

ITEMS.update(phone=draw_phone, chai=draw_chai, money=draw_money, paper=draw_paper, gift=draw_gift, rose=draw_rose, burger=draw_burger)
HAND_OFF = {'box': (10, -40, 0, .9), 'cover': (6, -50, -8, .9), 'phone': (6, -40, -6, .9), 'chai': (14, -26, 0, .85),
            'money': (10, -30, -10, .8), 'paper': (10, -46, -6, .85), 'gift': (10, -40, 0, .8), 'rose': (6, -40, 10, .9),
            'burger': (10, -30, 0, .8)}

def hand_item(name, extra=None):
    def f(c, hand, th):
        x, y = hand; dx, dy, r, s = HAND_OFF.get(name, (0, -30, 0, .9))
        if name == 'box': draw_box(c, x + dx, y + dy, r, s)
        elif name in ITEMS: ITEMS[name](c, x + dx, y + dy, r, s)
    return f

# ---------------- captions ----------------
def caption(words, cur, size=88):
    lay = Image.new('RGBA', (W, 440), (0, 0, 0, 0)); d = ImageDraw.Draw(lay); f = font(size)
    lines, line = [], []
    for i, w in enumerate(words):
        if line and d.textlength(' '.join(x for _, x in line + [(i, w)]), font=f) > W - 140: lines.append(line); line = []
        line.append((i, w))
    if line: lines.append(line)
    yy = 10
    d.rounded_rectangle((30, 0, W - 30, len(lines) * (size + 10) + 30), 40, fill=(0, 0, 0, 110))
    for ln in lines:
        txt = ' '.join(w for _, w in ln); x = (W - d.textlength(txt, font=f)) / 2
        for i, w in ln:
            d.text((x, yy), w, font=f, fill=(255, 222, 40) if i == cur else (255, 255, 255), stroke_width=10, stroke_fill=(0, 0, 0))
            x += d.textlength(w + ' ', font=f)
        yy += size + 10
    return lay

def chunks(text, n=3):
    w = text.split(); return [w[i:i + n] for i in range(0, len(w), n)]

# ---------------- audio ----------------
def load_audio(p):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', p, '-f', 's16le', '-ac', '1', '-ar', str(M.SR), '-'], capture_output=True, check=True)
    a = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768
    nz = np.where(np.abs(a) > .01)[0]
    return a[max(0, nz[0] - 600): nz[-1] + 1600] if len(nz) else a

def envelope(a):
    hop = M.SR // FPS; n = len(a) // hop + 1
    e = np.array([np.sqrt(np.mean(a[i * hop:(i + 1) * hop] ** 2)) if i * hop < len(a) else 0 for i in range(n)])
    e = e / (np.percentile(e, 95) + 1e-6); return np.clip(e * 1.1 - .1, 0, 1)

def trombone(v=.3):
    out = []
    for i, (f, d) in enumerate([(311, .35), (293, .35), (277, .35), (262, 1.0)]):
        t = M.t_(d); vib = 1 + (.012 * np.sin(2 * np.pi * 6 * t) if i == 3 else 0)
        ph = 2 * np.pi * np.cumsum(f * vib) / M.SR
        saw = sum(np.sin(k * ph) / k for k in range(1, 8))
        env = np.minimum(1, t / .04) * np.minimum(1, (d - t) / .08).clip(0)
        out.append(v * .5 * saw * env)
    return np.concatenate(out)

def thud(v=.6):
    t = M.t_(.3); f = 90 * np.exp(-t * 8) + 40
    return v * np.exp(-t * 12) * np.sin(2 * np.pi * np.cumsum(f) / M.SR) + .3 * v * np.random.default_rng(3).standard_normal(len(t)) * np.exp(-t * 40)

def step(v=.18): return M.kick(v)
def scratch(v=.35):
    t = M.t_(.35); f = 900 * np.exp(-t * 6) + 200
    n = np.random.default_rng(5).standard_normal(len(t)); ph = np.sin(2 * np.pi * np.cumsum(f) / M.SR)
    return v * (n * .6 + ph) * np.exp(-t * 4) * (np.sin(np.pi * t / .35) ** .5)
def dundun(v=.4):
    out = np.zeros(int(1.3 * M.SR))
    for at, f in ((0, 98), (.45, 92), (.75, 73)):
        t = M.t_(.55); tone = sum(np.sign(np.sin(2 * np.pi * f * k * t)) / k for k in (1, 2, 3)) * .3
        M.put(out, v * tone * np.exp(-t * 3) * np.minimum(1, t / .02), at)
    return out
def rimshot(v=.5):
    out = np.zeros(int(1.4 * M.SR)); M.put(out, M.clap(v * .9, 1), 0); M.put(out, M.kick(v * .8), .2); M.put(out, M.clap(v, 2), .2)
    t = M.t_(1.0); n = np.random.default_rng(9).standard_normal(len(t)); hi = np.diff(np.diff(n, prepend=0), prepend=0) / 4
    M.put(out, v * .5 * hi * np.exp(-t * 3), .6); M.put(out, M.kick(v * .7), .6); return out

# ---------------- director ----------------
DEFAULT = dict(pose='idle', eyes='normal', expr='smile', glasses=None, fx=[], lean=0)

class Char:
    def __init__(s, who):
        s.who = who; s.pup = Puppet(who); s.x = HOME[who]; s.item = None
        s.cur = dict(DEFAULT); s.prev_arms = dict(POSES['idle']); s.t_change = -10
        s.lying = False; s.fall_t = None

HEADS = {}
def load_heads():
    import json as _j
    m = _j.load(open(os.path.join(HERE, 'heads', 'meta.json')))
    for k, v in m.items():
        im = np.array(Image.open(os.path.join(HERE, 'heads', k + '.png')).convert('RGBA'))
        HEADS[k] = (skia.Image.fromarray(im, colorType=skia.kRGBA_8888_ColorType), v)

def pick_head(who, st):
    e, x, g = st.get('eyes'), st.get('expr'), st.get('glasses')
    if who == 'vip':
        if e in ('wide', 'dizzy') or g in ('up', 'off'): return 'vip_shocked'
        if e == 'angry': return 'vip_angry'
        if x in ('grin', 'laugh', 'open', 'shout'): return 'vip_grin'
        if x == 'smug': return 'vip_smug'
        return 'vip_normal'
    if e == 'happy': return 'girl_happy'
    if e == 'shockhands': return 'girl_shocked'
    if e == 'wide': return 'girl_wide'
    if e in ('angry', 'sus'): return 'girl_angry'
    return 'girl_normal'

def build(ep, vdir):
    beats, t = [], 0.0
    clips = {}
    for i, b in enumerate(ep['beats']):
        b = dict(b)
        if 'say' in b:
            a = load_audio(os.path.join(vdir, f"l{b['line']:02d}.mp3")); clips[i] = a
            b['dur'] = len(a) / M.SR + b.get('pad', .15)
        b['t0'] = t; t += b['dur']; beats.append(b)
    return beats, clips, t

def main(epf, vdir, out):
    ep = json.load(open(epf, encoding='utf-8'))
    beats, clips, T = build(ep, vdir)
    OUTRO = 1.2; total = T + OUTRO
    # cold-open teaser: the funniest moment (chappal hit / punch-zoom twist) is shown for 1s before the story
    TEASE = 1.0
    gb = next((b for b in beats if b.get('gag') == 'chappal'), None)
    pb = next((b for b in beats if b.get('cam') == 'punch' and 'say' in b), None)
    if gb: T0 = gb['t0'] + .15
    elif pb: T0 = pb['t0']
    else: T0 = [b for b in beats if 'say' in b][-2]['t0']
    T0 = max(0.0, min(T0, T - TEASE))
    FI_T0 = int(round(T0 * FPS))
    envs = {i: envelope(a) for i, a in clips.items()}
    # ---------- audio
    buf = np.zeros(int((total + 1) * M.SR), np.float32)
    for i, a in clips.items(): M.put(buf, a, beats[i]['t0'])
    bed = M.song_bed(int(total / 2.4) + 2, bpm=112, drums=True, v=.5)[:len(buf)]; buf[:len(bed)] += bed * .28
    for b in beats:
        t0 = b['t0']
        for sfx in b.get('sfx', []):
            name, dt = (sfx, 0) if isinstance(sfx, str) else sfx
            snd = {'pop': M.pop(.4), 'whoosh': M.whoosh(.3), 'boing': M.boing(.35), 'chime': M.chime(.35),
                   'trombone': trombone(.28), 'thud': thud(.7), 'scratch': scratch(.4), 'dundun': dundun(.45), 'rimshot': rimshot(.5)}[name]
            M.put(buf, snd, t0 + dt)
        if b.get('walk_in'):
            for k in range(int(b['dur'] / .3)): M.put(buf, step(), t0 + k * .3)
    M.put(buf, M.chime(.3), T)
    buf = np.clip(buf / max(1, np.abs(buf).max() / .95), -1, 1)
    wav = out + '.wav'
    with wave.open(wav, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(M.SR); w.writeframes((buf * 32767).astype(np.int16).tobytes())
    # ---------- video
    load_heads(); BG = room(); surf = skia.Surface(W, H); c = surf.getCanvas()
    chars = {'vip': Char('vip'), 'girl': Char('girl')}
    rng = random.Random(4); blinks = {k: sorted(rng.uniform(0, total) for _ in range(int(total / 2.6))) for k in chars}
    TF = font(62); OF = font(110); OF2 = font(74); GF = font(120)
    TITLE = ''.join(ch_ for ch_ in ep['title'] if ord(ch_) < 0x2000).strip(); tsz = 62
    while tsz > 34 and ImageDraw.Draw(Image.new('RGB', (1, 1))).textlength(TITLE, font=font(tsz)) > W - 190: tsz -= 2
    TF2 = font(tsz); LOOP = .35; FIRST = None
    HOOK = ''.join(ch_ for ch_ in ep.get('hook', '') if ord(ch_) < 0x2000).strip(); HOOK_SZ = 130
    while HOOK and HOOK_SZ > 60 and ImageDraw.Draw(Image.new('RGB', (1, 1))).textlength(HOOK, font=font(HOOK_SZ)) > W - 120: HOOK_SZ -= 4
    HOOK_END = next((b['t0'] for b in beats if 'say' in b), 1.6)
    ff = subprocess.Popen(['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                           '-i', wav, '-c:v', 'libx264', '-preset', 'slow', '-crf', '16', '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k',
                           '-shortest', '-movflags', '+faststart', out], stdin=subprocess.PIPE)
    cam = dict(z=1.0, x=W / 2, y=1200)
    last_bi = -1; flying = []   # flying props: dict(kind, t0, dur, p0, p1, arc, spin, then)
    nf = int(total * FPS)
    for fi in range(nf):
        t = fi / FPS
        bi = max(i for i, b in enumerate(beats) if b['t0'] <= t) if t < T else len(beats) - 1
        b = beats[bi]; lt = t - b['t0']
        if bi != last_bi:
            # apply beat changes to characters
            for k, ch in chars.items():
                ch.prev_arms = cur_arms(ch, t); ch.t_change = t
                spec = None
                if b.get('who') == k: spec = b
                elif b.get('who') and b.get('listener'): spec = b['listener']
                if spec:
                    for key in ('pose', 'eyes', 'expr', 'glasses', 'fx', 'lean'):
                        if key in spec: ch.cur[key] = spec[key]
                    if 'fx' not in spec: ch.cur['fx'] = []
                    if 'dx' in spec: ch.move = (ch.x, ch.x + spec['dx'], t, .45)
                for ev in b.get('events', []):
                    if ev.get('who') != k: continue
                    if ev['do'] == 'appear': ch.item = ev['item']
                    if ev['do'] == 'drop': ch.item = None
            for ev in b.get('events', []):
                if ev['do'] in ('give', 'reveal'): ev['_t'] = b['t0'] + ev.get('at', 0) * b['dur']
            if b.get('gag') == 'chappal':
                v = chars['vip']; b['_hit'] = b['t0'] + .65
                flying.append(dict(kind='chappal', t0=b['t0'], dur=.65, p0=(1180, 820), p1=(v.x + 20, FLOOR - (v.pup.height() - 20) * SCALE),
                                   arc=-160, spin=900, then='bounce'))
            last_bi = bi
        # timed events
        for ev in b.get('events', []):
            if ev.get('_t') is not None and t >= ev['_t'] and not ev.get('_done'):
                ev['_done'] = True
                src, dst = chars[ev.get('from', 'vip')], chars[ev.get('to', 'girl')]
                if ev['do'] == 'give':
                    src.item = None
                    flying.append(dict(kind=ev['item'], t0=t, dur=.45, p0=(src.x + 80 * FACE[src.who], 1150), p1=(dst.x + 70 * FACE[dst.who], 1150),
                                       arc=-180, spin=360, then=('hold', dst.who, ev['item'])))
                if ev['do'] == 'reveal':
                    old_item = src.item or 'box'; src.item = None
                    hx = src.x + 60 * FACE[src.who]
                    flying.append(dict(kind=old_item, t0=t, dur=.7, p0=(hx, 1120), p1=(hx - 260 * FACE[src.who], FLOOR - 60), arc=-260, spin=-500, then='floor', lid=1))
                    flying.append(dict(kind=ev.get('item', 'cover'), t0=t, dur=.6, p0=(hx, 1100), p1=(hx + 10, 1000), arc=-380, spin=720, then=('hold', src.who, ev.get('item', 'cover'))))
        # ----- camera
        tgt = b.get('cam', 'wide')
        if t >= T: tgt = 'wide'
        if tgt == 'wide': tz, tx, ty = 1.0, W / 2, 1200
        else:
            who = b.get('who') if tgt in ('speaker', 'punch') else tgt
            if who not in chars: who = 'vip'
            tz = 1.38 if tgt == 'punch' else 1.2; tx, ty = chars[who].x, 1080
        k = .22 if tgt == 'punch' else .1
        cam['z'] += (tz - cam['z']) * k; cam['x'] += (tx - cam['x']) * k; cam['y'] += (ty - cam['y']) * k
        shake = 0
        if b.get('gag') == 'chappal' and 0 <= t - b['_hit'] < .3: shake = 18 * math.sin(t * 90)
        imp = [b['t0'] + d for d in b.get('impact', [])] + ([b['_hit']] if b.get('_hit') else [])
        ik = 0
        if ik > 0 and not shake: shake = 12 * ik * math.sin(t * 80)
        # ----- draw
        c.save(); c.drawImage(BG, 0, 0)
        c.translate(W / 2 + shake, 1200); c.scale(cam['z'], cam['z']); c.translate(-cam['x'], -cam['y'])
        if cam['z'] > 1.0: pass
        headpos = {}
        for k in ('vip', 'girl'):
            ch = chars[k]; st = char_state(ch, b, bi, beats, t, lt, envs, blinks[k])
            # shadow
            c.drawOval(skia.Rect.MakeLTRB(st['x'] - 110, FLOOR - 4, st['x'] + 110, FLOOR + 26), P(skia.Color(0, 0, 0, 50)))
            hn = pick_head(k, st); st['himg'] = HEADS[hn]
            if hn == 'girl_shocked': st['nohands'] = True
            ch.pup.draw(c, st, SCALE)
            hy_w = st['y'] - (ch.pup.torso + 12 + ch.pup.R) * SCALE
            headpos[k] = (W / 2 + shake + (st['x'] - cam['x']) * cam['z'], 1200 + (hy_w - cam['y']) * cam['z'], ch.pup.R * SCALE * cam['z'])
        for fp in list(flying):
            p = (t - fp['t0']) / fp['dur']
            if p >= 1:
                th = fp['then']
                if isinstance(th, tuple) and th[0] == 'hold': chars[th[1]].item = th[2]; flying.remove(fp); continue
                if th == 'floor': fp['done_pos'] = fp['p1']; p = 1
                if th == 'bounce':
                    flying.remove(fp)
                    v = chars['vip']
                    flying.append(dict(kind='glasses', t0=t, dur=.9, p0=(v.x + 20, fp['p1'][1] + 110), p1=(v.x - 170, FLOOR - 20), arc=-300, spin=-720, then='floor'))
                    flying.append(dict(kind='chappal', t0=t, dur=.8, p0=fp['p1'], p1=(fp['p1'][0] + 330, FLOOR - 40), arc=-260, spin=540, then='floor'))
                    continue
            x = fp['p0'][0] + (fp['p1'][0] - fp['p0'][0]) * min(p, 1)
            y = fp['p0'][1] + (fp['p1'][1] - fp['p0'][1]) * min(p, 1) + fp['arc'] * 4 * min(p, 1) * (1 - min(p, 1))
            ITEMS[fp['kind']](c, x, y, fp['spin'] * min(p, 1), 1.0) if fp['kind'] != 'box' else draw_box(c, x, y, fp['spin'] * min(p, 1), 1, fp.get('lid', 0))
        c.restore()
        if ik > 0:
            rnd = random.Random(int(t * 20))
            for _ in range(46):
                ang = rnd.uniform(0, 2 * math.pi); r0 = rnd.uniform(560, 760); wdt = rnd.uniform(.012, .03)
                path = skia.Path(); cx_, cy_ = W / 2, 1000
                path.moveTo(cx_ + 1600 * math.cos(ang - wdt), cy_ + 1600 * math.sin(ang - wdt)); path.lineTo(cx_ + r0 * math.cos(ang), cy_ + r0 * math.sin(ang))
                path.lineTo(cx_ + 1600 * math.cos(ang + wdt), cy_ + 1600 * math.sin(ang + wdt)); path.close()
                c.drawPath(path, P(skia.Color(20, 20, 20, int(200 * ik))))
            if ik > .8: c.drawRect(skia.Rect.MakeWH(W, H), P(skia.Color(255, 255, 255, int(255 * (ik - .8) / .2 * .7))))
        img = surf.makeImageSnapshot().toarray()  # BGRA
        fr = Image.fromarray(img[:, :, [2, 1, 0, 3]].copy(), 'RGBA')
        dr = ImageDraw.Draw(fr)
        if b.get('gag') == 'lightsout' and t < T:
            lo = lt / b['dur']
            dark = 0 if lt < .12 else (150 if lt < .2 else (0 if lt < .28 else (240 if lo < .9 else int(240 * (1 - (lo - .9) / .1)))))
            if dark:
                fr.alpha_composite(Image.new('RGBA', (W, H), (0, 0, 10, dark))); dr = ImageDraw.Draw(fr)
                if dark >= 200:
                    for k, (hx_, hy_, rr) in headpos.items():
                        blink_ = (int(lt * 3) % 4 == 3)
                        for sx in (-1, 1):
                            ex_, ey_ = hx_ + sx * rr * .38, hy_ - rr * .05
                            if blink_: dr.line((ex_ - rr * .14, ey_, ex_ + rr * .14, ey_), fill=(255, 255, 255), width=6)
                            else:
                                dr.ellipse((ex_ - rr * .16, ey_ - rr * .2, ex_ + rr * .16, ey_ + rr * .2), fill=(255, 255, 255))
                                dr.ellipse((ex_ - rr * .06 + sx * 4, ey_ - rr * .06, ex_ + rr * .06 + sx * 4, ey_ + rr * .06), fill=(0, 0, 0))
        if t < T:
            if b.get('say') and lt <= b['dur'] - b.get('pad', .15):
                ch_ = chunks(b['say']); dur = b['dur'] - b.get('pad', .15)
                lens = [sum(len(w) + 1 for w in q) for q in ch_]; tot = sum(lens); acc = 0; ci = len(ch_) - 1
                for kk, L in enumerate(lens):
                    if lt < (acc + L) / tot * dur: ci = kk; break
                    acc += L
                q = ch_[ci]; cst = acc / tot * dur; cd = lens[ci] / tot * dur
                wi = min(len(q) - 1, int((lt - cst) / max(cd, .01) * len(q)))
                lay = caption(q, wi); sc = .8 + .2 * eout((lt - cst) / .1)
                lay = lay.resize((int(W * sc), int(440 * sc))); fr.alpha_composite(lay, ((W - lay.width) // 2, 330))
            if b.get('text'):
                k_ = eout(lt / .25); f = font(max(10, int(120 * k_)))
                dr.text((W / 2, 520), b['text'], font=f, fill=(255, 60, 60), anchor='mm', stroke_width=12, stroke_fill=(255, 255, 255))
            if t < 2.8:
                y = int(110 - 220 * (1 - eout(t / .4)))
                dr.rounded_rectangle((70, y, W - 70, y + 110), 30, fill=(20, 20, 20)); dr.text((W / 2, y + 55), TITLE, font=TF2, fill=(255, 222, 40), anchor='mm')
            if HOOK and .03 < t < max(HOOK_END, 1.5):
                hk = eout(t / .22) * (1 + .06 * math.sin(t * 14)); f = font(max(40, int(HOOK_SZ * hk)))
                dr.text((W / 2, 560), HOOK, font=f, fill=(255, 222, 40), anchor='mm', stroke_width=14, stroke_fill=(0, 0, 0))
        else:
            lt2 = t - T; k_ = eout(lt2 / .35)
            ov = Image.new('RGBA', (W, H), (0, 0, 0, int(110 * k_))); fr.alpha_composite(ov)
            dr = ImageDraw.Draw(fr)
            dr.text((W / 2, 520), 'FOLLOW KARO!', font=font(max(10, int(118 * k_))), fill=(255, 222, 40), anchor='mm', stroke_width=12, stroke_fill=(0, 0, 0))
            dr.text((W / 2, 660), 'VIP Bhai ki agli kahani kal', font=font(max(10, int(64 * k_))), fill=(255, 255, 255), anchor='mm', stroke_width=8, stroke_fill=(0, 0, 0))
        if fi == FI_T0: FIRST = fr.copy()
        if FIRST is not None and t > total - LOOP: fr = Image.blend(fr, FIRST, min(1.0, (t - (total - LOOP)) / LOOP))
        ff.stdin.write(fr.tobytes())
    ff.stdin.close(); ff.wait(); os.remove(wav)
    # prepend the teaser (cut from the rendered story) so the first second shows the twist
    body = out + '.body.mp4'; os.replace(out, body)
    # the teaser carries the hook question big at the bottom, so the very first frame names the conflict
    dtx = ''
    if HOOK:
        hf = out + '.hook.txt'; open(hf, 'w', encoding='utf-8').write(HOOK)
        hsz = 120
        while hsz > 60 and ImageDraw.Draw(Image.new('RGB', (1, 1))).textlength(HOOK, font=font(hsz)) > W - 140: hsz -= 4
        esc = lambda s: s.replace('\\', '/').replace(':', '\\:').replace("'", "\\'")
        dtx = (f",drawtext=fontfile='{esc(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'Baloo2.ttf'))}':textfile='{esc(hf)}'"
               f":fontsize={hsz}:fontcolor=0xFFDE28:borderw=12:bordercolor=black:x=(w-text_w)/2:y=h*0.80")
    fc = (f"[0:v]split[v1][v2];[0:a]asplit[a1][a2];"
          f"[v1]trim=start={T0:.3f}:duration={TEASE},setpts=PTS-STARTPTS{dtx}[tv];[a1]atrim=start={T0:.3f}:duration={TEASE},asetpts=PTS-STARTPTS,afade=t=out:st={TEASE - .12:.2f}:d=0.12[ta];"
          f"[v2]setpts=PTS-STARTPTS[mv];[a2]asetpts=PTS-STARTPTS[ma];[tv][ta][mv][ma]concat=n=2:v=1:a=1[v][a]")
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', body, '-filter_complex', fc, '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-preset', 'slow', '-crf', '16',
                    '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-r', str(FPS), '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', out], check=True)
    os.remove(body); total += TEASE
    if HOOK and os.path.exists(out + '.hook.txt'): os.remove(out + '.hook.txt')
    print('RENDERED', out, round(total, 1))

TYPE = None
def icon(c, who, st, lt, ch):
    global TYPE
    if TYPE is None: TYPE = skia.Typeface.MakeFromFile(os.path.join(HERE, 'Baloo2.ttf'))
    e, x = st.get('eyes'), st.get('expr')
    hx = st['x']; hy = st['y'] - (ch.pup.torso + 2.4 * ch.pup.R + 40) * SCALE
    pop = eout(lt / .2); bob = 8 * math.sin(lt * 6)
    def txt(s, col, sz, dx=0):
        f = skia.Font(TYPE, sz * pop); f.setEmbolden(True)
        tb = skia.TextBlob.MakeFromString(s, f); w = f.measureText(s)
        c.drawTextBlob(tb, hx + dx - w / 2, hy + bob, P(skia.Color(0, 0, 0), 12))
        c.drawTextBlob(tb, hx + dx - w / 2, hy + bob, P(col))
    if st.get('stars') is not None: return
    if e == 'sus': txt('?', skia.Color(255, 220, 40), 120, 90 * FACE[who])
    elif e in ('wide', 'shockhands') and lt < 1.2: txt('!!', skia.Color(255, 60, 60), 120, 90 * FACE[who])
    elif x == 'smug' and who == 'vip':
        for k_, (dx, dy) in enumerate([(-140, 40), (150, -10), (120, 90)]):
            s_ = (12 + 6 * math.sin(lt * 7 + k_)) * pop
            ch.pup.star(c, hx + dx, hy + dy + 60, s_)

def cur_arms(ch, t):
    p = (t - ch.t_change) / .22
    tgt = POSES[ch.cur['pose']]
    return {k: ch.prev_arms[k] + (tgt[k] - ch.prev_arms[k]) * ease(p) for k in tgt}

def char_state(ch, b, bi, beats, t, lt, envs, blinks):
    who = ch.who; speaking = b.get('who') == who and 'say' in b
    arms = cur_arms(ch, t)
    # movement
    if getattr(ch, 'move', None):
        x0, x1, ts, du = ch.move; p = (t - ts) / du
        ch.x = x0 + (x1 - x0) * ease(p)
        walking = 0 < p < 1
    else: walking = False
    st = dict(x=ch.x, y=FLOOR - (ch.pup.ul + ch.pup.ll_ + 4) * SCALE, face=FACE[who], arms=arms, legs=dict(LEGS),
              eyes=ch.cur['eyes'], expr=ch.cur['expr'], tilt=0, lean=ch.cur.get('lean', 0), pose_name=ch.cur['pose'])
    if ch.cur.get('glasses'): st['glasses'] = ch.cur['glasses']
    if ch.item: st['item'] = hand_item(ch.item)
    fx = ch.cur.get('fx', [])
    # walk-in intro
    if b.get('walk_in') == who:
        p = lt / b['dur']; ch.x = -220 + (HOME[who] + 220) * ease(min(1, p * 1.05)); st['x'] = ch.x
        walking = p < .95
    if walking:
        ph = t * 2 * math.pi * 1.7
        st['legs'] = dict(ll=-26 * math.sin(ph), lk=max(0, 35 * math.sin(ph + 1.2)), rl=-26 * math.sin(ph), rk=max(0, -35 * math.sin(ph + 1.2)))
        st['y'] -= abs(math.sin(ph)) * 10
        st['arms'] = dict(arms); st['arms']['ls'] = arms['ls'] - 18 * math.sin(ph); st['arms']['rs'] = arms['rs'] + 18 * math.sin(ph)
        st['tilt'] = 3 * math.sin(ph)
    # talking
    if speaking:
        e = envs.get(bi); fi = int(lt * FPS)
        st['mouth'] = float(e[fi]) if e is not None and fi < len(e) else 0
        st['tilt'] += 4 * math.sin(lt * 5.3); st['y'] -= 6 * st['mouth']
        if ch.cur['pose'] in ('idle', 'point', 'offer', 'hold', 'hold_up', 'shrug'):
            st['arms'] = dict(st['arms']); st['arms']['rs'] += 10 * math.sin(lt * 6.5); st['arms']['re'] += 8 * math.sin(lt * 4.1)
    else:
        st['tilt'] += 2 * math.sin(t * 1.6 + (0 if who == 'vip' else 2))
        st['y'] -= 3 * math.sin(t * 2.2)
    if any(0 <= t - bt < .13 for bt in blinks): st['blink'] = True
    if 'jump' in fx: st['y'] -= 90 * max(0, math.sin(math.pi * min(lt / .45, 1)))
    if 'shake' in fx and lt < .6: st['x'] += 9 * math.sin(lt * 70)
    if 'laugh' in fx:
        st['y'] -= 10 * abs(math.sin(lt * 13)); st['tilt'] += 6 * math.sin(lt * 13); st['lean'] = -8 + 4 * math.sin(lt * 13)
        st['arms'] = dict(st['arms']); st['arms']['re'] += 10 * math.sin(lt * 13)
    if 'shakebox' in fx:
        st['arms'] = dict(st['arms']); st['arms']['re'] += 14 * math.sin(lt * 22)
    if 'sweat' in fx: st['sweat'] = True
    if 'anger' in fx: st['anger'] = True; st['x'] += 3 * math.sin(lt * 40)
    if 'tremble' in fx: st['x'] += 4 * math.sin(lt * 55)
    # chappal hit + fall
    if b.get('gag') == 'chappal' and who == 'vip' and t >= b['_hit']:
        ch.fall_t = ch.fall_t or b['_hit']
    if ch.fall_t is not None and who == 'vip':
        dt = t - ch.fall_t; p = eout(dt / .25)
        st['lean'] = 14 * math.sin(dt * 5) * min(1, dt * 3); st['tilt'] = 10 * math.sin(dt * 5 + 1)
        st['x'] += 12 * math.sin(dt * 5)
        st['stars'] = t; st['eyes'] = 'dizzy'; st['glasses'] = 'off'; st['expr'] = 'grin'; st['mouth'] = 0
        st['bump'] = p; st['arms'] = dict(ls=35 + 10 * math.sin(dt * 6), le=20, rs=35 - 10 * math.sin(dt * 6), re=20)
        st['legs'] = dict(ll=12, lk=8, rl=12, rk=8)
        st['sweat'] = False
    return st

if __name__ == '__main__':
    main(*sys.argv[1:4])
