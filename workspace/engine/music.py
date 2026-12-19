"""All music and sound effects are synthesized here with numpy: 100% original, royalty-free."""
import numpy as np
SR=44100
NOTE={n:i for i,n in enumerate(['C','C#','D','D#','E','F','F#','G','G#','A','A#','B'])}
def hz(n,o=4): return 440*2**((NOTE[n]+12*(o-4)-9)/12)
def t_(d): return np.arange(int(d*SR))/SR
def xylo(f,d=.5,v=.5):
    t=t_(d); e=np.exp(-t*7)
    return v*e*(np.sin(2*np.pi*f*t)+.35*np.sin(2*np.pi*2.01*f*t)*np.exp(-t*12)+.15*np.sin(2*np.pi*3.9*f*t)*np.exp(-t*20))
def pad(fs,d,v=.12):
    t=t_(d); a=np.minimum(1,t/0.3)*np.minimum(1,(d-t)/0.4).clip(0)
    return v*a*sum(np.sin(2*np.pi*f*t)+.3*np.sin(2*np.pi*f*2*t) for f in fs)/len(fs)
def bass(f,d,v=.35):
    t=t_(d); return v*np.exp(-t*3)*np.sin(2*np.pi*f*t)
def kick(v=.8):
    t=t_(.25); f=50+120*np.exp(-t*30); return v*np.exp(-t*14)*np.sin(2*np.pi*np.cumsum(f)/SR)
def clap(v=.35,seed=0):
    t=t_(.18); n=np.random.default_rng(seed).standard_normal(len(t)); n=np.diff(n,prepend=0)
    return v*n*np.exp(-t*25)
def shaker(v=.08,seed=0):
    t=t_(.06); n=np.random.default_rng(seed).standard_normal(len(t)); n=np.diff(np.diff(n,prepend=0),prepend=0)/3
    return v*n*np.exp(-t*60)
def put(buf,x,at):
    i=int(at*SR); 
    if i>=len(buf): return
    x=x[:len(buf)-i]; buf[i:i+len(x)]+=x

CHORDS=[('C',['C','E','G']),('G',['G','B','D']),('A',['A','C','E']),('F',['F','A','C'])]
MEL=[0,2,4,7,9]  # pentatonic degrees in C
def scale_hz(deg,o=5):
    names=['C','D','E','G','A']; return hz(names[deg%5],o+deg//5)

def song_bed(bars,bpm=100,drums=True,v=1.0,seed=7):
    beat=60/bpm; buf=np.zeros(int(bars*4*beat*SR)+SR)
    rng=np.random.default_rng(seed)
    motif=[rng.integers(0,7) for _ in range(8)]
    for b in range(bars):
        root,ch=CHORDS[b%4]; t0=b*4*beat
        put(buf,pad([hz(n,4) for n in ch],4*beat,.07*v),t0)
        for k in range(4):
            put(buf,bass(hz(root,2),beat*.9,.3*v),t0+k*beat)
            if drums:
                if k in(0,2): put(buf,kick(.7*v),t0+k*beat)
                if k in(1,3): put(buf,clap(.25*v,b*4+k),t0+k*beat)
                for h in range(2): put(buf,shaker(.06*v,b*8+k*2+h),t0+k*beat+h*beat/2)
        for k in range(8):
            if rng.random()<.8:
                deg=(motif[k]+ (b%2)*2)%7
                put(buf,xylo(scale_hz(deg,5),.45,.16*v),t0+k*beat/2)
    return buf

def underscore(d,v=.5,seed=3):
    bpm=90; beat=60/bpm; bars=int(d/(4*beat))+1
    buf=np.zeros(int(d*SR)+SR); rng=np.random.default_rng(seed)
    for b in range(bars):
        root,ch=CHORDS[b%4]; t0=b*4*beat
        put(buf,pad([hz(n,4) for n in ch],4*beat,.05*v),t0)
        for k in range(4):
            n=ch[k%3]; put(buf,xylo(hz(n,5),.4,.05*v),t0+k*beat)
    return buf[:int(d*SR)]

def jingle(d=7.0):
    buf=np.zeros(int(d*SR))
    arp=['C','E','G','C','E','G','A','G']
    for i,n in enumerate(arp): put(buf,xylo(hz(n,5 if i<3 else 6 if n=='C' and i==3 else 5),.5,.35),.15*i)
    for k in range(10): put(buf,kick(.6),1.4+k*.6); put(buf,clap(.25,k),1.7+k*.6)
    melody=[('C',5),('E',5),('G',5),('A',5),('G',5),('E',5),('C',6),('C',6)]
    for i,(n,o) in enumerate(melody): put(buf,xylo(hz(n,o),.6,.3),1.4+i*.6)
    put(buf,pad([hz('C',4),hz('E',4),hz('G',4)],d-1.2,.12),1.2)
    return buf

def boing(v=.25):
    t=t_(.35); f=180+500*t*np.exp(-t*3); return v*np.exp(-t*6)*np.sin(2*np.pi*np.cumsum(f)/SR)
def whoosh(v=.25):
    t=t_(.5); n=np.random.default_rng(1).standard_normal(len(t)); e=np.sin(np.pi*t/.5)**2
    k=np.ones(30)/30; return v*e*np.convolve(n,k,'same')*3
def pop(v=.3):
    t=t_(.08); return v*np.exp(-t*60)*np.sin(2*np.pi*900*t)
def chime(v=.2):
    return sum(xylo(hz(n,7),.8,v/3) for n in ['C','E','G'])

def villain_sting(v=.5):
    """dark low brass-like hit + drum roll for Tiger's entrance"""
    d=2.2; t=t_(d); buf=np.zeros(len(t))
    for i,(f,at) in enumerate([(hz('C',2),0),(hz('D#',2),.35),(hz('F#',2),.7)]):
        tt=t_(d-at); e=np.minimum(1,tt/0.03)*np.exp(-tt*1.6)
        tone=sum(np.sign(np.sin(2*np.pi*f*k*tt))/k for k in (1,2,3))*0.33
        put(buf,v*e*tone,at)
    for k in range(14): put(buf,kick(.35*v*(k/14)),1.0+k*0.07)
    put(buf,kick(v),2.0)
    return buf
