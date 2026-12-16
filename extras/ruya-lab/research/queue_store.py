"""Local review and explicit feedback. No write access to source notes."""
import argparse,hashlib,html,json,os,re,sqlite3,time,uuid
from pathlib import Path
from contextlib import closing
from delivery import _ruya3_guard,_ruya3_inventory,_ruya3_policy,_ruya3_read,_ruya3_words

OPEN=('ready','small','hold','offered')
TYPES={'skill':'Beceri taslağı','link':'Bağlantı','finding':'Bulgu','dependency':'Bağlı plan',
       'repeat':'Tekrar','outcome':'Sonuç','transfer':'Yöntem','conflict':'Çelişki'}
STATUS={'ready':'Özet bekliyor','small':'Yalnız inceleme sayfası','hold':'Beklemede','offered':'Özete eklendi, yanıt yok'}
def enc(v):return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def digest(s):return hashlib.sha256(s if isinstance(s,bytes) else s.encode()).hexdigest()
def meta(c):return {k:json.loads(v) for k,v in c.execute('SELECT k,v FROM meta')}
def log(c,event,**data):c.execute('INSERT INTO delivery_log VALUES(?,?,?)',(time.time(),event,enc(data)))
def init(c):
    c.execute('CREATE TABLE IF NOT EXISTS delivery_log(at REAL,kind TEXT,data TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS delivery_snapshots(id TEXT PRIMARY KEY,stamp TEXT NOT NULL)')
    c.execute('''CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,topic TEXT,created REAL,state TEXT,
                body TEXT,snapshot TEXT,shown REAL,due REAL,run TEXT)''')

def bounds(c,vault,home):
    m=meta(c)
    vault=Path(vault).resolve(); home=Path(home).resolve()
    if m.get('version')!='0.3.0' or not home.is_dir() or vault==home or vault in home.parents:
        raise ValueError('unsafe trial directory or version')
    if m['bind'][0]!=str(vault) or not Path(m['bind'][1]).is_absolute():raise ValueError('vault binding')
    return vault,home,Path(m['bind'][1])

def clean(text):
    from corpus import PERSONAL,OPT_OUT
    text=' '.join(str(text).split())
    if (not text or len(text)>3200 or PERSONAL.search(text) or OPT_OUT.search(text)
            or re.search(r'(?i)(?:api[_-]?key|password|authorization|secret|token)\s*[:=]|\b(?:sk-|gh[pousr]_|github_pat_)[\w-]{12,}|[\u200b-\u200f\u202a-\u202e\u2066-\u2069]',text)):
        raise ValueError('unsafe or empty summary')
    return text

def render(text):
    return re.sub(r'([\\\[\]*_#`|!])',r'\\\1',html.escape(text,quote=False))

def write(path,body):
    if path.resolve()!=path:raise ValueError('redirected output')
    tmp=path.with_name('.review-'+uuid.uuid4().hex)
    with tmp.open('x',encoding='utf8',newline='\n') as f:
        f.write(body);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)


def remember(c,snapshot,path,raw):
    from delivery import _ruya3_parts,_ruya3_digests
    parts=_ruya3_parts(raw.decode('utf-8-sig'))
    data=b''.join(_ruya3_digests(parts,snapshot))
    c.execute('INSERT OR IGNORE INTO delivery_lines VALUES(?,?,?)',(snapshot,path,data))

def line_schema(c):
    c.execute('CREATE TABLE IF NOT EXISTS delivery_lines(snap TEXT,path TEXT,hashes BLOB NOT NULL,PRIMARY KEY(snap,path)) WITHOUT ROWID')


def capture(c,vault,home):
    line_schema(c)
    verified={}

    stamp=_ruya3_inventory(vault)
    docs={}
    index=home/'corpus.sqlite3'
    if not index.exists() and not meta(c).get('synthetic_fixture'):
        raise ValueError('index unavailable')
    if index.exists():
        with closing(sqlite3.connect(index.as_uri()+'?mode=ro',uri=True)) as db:
            for path,sha,record,sig,reason in db.execute(
                    "SELECT path,sha,record_id,record_signature,reason FROM docs WHERE coalesce(source_key,'')=''"):
                docs[path]=(sha,record,sig,reason)
        if not docs:raise ValueError('index unavailable')
        # Include newly added files and changes during the research pass in the live check.
        for path in list(stamp):
            if path not in docs:
                stamp.pop(path)
                continue
            data=_ruya3_read(vault,path)
            if digest(data)!=docs[path][0]:stamp.pop(path)
            else:verified[path]=data
    else:
        verified={path:_ruya3_read(vault,path) for path in stamp}
    raw=enc(stamp);snapshot=digest(raw)
    c.execute('INSERT OR IGNORE INTO delivery_snapshots VALUES(?,?)',(snapshot,raw))
    for path,content in verified.items():remember(c,snapshot,path,content)
    return docs,snapshot

def card(p,refs,docs,vault):
    kind=p['kind']
    if kind not in TYPES:raise ValueError('kind')
    target=p['target_id']
    ids=list(dict.fromkeys([target]+p['source_ids']+p['counter_ids']))
    if len(ids)<2:raise ValueError('insufficient references')
    sources=[]; evidence=set()
    for ident in ids:
        ref=refs[ident]
        path=ref['path']; sha=ref['source_hash']
        raw=_ruya3_read(vault,path)
        if digest(raw)!=sha:raise ValueError('source changed')
        lines=raw.decode('utf-8-sig').splitlines()
        a,b=ref['start'],ref['end']
        if not 1<=a<=b<=len(lines):raise ValueError('range')
        if not ref['text'].strip():raise ValueError('empty reference')
        evidence.add(digest(' '.join(ref['text'].casefold().split())))
        r=dict(path=path,start=a,end=b,source_hash=sha,role='Hedef' if ident==target else
               'Karşı örnek' if ident in p['counter_ids'] else 'Dayanak')
        if docs:
            if path not in docs or docs[path][3] or not docs[path][1] or docs[path][0]!=sha:raise ValueError('index permission')
            r.update(record=docs[path][1],signature=docs[path][2])
        sources.append(r)
    if len(evidence)<2:raise ValueError('duplicate evidence')
    target_text=clean(p['target'])
    item=dict(kind=kind,target=target_text,reason=clean(p['reason']),action=clean(p['action']),
              title=re.sub(r"[^\w .,()'’+/-]",' ',target_text)[:85],refs=sources,
              important=bool(p.get('important') or kind=='skill'),policy=_ruya3_policy(vault))
    if p.get('scope','').strip():item['scope']=clean(p['scope'])
    names=[Path(r['path']).stem.casefold() for r in sources]
    item['names']=sorted({s for s in names if len(s)>=6 and s not in ('kurallar','readme','index')})
    item['terms']=sorted(_ruya3_words(target_text+' '+' '.join(names)))
    if kind=='skill':
        skill=p['skill']
        if not isinstance(skill['steps'],list) or not skill['steps']:raise ValueError('steps')
        item['skill']={k:clean(skill[k]) for k in ('when','exception','test')}
        item['skill']['steps']=[clean(step) for step in skill['steps']]
    return item,digest(enc([kind,sources[0]['path'],sorted(evidence)]))

def publish(c,vault,home,run,approved,refs,*,defer_display=False):
    init(c)
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    ids=[]; published_indexes=[]
    if approved:
        docs,snapshot=capture(c,vault,home)
        check=_ruya3_guard(c,vault,state)
    for pos,p in enumerate(approved):
        try:
            item,topic=card(p,refs,docs,vault)
            if not check(item,snapshot):raise ValueError('changed dependencies')
        except (KeyError,OSError,TypeError,ValueError,sqlite3.Error) as e:
            log(c,'quarantined',run=run,category=type(e).__name__);continue
        old=c.execute('SELECT id,state,shown,due FROM cards WHERE topic=? ORDER BY created DESC LIMIT 1',(topic,)).fetchone()
        if old and (old[1] in ('rejected','accepted','edited') or (old[2] and old[1]!='hold')):
            log(c,'suppressed',id=old[0],run=run);continue
        ident=digest(enc([topic,[r['source_hash'] for r in item['refs']],snapshot,str(run)]))[:16]
        status='ready' if item['important'] else 'small'
        if old:
            if old[0]==ident:continue
            oldbody,oldsnap=c.execute('SELECT body,snapshot FROM cards WHERE id=?',(old[0],)).fetchone()
            if old[1] in OPEN and check(json.loads(oldbody),oldsnap):continue
            if old[1]=='hold':status='hold'
            c.execute("UPDATE cards SET state='superseded' WHERE id=?",(old[0],))
        c.execute('INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?)',(ident,topic,time.time(),status,enc(item),snapshot,
                  old[2] if old else None,old[3] if old else None,str(run)))
        ids.append(ident);published_indexes.append(pos)
        log(c,'published',id=ident,run=run,category=item['kind'])
    if defer_display:
        c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('render_pending','true')")
    else:display(c,vault,home)
    return dict(published=len(ids),ids=ids,published_indexes=published_indexes,page=str(home/'INCELEME.md'))

def method(item,k,links):
    skill=item['skill']
    return '\n'.join(['---','name: ruya-'+k,'description: '+json.dumps(skill['when'],ensure_ascii=False),
        'status: draft','activation: manual','---','','# '+render(item['target']),'',
        'Pasif inceleme taslağı. Kaynakları ve istisnayı yeniden kontrol et.','',
        *(['## Kapsam',render(item['scope']),''] if item.get('scope') else []),'## Kullanım koşulu',render(skill['when']),'','## Gözlenen yarar',render(item['reason']),'',
        '## Adımlar',*['- '+render(t) for t in skill['steps']],'','## İstisna',render(skill['exception']),
        '','## Sonraki sınama',render(skill['test']),'','## Kanıt',*links,''])

def display(c,vault,home):
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    check=_ruya3_guard(c,vault,state)
    rows=c.execute("SELECT id,state,body,snapshot,due FROM cards WHERE state IN (?,?,?,?) ORDER BY state='small',created DESC,id",OPEN).fetchall()
    page=['# Rüya incelemesi','',time.strftime('%Y-%m-%d %H.%M')+' · 0.3.0','',
          'Kart koduyla Uygula, Düzenle, Beklet veya Reddet diyebilirsin. Bu kararlar yalnız deney kaydına yazılır. Not düzenleme ve beceri etkinleştirme ayrı bir karar gerektirir.','']
    visible=[]
    for k,status,body,snap,due in rows:
        item=json.loads(body)
        if not re.fullmatch('[0-9a-f]{16}',k):continue
        try:fresh=check(item,snap)
        except (OSError,ValueError,sqlite3.Error):fresh=False
        if not fresh:
            c.execute("UPDATE cards SET state='stale' WHERE id=?",(k,))
            log(c,'stale',id=k);continue
        visible.append(dict(id=k,state=status,body=item))
        links=[]
        for ref in item['refs']:
            path=vault/ref['path']
            links.append(f"- {ref['role']} · [{render(path.stem)} · {ref['start']}–{ref['end']}]({path.as_uri()}#L{ref['start']}) · {ref['source_hash'][:12]}")
        page.extend(['## '+render(item['target'])+' · '+k,'',TYPES[item['kind']]+' · '+STATUS[status]+
                     (' · '+time.strftime('%d.%m %H.%M',time.localtime(due)) if due else ''),'',
                     *(['**Kapsam** · '+render(item['scope']),''] if item.get('scope') else []),
                     render(item['reason']),'','**Öneri** · '+render(item['action']),'',*links,''])
        if item['kind']=='skill':
            d=home/'taslak'/k
            if d.resolve()!=d:raise ValueError('unsafe draft path')
            d.mkdir(parents=True,exist_ok=True)
            p=d/'SKILL.md';raw=method(item,k,links)
            if not p.exists() and not p.is_symlink():
                tmp=p.with_name('.draft-'+uuid.uuid4().hex)
                with tmp.open('xb') as f:
                    f.write(raw.encode('utf8'));f.flush();os.fsync(f.fileno())
                # Windows rename refuses to overwrite a concurrent user edit.
                if os.name=='nt':os.rename(tmp,p)
                else:os.link(tmp,p)
            if p.resolve()==p and not p.is_symlink() and p.read_bytes()==raw.encode():
                if not c.execute("SELECT 1 FROM delivery_log WHERE kind='draft' AND json_extract(data,'$.id')=? LIMIT 1",(k,)).fetchone():
                    log(c,'draft',id=k,sha=digest(raw))
                page.extend(['[Etkin olmayan beceri taslağı]('+p.as_uri()+')',''])
            else:page.append('Taslak dışarıda değişti. Elle doğrulama gerekiyor.')
    if not visible:page.append('İnceleme bekleyen güncel öneri yok.')
    write(home/'INCELEME.md','\n'.join(page)+'\n')
    c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('render_pending','false')")
    return visible

ANSWER_STATES={'uygula':'accepted','düzenle':'edited','duzenle':'edited','reddet':'rejected','beklet':'hold'}

def decided(c,key,status):
    # An applied change can invalidate the original evidence. Bind feedback to the
    # last recorded decision for this exact card, never to a new card on its topic.
    if status not in ('accepted','edited','rejected'):
        return False
    row=c.execute("""SELECT json_extract(data,'$.choice') FROM delivery_log
                     WHERE kind='answer' AND json_extract(data,'$.id')=?
                     ORDER BY rowid DESC LIMIT 1""",(key,)).fetchone()
    return bool(row and ANSWER_STATES.get(row[0])==status)

def respond(c,vault,home,command,key,choice,note='',hours=None):
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    m=meta(c)
    if m['mode']!='live' or not m['start']<=time.time()<m['end'] or (home/'DUR').exists():raise ValueError('inactive')
    if not re.fullmatch('[0-9a-f]{8,16}',key):raise ValueError('id')
    rows=c.execute('SELECT id,state,body,snapshot FROM cards WHERE id LIKE ?',(key+'%',)).fetchall()
    if len(rows)!=1:raise ValueError('ambiguous id')
    k,status,body,snap=rows[0]
    if note:note=clean(note)
    if command=='answer':
        if status not in OPEN:raise ValueError('already answered')
        if not _ruya3_guard(c,vault,state)(json.loads(body),snap):raise ValueError('stale')
        status=ANSWER_STATES[choice]
        if status=='edited' and not note:raise ValueError('scope required')
        if hours is not None and (status!='hold' or not 1<=hours<=168):raise ValueError('hours')
        c.execute('UPDATE cards SET state=?,due=? WHERE id=?',(status,time.time()+hours*3600 if hours else None,k))
    elif command!='outcome' or choice not in ('faydali','gereksiz','yanlis','belirsiz','uygulandi','degisti','karsi_ornek') or (choice!='belirsiz' and not note):
        raise ValueError('outcome evidence required')
    elif not decided(c,k,status):
        raise ValueError('matching decision required')
    log(c,command,id=k,choice=choice,note=note)
    display(c,vault,home)
    return dict(id=k,state=status,source_modified=False)

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--vault',type=Path,required=True)
    ap.add_argument('--home',type=Path,required=True)
    ap.add_argument('command',choices=['show','answer','outcome'])
    ap.add_argument('id',nargs='?')
    ap.add_argument('choice',nargs='?')
    ap.add_argument('--hours',type=int)
    ap.add_argument('--note',default='')
    a=ap.parse_args()
    db=a.home.resolve()/'trial.db'
    if db.is_symlink():raise ValueError('database path')
    with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True)) as c,c:
        if a.command=='show':result=dict(count=len(display(c,a.vault,a.home)),page=str(a.home/'INCELEME.md'))
        else:result=respond(c,a.vault,a.home,a.command,a.id,a.choice,a.note,a.hours)
    print(enc(result))
