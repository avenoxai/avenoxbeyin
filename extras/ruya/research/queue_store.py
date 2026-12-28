"""Local review and explicit feedback. No write access to source notes."""
import argparse,hashlib,html,json,os,re,sqlite3,sys,time,uuid
from pathlib import Path
from contextlib import closing
from ruya_files import rename_file,write_file
from delivery import _ruya3_guard,_ruya3_inventory,_ruya3_policy,_ruya3_read,_ruya3_words

OPEN=('ready','small','hold','offered')
TYPES={'skill':'Beceri taslağı','link':'Bağlantı','finding':'Bulgu','dependency':'Bağlı plan',
       'repeat':'Tekrar','outcome':'Sonuç','transfer':'Yöntem','conflict':'Hatırlatma · Plan çelişkisi'}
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
    vault=Path(vault).expanduser().resolve(); home=Path(home).expanduser().resolve()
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
    write_file(path,body.encode('utf8'))


def remember(c,snapshot,path,raw):
    from delivery import _ruya3_parts,_ruya3_digests,_ruya3_text
    parts=_ruya3_parts(_ruya3_text(path,raw))
    data=b''.join(_ruya3_digests(parts,snapshot))
    c.execute('INSERT OR IGNORE INTO delivery_lines VALUES(?,?,?)',(snapshot,path,data))

def line_schema(c):
    c.execute('CREATE TABLE IF NOT EXISTS delivery_lines(snap TEXT,path TEXT,hashes BLOB NOT NULL,PRIMARY KEY(snap,path)) WITHOUT ROWID')


def capture(c,vault,home,baseline=None):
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
                if baseline and path in baseline:
                    data=_ruya3_read(vault,path)
                    if digest(data)==baseline[path]:
                        verified[path]=data
                        continue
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
    sources=[]; evidence=set(); proof=set()
    for ident in ids:
        ref=refs[ident]
        path=ref['path']; sha=ref['source_hash']
        raw=_ruya3_read(vault,path)
        if digest(raw)!=sha:raise ValueError('source changed')
        from corpus import physical_lines
        lines=physical_lines(raw)
        a,b=ref['start'],ref['end']
        if not 1<=a<=b<=len(lines):raise ValueError('range')
        if not ref['text'].strip():raise ValueError('empty reference')
        # Unmasked references must cite the right range. Brokered excerpts can
        # contain locally substituted names, so retain their verified coordinates.
        if not ref.get('doc_id') and ref['text'].strip() not in '\n'.join(lines[a-1:b]):
            raise ValueError('wrong evidence range')
        evidence.add(digest(' '.join(ref['text'].casefold().split())))
        proof.add((ident in p['counter_ids'],digest(' '.join(ref['text'].casefold().split()))))
        r=dict(path=path,start=a,end=b,source_hash=sha,role='Hedef' if ident==target else
               'Karşı örnek' if ident in p['counter_ids'] else 'Dayanak')
        if docs:
            if path not in docs or docs[path][3] or not docs[path][1] or docs[path][0]!=sha:raise ValueError('index permission')
            r.update(record=docs[path][1],signature=docs[path][2])
        from freshness import anchor, _fingerprint
        r['anchors']=anchor(lines,a,b)
        r['span']=_fingerprint([line.strip() for line in lines[a-1:b] if line.strip()])
        # Which nonblank lines were read. The others were withheld then and cannot spoil this card later.
        read=ref['text'].split('\n')
        if len(read)!=b-a+1:read=lines[a-1:b]
        r['sent']=[n for n,part in enumerate(part for part,line in zip(read,lines[a-1:b]) if line.strip()) if part.strip()]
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
    item['proof']=digest(enc(sorted(proof)))
    return item,digest(enc([kind,sources[0]['path'],item['proof'],_phrase(item['target']),
                            _phrase(item['action']),_phrase(item.get('scope',''))]))

# Historical feedback is not permission to apply a change. Keep it independent of
# evidence validity, trial usage counters and source notes. Never send it to a model.
RESOLUTIONS = {'reddet':'Ret', 'not':'Not alındı', 'test':'Yalnız deney',
               'kosullu':'Koşullu kullanım', 'kapsam':'Kapsam dışı'}

def _phrase(value):
    return ' '.join(re.findall(r'[^\W_]+',value.casefold().replace('\u0307','').replace('ı','i')))


def _feedback(c, key, item, choice, note, *, origin, aliases=()):
    if choice not in RESOLUTIONS or not isinstance(note,str) or not re.fullmatch('[a-f0-9]{16}',key):
        raise ValueError('decision or reference')
    if c.execute("SELECT 1 FROM delivery_log WHERE kind='feedback' AND json_extract(data,'$.id')=?", (key,)).fetchone():
        raise ValueError('already answered')
    target,action=(_phrase(item[k]) for k in ('target','action'))
    if not target or not action:raise ValueError('empty feedback reference')
    # Optional, explicitly scoped word-prefix groups for recurring paraphrases.
    groups=[]
    for alias in aliases:
        terms=sorted(set(_phrase(alias).split()))
        if len(terms)<3 or any(len(w)<3 for w in terms):raise ValueError('narrow alias required')
        groups.append(terms)
    from repeat_review import profile
    log(c,'feedback',id=key,choice=choice,note=clean(note),origin=origin,
        profile=profile(item),proof=item.get('proof'),
        signature=digest(enc([target,action])),aliases=groups)


def archive_feedback(c,vault,home,origin,key,item,choice,note,*,aliases=()):
    _active(c,vault,home)
    if origin not in ('draft','legacy') or c.execute('SELECT 1 FROM cards WHERE id=?',(key,)).fetchone():
        raise ValueError('archive reference')
    _feedback(c,key,item,choice,note,origin=origin,aliases=aliases)


def _prior_feedback(c,item):
    target,action=(_phrase(item[k]) for k in ('target','action'))
    identity=digest(enc([target,action]))
    words=(target+' '+action).split()
    for (raw,) in c.execute("SELECT data FROM delivery_log WHERE kind='feedback'"):
        row=json.loads(raw)
        if row['signature']==identity or any(
                all(any(w.startswith(term) for w in words) for term in group)
                for group in row['aliases'] if len(group)>=3):
            return row['id']


def publish(c,vault,home,run,approved,refs,*,defer_display=False,baseline=None):
    init(c)
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    ids=[]; published_indexes=[]
    pending=c.execute("SELECT id,body,snapshot FROM cards WHERE state IN (?,?,?,?,'stale')",OPEN).fetchall()
    review=dict(refreshed=0,blocked=0)
    if approved or pending:
        inventory=_ruya3_inventory(vault) if pending else None
        docs,snapshot=capture(c,vault,home,baseline)
        check=_ruya3_guard(c,vault,state)
        if pending:
            from freshness import review_pending
            review=review_pending(c,vault,state,docs,snapshot,pending,inventory,log)
    for pos,p in enumerate(approved):
        try:
            item,topic=card(p,refs,docs,vault)
            if not check(item,snapshot):raise ValueError('changed dependencies')
        except (KeyError,OSError,TypeError,ValueError,sqlite3.Error) as e:
            # Persist only fixed reason codes, never paths or user text.
            reason = str(e) if isinstance(e, ValueError) and str(e) in {
                'kind','source changed','range','index permission','wrong evidence range',
                'duplicate evidence','empty reference','changed dependencies','steps',
                'insufficient references','unsafe or empty summary'} else 'validation'
            log(c,'quarantined',run=run,category=type(e).__name__,reason=reason,position=pos)
            continue
        from repeat_review import relation
        prior,disposition=relation(c,item,_prior_feedback(c,item))
        if disposition=='duplicate':
            log(c,'suppressed',id=prior,run=run,reason='feedback')
            continue
        # A new draft may share its summary and evidence with a different open
        # draft. Match the full skill here just as repeat_review.relation does.
        previous=c.execute('SELECT id,state,shown,due,body,snapshot FROM cards WHERE topic=? ORDER BY created DESC',(topic,))
        old=next((row for row in previous if item['kind']!='skill' or row[1] not in ('ready','small')
                  or json.loads(row[4]).get('skill')==item['skill']),None)
        if old and (old[1] in ('rejected','accepted','edited','closed') or (old[2] and old[1]!='hold')):
            log(c,'suppressed',id=old[0],run=run);continue
        identity=[topic,[r['source_hash'] for r in item['refs']],snapshot,str(run)]
        if item['kind']=='skill':identity.append(item['skill'])
        ident=digest(enc(identity))[:16]
        status='ready' if item['important'] else 'small'
        if disposition=='review':
            item['related']=prior
            status='small'
        if old:
            if old[0]==ident:continue
            oldbody,oldsnap=old[4],old[5]
            if old[1] in OPEN and check(json.loads(oldbody),oldsnap):continue
            keep_hold=(old[1]=='hold' or (old[1]=='stale' and old[3] is not None))
            if keep_hold:status='hold'
            c.execute("UPDATE cards SET state='superseded' WHERE id=?",(old[0],))
        else:
            keep_hold=False
        c.execute('INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?)',(ident,topic,time.time(),status,enc(item),snapshot,
                  old[2] if old else None,old[3] if keep_hold else None,str(run)))
        ids.append(ident);published_indexes.append(pos)
        log(c,'published',id=ident,run=run,category=item['kind'])
    if defer_display:
        c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('render_pending','true')")
    else:display(c,vault,home)
    return dict(published=len(ids),review=review,ids=ids,published_indexes=published_indexes,page=str(home/'INCELEME.md'))

def method(item,k,links):
    skill=item['skill']
    return '\n'.join(['---','name: ruya-'+k,'description: '+json.dumps(skill['when'],ensure_ascii=False),
        'status: draft','activation: manual','---','','# '+render(item['target']),'',
        'Pasif inceleme taslağı. Kaynakları ve istisnayı yeniden kontrol et.','',
        *(['## Kapsam',render(item['scope']),''] if item.get('scope') else []),'## Kullanım koşulu',render(skill['when']),'','## Gözlenen yarar',render(item['reason']),'',
        '## Adımlar',*['- '+render(t) for t in skill['steps']],'','## İstisna',render(skill['exception']),
        '','## Sonraki sınama',render(skill['test']),'','## Kanıt',*links,''])

def record_review(c,vault,home,key,token,reason,group=''):
    """Store a local routing result against exact evidence. Never update a decision."""
    vault,home,state=_active(c,vault,home)
    row=c.execute("SELECT body,snapshot,state FROM cards WHERE id=?",(key,)).fetchone()
    if not row or row[2] not in OPEN:raise ValueError('not open')
    result=_ruya3_guard(c,vault,state).inspect(key,json.loads(row[0]),row[1])
    if not token or result.get('token')!=token:raise ValueError('review changed')
    if reason not in ('unrelated','scope','distant','uncertain','conflict','recorded','duplicate'):
        raise ValueError('review reason')
    if (group or reason=='duplicate') and (not re.fullmatch('[0-9a-f]{16}',group) or group==key or
            not c.execute("SELECT 1 FROM cards WHERE id=?",(group,)).fetchone()):
        raise ValueError('review group')
    log(c,'review_only',id=key,reason=reason,token=token,group=group)


def display(c,vault,home):
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    check=_ruya3_guard(c,vault,state)
    rows=c.execute("SELECT id,state,body,snapshot,due FROM cards WHERE state IN (?,?,?,?,'stale') ORDER BY state='small',created DESC,id",OPEN).fetchall()
    from ruya_settings import VERSION as release
    page=['# Rüya incelemesi','',time.strftime('%Y-%m-%d %H.%M')+' · '+release,'',
          'Kart koduyla Uygula, Düzenle, Beklet veya Reddet diyebilirsin. Bu kararlar yalnız deney kaydına yazılır. Not düzenleme ve beceri etkinleştirme ayrı bir karar gerektirir.','']
    from delivery import _ruya3_labels
    visible=[]; blocked=[]; reviews=[]
    for k,status,body,snap,due in rows:
        item=json.loads(body)
        if not re.fullmatch('[0-9a-f]{16}',k):continue
        try:detail=check.inspect(k,item,snap)
        except (OSError,ValueError,TypeError,KeyError,IndexError,sqlite3.Error):detail=dict(reason='source')
        reason=detail['reason']
        fresh=reason=='fresh'
        if reason not in ('source','refusal','fresh','overflow'):
            group=detail.get('group')
            label=(' · '+group) if group and re.fullmatch('[0-9a-f]{16}',group) else ''
            title=item.get('title','')
            if re.fullmatch(r"[\w .,()'’+/-]{1,85}",title):
                try:label+=' · '+render(clean(title))
                except ValueError:pass
            reviews.append('- '+k+label+' · '+_ruya3_labels()[reason])
            continue
        if not fresh:
            # Evidence can be unavailable or no longer shareable. Preserve the
            # open decision and its due date without displaying unverified text.
            blocked.append('- '+k+' · '+STATUS.get(status,'Yanıt yok')+' · '+_ruya3_labels()[reason])
            continue
        if status=='stale':
            shown=c.execute("SELECT shown FROM cards WHERE id=?",(k,)).fetchone()[0]
            status='hold' if due else ('offered' if shown else 'small')
            c.execute("UPDATE cards SET state=? WHERE id=?",(status,k))
        visible.append(dict(id=k,state=status,body=item))
        links=[]
        for ref in item['refs']:
            path=vault/ref['path']
            links.append(f"- {ref['role']} · [{render(path.stem)} · {ref['start']}–{ref['end']}]({path.as_uri()}#L{ref['start']}) · {ref['source_hash'][:12]}")
        page.extend(['## '+render(item['target'])+' · '+k,'',TYPES[item['kind']]+' · '+STATUS[status]+
                     (' · '+time.strftime('%d.%m %H.%M',time.localtime(due)) if due else ''),'',
                     *(['Önceki kararla ilişkili · '+item['related']+' · Yeni kanıtı ayrı incele.'] if item.get('related') else []),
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
                if os.name=='nt':rename_file(tmp,p)
                else:
                    try:os.link(tmp,p)
                    except FileExistsError:pass
                    finally:tmp.unlink(missing_ok=True)
            if p.resolve()==p and not p.is_symlink() and p.read_bytes()==raw.encode():
                if not c.execute("SELECT 1 FROM delivery_log WHERE kind='draft' AND json_extract(data,'$.id')=? LIMIT 1",(k,)).fetchone():
                    log(c,'draft',id=k,sha=digest(raw))
                page.extend(['[Etkin olmayan beceri taslağı]('+p.as_uri()+')',''])
            else:page.append('Taslak dışarıda değişti. Elle doğrulama gerekiyor.')
    if blocked:
        page.extend(['## Kaynak kontrolü gereken yanıtsız kartlar','',
                     'Bu kartlar silinmedi. Kaynakları tekrar doğrulamadan uygulama yapılamaz. '
                     'Kart kimliğiyle kaynağı yeniden inceleyebilir veya gerekçeyle kapatabilirsin.',
                     '',*blocked,''])
    if reviews:page.extend(['## Karar ve kapsam incelemesi','',*reviews,''])
    elif not visible and not blocked:page.append('İnceleme bekleyen güncel öneri yok.')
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

def _active(c,vault,home):
    vault,home,state=bounds(c,vault,home)
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    m=meta(c)
    persistent = m.get('continuous') is True and m.get('interval_hours') == 48 and m['end']-m['start']==604800
    if m['mode']!='live' or not m['start']<=time.time()<(float('inf') if persistent else m['end']) or (home/'DUR').exists():raise ValueError('inactive')
    return vault,home,state


def respond(c,vault,home,command,key,choice,note='',hours=None,*,aliases=()):
    vault,home,state=_active(c,vault,home)
    if not isinstance(key,str) or not re.fullmatch('[0-9a-f]{8,16}',key):raise ValueError('id')
    rows=c.execute('SELECT id,state,body,snapshot FROM cards WHERE id LIKE ?',(key+'%',)).fetchall()
    if len(rows)!=1:raise ValueError('ambiguous id')
    k,status,body,snap=rows[0]
    if note:note=clean(note)
    if command=='close':
        if status not in (*OPEN,'stale') or hours is not None:raise ValueError('not open')
        _feedback(c,k,json.loads(body),choice,note,origin='card',aliases=aliases)
        c.execute("UPDATE cards SET state='closed',due=NULL WHERE id=?",(k,))
        display(c,vault,home)
        return dict(id=k,state='closed',choice=choice,source_modified=False)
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
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap=argparse.ArgumentParser()
    ap.add_argument('--vault',type=Path,required=True)
    ap.add_argument('--home',type=Path,required=True)
    ap.add_argument('command',choices=['show','answer','outcome','close'])
    ap.add_argument('id',nargs='?')
    ap.add_argument('choice',nargs='?')
    ap.add_argument('--hours',type=int)
    ap.add_argument('--note',default='')
    a=ap.parse_args()
    a.vault=a.vault.expanduser()
    a.home=a.home.expanduser()
    db=a.home.resolve()/'trial.db'
    if db.is_symlink():raise ValueError('database path')
    with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True)) as c,c:
        if a.command=='show':
            current=len(display(c,a.vault,a.home))
            total=c.execute("SELECT count(*) FROM cards WHERE state IN (?,?,?,?,'stale')",OPEN).fetchone()[0]
            result=dict(count=total,current=current,needs_review=total-current,page=str(a.home/'INCELEME.md'))
        else:result=respond(c,a.vault,a.home,a.command,a.id,a.choice,a.note,a.hours)
    print(enc(result))
