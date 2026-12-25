"""Connect the local inventory, daily sampler, Jev, two isolated readers and review queue."""
import sys,time,hashlib,traceback,re
from contextlib import closing
from collections import Counter
from trial import ROOT,VAULT,STATE,HOME,db,gate,claim,get,put,log,dumps,save,local,VERSION
import research,sampler,modelio,ruya_settings as settings
from corpus import Corpus
from embedding import EmbeddingIndex
from tools_read import ToolsRead

def sample_rows(chunks,allowed):
    for x in chunks.values():
        if x.id not in allowed:continue
        area=x.evidence.get('area','other')
        if area=='project' and '/' in x.path: area+=':'+x.path.split('/')[1]
        yield dict(id=x.id,doc_id=x.doc_id,area=area,date=str(x.date or '')[:10],kind=x.kind or area,
                   event_id=x.evidence.get('event') or '',text=x.text)

def in_window(c):
    # The stored choice opens the later weeks. The grant itself must still be on when one is used.
    return gate(c) and (time.time()<get(c,'end',0) or settings.allowed('continuous'))

def remote_active():
    # Called both on the model thread and inside the Jev transport worker.
    import trial,sqlite3
    try:
        with closing(trial.db(HOME,'ro')) as reader:
            return settings.permitted('research','astra','research_jev') and in_window(reader) and (HOME/'trial.db').is_file()
    except (ValueError,sqlite3.Error,OSError):return False

def choose(corpus,tools,embed,chunks,day,history,retry):
    import ranking
    rows=list(sample_rows(chunks,corpus.candidate_ids()))
    if not rows:raise RuntimeError('no remote-eligible corpus')
    pre,r,_=sampler.select(rows,day,history,budget=17500)
    unranked=r['channels']['blind']['selected_ids']
    # Protect a rotating stratum from any relevance score, even a zero.
    blind=list(unranked)
    if not blind:
        blind=[min(rows,key=lambda x:hashlib.sha256((day+x['id']).encode()).digest())['id']]
    seed_focus=list(dict.fromkeys(list(retry)[:3]+[i for i in pre if i not in blind]))
    focus=[p['id'] for p in tools.packet(seed_focus)][:8]
    ranks=ranking.rank(VAULT,corpus,tools,embed,focus,retry_ids=retry,active=remote_active, use_jev=settings.allowed('research_jev'))
    scores={k:v for k,v in ranks['scores'].items() if k not in blind}
    sampled,report,nxt=sampler.select(rows,day,history,budget=17500,scores=scores)
    # Independent reserve plus cross-method disagreements and highly-ranked neighbours.
    extras=list(dict.fromkeys([*ranks['report']['disagreements'],*ranks['ids']]))
    required=[*blind,*focus]
    order=list(dict.fromkeys([*required,*sampled,*extras[:70]]))
    projected={item['id']:item for item in tools.packet(order)}
    def take(ids,limit,kept):
        for i in ids:
            if i not in projected or i in kept:continue
            cost=len(projected[i]['text'])
            if cost<=limit:
                kept.append(i);limit-=cost
        return limit
    keep=[]
    reserve=take(blind,2800,keep)
    rest=take([*focus,*sampled],17200,keep)
    rest=take(extras,5500+rest+reserve,keep)
    take(order,rest,keep)
    if not keep:raise RuntimeError('no safe seed')
    if not set(keep).intersection(blind):
        # Rotate across available unscored records if the first choices were withheld.
        candidates=[x['id'] for x in rows if x['id'] not in keep and x['id'] not in scores]
        for item in tools.packet(sorted(candidates,key=lambda i:hashlib.sha256((day+i).encode()).digest())[:80]):
            if len(item['text'])<=2800:
                blind.append(item['id']);keep.insert(0,item['id']);projected[item['id']]=item;break
    groups={i:k for k,v in report['channels'].items() for i in v['selected_ids']}
    actual=Counter()
    for i in keep:actual['blind' if i in blind else groups.get(i,'neighbors')]+=len(projected[i]['text'])
    report.update(actual_packet_chars=dict(actual),blind_ids=[i for i in blind if i in keep],seed_ids=keep,
                  local_candidates=len(rows),withheld=len(set(order)-projected.keys()),
                  missed_areas=sorted({x['area'] for x in rows if x['id'] not in keep}-{x['area'] for x in rows if x['id'] in keep}))
    return keep,report,nxt,ranks

def key(x):
    return hashlib.sha256(dumps(x).encode()).hexdigest()
def independent(refs,ids):
    unique=set();texts=set();spans={}
    for i in ids:
        r=refs[i]
        if r.get('derived'):continue
        text=' '.join(r['text'].casefold().split())
        if text in texts:continue
        event=r.get('event') or (r['doc_id'],r['start'],r['end'])
        if event in unique:continue
        ranges=spans.setdefault(r['doc_id'],[])
        if any(max(low,r['start'])<=min(high,r['end']) for low,high in ranges):continue
        ranges.append((r['start'],r['end']))
        texts.add(text);unique.add(event)
    return len(unique)

def eligible(result,refs,prior=()):
    ready=[];seen=set(prior);review=[]
    for cand in result['candidates']:
        card=cand.get('card');reason=None
        if cand['status']!='accepted' or not card:continue
        card=dict(card)
        target=card['target_id']
        ids=list(dict.fromkeys([*card['source_ids'],*cand['success_ids'],*card['counter_ids']]))
        if target not in refs:
            choices=[i for i in ids if i in refs and refs[i]['doc_id']==target]
            if len(choices)==1:target=choices[0]
        verdict=cand['reviews'][-1] if cand['reviews'] else {}
        if verdict.get('verdict')=='plan_conflict':
            before=set(verdict.get('supporting_ids',())) & set(card['source_ids']) & refs.keys()
            after=set(verdict.get('counter_ids',())) & set(card['counter_ids']) & refs.keys()
            if card['kind']=='skill' or not any(independent(refs,[i,j])==2 for i in before for j in after):
                reason='missing_plan_evidence'
            else:
                card.update(kind='conflict',important=True)
        if verdict.get('verdict') not in ('approve','plan_conflict'):
            reason='needs_fresh_approval'
        elif not target or not set(ids+[target])<=refs.keys():reason='incomplete_reference'
        elif independent(refs,[*card['source_ids'],target])<2:reason='duplicate_or_derived'
        elif card['kind']=='skill' and independent(refs,cand['success_ids'])<2:reason='no_two_independent_successes'
        elif re.search(r'(?i)https?://|[a-z]:[\\/]|@|<[^>]+>|(?:api[_ -]?key|password)\s*=|[\x00-\x08]',dumps(card)):
            reason='unsafe_output'
        if not reason:
            card['target_id']=target
            card['source_ids']=[i for i in dict.fromkeys(card['source_ids']+cand['success_ids']) if i!=target and i not in card['counter_ids']]
            if not card['source_ids']:reason='no_support'
            def fact(i):
                x=refs[i]
                return x.get('event') or key(' '.join(x['text'].casefold().split()))
            # Evidence alone cannot identify the proposed action.
            from repeat_review import phrase
            fp=key([card['kind'],refs[target]['path'],fact(target),sorted(set(map(fact,ids+[target]))),
                    phrase(card['target']),phrase(card['action']),phrase(card.get('scope','')),
                    sorted((i in card['counter_ids'],key(phrase(refs[i]['text']))) for i in ids+[target])])
            if fp in seen:reason='duplicate'
        if not reason:
            seen.add(fp)
            ready.append((fp,card))
        review.append(dict(id=cand['candidate_id'],status=reason or 'ready',evidence_sufficient=cand['sufficiency']['sufficient_for_card'],requires_user_decision=True))
    return ready,review

def cycle():
    import queue_store
    from broker import Broker
    with closing(db()) as c:
        if gate(c) and get(c,'render_pending'):
            with c:queue_store.display(c,VAULT,HOME)
        claimed=claim(c) if in_window(c) else None
        if not claimed:return dict(status='not_due')
        run,day=claimed
        folder=HOME/run;folder.mkdir()
        summary=dict(version=VERSION,release=settings.VERSION,run=run,day=day)
        def emit(name,**fields):
            with c:log(c,run,name,**fields)
        def current():return settings.allowed('research') and settings.allowed('astra') and in_window(c) and (HOME/'trial.db').is_file()
        try:
            if modelio.remaining() is None:raise research.TrialStopped('quota_guard')
            if not (HOME/'remote-identities.json').is_file():raise research.TrialStopped('identity_policy_missing')
            with closing(Corpus(VAULT,STATE,HOME/'corpus.sqlite3')) as corpus, EmbeddingIndex(HOME/'embeddings.bin',model='e5-base') as vec:
                inv=corpus.refresh()
                save(folder/'inventory.json',inv)
                chunks={x.id:x for x in corpus.chunks()}
                expected=sum(a.get('chunks',0) for a in inv['areas'].values())
                if not chunks or len(chunks)!=expected:raise RuntimeError('index_source_count_mismatch')
                t=time.monotonic()
                # The local E5 worker reads what a prompt could show, line by line, and nothing else.
                open_text=corpus.open_text()
                vs=vec.refresh(open_text)
                emit('index',chunks=len(chunks),elapsed=time.monotonic()-t,metrics=vs)
                if vs.get('indexed',len(open_text))!=len(open_text):raise RuntimeError('incomplete_vectors')
                tools=ToolsRead(corpus,semantic_search=vec.search)
                if not current():raise research.TrialStopped('window_closed')
                ids,plan,hist,ranks=choose(corpus,tools,vec,chunks,day,get(c,'sampler'),get(c,'retry_ids',[]))
                save(folder/'selection.json',plan);save(folder/'ranking.json',ranks)
                j=ranks['report']['jev']
                emit('routing',status=j['status'],http=j['http_requests'],scored=len(j['scored_ids']),retry=len(ranks['retry_ids']),
                     reason=j.get('reason'),cancellation_phase=j.get('cancellation_phase'))
                if not current() or j['status']=='cancelled':raise research.TrialStopped('routing_window_closed')
                with c:put(c,'retry_ids',ranks['retry_ids'])
                b=Broker(corpus,tools)
                seed=[dict(row) for row in b.packet(ids)]
                if not seed or not set(plan['blind_ids']).intersection(i['id'] for i in seed):raise RuntimeError('no_valid_blind_sample')
                for x in seed:
                    if x['id'] in ranks['scores'] and x['id'] not in plan['blind_ids']:x['score']=ranks['scores'][x['id']]
                summary.update(seed=len(seed),blind=len(plan['blind_ids']),jev=j['http_requests'],jev_scored=len(j['scored_ids']),chunks=len(chunks))
                class Checked(modelio.Session):
                    def __init__(self,role,work):
                        super().__init__(role,work)
                        self.guard=lambda: current() and b.guard()
                        self.permitted=current
                        self.on_usage=lambda stat:emit('model',**stat)
                    def ask(self,*a):
                        try:return super().ask(*a)
                        except RuntimeError as e:raise research.TrialStopped(str(e)) from e
                result=research.run(seed,b.call,dict(budgets={'max_search_limit':7,'max_read_limit':24,'max_independent_turns':5,'max_review_turns':4,'max_revision_turns':2}),
                                    emit,stop=lambda:not current(),session_factory=Checked)
                save(folder/'research.json',result)
                refs=b.refs
                save(folder/'links.json',{k:{i:v for i,v in x.items() if i!='text'} for k,x in refs.items()})
                threads={a['thread'] for stats in result['usage']['session_stats'].values() for a in stats}
                if any(x.get('attempt',0)>=3 for x in result['errors']):raise RuntimeError('invalid_response')
                if (len(threads)!=2 or not result['independence']['verified'] or result['scope']['stopped_early']
                      or not current() or not b.guard()):raise research.TrialStopped('research_incomplete')
                ready,reviews=eligible(result,refs,[x[0] for x in c.execute('SELECT fingerprint FROM decisions')])
                save(folder/'checks.json',reviews)
                from semantic_review import review_open
                review_open(c,VAULT,STATE,HOME,vec,current)
                with c:
                    c.execute('BEGIN IMMEDIATE')
                    if not current() or not b.guard():raise research.TrialStopped('source_changed')
                    published=queue_store.publish(c,VAULT,HOME,run,[card for _,card in ready],refs,defer_display=True,baseline=getattr(corpus,"generated_baseline",None))
                    for n in published['published_indexes']:
                        fp,card=ready[n]
                        c.execute('INSERT INTO decisions VALUES(?,?,?)',(fp,run,card['kind']))
                    put(c,'sampler',hist)
                    quarantined=c.execute("SELECT count(*) FROM delivery_log WHERE kind='quarantined' AND json_extract(data,'$.run')=?",(run,)).fetchone()[0]
                    summary.update(status='ok',quarantined=quarantined,review=published['review'],published=published['published'],candidates=len(result['candidates']),drafts=len(result['drafts']),
                                   rejected=len(result['rejected']),checks=dict(Counter(r['status'] for r in reviews)),turns=result['usage']['turns']['total'],
                                   tools=result['usage']['tool_calls']['total'],discovered=len(result['scope']['discovered_doc_ids']))
                with c:
                    queue_store.display(c,VAULT,HOME)
        except Exception as e:
            c.rollback()
            summary.update(status='blocked' if isinstance(e,research.TrialStopped) else 'error',error=type(e).__name__)
            if isinstance(e,RuntimeError):summary['reason']=str(e)[:120]
            save(folder/'diagnostic.json',dict(type=type(e).__name__,frames=traceback.format_tb(e.__traceback__)))
        with c:
            c.execute('UPDATE runs SET ended=?,status=?,summary=? WHERE id=?',(time.time(),summary['status'],dumps(summary),run))
            log(c,run,'finished',result=summary)
        save(folder/'summary.json',summary)
        return summary
_CENTER_ENV_KEYS = (
    'PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC',
    'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
    'PROGRAMDATA', 'HOMEDRIVE', 'HOMEPATH', 'LANG', 'LC_ALL', 'TZ',
    'PYTHONUTF8', 'PYTHONIOENCODING', 'RUYA_CONFIG',
)

def _center_env():
    import os
    return {k: v for k in _CENTER_ENV_KEYS if (v := os.environ.get(k)) is not None}

def _verify_center_runner(auto_dir):
    import stat
    from pathlib import Path
    folder = Path(auto_dir)
    if not folder.is_absolute() or '..' in folder.parts:
        raise ValueError('unsafe auto_dir')
    for part in (*reversed(folder.parents), folder):
        meta = part.lstat()
        if (not stat.S_ISDIR(meta.st_mode) or stat.S_ISLNK(meta.st_mode)
                or getattr(meta, 'st_reparse_tag', 0)):
            raise ValueError('unsafe auto_dir')
    refresh = folder / 'runner.py'
    info = refresh.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_reparse_tag', 0) or info.st_nlink != 1
            or refresh.resolve(strict=True) != refresh):
        raise ValueError('unsafe runner.py')
    return refresh

def _run_center_view(auto_dir):
    import subprocess
    refresh = _verify_center_runner(auto_dir)
    return subprocess.run(
        [sys.executable, '-I', '-B', '-X', 'utf8', str(refresh), 'view'],
        env=_center_env(), cwd=str(refresh.parent),
        timeout=240, check=True, creationflags=modelio.FLAGS,
    )

if __name__=='__main__':
    if sys.argv[1:]!=['cycle']:raise SystemExit(2)
    if not settings.allowed("research") or not settings.allowed("astra"): raise SystemExit(2)
    out=cycle()
    if out["status"] != "not_due" and settings.allowed("center"):
        import subprocess
        try:
            _run_center_view(settings.path("auto_dir"))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            save(HOME/"center-error.json", dict(at=time.time(),error=type(exc).__name__))
    if sys.stdout:print(dumps(out))
    if out['status'] not in ('ok','not_due'):raise SystemExit(1)
