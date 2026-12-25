"""Local research with a bounded first report. No scheduling side effects on import."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
from contextlib import closing
import hashlib,json,os,sqlite3,stat,time,uuid
import ruya_settings as settings
ROOT=settings.ROOT
HOME=settings.path("trial")
VAULT=settings.path("vault")
STATE=settings.path("state")
TR=timezone(timedelta(minutes=settings.SETTINGS.get("utc_offset_minutes",180)))
# Storage schema of the running trial. Do not invalidate an existing week.
VERSION='0.3.0'
WEEK=7*86400
INTERVAL=48*3600

def interval_seconds(c):
    # Existing 0.3.0 windows have no cadence field and use twelve-hour keys.
    hours=get(c,'interval_hours',12)
    if hours not in (12,48):
        raise ValueError('invalid research interval')
    return hours*3600

def slot_key(start,number,interval=INTERVAL):
    # Slot zero keeps its original database key. Future slots use scheduled local time.
    when=local(start+number*interval)
    return when.date().isoformat() if number==0 else when.isoformat(timespec='seconds')

def dumps(o):return json.dumps(o,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def _is_link_or_reparse(path):
    try:
        info=Path(path).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_reparse_tag',0)) or bool(getattr(info,'st_file_attributes',0)&0x400)
def _has_stop(home):
    return os.path.lexists(Path(home)/'DUR')
def save(p,obj):
    p=Path(p)
    if _is_link_or_reparse(p.parent) or _is_link_or_reparse(p):raise ValueError('file binding')
    tmp=p.with_name('.new-'+uuid.uuid4().hex)
    with tmp.open('x',encoding='utf8') as f:
        json.dump(obj,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)
def local(t):return datetime.fromtimestamp(t,TR)
def db(home=HOME,mode='rw'):
    home=Path(home)
    file=home/'trial.db'
    if _is_link_or_reparse(home) or _is_link_or_reparse(file) or file.resolve()!=file:raise ValueError('file binding')
    c=sqlite3.connect(file.as_uri()+'?mode='+mode,uri=True,timeout=3)
    c.row_factory=sqlite3.Row
    return c
def get(c,k,d=None):
    r=c.execute('SELECT v FROM meta WHERE k=?',(k,)).fetchone()
    return json.loads(r[0]) if r else d
def put(c,k,v):c.execute('INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)',(k,dumps(v)))
def log(c,run,event,**data):
    c.execute('INSERT INTO events(at,run,event,data) VALUES(?,?,?,?)',(time.time(),run,event,dumps(data)))
def gate(c,home=HOME,now=None):
    t=time.time() if now is None else now
    return (get(c,'mode')=='live' and get(c,'version')==VERSION and not _has_stop(home)
            and get(c,'bind')==[str(VAULT.resolve()),str(STATE.resolve())]
            and get(c,'end',0)-get(c,'start',0)==WEEK
            and get(c,'start',0)<=t
            and (t<get(c,'end',0) or (get(c,'continuous') is True and get(c,'interval_hours')==48)))
def init(home=HOME):
    import queue_store
    home=Path(home)
    if _is_link_or_reparse(home):raise ValueError('file binding')
    home.mkdir(parents=True,exist_ok=True)
    if os.path.lexists(home/'trial.db'):raise RuntimeError('already initialized')
    with closing(db(home,'rwc')) as c,c:
        c.executescript("""
        CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE events(at REAL,run TEXT,event TEXT,data TEXT);
        CREATE TABLE runs(id TEXT PRIMARY KEY,day TEXT UNIQUE,started REAL,ended REAL,status TEXT,summary TEXT);
        CREATE TABLE decisions(fingerprint TEXT PRIMARY KEY,run TEXT,kind TEXT);
        """)
        queue_store.init(c)
        for k,v in dict(version=VERSION,bind=[str(VAULT.resolve()),str(STATE.resolve())],mode='quiet',
                        previous_offer=0,start=0,end=0).items():put(c,k,v)
        log(c,'trial','init',version=VERSION)
def begin(c,home=HOME,previous=0,now=None,*,continuous=False):
    c.execute('BEGIN IMMEDIATE')
    if get(c,'start') or get(c,'mode')!='quiet' or _has_stop(home):raise ValueError('already started or closed')
    start=time.time() if now is None else now
    win=dict(continuous=continuous,version=VERSION,interval_hours=INTERVAL//3600,start=start,end=start+WEEK,local_start=local(start).isoformat(),
             local_end=local(start+WEEK).isoformat(),previous_offer=previous,mode='live',
             code={p.name:sha(p) for p in sorted(ROOT.iterdir()) if p.suffix in ('.py','.ps1')})
    for k,v in win.items():put(c,k,v)
    log(c,'trial','enabled',start=start,end=start+WEEK)
    c.commit()
    save(home/'window.json',win)
    return win
def claim(c,home=HOME,now=None):
    t=time.time() if now is None else now
    run=uuid.uuid4().hex[:16]
    c.execute('BEGIN IMMEDIATE')
    if not gate(c,home,t):
        c.rollback();return None
    start=get(c,'start')
    interval=interval_seconds(c)
    index=int((t-start)//interval)
    day=slot_key(start,index,interval)
    # Late wake-ups run only the current interval, never backfill an earlier one.
    if c.execute('SELECT 1 FROM runs WHERE started>=? AND started<? LIMIT 1',
                 (start+index*interval,start+(index+1)*interval)).fetchone():
        c.rollback();return None
    cursor=c.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,NULL,'running',NULL)",(run,day,t))
    if not cursor.rowcount:
        c.rollback();return None
    log(c,run,'attempt',day=day,code={n:sha(ROOT/n) if (ROOT/n).is_file() else None for n in get(c,'code')})
    c.commit()
    return run,day
def start():
    if not settings.allowed("research") or not settings.allowed("astra"):
        raise PermissionError("research disabled")
    with closing(db()) as c:
        win=begin(c,continuous=settings.allowed('continuous'))
        print(win['local_start'],win['local_end'])
def stop():
    if _is_link_or_reparse(HOME) or _is_link_or_reparse(HOME/'DUR'):raise ValueError('file binding')
    (HOME/'DUR').touch(exist_ok=True)
    with closing(db()) as c,c:
        put(c,'mode','off');log(c,'trial','stopped')
def status():
    with closing(db(HOME,'ro')) as c:
        print(dumps(dict(version=VERSION,mode=get(c,'mode'),active=gate(c),continuous=get(c,"continuous",False),start=get(c,'start'),end=get(c,'end'),
                         runs=[dict(x) for x in c.execute('SELECT id,day,status,started,ended FROM runs')])))
if __name__=='__main__':
    import sys
    if not settings.SETTINGS: raise SystemExit("Configure the trial first")
    {'init':init,'start':start,'stop':stop,'status':status}[sys.argv[1]]()
