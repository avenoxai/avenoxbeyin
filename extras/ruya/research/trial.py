"""Local research with a bounded first report. No scheduling side effects on import."""
from datetime import datetime, timedelta, timezone
from contextlib import closing
import hashlib,json,os,sqlite3,time,uuid
try:
    import ruya_settings as settings
except ValueError as exc:
    if __name__!='__main__':raise
    raise SystemExit(str(exc))
from ruya_files import write_file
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
def save(p,obj):
    write_file(p,json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8'))
def local(t):return datetime.fromtimestamp(t,TR)
def db(home=HOME,mode='rw'):
    file=home/'trial.db'
    if file.is_symlink() or file.resolve()!=file:raise ValueError('file binding')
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
    return (get(c,'mode')=='live' and get(c,'version')==VERSION and not (home/'DUR').exists()
            and get(c,'bind')==[str(VAULT.resolve()),str(STATE.resolve())]
            and get(c,'end',0)-get(c,'start',0)==WEEK
            and get(c,'start',0)<=t
            and (t<get(c,'end',0) or (get(c,'continuous') is True and get(c,'interval_hours')==48)))
def init(home=HOME):
    import queue_store
    home.mkdir(parents=True,exist_ok=True)
    path=home/'trial.db'
    if path.is_symlink():raise ValueError('file binding')
    try:
        os.close(os.open(path,os.O_CREAT|os.O_EXCL|os.O_RDWR,0o600))
    except FileExistsError:
        raise RuntimeError('already initialized') from None
    try:
        with closing(db(home,'rw')) as c,c:
            c.execute('BEGIN IMMEDIATE')
            for statement in (
                'CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT NOT NULL)',
                'CREATE TABLE events(at REAL,run TEXT,event TEXT,data TEXT)',
                'CREATE TABLE runs(id TEXT PRIMARY KEY,day TEXT UNIQUE,started REAL,ended REAL,status TEXT,summary TEXT)',
                'CREATE TABLE decisions(fingerprint TEXT PRIMARY KEY,run TEXT,kind TEXT)',
            ):
                c.execute(statement)
            queue_store.init(c)
            for k,v in dict(version=VERSION,bind=[str(VAULT.resolve()),str(STATE.resolve())],mode='quiet',
                            previous_offer=0,start=0,end=0).items():put(c,k,v)
            log(c,'trial','init',version=VERSION)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
def begin(c,home=HOME,previous=0,now=None,*,continuous=False):
    c.execute('BEGIN IMMEDIATE')
    if get(c,'start') or get(c,'mode')!='quiet' or (home/'DUR').exists():raise ValueError('already started or closed')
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
    (HOME/'DUR').touch(exist_ok=True)
    with closing(db()) as c,c:
        put(c,'mode','off');log(c,'trial','stopped')
def status():
    with closing(db(HOME,'ro')) as c:
        print(dumps(dict(version=VERSION,mode=get(c,'mode'),active=gate(c),continuous=get(c,"continuous",False),start=get(c,'start'),end=get(c,'end'),
                         runs=[dict(x) for x in c.execute('SELECT id,day,status,started,ended FROM runs')])))
def problem(exc):
    """One sentence for the terminal. A refusal keeps its own text, a broken trial.db is named."""
    file=HOME/'trial.db'
    if file.is_dir():reason='bir dosya değil, klasör'
    elif file.is_symlink():reason='bir bağlantı'
    elif not file.exists():reason='yok'
    elif not os.access(file,os.R_OK):return f'{file} okunamıyor, okuma izni yok. Dosyanın iznini düzeltin.'
    elif 'locked' in str(exc):return f'{file} başka bir işlem tarafından kullanılıyor. Biraz sonra yeniden deneyin.'
    elif 'not a database' in str(exc) or 'malformed' in str(exc):reason='bozuk ya da bir deney veritabanı değil'
    elif 'no such table' in str(exc) or isinstance(exc,json.JSONDecodeError):reason='beklenen biçimde bir deney veritabanı değil'
    elif isinstance(exc,sqlite3.Error):
        return f'{file} açılamıyor ya da yazılamıyor ({exc}). Dosyanın ve klasörünün iznini, diskteki yeri kontrol edin.'
    else:return f'{type(exc).__name__}: {exc}'
    # kur.py start never replaces an existing trial.db.
    move='Onu başka yere taşıyın, sonra' if os.path.lexists(file) else 'Dosyayı'
    return f'{file} {reason}. {move} yedeğinden geri yükleyin ya da kur.py start --apply ile yeni deney başlatın.'
if __name__=='__main__':
    import sys
    if not settings.SETTINGS: raise SystemExit(settings.missing())
    try:
        {'init':init,'start':start,'stop':stop,'status':status}[sys.argv[1]]()
    except (sqlite3.Error,OSError,ValueError,RecursionError) as exc:
        raise SystemExit(problem(exc))
