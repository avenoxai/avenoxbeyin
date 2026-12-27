"""Local delivery of reviewed titles. Every caller needs the live chat and research grants for this vault."""
# Test harnesses can select the real V3 code beside a synthetic vault.
_ENGINE = None


def take(vault,state,home,client,room=1500,*,notify_review=False,greeting=False):
    import sqlite3,time,json,re
    import ruya_settings as cfg
    from contextlib import closing
    from pathlib import Path
    start=time.monotonic()
    vault,state,home=[Path(x).resolve() for x in (vault,state,home)]
    db=home/'trial.db'
    if [cfg.path(k) for k in ('vault','state','trial')]!=[vault,state,home]:return ''
    if (not db.is_file() or db.is_symlink() or (home/'DUR').exists()
            or client not in ('codex','antigravity','claude')):return ''
    try:
        with closing(sqlite3.connect(db.as_uri()+'?mode=rw',uri=True,timeout=.025)) as c,c:
            c.execute('BEGIN IMMEDIATE')
            meta={k:json.loads(v) for k,v in c.execute('SELECT k,v FROM meta')}
            now=time.time()
            week=meta['end']
            if meta.get('continuous') is True and meta.get('interval_hours') == 48 and meta['end']-meta['start']==604800:
                meta['end']=float('inf')
            if (meta.get('render_pending') or meta.get('mode')!='live' or meta.get('version')!='0.3.0'
                or not meta['start']<=now<meta['end'] or meta['bind']!=[str(vault),str(state)]):return ''
            def permitted():
                at=time.time()
                later=('continuous',) if at>=week else ()
                return at<meta['end'] and cfg.permitted('chat','research',*later,stops=(home,))
            # Review-only entries never consume an offer, even on greeting.
            reviewed={row[0] for row in c.execute(
                "SELECT json_extract(data,'$.id') FROM delivery_log WHERE kind='review_only'")}
            spacing = 48*3600 if meta.get('interval_hours') == 48 else 24*3600
            def notice(blocked):
                blocked=[key for key in blocked if key not in reviewed]
                if not blocked or time.monotonic()-start>3:return ''
                if not greeting and c.execute("SELECT 1 FROM delivery_log WHERE kind='review_notice' AND at>? LIMIT 1",(now-spacing,)).fetchone():
                    return ''
                prior={i for (row,) in c.execute("SELECT data FROM delivery_log WHERE kind='review_notice'")
                       for i in json.loads(row)['ids']}
                new=[i for i in blocked if i not in prior and re.fullmatch('[0-9a-f]{16}',i)]
                if not new:return ''
                msg=f"Rüya · {len(new)} yanıtsız kart için kaynakları kontrol et. Bekleyen Öneriler sayfasına bak.\n"
                if len(msg.encode())>room or not permitted():return ''
                c.execute("INSERT INTO delivery_log VALUES(?,?,?)",(now,'review_notice',json.dumps(dict(ids=new,client=client))))
                return msg
            waiting=((meta.get('previous_offer') or 0)>now-spacing or
                     c.execute("SELECT 1 FROM delivery_log WHERE kind='offered' AND at>? LIMIT 1",(now-spacing,)).fetchone())
            if waiting:
                # On greeting, only signal the new count. Never expose old text or spend an offer.
                if not greeting:return ''
                return notice([key for (key,) in c.execute(
                    "SELECT id FROM cards WHERE state IN ('ready','small','stale') AND shown IS NULL")])
            rows=c.execute("""SELECT id,body,snapshot FROM cards WHERE state='ready' OR (state='hold' AND due<=?)
                              ORDER BY json_extract(body,'$.important') DESC,created,id""",(now,)).fetchall()
            # A reminder has no card content and is never counted as a delivery.
            blocked=[]
            if notify_review or greeting:
                blocked=[key for (key,) in c.execute("SELECT id FROM cards WHERE state='stale' AND shown IS NULL")]
            if greeting:
                blocked.extend(key for (key,) in c.execute("SELECT id FROM cards WHERE state='small' AND shown IS NULL"))
            if not rows:return notice(blocked)
            if not permitted():return ''
            selected=[]
            check=_ruya3_guard(c,vault,state)
            labels={'skill':'Beceri taslağı','link':'Bağlantı','finding':'Bulgu','dependency':'Bağlı plan',
                    'conflict':'Hatırlatma · Plan çelişkisi','repeat':'Tekrar','transfer':'Yöntem','outcome':'Sonuç'}
            for ident,raw,snap in rows:
                p=json.loads(raw)
                if not re.fullmatch('[0-9a-f]{16}',ident) or p['kind'] not in labels:continue
                # Reading every note once takes most of this. The hook itself ends after 5 seconds.
                if time.monotonic()-start>2.5:break
                reason=check.inspect(ident,p,snap)['reason'] if ident in reviewed else 'fresh'
                if reason!='fresh':
                    # A past review does not cover a source that can no longer be checked.
                    if reason in ('source','refusal','overflow') and (notify_review or greeting):
                        reviewed.discard(ident)
                        blocked.append(ident)
                    continue
                if not check(p,snap):
                    if notify_review or greeting:blocked.append(ident)
                    continue
                # Only sanitized, reviewed summaries. Never paste source text or feedback.
                title=p['title']
                if not re.fullmatch(r"[\w .,()'’+/-]{1,85}",title):title=''
                selected.append((ident,' · '.join(filter(None,[ident[:8],labels[p['kind']],title]))))
                if len(selected)==3:break
            while selected:
                msg='Rüya · Karar bekleyen öneriler\n'+'\n'.join(t for _,t in selected)
                msg+='\nUygula / Düzenle / Beklet / Reddet · '+(home/'INCELEME.md').as_posix()+'\n'
                if len(msg.encode())<=room:break
                selected.pop()
            if not selected:return notice(blocked)
            # check has just read the sources of every selected card. The grants come last.
            if time.monotonic()-start>3 or not permitted():return ''
            ids=[key for key,_ in selected]
            c.executemany("UPDATE cards SET state='offered',shown=?,due=NULL WHERE id=?",[(now,k) for k in ids])
            c.execute("INSERT INTO delivery_log VALUES(?,?,?)",(now,'offered',json.dumps(dict(ids=ids,client=client,ms=round(1000*(time.monotonic()-start))))))
            return msg
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        return ''


def _ruya3_inventory(vault):
    import os,stat
    # Scandir supplies metadata on Windows, including for siblings unindexed since publication.
    out={}
    def walk(folder,prefix):
        with os.scandir(folder) as stream:
            for f in stream:
                if f.name.startswith('.') or f.name in ('node_modules','__pycache__'):continue
                if not prefix and f.name.casefold() in ('🌙 860-ruya','860-ruya'):continue
                info=f.stat(follow_symlinks=False)
                # Links only: here a file that OneDrive manages has a tag too, without the link bit.
                if stat.S_ISLNK(info.st_mode) or getattr(info,'st_reparse_tag',0)&0x20000000:continue
                if stat.S_ISDIR(info.st_mode):
                    if not os.path.exists(os.path.join(f.path,'.git')):walk(f.path,prefix+f.name+'/')
                elif f.name.lower().endswith(('.md','.markdown','.txt','.canvas')):
                    out[prefix+f.name]=[info.st_size, info.st_mtime_ns,info.st_ctime_ns]
    walk(vault,'')
    return out


def _ruya3_read(vault,rel):
    import re,stat
    if not isinstance(rel,str) or any(not x or x.startswith('.') or re.search(r'[:\\\x00-\x1f]',x) for x in rel.split('/')):
        raise ValueError('invalid path')
    p=vault/rel
    if p.resolve()!=p or vault not in p.parents:raise ValueError('unsafe path')
    info=p.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink>1 or info.st_size>32*1024**2:raise ValueError('unsafe file')
    raw=p.read_bytes()
    if info.st_mtime_ns!=p.stat().st_mtime_ns or len(raw)!=info.st_size:raise ValueError('changed')
    return raw


def _ruya3_1254(error):
    return error.object[error.start:error.end].decode('cp1254','replace'),error.end


def _ruya3_loose(raw):
    """The words of a note a Windows editor saved as UTF-16 or Windows-1254. A replacement character
    would hide the refusal in "vazgeçildi", the topic in "yağış" and a sentence copied from a private note."""
    import codecs
    if raw[:2] in (b'\xff\xfe',b'\xfe\xff'):return raw.decode('utf-16','replace')
    codecs.register_error('ruya-1254',_ruya3_1254)  # only the bytes that are not UTF-8
    return raw.decode('utf-8-sig','ruya-1254')


def _ruya3_text(rel,raw):
    """One undecodable note must not hold every card, but a rule or text whose words cannot be seen still does."""
    rule=rel.rsplit('/',1)[-1].casefold() in ('kurallar.md','rules.md')
    # UTF-16 without a byte order mark: replacing would hide a refusal in it.
    if rule or b'\0' in raw and raw[:2] not in (b'\xff\xfe',b'\xfe\xff'):return raw.decode('utf-8-sig')
    return _ruya3_loose(raw)


def _ruya3_policy(vault):
    import hashlib
    return [hashlib.sha256((vault/name).read_bytes()).hexdigest() if (vault/name).exists() else None
            for name in ('.beyin-remote.json','.beyin-projects.json','.beyin-preferences.json')]


def _ruya3_survey(c,vault,state):
    """The privacy decision a prompt gets, taken now. Without it every card is held back."""
    from pathlib import Path
    try:
        from corpus import Permissions
        source=Permissions(vault,state,engine_root=_ENGINE)
        hard=source.identities(Path(c.execute('PRAGMA database_list').fetchone()[2]).parent)[0]
        survey=source.survey()
    except Exception:return None,None
    return survey,hard


def _ruya3_words(s):
    import re
    import unicodedata
    s = unicodedata.normalize('NFC', s)
    return {w[:7] for w in re.findall(r'[^\W_]{4,}',s.lower().replace('ı','i').replace('\u0307',''))
            if w not in ('icin','olan','daha','gibi','eden','yeni','sonra','gore','bunu','kadar','olarak','burada','links','created','modified','active','status','tags','section','title','type','note','guncel','proje','projeler','plan','yontem','karar','taslak','diger','with','from','this','that','2026') and not w.isdigit()}



def _ruya3_headings(lines):
    """(index, level, title) of each heading. A `# comment` in the frontmatter or in fenced code is none, a #tag neither."""
    import re
    fence,column='',0
    header=bool(lines) and lines[0].lstrip('\ufeff').strip()=='---' and any(line.strip()=='---' for line in lines[1:])
    for number,line in enumerate(lines):
        if header:
            header=not number or line.strip()!='---'
            continue
        if fence:
            # Closed by at least as many of its own marks and nothing after them.
            if line.lstrip().startswith(fence) and not line.strip().strip(fence[0]):
                fence=''
                continue
            # A fence that opened on the line of a list mark (1. ```bash) ends with that item.
            wide=line.expandtabs(4)
            if not wide.strip() or len(wide)-len(wide.lstrip())>=column:continue
            fence=''
        # ```code``` on one line opens nothing: a backtick fence has no backtick after its marks. ~~~old~~~ is struck text.
        opened=re.match(r'(\s*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(?:\[[^\]]\][ \t]+)?(`{3,}(?=[^`]*$)|~{3,}(?!~|.*~~))',line)
        if opened:
            fence,column=opened[2],len(opened[1].expandtabs(4)) if opened[1].strip() else 0
            continue
        mark=re.match(r' {0,3}(#{1,6})(?=[ \t]|$)',line)
        if mark:
            title=line[mark.end():].strip()
            plain=title.rstrip('#')
            yield number,len(mark[1]),(title if plain[-1:].strip() else plain).strip()


def _ruya3_parts(text):
    """Keep the heading context. A moved paragraph under an exception is new."""
    headings=[]
    lines=text.splitlines()
    marks={number:depth for number,depth,_ in _ruya3_headings(lines)}
    for number,line in enumerate(lines):
        line=line.strip()
        if not line:continue
        if number in marks:
            depth=marks[number]
            while headings and headings[-1][0]>=depth:headings.pop()
            headings.append((depth,line))
        yield ' '.join(h[1] for h in headings),line


def _ruya3_digests(parts,snap):
    import hashlib
    seed=snap.encode()+b'\0'
    return [hashlib.sha256(seed+(heading+'\0'+line).encode()).digest()[:16] for heading,line in parts]


def _ruya3_changed(c,snap,path,text):
    from difflib import SequenceMatcher
    parts=list(_ruya3_parts(text))
    # Old snapshots without a verified baseline are conservatively checked in full.
    row=None
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_lines'").fetchone():
        row=c.execute('SELECT hashes FROM delivery_lines WHERE snap=? AND path=?',(snap,path)).fetchone()
    if not row:
        # A new receipt cites its sources as JSON paths. They give context
        # to a revocation in the body but are not by themselves a decision.
        context = ''
        if path.startswith('receipts/') and text.startswith('---'):
            import hashlib, json
            lines = text.splitlines()
            try:
                end = lines.index('---', 1)
                header = json.loads('\n'.join(lines[1:end]))
                event = header['event_id']
                refs = header['refs']
                if (lines[0] == '---' and header.get('kind') == 'receipt'
                        and isinstance(event, str) and isinstance(refs, list)
                        and all(isinstance(ref, str) for ref in refs)
                        and path == 'receipts/' + hashlib.sha256(event.encode()).hexdigest() + '.md'
                        and json.dumps(header, ensure_ascii=False, indent=2).splitlines() == lines[1:end]):
                    context = ' '.join(refs)
                    parts = list(_ruya3_parts('\n'.join(lines[end+1:])))
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        return [((context+' '+h).strip(), t, parts[i-1][1] if i else '') for i,(h,t) in enumerate(parts)]
    raw=row[0]
    old=[raw[i:i+16] for i in range(0,len(raw),16)]
    new=_ruya3_digests(parts,snap)
    if old==new:return []
    if max(len(old),len(new))>12000:return [(h,t,parts[i-1][1] if i else '') for i,(h,t) in enumerate(parts)]
    ops=SequenceMatcher(None,old,new).get_opcodes()
    # The generated outcomes window drops complete entries at the front and
    # appends new ones. A surviving dated entry after the unchanged guide is
    # not a new decision. Still check the entire appended range below.
    if (path=="knowledge/v3/outcomes.md" and
            [op[0] for op in ops]==["equal","delete","equal","insert"]):
        import re
        first,tail=ops[2][3:5]
        header=[line for _,line in parts[:first]]
        if (header[:6]==['---','{','"generated": true,','"kind": "receipt-index"','}','---']
                and len(header)==9 and header[6]=="# Outcome source index"
                and header[7].startswith("This index links semantic receipts.")
                and re.match(r"Only the \d+ newest receipts are listed\.",header[8])
                and parts[tail-1][1].startswith("Source: ")
                and all(re.match(r"- \d{4}-\d\d-\d\d: ",parts[k][1]) for k in (first,tail))):
            ops=ops[3:]
    delta=[]
    for op,a,b,i,j in ops:
        if op=='equal':continue
        if op=='delete':
            # Removing a line can join an instruction to its preceding subject.
            delta.extend(range(max(0,i-1),min(len(parts),i+1)))
            continue
        delta.extend(range(i,j))
    return [(*parts[i],parts[i-1][1] if i else '') for i in delta]


def _ruya3_conflict(item,path,parts,sibling):
    import re
    import unicodedata
    from pathlib import Path
    name=unicodedata.normalize('NFC',Path(path).name).casefold()
    if sibling and name in ('kurallar.md','rules.md'):return True
    aliases=[unicodedata.normalize('NFC',n).casefold() for n in item['names']]
    words=set(item['terms'])
    subject=_ruya3_words(item['target'])
    action=_ruya3_words(item.get('action',''))-{'önce','kontrol','sonra','denetle','gereken','tekrar'}
    distinct=subject-{'gerçek','eski','güncel','devir','sonuç','sistem','deneme','tekrar'}
    overrides=r'(?i)(?:yürürlük|geçersiz(?!\s+kılmaz)|iptal|vazgeç|kaldırıl|uygulanma|yasak|hariç|bırakıldı|vazgeç|son verildi|durduruldu|yapılmasın|kullanılmasın|kullanılmayacak|artık\b|kullanma\b|durdur|yapma\b|redded|devre dışı|yerine geç|değişti|supersed|cancel|override|deprecat|do not|no longer|forbidden|revoked|prohibited)'
    mention=r'(?i)(?:istisna|except)'
    wide=r'(?i)(?:önceki karar|bu (?:proje|klasör|dizin)|tüm (?:eski|yöntem|karar)|hepsi|all previous|supersed)'
    for heading,line,nearby in parts:
        heading=unicodedata.normalize('NFC',heading)
        line=unicodedata.normalize('NFC',line)
        nearby=unicodedata.normalize('NFC',nearby)
        # Avoid sharing incidental terms across unrelated entries, links and filenames.
        text=re.sub(r'\]\((?:file:|[a-zA-Z]:/|https?://)[^)]*\)',']',line)

        if not text.startswith('|') and any(n in text.casefold() for n in aliases):return True
        for sentence in re.split(r'[.!?]\s+',text):
            context=' '.join((name,heading,sentence))
            override=re.search(overrides,context)
            if override or re.search(mention,context):
                # A new, attributed log entry has its own subject. Keep the
                # heading and explicit revocations, including cross-sentence ones.
                attributed=re.match(r'^\s*(?:\d{1,2}[./]\d{1,2}[./]\d{4}\s+)?\d{1,2}[:.]\d{2}\s+\([\w.-]+\s+[0-9a-f]{8,}\)\s+\w',sentence,re.I)
                separate=attributed and not sibling and not re.search(wide,context)
                scope=context if separate and not re.search(overrides, re.sub(r'(?i)\bartık\b','',context)) else context+' '+nearby
                # An explicit time scopes a schedule change. Avoid inferring that it
                # revokes an unrelated sentence or every topic in the same document.
                clock=r'(?<!\d)(?:[01]?\d|2[0-3])[:.][0-5]\d(?!\d)'
                if (re.search(clock,sentence) and re.search(r'(?i)\b(?:plan\w*|saat\w*|randevu\w*|tetik\w*|program\w*|takvim\w*|schedule\w*|meeting\w*)',sentence)
                        and not re.search(wide,scope) and not re.search(clock,item['target'])
                        and not re.search(r'(?i)(?:plan|saat|randevu|tetik|takvim|program|schedule|meeting)',item['target'])
                        and not any(n in scope.casefold() for n in aliases)
                        and not ((distinct or subject) & _ruya3_words(heading+' '+name))):
                    scope=sentence
                scoped=_ruya3_words(scope)
                if override and len(action & scoped)>=2:return True
                common=words & scoped
                # A change marker by itself is not the topic 'residual files'.
                if (not sibling and common=={'artik'} and len(subject)>1
                        and re.search(r'(?i)\bartık\s+\w+',sentence)
                        and not re.search(r'(?i)\bartık\s+(?:dosya|veri|kayıt|kalıntı|öğe|kopya|klasör)',scope)
                        and not re.search(overrides,re.sub(r'(?i)\bartık\b','',scope))):
                    common=set()
                # A mention of an exception plus one word from a secondary filename
                # elsewhere in the page title is not itself a new instruction.
                if (common and not override and len(common)==1 and not common & subject
                        and not common & _ruya3_words(sentence+' '+nearby)):
                    common=set()
                if (common or any(n in scope.casefold() for n in aliases)
                        or (sibling and re.search(wide,scope))):return True
            for clause in sentence.split('|'):
                local=_ruya3_words(clause)
                if len(local & distinct)>=2 or (subject and subject<=local):return True
            nearby=sentence

    return False


def _ruya3_guard(c,vault,state):
    import hashlib,json,sqlite3,re
    from contextlib import closing
    from pathlib import Path
    current=_ruya3_inventory(vault)
    policy=_ruya3_policy(vault)
    survey=[]  # Taken once, and only when the cheap checks left a card to show.
    cache={}; checked={}
    def changes(snap):
        if snap not in cache:
            old=json.loads(c.execute('SELECT stamp FROM delivery_snapshots WHERE id=?',(snap,)).fetchone()[0])
            deltas=[]
            for path in sorted(old.keys()|current.keys()):
                if current.get(path)==old.get(path):continue
                text=''
                if path in current:
                    text=_ruya3_text(path,_ruya3_read(vault,path))
                deltas.append((path,_ruya3_changed(c,snap,path,text)))
            cache[snap]=deltas
        return cache[snap]
    def shown(refs,*texts):
        if not survey:survey.extend(_ruya3_survey(c,vault,state))
        notes,hard=survey
        return notes is not None and notes.allows(refs,*texts,outward=True) and not (hard and any(map(hard.search,texts)))
    def comparable(hits):
        """May these changed lines be read by the local comparison worker?"""
        return shown([path for path,_ in hits],*(part for _,(heading,line,_) in hits for part in (heading,line)))
    def sources(item):
        if item['policy']!=policy:return False
        for ref in item['refs']:
            path=ref['path']
            if path not in current:return False
            if path not in checked:checked[path]=hashlib.sha256(_ruya3_read(vault,path)).hexdigest()
            if checked[path]!=ref['source_hash']:return False
            if ref.get('record'):
                with closing(sqlite3.connect((state/'memory.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=.02)) as db:
                    row=db.execute('SELECT payload FROM records WHERE id=?',(ref['record'],)).fetchone()
                if not row:return False
                canonical=json.dumps(json.loads(row[0]),ensure_ascii=False,sort_keys=True,separators=(',',':'))
                if hashlib.sha256(canonical.encode()).hexdigest()!=ref['signature']:return False
        skill=item.get('skill') or {}
        words=[item.get(k) or '' for k in ('title','target','reason','action','scope')]
        words+=[skill.get(k) or '' for k in ('when','exception','test')]+list(skill.get('steps') or ())
        return shown(item['refs'],*words)

    def collisions(item,snapshot):
        roots={str(Path(r['path']).parent) for r in item['refs']}
        for path,parts in changes(snapshot):
            sibling=str(Path(path).parent) in roots
            if sibling and Path(path).name.casefold() in ('kurallar.md','rules.md'):
                yield 'source',path,None
                continue
            for part in parts:
                if _ruya3_conflict(item,path,[part],sibling):
                    heading,line,prior=part
                    explicit=r'(?i)\b(?:yasak|reddet|redded|iptal|geçersiz|vazgeç|bırakıldı|durduruldu|uygulanma|yapılmasın|kullanılma|kullanma\b|yapma\b|no longer|do not|revoked|forbidden|prohibited|cancel|reject)'
                    # A denial must concern this proposal. A different sentence
                    # may report a cancellation for an entirely unrelated action.
                    subject=_ruya3_words(item['target'])
                    action=_ruya3_words(item.get('action',''))
                    def refusal(sentence):
                        if not re.search(explicit,sentence):return False
                        words=_ruya3_words(sentence)
                        return (bool(subject and subject<=words) or len(subject & words)>=2
                                or len(action & words)>=2
                                or bool(re.search(r'(?i)\b(?:tüm karar|önceki karar|all previous)',sentence)))
                    sentences=re.split(r'[.!?]\s+',line)
                    hard=refusal(heading) or any(refusal(s) for s in sentences)
                    yield ('refusal' if hard else 'overlap'),path,part

    def check(item,snapshot):
        if not sources(item):return False
        roots={str(Path(r['path']).parent) for r in item['refs']}
        return not any(_ruya3_conflict(item,path,parts,str(Path(path).parent) in roots)
                       for path,parts in changes(snapshot))

    reviews={}
    for raw, in c.execute("SELECT data FROM delivery_log WHERE kind='review_only' ORDER BY rowid"):
        row=json.loads(raw)
        reviews[row['id']]=row

    def inspect(key,item,snapshot):
        # No excerpt is persisted. A result authorizes neither delivery nor application.
        if not sources(item):return dict(reason='source')
        hits=[]
        for kind,path,part in collisions(item,snapshot):
            if kind!='overlap':return dict(reason=kind)
            if len(hits)>=12:return dict(reason='overflow')
            hits.append((path,part))
        hits.sort()
        token=hashlib.sha256(json.dumps([key,item,snapshot,hits],sort_keys=True).encode()).hexdigest()
        reason='overlap' if hits else 'fresh'
        group=''
        if key in reviews:
            row=reviews[key]
            if row['token']!=token:
                if not hits and row['reason'] in ('scope','recorded','duplicate','conflict'):
                    reason='changed'
            elif row['reason'] in _ruya3_labels():
                reason=row['reason']
                group=row.get('group','')
        return dict(reason=reason,hits=hits,token=token,group=group)
    check.inspect=inspect
    check.comparable=comparable
    return check


def _ruya3_labels():
    return {
        'source':'Kaynak, izin veya proje kuralı değişti. Yeniden doğrula.',
        'refusal':'Ret veya iptal ifadesi bulundu. Uygulama kapalı.',
        'overflow':'Çok sayıda eşleşme var. Elle karşılaştır.',
        'overlap':'Sözcük ortaklığı var. Anlamı doğrulanamadı, elle karşılaştır.',
        'changed':'İncelemeden sonra kanıt değişti. Yeniden karşılaştır.',
        'uncertain':'Yerel karşılaştırma kararın yönünü doğrulamıyor. Kapsamı ve tarihi incele.',
        'distant':'Yerel E5 benzerliği düşük. Farklı konular olabilir, elle karşılaştır.',
        'unrelated':'Değişiklik farklı bir işle ilgili görünüyor. Yalnız inceleme.',
        'scope':'Eşleşme önceki kararı geçersiz kılmıyor. Taslak kapsamı geniş, etkinleştirme yok.',
        'conflict':'Hatırlatma · Güncel plan önceki kararla çelişebilir. İki kaynağı karşılaştır.',
        'recorded':'Mevcut karar · Yeni öneri yok.',
        'duplicate':'Aynı öneri · Önceki kartla birlikte incele.',
    }
