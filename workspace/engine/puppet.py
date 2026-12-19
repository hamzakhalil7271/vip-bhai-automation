"""Rigged vector puppets for VIP Bhai and the girl (Zoya), drawn with skia.
Every limb, the head, eyes and mouth are separate so they can move."""
import math, skia

BLACK = skia.Color(18, 18, 18)
WHITE = skia.Color(255, 255, 255)
OUT = 6.5

def P(color, w=None, cap=True, aa=True):
    p = skia.Paint(AntiAlias=aa, Color=color)
    if w is not None:
        p.setStyle(skia.Paint.kStroke_Style); p.setStrokeWidth(w)
        if cap:
            p.setStrokeCap(skia.Paint.kRound_Cap); p.setStrokeJoin(skia.Paint.kRound_Join)
    return p

def d(theta):  # 0 = straight down, +90 = forward (+x)
    r = math.radians(theta); return math.sin(r), math.cos(r)

def poly(c, pts, fill, outline=BLACK, ow=OUT):
    path = skia.Path(); path.moveTo(*pts[0])
    for q in pts[1:]: path.lineTo(*q)
    path.close(); c.drawPath(path, P(fill))
    if outline is not None: c.drawPath(path, P(outline, ow))

def limb(c, pts, w, col, outline=BLACK):
    path = skia.Path(); path.moveTo(*pts[0])
    for q in pts[1:]: path.lineTo(*q)
    if outline is not None and col != outline: c.drawPath(path, P(outline, w + OUT * 2))
    c.drawPath(path, P(col, w))

def circle(c, x, y, r, fill, outline=BLACK, ow=OUT):
    c.drawCircle(x, y, r, P(fill))
    if outline is not None: c.drawCircle(x, y, r, P(outline, ow))

def ellipse(c, x, y, rx, ry, fill, outline=None, ow=OUT):
    rect = skia.Rect.MakeLTRB(x - rx, y - ry, x + rx, y + ry)
    c.drawOval(rect, P(fill))
    if outline is not None: c.drawOval(rect, P(outline, ow))

def curve(c, pts, col, w):
    """quadratic through midpoint control: pts = [p0, ctrl, p1]"""
    path = skia.Path(); path.moveTo(*pts[0]); path.quadTo(*pts[1], *pts[2]); c.drawPath(path, P(col, w))

# ---------------- poses (outward-positive degrees) ----------------
# keys: ls, le, rs, re (shoulder, elbow for screen-left / screen-right arm in local facing-right coords;
# 'r' is the FRONT arm, the one nearer the other character)
POSES = {
 'idle':      dict(ls=10, le=-6, rs=10, re=6),
 'hands_hips':dict(ls=48, le=-100, rs=48, re=-100),
 'point':     dict(ls=10, le=-5, rs=100, re=5),
 'hold_up':   dict(ls=10, le=-6, rs=150, re=-25),
 'hold':      dict(ls=10, le=-6, rs=45, re=-60),
 'offer':     dict(ls=10, le=-6, rs=85, re=-5),
 'shrug':     dict(ls=55, le=75, rs=55, re=75),
 'glasses':   dict(ls=40, le=-115, rs=150, re=-150),
 'cheeks':    dict(ls=30, le=-185, rs=30, re=-185),
 'arms_up':   dict(ls=150, le=20, rs=150, re=20),
 'scratch':   dict(ls=10, le=-6, rs=155, re=-150),
 'hands_up':  dict(ls=110, le=60, rs=110, re=60),
 'shake_box': dict(ls=10, le=-6, rs=125, re=-125),
 'cross':     dict(ls=-5, le=-100, rs=-5, re=-100),
 'belly':     dict(ls=20, le=-120, rs=20, re=-120),
 'think':     dict(ls=30, le=-120, rs=20, re=-160),
}
LEGS = dict(ll=5, lk=0, rl=5, rk=0)

def lerp(a, b, t): return a + (b - a) * t
def mix_pose(a, b, t):
    return {k: lerp(a[k], b.get(k, a[k]), t) for k in a}

class Puppet:
    def __init__(s, kind):
        s.kind = kind
        if kind == 'vip':
            s.R = 92; s.torso = 205; s.shw = 70; s.hipw = 30; s.ua, s.la, s.aw = 92, 88, 30
            s.ul, s.ll_, s.lw = 125, 125, 30; s.legcol = BLACK; s.armcol = BLACK
        else:
            s.R = 84; s.torso = 175; s.shw = 52; s.hipw = 28; s.ua, s.la, s.aw = 85, 80, 24
            s.ul, s.ll_, s.lw = 135, 135, 44; s.legcol = skia.Color(226, 216, 196); s.armcol = BLACK

    def height(s): return s.ul + s.ll_ + s.torso + 14 + 2 * s.R

    # state: x, y (hip), face(+1 right/-1 left), lean, tilt, arms(dict), legs(dict), expr, eyes, mouth(0..1),
    #        blink(bool), glasses('on','up','off'), sweat, anger, stars(t), item(callable drawing at hand)
    def draw(s, c, st, scale=1.0):
        c.save(); c.translate(st['x'], st['y']); c.scale(scale * st.get('face', 1), scale)
        c.rotate(st.get('spin', 0))
        A = st['arms']; L = st.get('legs', LEGS); lean = st.get('lean', 0)
        # legs (hip local)
        feet = []
        for side, a, k in ((-1, L['ll'], L['lk']), (1, L['rl'], L['rk'])):
            hx = side * s.hipw
            th = -a if side < 0 else a
            kx, ky = d(th); knee = (hx + kx * s.ul, ky * s.ul)
            fx, fy = d(th - k); foot = (knee[0] + fx * s.ll_, knee[1] + fy * s.ll_)
            if s.kind == 'girl':
                s.pant(c, (hx, 0), knee, foot)
            else:
                limb(c, [(hx, 0), knee, foot], s.lw, s.legcol)
            feet.append(foot)
        for fx_, fy_ in feet: s.shoe(c, fx_, fy_)
        # torso frame
        c.save(); c.rotate(lean)
        T = s.torso
        sh = {(-1): (-s.shw, -T), 1: (s.shw, -T)}
        cross = st.get('pose_name') == 'cross'
        if not cross: s.arm(c, -1, sh[-1], A['ls'], A['le'], st, back=True)
        s.body(c, st)
        # head
        c.save(); c.translate(0, -T - 12 - s.R + 6); c.rotate(st.get('tilt', 0))
        s.head(c, st)
        c.restore()
        if cross: s.arm(c, -1, sh[-1], A['ls'], A['le'], st, back=False)
        s.arm(c, 1, sh[1], A['rs'], A['re'], st, back=False)
        c.restore()
        c.restore()

    def arm(s, c, side, sh, a, e, st, back):
        th = a if side > 0 else -a
        ex, ey = d(th); elbow = (sh[0] + ex * s.ua, sh[1] + ey * s.ua)
        th2 = th + (e if side > 0 else -e)
        hx, hy = d(th2); hand = (elbow[0] + hx * s.la, elbow[1] + hy * s.la)
        if st.get('nohands') and not back: return
        limb(c, [sh, elbow, hand], s.aw, s.armcol)
        if side > 0 and st.get('item'): st['item'](c, hand, th2)
        if not st.get('nohands'): circle(c, hand[0], hand[1], 19 if s.kind == 'vip' else 15, WHITE)

    def pant(s, c, hip, knee, foot):
        def quad(a, b, w0, w1):
            dx, dy = b[0] - a[0], b[1] - a[1]; L = math.hypot(dx, dy) or 1; nx, ny = -dy / L, dx / L
            return [(a[0] + nx * w0, a[1] + ny * w0), (b[0] + nx * w1, b[1] + ny * w1), (b[0] - nx * w1, b[1] - ny * w1), (a[0] - nx * w0, a[1] - ny * w0)]
        col = s.legcol
        poly(c, quad(hip, knee, 26, 27), col, BLACK, 5)
        poly(c, quad(knee, (foot[0], foot[1] - 6), 27, 33), col, BLACK, 5)
        c.drawCircle(knee[0], knee[1], 24, P(col))
        # cargo pocket on thigh
        mx, my = (hip[0] + knee[0]) / 2, (hip[1] + knee[1]) / 2 + 20
        c.drawRoundRect(skia.Rect.MakeLTRB(mx - 14, my - 16, mx + 14, my + 22), 5, 5, P(skia.Color(200, 190, 170)))
        c.drawRoundRect(skia.Rect.MakeLTRB(mx - 14, my - 16, mx + 14, my + 22), 5, 5, P(BLACK, 2.5))
        c.drawLine(mx - 14, my - 6, mx + 14, my - 6, P(BLACK, 2.5))

    def shoe(s, c, x, y):
        if s.kind == 'vip':
            path = skia.Path(); path.moveTo(x - 22, y - 4); path.quadTo(x - 22, y - 26, x + 4, y - 22)
            path.quadTo(x + 38, y - 14, x + 40, y + 4); path.lineTo(x - 22, y + 4); path.close()
            c.drawPath(path, P(BLACK)); c.drawPath(path, P(skia.Color(120, 120, 120), 3))
            curve(c, [(x - 8, y - 18), (x + 6, y - 20), (x + 18, y - 14)], skia.Color(200, 200, 200), 3)
        else:
            rect = skia.Rect.MakeLTRB(x - 32, y - 26, x + 44, y + 8)
            c.drawRoundRect(rect, 14, 14, P(WHITE)); c.drawRoundRect(rect, 14, 14, P(BLACK, 5))
            c.drawLine(x - 30, y - 2, x + 42, y - 2, P(skia.Color(160, 160, 160), 5))
            for k in range(3): c.drawLine(x - 4 + k * 9, y - 22, x + 2 + k * 9, y - 14, P(BLACK, 2.5))

    def body(s, c, st):
        T = s.torso
        if s.kind == 'vip':
            poly(c, [(-s.shw - 6, -T), (s.shw + 6, -T), (s.hipw + 30, 4), (-s.hipw - 30, 4)], BLACK)
            poly(c, [(-24, -T - 2), (24, -T - 2), (0, -T + 78)], WHITE, BLACK, 4)
            poly(c, [(0, -T + 6), (-9, -T + 22), (0, -T + 105), (9, -T + 22)], BLACK, BLACK, 2)
            c.drawLine(-24, -T, -40, -T + 85, P(skia.Color(70, 70, 70), 3))
            c.drawLine(24, -T, 40, -T + 85, P(skia.Color(70, 70, 70), 3))
            poly(c, [(36, -T + 70), (54, -T + 66), (52, -T + 76)], WHITE, None)
            for yy in (-T + 120, -T + 150): circle(c, 0, yy, 4, skia.Color(60, 60, 60), None)
        else:
            poly(c, [(-s.shw - 4, -T + 6), (s.shw + 4, -T + 6), (s.hipw + 16, 0), (-s.hipw - 16, 0)], BLACK)
            c.drawRoundRect(skia.Rect.MakeLTRB(-s.shw + 30, -T - 10, s.shw - 30, -T + 14), 8, 8, P(BLACK))
            c.drawLine(-s.hipw - 16, -6, s.hipw + 16, -6, P(skia.Color(40, 30, 25), 10))
            c.drawRoundRect(skia.Rect.MakeLTRB(-9, -13, 9, 1), 3, 3, P(skia.Color(200, 170, 80)))
            # shoulder bag strap + bag on back hip
            c.drawLine(-s.shw + 6, -T + 8, -s.hipw - 22, -10, P(BLACK, 5))
            r = skia.Rect.MakeLTRB(-s.hipw - 50, -30, -s.hipw - 4, 12)
            c.drawRoundRect(r, 8, 8, P(skia.Color(25, 25, 25))); c.drawRoundRect(r, 8, 8, P(BLACK, 4))
            c.drawLine(-s.hipw - 46, -18, -s.hipw - 8, -18, P(skia.Color(70, 70, 70), 3))
            c.drawCircle(-s.hipw - 27, -12, 4, P(skia.Color(210, 175, 80)))

    def head(s, c, st):
        if st.get('himg') is not None: return s.head_img(c, st)
        R = s.R; ex = st.get('eyes', 'normal'); fwd = 8
        if s.kind == 'girl':
            hair = skia.Color(43, 29, 23)
            # back hair + strands
            path = skia.Path(); path.moveTo(-R - 8, -10)
            path.cubicTo(-R - 30, 80, -R + 4, 130, -R + 20, 150); path.lineTo(-R + 40, 60)
            path.lineTo(R - 40, 60); path.lineTo(R - 20, 150); path.cubicTo(R - 4, 130, R + 30, 80, R + 8, -10); path.close()
            c.drawPath(path, P(hair))
            circle(c, 14, -R - 26, 40, hair, BLACK, 3)
            for k in range(3): curve(c, [(-12 + k * 12, -R - 50), (14 + k * 6, -R - 26), (-4 + k * 14, -R - 2)], skia.Color(80, 60, 50), 3)
        circle(c, 0, 0, R, WHITE)
        if s.kind == 'vip':
            for (x0, y0, x1, y1, cx, cy) in [(-30, -R + 6, -70, -R - 40, -60, -R - 10), (-10, -R + 2, -30, -R - 50, -12, -R - 30),
                                              (10, -R + 2, 16, -R - 55, 20, -R - 30), (28, -R + 6, 60, -R - 40, 48, -R - 20),
                                              (-50, -R + 20, -92, -R - 6, -80, -R + 6)]:
                path = skia.Path(); path.moveTo(x0, y0); path.quadTo(cx, cy, x1, y1); c.drawPath(path, P(BLACK, 7))
        s.face(c, st, ex, fwd)
        if s.kind == 'girl':
            hair = skia.Color(43, 29, 23)
            path = skia.Path(); path.moveTo(-R - 4, 4); path.cubicTo(-R, -R * 1.2, R, -R * 1.3, R + 4, 4)
            path.quadTo(R - 10, -R * .45, R * .25, -R * .55); path.quadTo(0, -R * .2, -R * .3, -R * .55)
            path.quadTo(-R + 6, -R * .4, -R - 4, 4); path.close()
            c.drawPath(path, P(hair))
            for sx in (-1, 1):
                curve(c, [(sx * (R - 6), -10), (sx * (R + 10), 60), (sx * (R - 10), 120)], hair, 10)
        if st.get('sweat'):
            for i, (sx, sy) in enumerate([(R - 10, -R * .4), (R + 8, -R * .05)]):
                path = skia.Path(); path.moveTo(sx, sy - 22); path.quadTo(sx + 14, sy + 4, sx, sy + 10)
                path.quadTo(sx - 14, sy + 4, sx, sy - 22); c.drawPath(path, P(skia.Color(120, 200, 255))); c.drawPath(path, P(BLACK, 3))
        if st.get('anger'):
            col = skia.Color(230, 30, 40); x, y = R * .75, -R * .8
            for a in range(4):
                c.save(); c.translate(x, y); c.rotate(a * 90 + 45)
                curve(c, [(6, -16), (12, -8), (18, -16)], col, 6); c.restore()
        if st.get('bump'):
            k = st['bump']
            ellipse(c, -10, -R + 6 - 18 * k, 30 * k + 1, 24 * k + 1, skia.Color(255, 120, 120), BLACK, 5)
            ellipse(c, -18, -R - 2 - 22 * k, 8 * k + 1, 5 * k + 1, WHITE)
        if st.get('stars') is not None:
            t = st['stars']
            for k in range(4):
                ang = t * 6 + k * math.pi / 2
                s.star(c, math.cos(ang) * R * 1.1, -R * 1.05 + math.sin(ang) * 20, 16)
        if st.get('blush') or s.kind == 'girl':
            for sx in (-1, 1): ellipse(c, sx * 46 + fwd, 30, 16, 9, skia.Color(255, 170, 185, 200))

    def head_img(s, c, st):
        img, m = st['himg']; R = s.R
        k = R / m['r'] * (1.0 if s.kind == 'vip' else 0.9)
        mo = st.get('mouth', 0)
        c.save(); c.scale(k, k)
        sy = 1 + (.06 * mo if m['kind'] != 'closed' else 0)
        c.translate(-m['cx'], -m['cy']); 
        if sy != 1:
            c.save(); c.translate(0, m['cy'] - m['r']); c.scale(1, sy); c.translate(0, -(m['cy'] - m['r']))
        c.drawImage(img, 0, 0, skia.SamplingOptions(skia.CubicResampler.Mitchell()), skia.Paint(AntiAlias=True))
        if sy != 1: c.restore()
        if m['kind'] == 'closed' and mo > .08:
            r = m['r']; mx, my = m['mx'], m['my']
            ellipse(c, mx, my, r * .34, r * .17, WHITE)
            w = r * (.2 + .05 * mo); h = r * (.06 + .26 * mo)
            rect = skia.Rect.MakeLTRB(mx - w, my - h * .35, mx + w, my + h * .65)
            c.drawOval(rect, P(skia.Color(120, 20, 30))); c.drawOval(rect, P(BLACK, max(2.5, r * .045)))
            if h > r * .12: ellipse(c, mx, my + h * .38, w * .55, h * .18, skia.Color(240, 100, 110))
        c.restore()
        R = s.R
        if st.get('sweat'):
            for (sx, sy_) in [(R - 6, -R * .4), (R + 10, -R * .05)]:
                path = skia.Path(); path.moveTo(sx, sy_ - 22); path.quadTo(sx + 14, sy_ + 4, sx, sy_ + 10)
                path.quadTo(sx - 14, sy_ + 4, sx, sy_ - 22); c.drawPath(path, P(skia.Color(120, 200, 255))); c.drawPath(path, P(BLACK, 3))
        if st.get('anger') and s.kind == 'vip':
            col = skia.Color(230, 30, 40); x, y = R * .75, -R * .8
            for a in range(4):
                c.save(); c.translate(x, y); c.rotate(a * 90 + 45); curve(c, [(6, -16), (12, -8), (18, -16)], col, 6); c.restore()
        if st.get('bump'):
            kb = st['bump']; ellipse(c, -10, -R + 2 - 18 * kb, 30 * kb + 1, 24 * kb + 1, skia.Color(255, 120, 120), BLACK, 5)
            ellipse(c, -18, -R - 6 - 22 * kb, 8 * kb + 1, 5 * kb + 1, WHITE)
        if st.get('stars') is not None:
            t = st['stars']
            for kk in range(4):
                ang = t * 6 + kk * math.pi / 2; s.star(c, math.cos(ang) * R * 1.15, -R * 1.1 + math.sin(ang) * 20, 16)

    def star(s, c, x, y, r):
        path = skia.Path()
        for i in range(10):
            a = -math.pi / 2 + i * math.pi / 5; rr = r if i % 2 == 0 else r * .45
            (path.moveTo if i == 0 else path.lineTo)(x + rr * math.cos(a), y + rr * math.sin(a))
        path.close(); c.drawPath(path, P(skia.Color(255, 215, 40))); c.drawPath(path, P(BLACK, 3))

    def face(s, c, st, ex, fwd):
        R = s.R; m = st.get('mouth', 0); expr = st.get('expr', 'smile')
        gl = st.get('glasses', 'on' if s.kind == 'vip' else 'off')
        blink = st.get('blink', False)
        ey = -6 if s.kind == 'vip' else 4; sep = 34 if s.kind == 'vip' else 32
        if gl != 'on':
            for sx in (-1, 1):
                x = sx * sep + fwd
                if ex == 'dizzy':
                    path = skia.Path(); ang0 = (st.get('stars') or 0) * 8 * sx
                    for i in range(40):
                        a = ang0 + i * .45; r = 2 + i * .55
                        (path.moveTo if i == 0 else path.lineTo)(x + r * math.cos(a), ey + r * math.sin(a))
                    c.drawPath(path, P(BLACK, 4.5)); continue
                if ex == 'happy' or blink:
                    curve(c, [(x - 14, ey + (4 if blink else 6)), (x, ey - (0 if blink else 10)), (x + 14, ey + (4 if blink else 6))], BLACK, 6)
                elif ex == 'wide':
                    circle(c, x, ey, 24, WHITE, BLACK, 5); circle(c, x + 3, ey + 2, 8, BLACK, None)
                elif s.kind == 'girl':
                    ellipse(c, x, ey, 15, 19, BLACK); circle(c, x + 5, ey - 7, 5, WHITE, None); circle(c, x - 4, ey + 6, 2.5, WHITE, None)
                    c.drawLine(x + sx * 12, ey - 14, x + sx * 22, ey - 20, P(BLACK, 3.5))
                    c.drawLine(x + sx * 14, ey - 6, x + sx * 24, ey - 9, P(BLACK, 3.5))
                else:
                    ellipse(c, x, ey, 14, 18, WHITE, BLACK, 5); circle(c, x + 4, ey + 2, 7, BLACK, None)
                if ex == 'angry':
                    c.drawLine(x - sx * 20, ey - 34, x + sx * 14, ey - 22, P(BLACK, 7))
                elif ex == 'wide':
                    curve(c, [(x - 16, ey - 38), (x, ey - 48), (x + 16, ey - 38)], BLACK, 5)
                elif ex == 'sus':
                    if sx == 1: curve(c, [(x - 16, ey - 34), (x, ey - 44), (x + 16, ey - 36)], BLACK, 5)
                    else: c.drawLine(x - 16, ey - 26, x + 16, ey - 26, P(BLACK, 5))
        if s.kind == 'vip' and gl in ('on', 'up'):
            gy = ey if gl == 'on' else -R * .62
            for sx in (-1, 1):
                x = sx * 34 + fwd
                path = skia.Path(); path.addRoundRect(skia.Rect.MakeLTRB(x - 30, gy - 20, x + 30, gy + 20), 12, 12)
                c.drawPath(path, P(BLACK))
                c.drawLine(x - 16, gy - 10, x - 4, gy - 14, P(skia.Color(140, 140, 140), 4))
            c.drawLine(-6 + fwd, gy - 8, 6 + fwd, gy - 8, P(BLACK, 6))
            c.drawLine(-64 + fwd, gy - 10, -R + 4, gy - 4, P(BLACK, 6))
            if gl == 'on' and ex == 'angry':
                for sx in (-1, 1): c.drawLine(fwd + sx * 60, -R * .5, fwd + sx * 12, -R * .32, P(BLACK, 7))
        # mouth
        my = 46 if s.kind == 'vip' else 50; mx = fwd + 2
        if m > 0.06 or expr in ('open', 'shout', 'laugh'):
            o = max(m, .55 if expr in ('open', 'shout', 'laugh') else 0)
            w = (24 if s.kind == 'vip' else 18) + (10 if expr in ('shout', 'laugh') else 0)
            h = 4 + 26 * o
            path = skia.Path()
            if expr == 'laugh' or expr == 'grin':
                path.moveTo(mx - w - 6, my - 6); path.quadTo(mx, my - 2, mx + w + 6, my - 6); path.quadTo(mx, my + h * 1.6, mx - w - 6, my - 6)
            else:
                path.addOval(skia.Rect.MakeLTRB(mx - w, my - h / 2, mx + w, my + h / 2))
            c.drawPath(path, P(skia.Color(120, 20, 30))); c.drawPath(path, P(BLACK, 4.5))
            if h > 14: ellipse(c, mx, my + h * .22, w * .55, h * .2, skia.Color(240, 100, 110))
        elif expr in ('frown',):
            curve(c, [(mx - 20, my + 8), (mx, my - 8), (mx + 20, my + 8)], BLACK, 5)
        elif expr == 'smug':
            curve(c, [(mx - 22, my - 4), (mx + 2, my + 12), (mx + 26, my - 10)], BLACK, 5)
        elif expr == 'nervous':
            path = skia.Path(); path.moveTo(mx - 24, my)
            for i in range(1, 7): path.lineTo(mx - 24 + i * 8, my + (-6 if i % 2 else 6))
            c.drawPath(path, P(BLACK, 4.5))
        else:
            curve(c, [(mx - 20, my - 4), (mx, my + 12), (mx + 20, my - 4)], BLACK, 5)
