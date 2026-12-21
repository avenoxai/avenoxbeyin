"""Wholly synthetic. Does not consume a live offer."""
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import unittest,sqlite3,tempfile,json,time,os
import queue_store as q
from delivery import take

class Delivery(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.v,self.s,self.h=(root/x for x in ('vault','state','home'))
        for p in (self.v,self.s,self.h):p.mkdir()
        self.c=c=sqlite3.connect(self.h/'trial.db')
        self.addCleanup(c.close)
        c.execute('CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT)')
        q.init(c)
        for k,v in dict(mode='live',version='0.3.0',start=time.time()-100,end=time.time()+80000,
                        bind=[str(self.v),str(self.s)],previous_offer=0,synthetic_fixture=True).items():
            self.put(k,v)
        self.dir=self.v/'knowledge'
        self.dir.mkdir()
        self.refs={}
        for k,text in [('s','Deniz feneri denemesi iyi sonuç verdi.'),('t','İkinci ışık kontrolü tamamlandı.')]:
            path=self.dir/(k+'.md')
            path.write_text(text,encoding='utf8')
            self.refs[k]=dict(path='knowledge/'+k+'.md',text=text,start=1,end=1,source_hash=q.digest(path.read_bytes()))
        self.card=dict(source_ids=['s','t'],target_id='t',counter_ids=[],kind='skill',
              target='Fener kontrolü',action='Önce test et',reason='İki defa çalıştı',important=True,
              skill=dict(when='Işık testi',steps=['Kabloyu denetle'],exception='Yağışta dur',test='Yeniden dene'))
        self.k=self.publish()['ids'][0]

    def put(self,k,v):
        with self.c:self.c.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(k,json.dumps(v)))
    def publish(self):
        with self.c:return q.publish(self.c,self.v,self.h,'r',[self.card],self.refs)
    def call(self,client='codex',room=1200):return take(self.v,self.s,self.h,client,room)
    def answer(self,*args,**kwargs):
        with self.c:return q.respond(self.c,self.v,self.h,'answer',self.k[:8],*args,**kwargs)
    def test_new_offer_waits_two_days(self):
        self.put('interval_hours',48)
        self.put('previous_offer',time.time()-47*3600)
        self.assertFalse(self.call())
        self.put('previous_offer',time.time()-48*3600-1)
        self.assertTrue(self.call())

    def test_rolling_receipt_index_does_not_replay_the_surviving_first_entry(self):
        import delivery
        path = "knowledge/v3/outcomes.md"
        header = ('---\n{\n  "generated": true,\n  "kind": "receipt-index"\n}\n---\n'
                  '# Outcome source index\n\nThis index links semantic receipts. '
                  'It is not an automatic knowledge compiler.\n\n'
                  'Only the 2 newest receipts are listed. Older receipts remain in '
                  '`receipts/`; `python3 beyin.py recap --since YYYY-MM-DD --until YYYY-MM-DD` lists them by date.\n\n')
        first = "- 2026-02-01: İlk teslim.\n  Source: [[receipts/first]]\n"
        prior = "- 2026-02-02: Fener kontrolü kaldırıldı.\n  Source: [[receipts/old]]\n"
        new = "- 2026-02-03: Çizim tamamlandı.\n  Source: [[receipts/new]]\n"
        def changes(before, after, name=path):
            hashes = delivery._ruya3_digests(delivery._ruya3_parts(before), "snap")
            self.c.execute("INSERT OR REPLACE INTO delivery_lines VALUES (?,?,?)",
                           ("snap", name, b"".join(hashes)))
            return [line for _,line,_ in delivery._ruya3_changed(self.c,"snap",name,after)]
        old = header + first + prior
        rolled = header + prior + new
        self.assertEqual(changes(old, rolled), [line.strip() for line in new.splitlines()])
        self.assertIn(prior.splitlines()[0], changes(old, rolled, "notes.md"))
        self.assertIn(prior.splitlines()[0], changes(old, rolled.replace('"generated": true','"generated": false')))
        self.assertIn(prior.splitlines()[0], changes(header + first + new, rolled))
        self.assertIn(prior.splitlines()[0], changes(old, header + prior))

    def test_rolling_window_skip_needs_the_generated_index_shape(self):
        # Each variant keeps the delete-then-append shape and breaks one index check.
        import delivery
        path = "knowledge/v3/outcomes.md"
        top = '---\n{\n  "generated": true,\n  "kind": "receipt-index"\n}\n---\n'
        title = "# Outcome source index\n\n"
        intro = "This index links semantic receipts. It is not an automatic knowledge compiler.\n\n"
        guide = "Only the 2 newest receipts are listed. Older receipts remain in `receipts/`.\n\n"
        first = "- 2026-02-01: İlk teslim.\n  Source: [[receipts/first]]\n"
        prior = "- 2026-02-02: Fener kontrolü kaldırıldı.\n  Source: [[receipts/old]]\n"
        new = "- 2026-02-03: Çizim tamamlandı.\n  Source: [[receipts/new]]\n"
        def changes(header, survivor=prior):
            hashes = delivery._ruya3_digests(delivery._ruya3_parts(header + first + survivor), "snap")
            self.c.execute("INSERT OR REPLACE INTO delivery_lines VALUES (?,?,?)",
                           ("snap", path, b"".join(hashes)))
            return [line for _,line,_ in delivery._ruya3_changed(self.c, "snap", path, header + survivor + new)]
        self.assertEqual(changes(top + title + intro + guide), [line.strip() for line in new.splitlines()])
        undated = "- Fener kontrolü kaldırıldı.\n  Source: [[receipts/old]]\n"
        unsourced = "- 2026-02-02: Fener kontrolü kaldırıldı.\n"
        for header, survivor in (
                (top.replace('"generated": true', '"generated": false') + title + intro + guide, prior),
                (top + "# Müşteri arşivi\n\n" + intro + guide, prior),
                (top + title + "Şifre notları burada.\n\n" + guide, prior),
                (top + title + intro + "Arşiv elle tutulur.\n\n", prior),
                (top + title + intro + guide + "Ek satır.\n\n", prior),
                (top + title + intro + guide, undated),
                (top + title + intro + guide, unsourced)):
            self.assertIn(survivor.splitlines()[0], changes(header, survivor), header)

    def test_invalid_evidence_keeps_decision_and_notice_private(self):
        path = self.dir/'s.md'
        original = path.read_bytes()
        path.write_text('Yeni karar', encoding='utf8')
        with self.c:
            self.assertEqual(q.display(self.c,self.v,self.h), [])
        page = (self.h/'INCELEME.md').read_text('utf8')
        self.assertIn(self.k, page)
        self.assertNotIn(self.card['target'], page)
        self.assertNotIn(self.card['action'], page)
        self.assertFalse(self.call())
        notice = take(self.v,self.s,self.h,'codex',notify_review=True)
        self.assertIn('1 yanıtsız', notice)
        self.assertNotIn(self.card['target'], notice)
        self.assertFalse(take(self.v,self.s,self.h,'codex',notify_review=True))
        self.assertEqual(self.c.execute('SELECT state,shown FROM cards').fetchone(), ('ready',None))
        with self.assertRaisesRegex(ValueError,'stale'):
            self.answer('uygula')
        path.write_bytes(original)
        self.assertIn(self.k[:8],self.call())

    def test_legacy_stale_feedback_neither_applies_nor_reoffers(self):
        with self.c:
            self.c.execute("UPDATE cards SET state='stale'")
        with self.assertRaises(ValueError), self.c:
            q.respond(self.c,self.v,self.h,'close',self.k,'uygula','Önce kontrol')
        with self.c:
            result=q.respond(self.c,self.v,self.h,'close',self.k,'kosullu','Gerekirse',
                             aliases=['fener ışık ölçüm'])
        self.assertFalse(result['source_modified'])
        self.assertEqual(result['state'],'closed')
        with self.assertRaises(ValueError):
            self.answer('uygula')
        with self.assertRaises(ValueError):
            self.outcome('uygulandi')
        self.assertFalse(take(self.v,self.s,self.h,'codex',notify_review=True))
        self.card.update(target_id='s')
        self.assertEqual(self.publish()['published'],0)
        self.card.update(target='Fenerler için ışık ölçümü', action='Sonucu denetle')
        self.assertEqual(self.publish()['published'],0)
        self.card.update(target='Denizden gelen ışık', action='Spotu ayarla')
        self.assertEqual(self.publish()['published'],1)

    def test_draft_does_not_increment_card_count(self):
        key = '0'*16
        with self.c:
            q.archive_feedback(self.c,self.v,self.h,'draft',key,self.card,'not','Soru havuzu')
        with self.assertRaises(ValueError), self.c:
            q.archive_feedback(self.c,self.v,self.h,'legacy',key,self.card,'reddet','Yeni cevap')
        self.assertEqual(self.c.execute('SELECT count(*) FROM cards').fetchone()[0],1)
        self.assertEqual(q._prior_feedback(self.c,self.card),key)

    def test_greeting_counts_new_cards_once_without_spending_offer(self):
        self.put('previous_offer',time.time()-15)
        def prompt(room=1200):
            return take(self.v,self.s,self.h,'codex',greeting=True,room=room)
        self.assertFalse(self.call())
        self.assertFalse(prompt(12))
        with ThreadPoolExecutor(3) as pool:
            replies=list(pool.map(lambda _: prompt(),range(3)))
        self.assertEqual(sum(map(bool,replies)),1)
        self.assertIn('1 yanıtsız',''.join(replies))
        self.assertNotIn(self.card['target'],''.join(replies))
        self.assertFalse(prompt())
        self.assertEqual(self.c.execute('SELECT state,shown FROM cards').fetchone(), ('ready',None))
        self.put('previous_offer',0)
        self.assertIn(self.k[:8],prompt())
        self.assertFalse(prompt())
        self.card.update(target_id='s', kind='link', important=False)
        self.assertEqual(self.publish()['published'],1)
        self.assertIn('1 yanıtsız',prompt())
        self.assertFalse(prompt())

    def daily(self):
        with self.c:
            return q.publish(self.c,self.v,self.h,'daily',[],self.refs)

    def test_daily_refresh_moves_unchanged_evidence_without_new_decision(self):
        self.answer('beklet',hours=3)
        before=self.c.execute("SELECT id,state,due,shown FROM cards").fetchone()
        path=self.dir/'s.md'
        path.write_text('\n'+self.refs['s']['text']+'\n\n## Kitaplar\nİki kitap ödünç alındı.',encoding='utf8')
        with self.assertRaises(ValueError):self.answer('uygula')
        self.assertEqual(self.daily()['published'],0)
        self.assertEqual(self.c.execute("SELECT id,state,due,shown FROM cards").fetchone(),before)
        row=json.loads(self.c.execute("SELECT body FROM cards").fetchone()[0])
        ref=next(r for r in row['refs'] if r['path']=='knowledge/s.md')
        self.assertEqual((ref['start'],ref['source_hash']),(2,q.digest(path.read_bytes())))
        self.assertEqual(self.answer('uygula')['state'],'accepted')

    def test_daily_keeps_changed_heading_revocation_and_duplicate_ambiguous(self):
        original=self.refs['s']['text']
        for s in ('# İptal\n'+original,original+'\n'+original,original+' Ancak artık geçersiz.',
                  original+'\n\n## Sonuç\nFener kontrolü iptal.'):
            (self.dir/'s.md').write_text(s,encoding='utf8')
            self.daily()
            with self.assertRaises(ValueError):self.answer('uygula')

    def test_daily_does_not_erase_conflicting_new_note_or_policy_change(self):
        (self.dir/'s.md').write_text('\n'+self.refs['s']['text'],encoding='utf8')
        extra=self.dir/'index.md'
        extra.write_text('Fener kontrolü artık yasak.',encoding='utf8')
        self.daily()
        with self.assertRaises(ValueError):self.answer('uygula')
        extra.write_text('[[Fener kontrolü]]',encoding='utf8')
        self.daily()
        self.assertTrue(self.call())
        (self.v/'.beyin-remote.json').write_text('{}')
        self.daily()
        with self.assertRaises(ValueError):self.answer('uygula')

    def test_daily_never_reopens_closed_or_rejected_cards(self):
        self.answer('reddet')
        (self.dir/'t.md').write_text('\n'+self.refs['t']['text'],encoding='utf8')
        self.daily()
        self.assertEqual(self.c.execute('select state from cards').fetchone()[0],'rejected')
        self.assertFalse(self.call())

    def test_same_evidence_different_action_survives(self):
        self.answer('reddet')
        self.card.update(action='Kabloyu sök ve fotoğraf çek')
        self.assertEqual(self.publish()['published'],1)

    def test_decision_paraphrase_and_changed_proof(self):
        self.card.update(target='Pompanın güç kablosu',action='Güç kablosunu kontrol et')
        key=self.publish()['ids'][0]
        with self.c:q.respond(self.c,self.v,self.h,'answer',key,'reddet','Daha önce denendi')
        self.card.update(target='Pompa güç kablosu',action='Güç kablosunu denetle')
        self.assertEqual(self.publish()['published'],0)
        new=self.dir/'counter.md'
        new.write_text('Bağımsız bir saha ölçümü.',encoding='utf8')
        self.refs['x']=dict(path='knowledge/counter.md',text=new.read_text('utf8'),start=1,end=1,
                            source_hash=q.digest(new.read_bytes()))
        self.card.update(counter_ids=['x'])
        related=self.publish()['ids'][0]
        row=self.c.execute("SELECT state,body FROM cards WHERE id=?",(related,)).fetchone()
        self.assertEqual(row[0],'small')
        self.assertEqual(json.loads(row[1])['related'],key)
        self.assertEqual(self.c.execute("SELECT state FROM cards WHERE id=?",(key,)).fetchone()[0],'rejected')
        self.assertEqual(self.publish()['published'],0)

    def test_explicit_alias_never_hides_reversal_or_other_object(self):
        self.card.update(target='Ana panonun kilidi',action='Ana pano kilidini aç')
        key=self.publish()['ids'][0]
        with self.c:q.respond(self.c,self.v,self.h,'close',key,'reddet','Gereksiz',
                              aliases=['ana pano kilit'])
        for action in ['Ana pano kilidini kapat','Ana pano kilidini açma','Ana pano kablosunu aç']:
            self.card.update(action=action)
            self.assertEqual(self.publish()['published'],1,action)

    def test_legacy_oppositions(self):
        for i,(first,second) in enumerate([('al','alma'),('ertele','iptal et'),('aç','kapat')]):
            self.card.update(target=f'Kayıt işlemi {i}',action=first)
            key=self.publish()['ids'][0]
            with self.c:q.respond(self.c,self.v,self.h,'close',key,'not','Not edildi')
            self.card.update(action=second)
            self.assertEqual(self.publish()['published'],1)

    def test_changing_only_calendar_wording_is_not_new_evidence(self):
        self.card.update(target='Kasım dökümü',action='3 Kasım günü stokları kontrol et')
        key=self.publish()['ids'][0]
        with self.c:q.respond(self.c,self.v,self.h,'answer',key,'reddet','Bitti')
        self.card.update(action='4 Kasım günü stokları denetle')
        self.assertFalse(self.publish()['ids'])
        self.card.update(action='4 Kasım günü 50 adet kablo say')
        self.assertTrue(self.publish()['ids'])

    def test_changed_project_and_wrong_line(self):
        self.answer('reddet')
        path=self.dir/'other-project.md'
        path.write_bytes((self.dir/'t.md').read_bytes())
        self.refs['t'].update(path='knowledge/other-project.md')
        self.assertTrue(self.publish()['ids'])
        path.write_text('Başka satır.\n'+self.refs['t']['text'],encoding='utf8')
        self.refs['t'].update(source_hash=q.digest(path.read_bytes()))
        self.card.update(target='Başka konu')
        self.assertFalse(self.publish()['ids'])

    def test_new_note_contradicts_action_without_target_label(self):
        self.card.update(target='Sera sabah rutini',action='Düşük basınçlı kuyu suyuyla damlama yap')
        key=self.publish()['ids'][0]
        extra=self.dir/'uyari.md'
        extra.write_text('Düşük basınçlı kuyu suyu yaprakları yaktı. Bu yöntem bırakıldı.',encoding='utf8')
        self.daily()
        with self.assertRaises(ValueError),self.c:
            q.respond(self.c,self.v,self.h,'answer',key,'uygula')

    def test_overlap_is_review_only_and_bound_to_each_revision(self):
        from delivery import _ruya3_guard
        def inspect():
            item,snap=self.c.execute("SELECT body,snapshot FROM cards").fetchone()
            return _ruya3_guard(self.c,self.v,self.s).inspect(self.k,json.loads(item),snap)
        file=self.dir/'ledger.md'
        file.write_text('Fener kontrolü için biletler artık ayrı sayılıyor. Kıyı turu iptal.',encoding='utf8')
        result=inspect()
        self.assertEqual(result['reason'],'overlap')
        with self.c:q.record_review(self.c,self.v,self.h,self.k,result['token'],'unrelated')
        self.assertEqual(inspect()['reason'],'unrelated')
        self.assertFalse(self.call())
        with self.assertRaisesRegex(ValueError,'stale'):self.answer('uygula')
        file.write_text('Fener kontrolü için fişler artık ayrı sayılıyor.',encoding='utf8')
        self.assertEqual(inspect()['reason'],'overlap')
        with self.assertRaises(ValueError),self.c:
            q.record_review(self.c,self.v,self.h,self.k,result['token'],'unrelated')
        file.write_text('Fener kontrolü reddedildi.',encoding='utf8')
        self.assertEqual(inspect()['reason'],'refusal')
        file.write_text('Fener kontrolü için fişler artık ayrı sayılıyor.',encoding='utf8')
        (self.v/'.beyin-preferences.json').write_text('{}')
        self.assertEqual(inspect()['reason'],'source')
        (self.v/'.beyin-preferences.json').unlink()
        (self.dir/'s.md').write_text('Other text.')
        self.assertEqual(inspect()['reason'],'source')

    def test_review_is_not_a_decision_or_an_offer(self):
        from delivery import _ruya3_guard
        item,snap=self.c.execute("SELECT body,snapshot FROM cards").fetchone()
        result=_ruya3_guard(self.c,self.v,self.s).inspect(self.k,json.loads(item),snap)
        with self.c:
            q.record_review(self.c,self.v,self.h,self.k,result['token'],'recorded')
            q.display(self.c,self.v,self.h)
        self.assertFalse(self.call())
        self.assertFalse(take(self.v,self.s,self.h,'codex',greeting=True))
        self.assertIn('Mevcut karar',(self.h/'INCELEME.md').read_text('utf8'))
        self.assertEqual(self.c.execute('SELECT state,shown FROM cards').fetchone(),('ready',None))
        self.assertFalse(self.c.execute("SELECT 1 FROM delivery_log WHERE kind IN ('answer','feedback')").fetchall())

    def test_open_paraphrase_does_not_spend_second_offer(self):
        self.card.update(target='Kulübe kilidi',action='Metal kilidi kontrol et')
        self.assertTrue(self.publish()['ids'])
        self.card.update(action='Metal kilidi denetle')
        self.assertFalse(self.publish()['ids'])
        self.card.update(action='Metal kilidi kapat')
        self.assertTrue(self.publish()['ids'])

    def test_offline_triage_and_conflict_reminder(self):
        import semantic_review
        from unittest.mock import Mock
        from delivery import _ruya3_guard
        path=self.dir/'calendar.md'
        model=Mock()
        model.encode.return_value=[[1.,0.],[0.,1.]]
        def cycle():
            semantic_review.review_open(self.c,self.v,self.s,self.h,model,lambda:True)
            with self.c:q.display(self.c,self.v,self.h)
            return (self.h/'INCELEME.md').read_text('utf8')
        path.write_text('Fener kontrolü iptal edildi.',encoding='utf8')
        self.assertIn('Ret veya iptal',cycle())
        model.encode.assert_not_called()
        path.write_text('Fener kontrolü faturaları artık ayrı tutuluyor.',encoding='utf8')
        model.encode.side_effect=RuntimeError()
        self.assertIn('Anlamı doğrulanamadı',cycle())
        model.encode.side_effect=None
        self.assertIn('benzerliği düşük',cycle())
        self.assertNotIn('faturaları',cycle())
        path.write_text('Fener kontrolü artık kış planında yok.',encoding='utf8')
        raw,snap=self.c.execute('SELECT body,snapshot FROM cards').fetchone()
        info=_ruya3_guard(self.c,self.v,self.s).inspect(self.k,json.loads(raw),snap)
        with self.c:q.record_review(self.c,self.v,self.h,self.k,info['token'],'conflict')
        self.assertIn('Hatırlatma',cycle())
        self.assertFalse(self.call())
        self.assertEqual(semantic_review.compare(json.loads(raw), info['hits'], Mock(encode=lambda *a,**k:[[1],[float('nan')]])),'uncertain')

    def test_long_local_comparison_and_expired_review(self):
        import semantic_review
        from unittest.mock import Mock
        model=Mock()
        model.encode.side_effect=lambda texts,role:[[1.,0.]]+[[0.,1.] for _ in texts[1:]]
        path=self.dir/'archive.md'
        path.write_text('Günlük işlem tamamlandı. '*36+'Fener kontrolü artık ayrı izleniyor.',encoding='utf8')
        semantic_review.review_open(self.c,self.v,self.s,self.h,model,lambda:True)
        model.encode.assert_called_once()
        self.assertFalse(self.call())
        path.write_text('Sadece çizimler güncellendi.',encoding='utf8')
        self.assertIn(self.k[:8],self.call())

    def test_offer(self):
        self.assertTrue((self.h/'taslak'/self.k/'SKILL.md').is_file())
        self.assertFalse(list(self.v.rglob('SKILL.md')))
        self.assertNotIn(self.refs['s']['text'],(self.h/'INCELEME.md').read_text('utf8'))
        self.assertEqual(self.call(room=65),'')
        self.put('previous_offer',time.time()-50); self.assertFalse(self.call())
        self.put('previous_offer',0)
        with ThreadPoolExecutor(3) as pool:messages=list(pool.map(self.call,['codex','claude','antigravity']))
        self.assertEqual(sum(map(bool,messages)),1)
        self.assertIn(self.k[:8],''.join(messages))
        self.assertFalse(self.call())
        self.assertEqual(self.publish()['published'],0)
        with self.c:self.c.execute("UPDATE delivery_log SET at=at-86500")
        self.assertFalse(self.call())
        self.assertEqual(self.c.execute('SELECT state FROM cards').fetchone()[0],'offered')

    def test_unrelated_cancel(self):
        (self.dir/'kitap.md').write_text('Başka işin denemesi iptal edildi.',encoding='utf8')
        self.assertTrue(self.call())
    def test_area_rule(self):
        (self.dir/'Kurallar.md').write_text('Bu dizindeki tüm eski kararlar iptal.',encoding='utf8')
        self.assertFalse(self.call())
    def test_scope(self):
        self.card.update(scope='Yalnız gündüz',target_id='s')
        self.assertEqual(self.publish()['published'],1)
        self.assertIn('Yalnız gündüz',(self.h/'INCELEME.md').read_text('utf8'))
        self.assertTrue(any('Yalnız gündüz' in p.read_text('utf8') for p in (self.h/'taslak').glob('*/SKILL.md')))
    def test_freshness(self):
        (self.dir/'takvim.md').write_text('Bugün bulutlu hava.',encoding='utf8')
        with self.c:self.assertEqual(len(q.display(self.c,self.v,self.h)),1)
        (self.dir/'istisna.md').write_text('Fener kontrolü artık yasak.',encoding='utf8')
        self.assertFalse(self.call())
        with self.assertRaises(ValueError):self.answer('uygula')
        with self.c:self.assertEqual(q.display(self.c,self.v,self.h),[])
    def test_outside(self):
        (self.v/'new.md').write_text('Fener kontrolü yürürlükten kaldırıldı.',encoding='utf8')
        self.assertFalse(self.call())
    def test_permissions(self):
        (self.v/'.beyin-remote.json').write_text('{}')
        self.assertFalse(self.call())
    def test_counter(self):
        self.card.update(kind='link',important=True,counter_ids=['x'])
        path=self.dir/'counter.md';path.write_text('Counter')
        self.refs['x']=dict(path='knowledge/counter.md',text='Counter',start=1,end=1,source_hash=q.digest(b'Counter'))
        self.answer('reddet')
        self.assertEqual(self.publish()['published'],1)
        path.write_text('changed')
        self.assertFalse(self.call())
    def test_stale(self):
        (self.dir/'s.md').write_text('revoked')
        self.assertFalse(self.call())
    def outcome(self,choice):
        with self.c:
            return q.respond(self.c,self.v,self.h,'outcome',self.k[:8],choice,'Deneme kaydı')

    def test_outcome_after_edit(self):
        self.answer('uygula')
        target=self.dir/'t.md'
        target.write_text('Kaynak güncellendi.',encoding='utf8')
        for choice in ('uygulandi','faydali'):
            result=self.outcome(choice)
            self.assertEqual(result['state'],'accepted')
            self.assertFalse(result['source_modified'])
        self.assertEqual(target.read_text('utf8'),'Kaynak güncellendi.')
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM delivery_log WHERE kind='outcome'").fetchone()[0],2)

    def test_outcome_requires_matching_answer(self):
        with self.assertRaises(ValueError):self.outcome('faydali')
        self.answer('beklet',hours=1)
        with self.assertRaises(ValueError):self.outcome('uygulandi')
        self.answer('reddet')
        with self.c:self.c.execute("UPDATE cards SET state='accepted' WHERE id=?",(self.k,))
        with self.assertRaises(ValueError):self.outcome('faydali')
        self.assertFalse(self.c.execute("SELECT 1 FROM delivery_log WHERE kind='outcome'").fetchone())

    def test_edit_before_answer_still_blocks(self):
        (self.dir/'t.md').write_text('Kaynak değişti.',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'stale'):self.answer('uygula')

    def test_repeat(self):
        self.answer('beklet',hours=1)
        self.assertFalse(self.call())
        with self.c:self.c.execute('UPDATE cards SET due=due-3700')
        self.assertTrue(self.call())
        self.answer('uygula')
        with self.assertRaises(ValueError):
            q.respond(self.c,self.v,self.h,'outcome',self.k,'faydali')
        with self.c:
            result=q.respond(self.c,self.v,self.h,'outcome',self.k,'faydali','Tekrarlanan hata çözüldü')
            self.assertFalse(result['source_modified'])
        self.assertEqual(self.publish()['published'],0)
    def test_stop(self):
        (self.h/'DUR').touch()
        self.assertFalse(self.call())
    def test_expired(self):
        self.put('end',time.time()-1)
        self.assertFalse(self.call())
    def test_personal(self):
        self.card.update(target='example@invalid.test')
        self.assertEqual(self.publish()['published'],0)
    def test_quiet(self):
        self.put('mode','quiet')
        self.assertFalse(self.call())
    def test_wrong_binding(self):
        self.put('bind',['x','y']);self.assertFalse(self.call())

    def test_omitted_source_needs_a_verified_baseline(self):
        path=self.dir/'external.md'
        path.write_bytes(b'previous')
        hashes={'knowledge/external.md':q.digest(path.read_bytes())}
        with closing(sqlite3.connect(self.h/'corpus.sqlite3')) as db,db:
            db.execute('CREATE TABLE docs(path TEXT,sha TEXT,record_id TEXT,record_signature TEXT,reason TEXT,source_key TEXT)')
            db.execute("INSERT INTO docs VALUES('knowledge/s.md',?,'r','z','','')",(self.refs['s']['source_hash'],))
        def stamp(baseline):
            docs,key=q.capture(self.c,self.v,self.h,baseline)
            self.assertNotIn('knowledge/external.md',docs)
            return json.loads(self.c.execute('SELECT stamp FROM delivery_snapshots WHERE id=?',(key,)).fetchone()[0])
        self.assertNotIn('knowledge/external.md',stamp(None))
        self.assertIn('knowledge/external.md',stamp(hashes))
        path.write_bytes(b'changed')
        self.assertNotIn('knowledge/external.md',stamp(hashes))

    def test_before_publish(self):
        self.answer('reddet')
        self.card.update(kind='link')
        with closing(sqlite3.connect(self.h/'corpus.sqlite3')) as db,db:
            db.execute('CREATE TABLE docs(path TEXT,sha TEXT,record_id TEXT,record_signature TEXT,reason TEXT,source_key TEXT)')
            with closing(sqlite3.connect(self.s/'memory.sqlite3')) as mem,mem:
                mem.execute('CREATE TABLE records(id TEXT,payload TEXT)')
                for ident,r in self.refs.items():
                    rec=q.enc(dict(source=r['path']))
                    db.execute("INSERT INTO docs VALUES(?,?,?,?,'','')",(r['path'],r['source_hash'],ident,q.digest(rec)))
                    mem.execute('INSERT INTO records VALUES(?,?)',(ident,rec))
        new=self.dir/'added.md'
        new.write_text('Önceki fener kontrolü iptal edildi.',encoding='utf8')
        self.assertEqual(self.publish()['published_indexes'],[])
        new.write_text('Seyahat takvimi',encoding='utf8')
        self.assertEqual(self.publish()['published_indexes'],[0])
        with closing(sqlite3.connect(self.s/'memory.sqlite3')) as mem,mem:
            mem.execute("""UPDATE records SET payload='{"visibility":"private"}'""")
        self.assertFalse(self.call())

    def test_silence_and_edit(self):
        self.answer('reddet')
        self.card.update(kind='finding',important=False)
        ident=self.publish()['ids'][0]
        self.assertFalse(self.call())
        with self.assertRaises(ValueError):
            q.respond(self.c,self.v,self.h,'answer',ident,'duzenle')
        with self.c:
            result=q.respond(self.c,self.v,self.h,'answer',ident,'duzenle','Yalnız ilk deneme')
        self.assertEqual(result['state'],'edited')

if __name__=='__main__':unittest.main()
