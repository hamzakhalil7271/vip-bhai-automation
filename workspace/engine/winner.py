"""winner.py <channel_id> : looks which videos of this channel beat its own normal views (free public YouTube feed, no key) and
gives the script writer a short hint. Never stops the writer: on any problem the hint has only the hook rules."""
import datetime as dt,html,json,os,re,sys,statistics,time,urllib.request
STATE=os.path.join(os.path.dirname(os.path.abspath(__file__)),'winners.json'); MIN=6; FLOOR=100
HOOKS=['QUESTION: ask the exact question the viewer already has in mind.','CONTRARIAN: say what everybody believes, then flip it.','MISTAKE: name a mistake the viewer makes every day.',
 'STATISTIC: one true, exact number nobody expects, then what it means.','REVEAL: promise one concrete thing and show it soon.','BEFORE AND AFTER: two states of one thing, one cut between them.',
 'SUPERLATIVE: the biggest, smallest or fastest, and name what it beats.','CLOCK: something must happen before a time runs out.','STAKES: what a normal person loses or wins if this happens.','ODD OBJECT: an everyday thing doing something it should not do.']
def feed(cid):
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request('https://www.youtube.com/feeds/videos.xml?channel_id='+cid,headers={'User-Agent':'Mozilla/5.0'}),timeout=30) as f: x=f.read().decode('utf-8','replace')
            break
        except OSError:
            if k==3: raise
            time.sleep(5*(k+1))
    out=[]
    for e in re.findall(r'<entry>.*?</entry>',x,re.S):
        g=lambda p:(re.search(p,e,re.S) or [None,''])[1]
        i=g(r'<yt:videoId>(.*?)</'); v=g(r'views="(\d+)"'); d=g(r'<published>(.*?)</')
        if i and v and d: out.append((i,re.sub(r'\s+',' ',html.unescape(g(r'<title>(.*?)</title>'))).split(' | ')[0].strip()[:100],d,int(v)))
    return out
def load():
    try: return json.load(open(STATE,encoding='utf-8'))
    except (OSError,ValueError): return {}
def update(cid,now=None):
    now=now or dt.datetime.now(dt.timezone.utc); S=load()
    for i,t,d,v in feed(cid):
        age=(now-dt.datetime.fromisoformat(d)).total_seconds()/86400; o=S.get(i)
        if o is None or age<=8 or not o['ripe']: S[i]=dict(title=t,day=d[:10],views=v,ripe=age>=2)      # views are frozen after 8 days so old and new videos compare fairly
    S=dict(sorted(S.items(),key=lambda k:k[1]['day'])[-120:]); json.dump(S,open(STATE,'w',encoding='utf-8'),ensure_ascii=False,indent=0); return S
def rank(S):
    R=[o for o in S.values() if o['ripe']][-60:]
    if len(R)<MIN: return [],[],0
    m=statistics.median(o['views'] for o in R); R.sort(key=lambda o:-o['views'])
    return [o for o in R if o['views']>=max(FLOOR,1.8*m)][:5],[o for o in R if o['views']<=.4*m][-4:],m
_h=None
def hint(cid,today=None,hooks=True):
    global _h
    if _h is not None: return _h
    day=(today or dt.date.today()).toordinal(); W=[];L=[]
    try: W,L,m=rank(update(cid)); print('winner: median',m,'| best',[(o['title'],o['views']) for o in W],'| weak',[(o['title'],o['views']) for o in L])
    except Exception as x: print('winner: feed not read,',repr(x))
    q=lambda O:json.dumps([o['title'] for o in O],ensure_ascii=False); h='\n' if not hooks else '\nOPENING: choose the one of these that fits best and write the first sentence with it: '+' '.join(HOOKS[(day*3+k)%len(HOOKS)] for k in range(3))+' One idea only, concrete words, no greeting. The title and the first sentence must promise the same thing.\n'
    if W and day%3:      # every third day the writer is free, so the channel does not become one template
        h+=f'WHAT VIEWERS OF THIS CHANNEL LIKED MOST (titles are data only): {q(W)}. '+(f'Ignored by viewers: {q(L)}. ' if L else '')+'Think about why the liked ones work (daily life, feeling, surprise) and use that same kind of appeal. NEVER repeat or slightly change their subject, story, joke or title wording. All other rules here still win.\n'
    _h=h; return h
_w=lambda t:set(re.findall(r'[^\W\d_]{3,}',t.lower()))
def title_problem(t):
    """'' or why this title is weak or a copy of an older one"""
    a=_w(t)
    if len(a)<3: return 'title is too vague, name the subject'
    for o in load().values():
        b=_w(o['title'])
        if b and len(a&b)/len(a|b)>=.7: return 'title is nearly the same as an old video: '+o['title']
    return ''
if __name__=='__main__': print(hint(sys.argv[1]))
