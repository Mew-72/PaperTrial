"""Read-only paper experiment. One process per database."""
import datetime as dt, json, math, os, sqlite3, statistics, sys, time
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from pathlib import Path
import upstox

env = Path(__file__).with_name(".env")
if env.exists():
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

NSE = "--upstox" in sys.argv
LABEL = os.getenv("UPSTOX_INSTRUMENT","NSE") if NSE else "BTC/USD"
UNIT = "INR " if NSE else "$"
DAYS = int(os.getenv("TRIAL_DAYS","7"))
if DAYS < 0: raise SystemExit("Invalid TRIAL_DAYS")
ROOT = 'https://api.exchange.coinbase.com/products/BTC-USD/'
TOKEN, CHAT = os.getenv('TG_TOKEN'), os.getenv('TG_CHAT')
FEE = float(os.getenv('FEE_BPS','60'))/10000
if NSE:
    FEE = float(os.getenv("NSE_FEE_BPS","15"))/10000
    TOKEN = CHAT = None
if not 0 <= FEE < .1: raise SystemExit("Invalid fee")
def fetch(url, data=None):
    req=Request(url, urlencode(data).encode() if data else None, {'User-Agent':'PaperLab/1'})
    with urlopen(req,timeout=12) as r:
        return json.load(r)

def valid_book(bid, ask, bid_size, ask_size):
    return (0 < bid < ask < math.inf and 0 < bid_size < math.inf
            and 0 < ask_size < math.inf)


def valid_closes(prices):
    return all(0 < value < math.inf for value in prices)


def quote():
    if NSE: return upstox.book()
    q=fetch(ROOT+'book?level=1')
    stamp=dt.datetime.fromisoformat(q['time'])
    if stamp.tzinfo is None: raise ValueError("Missing exchange timezone")
    t=stamp.timestamp()
    b,v=map(float,q['bids'][0][:2])
    a,w=map(float,q['asks'][0][:2])
    if q.get('auction_mode') or not -1<=time.time()-t<=10 or not valid_book(b,a,v,w):
        raise ValueError('Invalid or stale book')
    return t,b,a,v,w

def candles():
    if NSE: return upstox.closes()
    end=int(time.time()//60)*60-60
    rows=fetch(ROOT+f'candles?granularity=60&start={end-31*60}&end={end+60}')
    d={r[0]:float(r[4]) for r in rows}
    return end,[d[end-i*60] for i in range(30,-1,-1)]

def filters(x):
    prompt=('Paper experiment. Is the rising trend supported by the recent closes? '
            f'Answer YES or NO. {LABEL} one-minute closes: '+json.dumps(x))
    out={}
    if os.getenv('OPENAI_API_KEY'):
        try:
            from openai import OpenAI
            r=OpenAI(timeout=15,max_retries=0).responses.create(
                model=os.environ['OPENAI_MODEL'],input=prompt,max_output_tokens=500,store=False)
            s=r.output_text.strip().upper().strip('.')
            if s not in ('YES','NO'): raise ValueError()
            out['OpenAI']=(s=='YES',s)
        except Exception as e: out['OpenAI']=(None,type(e).__name__)
    if os.getenv('GEMINI_API_KEY'):
        try:
            from google import genai
            c=genai.Client(api_key=os.environ['GEMINI_API_KEY'],http_options={'api_version':'v1beta','timeout':15000})
            r=c.decisions.create(model='gemini-decision-2',input=[{'type':'text','text':prompt}],
                questions={'trend':{'type':'noul','instructions':'Is the recent upward trend sustained?'}})
            p=float(r.answers['trend'].noul)
            if not 0<=p<=1: raise ValueError()
            out['Gemini']=(p>=.65,f'trend score {p:.3f}')
        except Exception as e: out['Gemini']=(None,type(e).__name__)
    if len(out)==2:
        votes=[i[0] for i in out.values()]
        out['Both']=(None if None in votes else all(votes),str(votes))
    return out

def tg(method,**data):
    return fetch('https://api.telegram.org/bot'+TOKEN+'/'+method,data)['result']

def send(msg):
    print(msg,flush=True)
    if TOKEN and CHAT:
        try: tg('sendMessage',chat_id=CHAT,text=msg[:4000])
        except Exception: print('Telegram delivery failed',flush=True)

def report(s):
    lines=[f'{LABEL} • PAPER • 5000 points each','Latest quote UTC '+s.get('stamp','unavailable')]
    for name,p in s['bots'].items():
        pos=s['positions'].get(name)
        mark=0 if not pos else pnl(pos,s['bid'])
        lines.append(f"{name} | {5000+p+mark:.2f} | realized {p:+.2f} | open {mark:+.2f}")
        if pos: lines.append(f"  Buy @ {UNIT}{pos['price']:.2f} • {pos['why']}")
        elif name in s['why']: lines.append('  '+s['why'][name])
    return '\n'.join(lines+[f"Rejected closed {s['n']} • hypothetical sum {s['shadow']:+.2f} pts",
        'Paused' if s['pause'] else 'Monitoring','/recent /rejected /pause /resume /status'])

def pnl(p,b):
    return p['stake']*(b/p['price']*(1-p['fee'])/(1+p['fee'])-1)

def save_state(db, state):
    with db:
        db.execute('INSERT OR REPLACE INTO state VALUES(1,?)', (json.dumps(state, allow_nan=False),))


def entry_command(state, message):
    command = message.get('text')
    if command not in ('/pause', '/resume'):
        return None
    if not abs(time.time() - message.get('date', 0)) <= 120:
        return 'Expired command. Send again.'
    state['pause'] = command == '/pause'
    if state['pause']:
        state['pending'].clear()
    return 'Entries paused. Exits active.' if state['pause'] else 'Entries enabled.'


def run():
    if NSE: upstox.instrument()
    db=sqlite3.connect(LABEL.replace('|','-')+'.db' if NSE else 'paper.db')
    db.executescript('CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,data TEXT); CREATE TABLE IF NOT EXISTS events(t REAL,msg TEXT);')
    row=db.execute('SELECT data FROM state').fetchone()
    s=json.loads(row[0]) if row else dict(start=None,offset=0,bar=0,last=0,bots={'Hold':0,'Momentum':0,'Reversion':0},
        positions={},pending={},n=0,shadow=0,why={},pause=False,day='',calls=0)
    def save():
        save_state(db,s)
    def log(msg,notify=False):
        db.execute('INSERT INTO events VALUES(?,?)',(time.time(),msg))
        save()
        if notify: send(msg)
    save()
    send(LABEL+' Paper only • /status /recent /rejected /pause /resume')
    while True:
        if TOKEN and CHAT:
            try:
                for u in tg('getUpdates',offset=s['offset'],timeout=0):
                    s['offset']=u['update_id']+1
                    m=u.get('message',{})
                    if str(m.get('chat',{}).get('id'))!=CHAT or m['chat']['type']!='private': continue
                    cmd=m.get('text','')
                    reply=entry_command(s,m)
                    if reply:
                        save()
                        send(reply)
                    elif cmd in ('/recent','/rejected'):
                        pattern='%REJECT%' if cmd=='/rejected' else '%'
                        send('\n'.join(r[0] for r in db.execute("SELECT datetime(t,'unixepoch')||' '||msg FROM events WHERE msg LIKE ? ORDER BY rowid DESC LIMIT 10",(pattern,))) or 'No events')
                    else: send(report(s))
                save()
            except Exception: print('Telegram polling unavailable',flush=True)
        try:
            if NSE and not upstox.active():
                print("NSE closed",flush=True)
                if '--once' in sys.argv: return
                time.sleep(60)
                continue
            tick(db,s,log)
            save()
            if '--once' in sys.argv: print(report(s)); return
        except (ValueError,KeyError,IndexError,OSError,TypeError,OverflowError) as e:
            print('Skipped feed cycle',type(e).__name__,getattr(e,'code',''),flush=True)
            if '--once' in sys.argv: raise
        time.sleep(10)

def tick(db,s,log):
    t,b,a,v,w=quote()
    if t<=s['last']: raise ValueError()
    s.update(last=t,bid=b,stamp=dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat(timespec='seconds'))
    day=s['stamp'][:10]
    if day!=s['day']:
        if s['day']: send(report(s))
        s.update(day=day,calls=0)
    if s['start'] is None: s['start']=t
    done=DAYS and t>=s['start']+DAYS*86400
    for k,p in list(s['positions'].items()):
        r=b/p['price']-1
        if 'exit' not in p:
            if not done and (k=='Hold' or (t-p['t']<3600 and -.01<r<.02)): continue
            p['exit']='trial end' if done else 'stop' if r<=-.01 else 'target' if r>=.02 else '60 min'
            if v<p['qty'] or time.time()-t>10:
                log(f"{k} triggered {p['exit']}, waiting for a fresh bid")
        if v<p['qty'] or time.time()-t>10: continue
        gain=pnl(p,b)
        del s['positions'][k]
        if p['reject']:
            s['n']+=1
            s['shadow']+=gain
        else: s['bots'][k]+=gain
        reason=p['exit']
        log(f"{k} sell {UNIT}{b} {reason} {gain:+.2f} pts • {p['why']}",not p['reject'])
    if done:
        s['pending'].clear()
        if not s['positions']:
            log('Trial complete\n'+report(s),True)
            raise SystemExit
        return
    if s['pause']: return
    for k,p in list(s['pending'].items()):
        if t<=p['t']: continue
        if time.time()-p['t']>60:
            del s['pending'][k]
            log(k+' expired without fresh fill')
            continue
        if (a-b)/b>.001 or time.time()-t>10: continue
        # 5000 points represent a reference $60 portfolio, not a live FX conversion.
        qty=p['stake']*.012/(a*(1+FEE))
        if NSE:
            qty=int(p['stake']/(a*(1+FEE)))
            if qty<1:
                del s['pending'][k]
                log(k+' insufficient points for one share')
                continue
        if w<qty: continue
        if NSE:
            p['stake']=qty*a*(1+FEE)
        del s['pending'][k]
        s['positions'][k]=dict(p,t=t,price=a,fee=FEE,qty=qty)
        log(f"{k} buy {UNIT}{a} • {p['why']}",not p['reject'])
    if int(t//300)<=s['bar']: return
    if NSE and dt.datetime.fromtimestamp(t,upstox.IST).time()<dt.time(9,46): return
    end,x=candles()
    if not valid_closes(x): raise ValueError("Invalid candle")
    if time.time()-t>10: raise ValueError("slow feed")
    s['bar']=int(t//300)
    def queue(name,vote,why):
        balance=s['bots'].setdefault(name,0)+5000
        s['why'][name]=why
        if vote is None:
            log(name+' unavailable '+why)
            return
        key=name if vote else 'REJECT '+name+' '+str(end)
        if key in s['positions'] or key in s['pending'] or balance<=4750: return
        s['pending'][key]=dict(t=time.time(),why=why,reject=not vote,stake=min(balance,5000 if name=='Hold' else 1000))
        log(key+' queued '+why)
    queue('Hold',True,'week benchmark')
    high=max(x[-21:-1])
    mean=statistics.mean(x[:-1])
    sd=statistics.pstdev(x[:-1])
    z=(x[-1]-mean)/sd if sd else 0
    why=f'close {x[-1]} vs 20m high {high}'
    log(f'bar {end} {why} z={z:.2f}')
    if z<=-2: queue('Reversion',True,f'30m z={z:.2f}')
    if x[-1]>high:
        queue('Momentum',True,why)
        if not NSE and s['calls']<12 and (os.getenv('OPENAI_API_KEY') or os.getenv('GEMINI_API_KEY')):
            s['calls']+=1
            # Reserve a round durably before making a potentially billable call.
            save_state(db,s)
            for name,(vote,detail) in filters(x).items():
                queue(name,vote,why+' '+detail)
    if '--once' not in sys.argv: print(report(s),flush=True)

if __name__=='__main__':
    if '--chat' in sys.argv:
        for u in tg('getUpdates',timeout=0):
            c=u.get('message',{}).get('chat',{})
            if c.get('type')=='private': print(c['id'],c.get('username',''))
    else: run()
