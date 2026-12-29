"""Wholly synthetic. Does not consume a live offer."""
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import unittest,sqlite3,tempfile,json,time,os
import queue_store as q
from unittest.mock import Mock, patch
import chat
import semantic_review
import delivery
import ruya_settings as cfg
from contextlib import ExitStack
from delivery import take, _ruya3_conflict as conflict

class DeliveryFixture(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.v,self.s,self.h=(root/x for x in ('vault','state','home'))
        for p in (self.v,self.s,self.h):p.mkdir()
        # A vault V3 knows, and the live grants of the person who owns it.
        self.enterContext(patch.object(delivery,'_ENGINE',os.environ['BEYIN_ENGINE_ROOT']))
        self.enterContext(patch.object(cfg,'path',side_effect=dict(vault=self.v,state=self.s,trial=self.h).__getitem__))
        self.enterContext(patch.object(cfg,'allowed',return_value=True))
        with closing(sqlite3.connect(self.s/'memory.sqlite3')) as mem,mem:
            mem.execute('CREATE TABLE records(id TEXT PRIMARY KEY,payload TEXT)')
        self.c = c = self.enterContext(closing(sqlite3.connect(self.h / "trial.db")))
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
    def sync(self,**fields):
        with closing(sqlite3.connect(self.s/'memory.sqlite3')) as mem,mem:
            for path in self.v.rglob('*.md'):
                rel=path.relative_to(self.v).as_posix()
                mem.execute('INSERT OR REPLACE INTO records VALUES(?,?)',(rel,json.dumps(dict(source=rel,**fields))))
    def publish(self):
        self.sync()
        with self.c:return q.publish(self.c,self.v,self.h,'r',[self.card],self.refs)
    def call(self, client="codex", room=1200, **options):
        return take(self.v, self.s, self.h, client, room, **options)
    def answer(self,*args,**kwargs):
        with self.c:return q.respond(self.c,self.v,self.h,'answer',self.k[:8],*args,**kwargs)
    def inspect(self,key=None):
        from delivery import _ruya3_guard
        key=key or self.k
        item,snap=self.c.execute("SELECT body,snapshot FROM cards WHERE id=?",(key,)).fetchone()
        return _ruya3_guard(self.c,self.v,self.s).inspect(key,json.loads(item),snap)
    def review(self,reason,key=None,group=''):
        with self.c:q.record_review(self.c,self.v,self.h,key or self.k,self.inspect(key)['token'],reason,group)
    def page(self):
        with self.c:q.display(self.c,self.v,self.h)
        return (self.h/'INCELEME.md').read_text('utf8')
    def second_week(self):
        start = time.time() - 8 * 86400
        self.put("start", start)
        self.put("end", start + 7 * 86400)
        self.put("interval_hours", 48)

class ReviewTime(DeliveryFixture):
    def test_review_header_and_hold_deadline_use_the_trial_offset(self):
        import trial
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 5, 1, 17, 30, tzinfo=timezone.utc).timestamp()
        self.put("start", now - 60)
        self.put("end", now - 60 + trial.WEEK)
        with patch.object(time, "time", return_value=now), patch.object(time, "localtime", time.gmtime):
            with patch.object(trial, "TR", timezone(timedelta(hours=5, minutes=30))):
                self.answer("beklet", hours=2)
                page = self.page()
                self.assertIn("2026-05-01 23.00", page)
                self.assertIn("Beklemede · 02.05 01.00", page)

class Chat(DeliveryFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ))
        for name in ("BEYIN_V3_SKIP", "BEYIN_V3_INTERNAL"):
            os.environ.pop(name, None)
    def chat(self, client="claude", *, grants=("chat", "research"), file=None, **event):
        payload = dict(hook_event_name="SessionStart", cwd=str(self.v)) | event
        installed = file or self.v / ".agents/skills/ruya/research/chat.py"
        with patch.object(chat, "__file__", str(installed)), patch.object(cfg, "allowed", side_effect=grants.__contains__):
            return chat.context(payload, client)
    def test_chat_checks_client_scope_and_consent_before_offering(self):
        self.assertFalse(self.chat("codex", grants=()))
        self.assertFalse(self.chat("codex", cwd=str(self.s)))
        self.assertFalse(self.chat("codex", hook_event_name="Stop"))
        self.assertTrue(self.chat("codex"))
        self.assertFalse(self.chat("codex"))
    def test_chat_honors_the_memory_opt_outs_without_spending_the_offer(self):
        self.assertFalse(self.chat(no_memory=True))
        for name in ("BEYIN_V3_SKIP", "BEYIN_V3_INTERNAL"):
            with patch.dict(os.environ, {name: "1"}):
                self.assertFalse(self.chat())
        self.assertEqual(self.c.execute("SELECT count(*) FROM delivery_log WHERE kind='offered'").fetchone(), (0,))
        self.assertTrue(self.chat())
    def test_chat_needs_both_grants_and_the_installed_copy(self):
        self.assertFalse(self.chat(grants=("chat",)))
        self.assertFalse(self.chat(grants=("research",)))
        self.assertFalse(self.chat(file=self.s / "research/chat.py"))
        self.assertTrue(self.chat())
    def test_chat_ends_with_the_continuous_grant_after_the_first_week(self):
        self.second_week()
        self.put("continuous", True)
        self.assertFalse(self.chat())
        self.assertEqual(self.c.execute("SELECT state FROM cards").fetchone()[0], "ready")
        self.assertTrue(self.chat(grants=("chat", "research", "continuous")))

class Delivery(DeliveryFixture):
    def test_only_a_chosen_48_hour_window_outlives_the_first_week(self):
        self.second_week()
        for chosen,hours in ((None,48),(False,48),(1,48),(True,12),(True,None)):
            with self.subTest(chosen=chosen,hours=hours):
                self.put("continuous",chosen)
                self.put("interval_hours",hours)
                self.assertFalse(self.call())
                with self.assertRaisesRegex(ValueError,"inactive"):self.answer("beklet",hours=3)
    def test_a_card_from_a_folder_excluded_in_v3_is_not_offered(self):
        import sys
        file=self.s/"index.json"
        with patch.object(sys,"path",[os.environ["BEYIN_ENGINE_ROOT"],*sys.path]):
            for content,held in (('{"excluded_dirs":["fener"]}',False),('{"excluded_dirs":["Arşiv","knowledge2"]}',False)):
                file.write_text(content,encoding="utf8")
                self.assertEqual(self.inspect()["reason"]=="source",held)
            other=self.v/"Depo"
            self.dir.rename(other)
            for ref in self.refs.values():ref["path"]=ref["path"].replace("knowledge/","Depo/")
            key=self.publish()["ids"][0]
            self.assertEqual(self.inspect(key)["reason"],"fresh")
            file.write_text('{"excluded_dirs":["depo"]}',encoding="utf8")
            self.assertEqual(self.inspect(key)["reason"],"source")
            self.assertFalse(self.call())
            file.unlink()
            (self.s/"index-root.json").write_text('{"root_excluded_dirs":["Depo"]}',encoding="utf8")
            self.assertEqual(self.inspect(key)["reason"],"source")
            with patch.dict(sys.modules,{"beyin_v3_index":None}):
                self.assertEqual(self.inspect(key)["reason"],"source")
    def note(self,rel,text,**fields):
        path=self.v/rel
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text,encoding='utf8')
        with closing(sqlite3.connect(self.s/'memory.sqlite3')) as mem,mem:
            mem.execute('INSERT OR REPLACE INTO records VALUES(?,?)',(rel,json.dumps(dict(source=rel,**fields))))
        return path
    def rest(self):
        """The next session may be offered the same card again."""
        with self.c:
            self.c.execute("DELETE FROM delivery_log")
            self.c.execute("UPDATE cards SET state='ready',shown=NULL")
    def test_a_card_is_held_when_the_origin_of_its_note_becomes_private(self):
        origin=self.note('300-Projects/Depo/Plan.md','Kule envanteri.')
        path=self.note('knowledge/s.md','---\nsources: [300-Projects/Depo/Plan.md]\n---\nDeniz feneri denemesi iyi sonuç verdi.')
        self.refs['s'].update(start=4,end=4,source_hash=q.digest(path.read_bytes()))
        self.card.update(target='Mercek bakımı')
        self.k=self.publish()['ids'][0]
        self.assertEqual(self.inspect()['reason'],'fresh')
        self.assertIn('Mercek',self.call())
        self.assertIn('Mercek',self.page())
        ways=dict(folder=lambda:(self.s/'index.json').write_text('{"excluded_dirs":["Depo"]}',encoding='utf8'),
                  mark=lambda:origin.write_text('---\nvisibility: private\n---\nKule envanteri.',encoding='utf8'),
                  gone=origin.unlink)
        for name,change in ways.items():
            with self.subTest(origin=name):
                self.rest()
                change()
                self.assertEqual(self.inspect()['reason'],'source')
                self.assertNotIn('Mercek',self.call(room=1500, notify_review=True))
                self.assertNotIn('Mercek',self.page())
                with self.assertRaisesRegex(ValueError,'stale'):self.answer('uygula')
                (self.s/'index.json').unlink(missing_ok=True)
                self.note('300-Projects/Depo/Plan.md','Kule envanteri.')
        self.rest()
        self.assertIn('Mercek',self.call())
    def test_a_card_is_held_when_its_words_turn_out_to_be_private(self):
        self.note('knowledge/ozel.md','---\ntag: gizli\n---\nBambaşka bir konu hakkında kayıt.')
        self.assertIn('Fener',self.call())
        for text in ('Deniz feneri denemesi iyi sonuç verdi.','Karar: önce test et, iki defa çalıştı mı bak. '):
            with self.subTest(text=text):
                self.rest()
                self.card.update(target='Fener ve mercek kontrolü',reason='İki defa çalıştı',action='Önce test et, iki defa çalıştı mı bak')
                if text.startswith('Karar'):self.k=self.publish()['ids'][0]
                self.note('knowledge/ozel.md','---\ntag: gizli\n---\n'+text)
                self.assertEqual(self.inspect()['reason'],'source')
                self.assertNotIn('iki defa çalıştı mı bak',self.page())
                self.note('knowledge/ozel.md','---\ntag: gizli\n---\nBambaşka bir konu hakkında kayıt.')
                self.assertEqual(self.inspect()['reason'],'fresh')
        self.note('850-Companion/Core.md','- Fener ve mercek kontrolü')
        self.assertEqual(self.inspect()['reason'],'source')
        self.note('850-Companion/Core.md','- Kule bekçisi')
        self.assertEqual(self.inspect()['reason'],'fresh')
        (self.h/'remote-identities.json').write_text('{"hard":["mercek"],"aliases":[]}',encoding='utf8')
        self.assertEqual(self.inspect()['reason'],'source')
    def test_a_card_about_a_project_outlives_a_private_note_that_names_it(self):
        name='Fener ve mercek kontrolü'
        self.note(f'300-Projects/{name}/Plan.md','Kule envanteri.')
        self.card.update(action=name+' için önce test et')
        self.k=self.publish()['ids'][0]
        def named(head):self.note('daily/2026-12-10.md',f'---\n{head}\n---\n## {name}\n\nHava güzeldi.')
        # A newer note about the project is compared with the card, whoever may read that note.
        named('kind: note')
        expected=self.inspect()['reason']
        self.assertEqual(expected,'overlap')
        for head in (f'visibility: private\nproject: {name}',f'Son Tarih: 3 Ocak\nproject: {name}'):
            with self.subTest(head=head):
                named(head)
                self.assertEqual(self.inspect()['reason'],expected)
                self.assertIn('Fener kontrolü',self.page())
    def test_a_line_that_was_withheld_from_the_start_does_not_hold_the_card(self):
        self.note('knowledge/ozel.md','---\ntag: gizli\n---\nKule bekçisi pazartesi taşınıyor.\n\nYedek mercek dolapta duruyor.')
        path=self.note('knowledge/s.md','Kule bekçisi pazartesi taşınıyor.\n\nDeniz feneri denemesi iyi sonuç verdi.\nYedek mercek kırıldı.')
        self.refs['s'].update(end=4,text='\n\nDeniz feneri denemesi iyi sonuç verdi.\nYedek mercek kırıldı.',
                              source_hash=q.digest(path.read_bytes()),doc_id='d')
        self.card.update(target='Mercek bakımı')
        self.k=self.publish()['ids'][0]
        row=json.loads(self.c.execute('SELECT body FROM cards WHERE id=?',(self.k,)).fetchone()[0])
        self.assertEqual([ref['sent'] for ref in row['refs'] if ref['path'].endswith('/s.md')],[[1,2]])
        self.assertEqual(self.inspect()['reason'],'fresh')
        self.note('knowledge/ozel.md','---\ntag: gizli\n---\nKule bekçisi pazartesi taşınıyor.\n\nYedek mercek kırıldı. Yedek mercek kırıldı.')
        self.assertEqual(self.inspect()['reason'],'source')
    def test_a_direct_caller_needs_the_live_grants_of_this_vault(self):
        self.second_week()
        self.put("continuous", True)
        def rows():return self.c.execute("SELECT count(*) FROM delivery_log WHERE kind='offered'").fetchone()[0]
        for grants in (("chat","research"),("research","continuous"),("chat","continuous"),()):
            with self.subTest(grants=grants),patch.object(cfg,"allowed",side_effect=grants.__contains__):
                self.assertEqual((self.call(room=1500),rows()),("",0))
        for key in ("vault","state","trial"):
            other=dict(vault=self.v,state=self.s,trial=self.h)|{key:self.h/"other"}
            with self.subTest(settings_for_another=key),patch.object(cfg,"path",side_effect=other.__getitem__):
                self.assertEqual((self.call(room=1500),rows()),("",0))
        self.assertTrue(self.call(room=1500))
        self.assertEqual(rows(),1)
    def test_the_comparison_worker_reads_no_private_line(self):
        model = Mock()
        model.encode.return_value = [[1., 0.], [0., 1.]]
        line='Fener kontrolü faturaları artık ayrı tutuluyor.'
        self.note('knowledge/defter.md',line)
        def compared():
            before=model.encode.call_count
            semantic_review.review_open(self.c,self.v,self.s,self.h,model,lambda:True)
            return model.encode.call_count-before
        self.note('knowledge/ozel.md','---\nvisibility: private\n---\nBaşka bir satır.\n\n'+line)
        self.assertEqual(compared(),0)
        (self.dir/'ozel.md').unlink()
        self.note('knowledge/defter.md','---\nsources: [Yok.md]\n---\n'+line)
        self.assertEqual(compared(),0)
        self.note('knowledge/defter.md',line)
        self.assertEqual(compared(),1)
    def test_grants_are_asked_again_right_before_an_offer_is_recorded(self):
        def rows():return self.c.execute("SELECT count(*) FROM delivery_log WHERE kind IN ('offered','review_notice')").fetchone()[0]
        def grants(answer):
            def ask(*keys,stops=()):
                asked.append((keys,stops,self.checked))
                return answer and live(*keys,stops=stops)
            return patch.object(cfg,"permitted",side_effect=ask)
        asked,live=[],cfg.permitted
        real=delivery._ruya3_guard
        def guard(*a):
            self.checked=True
            return real(*a)
        def withdrawn(*a):
            allowed.side_effect=lambda key:key!=gone
            return real(*a)
        for gone in ("chat","research"):
            with self.subTest(gone=gone),patch.object(cfg,"allowed",return_value=True) as allowed, \
                 patch.object(delivery,"_ruya3_guard",side_effect=withdrawn):
                self.assertFalse(self.call(room=1500))
                self.assertEqual(rows(),0)
        with patch.object(delivery,"_ruya3_guard",side_effect=guard),grants(True):
            self.checked=False
            self.assertTrue(self.call(room=1500))
            self.assertEqual((rows(),asked[-1]),(1,(("chat","research"),(self.h,),True)))
        self.rest()
        def stopped(*a):
            (self.h/'DUR').touch()
            return real(*a)
        with patch.object(delivery,"_ruya3_guard",side_effect=stopped):
            self.assertFalse(self.call(room=1500))
        self.assertEqual(rows(),0)
        (self.h/'DUR').unlink()
        with self.c:self.c.execute("UPDATE cards SET state='stale'")
        for answer in (False,True):
            with grants(answer):
                self.assertEqual(bool(self.call(room=1500, notify_review=True)),answer)
            self.assertEqual(rows(),int(answer))
    def test_continuous_delivery_after_the_first_week(self):
        self.second_week()
        self.assertFalse(self.call())
        self.put("continuous",True)
        self.assertTrue(self.call())
        self.answer("beklet",hours=3)
    def test_sharing_interval_belongs_to_the_window(self):
        # Trials started before 0.5.7 store no interval and keep one offer a day.
        for hours,ago,due in ((None,23,False),(None,25,True),(48,30,False),(48,49,True)):
            with self.subTest(hours=hours,ago=ago):
                with self.c:
                    self.c.execute("DELETE FROM delivery_log WHERE kind='offered'")
                    self.c.execute("UPDATE cards SET state='ready',shown=NULL")
                    self.c.execute("DELETE FROM meta WHERE k='interval_hours'")
                    self.c.execute("INSERT INTO delivery_log VALUES(?,'offered','{}')",(time.time()-ago*3600,))
                if hours:self.put('interval_hours',hours)
                self.assertEqual(bool(self.call()),due)
    def test_review_notice_interval_and_reviewed_cards(self):
        (self.dir/'ledger.md').write_text('Fener kontrolü için biletler artık ayrı sayılıyor.',encoding='utf8')
        def notice(hours,ago):
            with self.c:
                self.c.execute("DELETE FROM delivery_log WHERE kind='review_notice'")
                self.c.execute("DELETE FROM meta WHERE k='interval_hours'")
                self.c.execute("INSERT INTO delivery_log VALUES(?,'review_notice','{\"ids\":[]}')",(time.time()-ago*3600,))
            if hours:self.put('interval_hours',hours)
            return self.call(room=1500, notify_review=True)
        self.assertFalse(notice(48,30))
        self.assertIn('1 yanıtsız kart',notice(None,30))
        self.assertIn('1 yanıtsız kart',notice(48,49))
        # Once routed to the review section, a card stops asking for a source check.
        self.review('unrelated')
        self.assertFalse(notice(48,49))
        with self.c:self.c.execute("UPDATE cards SET state='small'")
        greet=lambda:self.call(room=1500, greeting=True)
        self.assertFalse(greet())
        with self.c:self.c.execute("DELETE FROM delivery_log WHERE kind='review_only'")
        self.assertIn('1 yanıtsız kart',greet())
    def test_checked_card_survives_the_cutoff_for_starting_another_check(self):
        self.card.update(target='Yeni deneme', target_id='s', kind='link', important=True)
        other=self.publish()['ids'][0]
        real=delivery._ruya3_guard
        elapsed=0
        def guard(*args):
            check=real(*args)
            def timed(*a):
                nonlocal elapsed
                result=check(*a)
                elapsed=2.6
                return result
            return timed
        with patch.object(delivery,'_ruya3_guard',guard), patch.object(time,'monotonic',lambda:elapsed):
            self.assertIn(self.k[:8],self.call())
        self.assertEqual(self.c.execute("SELECT state,shown FROM cards WHERE id=?",(other,)).fetchone(),('ready',None))
        self.assertFalse(self.call())
    def test_prior_review_does_not_hide_a_new_source_failure(self):
        self.review('recorded')
        self.assertFalse(self.call(room=1500, notify_review=True))
        (self.dir/'s.md').write_text('Başka bir not.',encoding='utf8')
        self.assertEqual(self.inspect()['reason'],'source')
        self.assertIn('Kaynak kontrolü gereken',self.page())
        msg=self.call(room=1500, notify_review=True)
        self.assertIn('1 yanıtsız',msg)
        self.assertNotIn(self.card['target'],msg)
        self.assertEqual(self.c.execute('SELECT state,shown FROM cards').fetchone(),('ready',None))
        self.assertFalse(self.call(room=1500, notify_review=True))
    def test_new_offer_waits_two_days(self):
        self.put('interval_hours',48)
        self.put('previous_offer',time.time()-47*3600)
        self.assertFalse(self.call())
        self.put('previous_offer',time.time()-48*3600-1)
        self.assertTrue(self.call())
    def test_new_receipt_path_is_context_not_a_decision(self):
        import hashlib
        header = dict(kind="receipt", event_id="sample", refs=["notes/fener-kararlari.md"])
        path = "receipts/" + hashlib.sha256(b"sample").hexdigest() + ".md"
        text = "---\n" + json.dumps(header, indent=2) + "\n---\n"
        item = dict(names=["fener-kararlari"], terms=["fener"], target="Fener kontrolü")
        def conflict(name, body, header=text):
            changes = delivery._ruya3_changed(self.c, "new", name, header+body)
            return delivery._ruya3_conflict(item, name, changes, False)
        self.assertFalse(conflict(path, "Çiçek listesine bir tür eklendi."))
        self.assertTrue(conflict(path, "Not güncellendi. Önceki karar iptal edildi."))
        self.assertTrue(conflict(path, "Fener kontrolü değişti."))
        # A rule at the start of the text is not a second header: the title below it still gives the subject.
        self.assertTrue(conflict(path, "---\n\n# Fener\n\nTür eklendi.\n\nBu yöntem artık yasak.\n\n---\n",
                                 text.replace("fener-kararlari", "liste")))
        self.assertTrue(conflict("notes/yeni.md", "Çiçek listesine bir tür eklendi."))
    def test_rolling_receipt_index_does_not_replay_the_surviving_first_entry(self):
        path = "knowledge/v3/outcomes.md"
        top = '---\n{\n  "generated": true,\n  "kind": "receipt-index"\n}\n---\n'
        title = "# Outcome source index\n\n"
        intro = "This index links semantic receipts. It is not an automatic knowledge compiler.\n\n"
        guide = "Only the 2 newest receipts are listed. Older receipts remain in `receipts/`.\n\n"
        header = top + title + intro + guide
        full = header[:-3] + "; `python3 beyin.py recap --since YYYY-MM-DD --until YYYY-MM-DD` lists them by date.\n\n"
        first = "- 2026-02-01: İlk teslim.\n  Source: [[receipts/first]]\n"
        prior = "- 2026-02-02: Fener kontrolü kaldırıldı.\n  Source: [[receipts/old]]\n"
        new = "- 2026-02-03: Çizim tamamlandı.\n  Source: [[receipts/new]]\n"
        def changes(before, after, name=path):
            hashes = delivery._ruya3_digests(delivery._ruya3_parts(before), "snap")
            self.c.execute("INSERT OR REPLACE INTO delivery_lines VALUES (?,?,?)", ("snap", name, b"".join(hashes)))
            return [line for _, line, _ in delivery._ruya3_changed(self.c, "snap", name, after)]
        for prefix in (header, full):
            old, rolled = prefix + first + prior, prefix + prior + new
            self.assertEqual(changes(old, rolled), [line.strip() for line in new.splitlines()])
            self.assertIn(prior.splitlines()[0], changes(old, rolled, "notes.md"))
            self.assertIn(prior.splitlines()[0], changes(old, rolled.replace('"generated": true','"generated": false')))
            self.assertIn(prior.splitlines()[0], changes(prefix + first + new, rolled))
            self.assertIn(prior.splitlines()[0], changes(old, prefix + prior))
        undated = "- Fener kontrolü kaldırıldı.\n  Source: [[receipts/old]]\n"
        unsourced = "- 2026-02-02: Fener kontrolü kaldırıldı.\n"
        for header, survivor in (
                (top.replace('"generated": true', '"generated": false') + title + intro + guide, prior),
                (top + "# Müşteri arşivi\n\n" + intro + guide, prior),
                (top + title + "Şifre notları burada.\n\n" + guide, prior),
                (top + title + intro + "Arşiv elle tutulur.\n\n", prior),
                (top + title + intro + guide + "Ek satır.\n\n", prior), (top + title + intro + guide, undated),
                (top + title + intro + guide, unsourced)):
            changed = changes(header + first + survivor, header + survivor + new)
            self.assertIn(survivor.splitlines()[0], changed, header)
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
        notice = self.call(room=1500, notify_review=True)
        self.assertIn('1 yanıtsız', notice)
        self.assertNotIn(self.card['target'], notice)
        self.assertFalse(self.call(room=1500, notify_review=True))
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
            result=q.respond(self.c,self.v,self.h,'close',self.k,'kosullu','Gerekirse', aliases=['fener ışık ölçüm'])
        self.assertFalse(result['source_modified'])
        self.assertEqual(result['state'],'closed')
        with self.assertRaises(ValueError):
            self.answer('uygula')
        with self.assertRaises(ValueError):
            self.outcome('uygulandi')
        self.assertFalse(self.call(room=1500, notify_review=True))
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
            return self.call(greeting=True,room=room)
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
    def test_a_quote_with_blank_edges_survives_an_unrelated_edit(self):
        from freshness import anchor
        path=self.dir/'s.md'
        text='  \n'+self.refs['s']['text']+'\n\t\n'
        path.write_bytes(text.encode('utf8'))
        self.refs['s'].update(text=text,start=1,end=3,source_hash=q.digest(path.read_bytes()))
        self.card.update(target='Deniz ışıkları')
        key=self.publish()['ids'][0]
        path.write_bytes((text+'## Kitaplar\nÖdünç listesi.').encode('utf8'))
        self.daily()
        self.assertEqual(self.inspect(key)['reason'],'fresh')
        path.write_bytes(text.replace('iyi','kötü').encode('utf8'))
        self.daily()
        self.assertEqual(self.inspect(key)['reason'],'source')
        self.assertIsNone(anchor([' ',''],1,2))
        self.assertIsNone(anchor(['# A','','not','','# A','','not',''],2,4))
    def unreadable(self):
        """One note as Windows PowerShell 5.1 or an old Turkish editor leaves it."""
        text='Alışveriş listesi, süt ve şeker\r\n'
        return {name:text.encode(name) for name in ('utf-16','cp1254')}
    def test_an_undecodable_note_does_not_stop_publication(self):
        for name,raw in self.unreadable().items():
            with self.subTest(encoding=name):
                (self.v/'liste.txt').write_bytes(raw)
                self.card.update(target='Mercek bakımı '+name.replace('-',' '))
                self.k=self.publish()['ids'][0]
                self.assertEqual(self.inspect()['reason'],'fresh')
                self.rest()
                self.assertIn('Mercek',self.call())
                self.assertIn('Mercek',self.page())
    def test_an_undecodable_note_added_later_does_not_hold_the_offer(self):
        for name,raw in self.unreadable().items():
            with self.subTest(encoding=name):
                self.rest()
                (self.v/'liste.txt').write_bytes(raw)
                self.assertEqual(self.inspect()['reason'],'fresh')
                self.assertIn('Fener',self.call())
                self.assertIn('Fener',self.page())
        # What can still be read of it is compared as before.
        refusal='Fener kontrolü iptal edildi, şimdilik.'
        for raw in (refusal.encode('cp1254'),refusal.encode('utf-16'),b'\xfe\xff'+refusal.encode('utf-16-be')):
            with self.subTest(refusal=raw[:2]):
                self.rest()
                (self.v/'liste.txt').write_bytes(raw)
                self.assertNotEqual(self.inspect()['reason'],'fresh')
                self.assertFalse(self.call())
        # Without a byte order mark its words cannot be seen, so the card stays closed.
        self.rest()
        (self.v/'liste.txt').write_bytes(refusal.encode('utf-16-le'))
        self.assertFalse(self.call())
    def test_turkish_letters_of_a_windows_1254_refusal_are_still_read(self):
        # In UTF-8 each of these holds the card. A replacement character would hide the refusal or the topic.
        cases=[('Fener kontrolü','Fener işinden vazgeçildi.'),('Fener kontrolü','Fener denemesi bırakıldı.'),
               ('Yağış ölçümü','Yağış ölçümü iptal edildi.'),('Yağış ölçümü','Yağış ölçümü yasak.')]
        for target,refusal in cases:
            self.card.update(target=target)
            ids=self.publish()['ids']
            if ids:self.k=ids[0]
            # The last one is a UTF-8 note with one broken byte.
            for raw in (refusal.encode('utf8'),refusal.encode('cp1254'),refusal.encode('utf8')+b' \xe7'):
                with self.subTest(refusal=refusal,raw=raw):
                    self.rest()
                    (self.v/'liste.txt').write_bytes(raw)
                    self.assertIn(self.inspect()['reason'],('refusal','overlap'))
                    self.assertNotIn(target,self.call())
            (self.v/'liste.txt').unlink()
    def test_a_sentence_of_an_undecodable_private_note_stays_private(self):
        sentence = "Şirketin yıllık bütçesi çok düşük kalacak"
        self.card.update(target="Yağış ölçümü", reason=sentence)
        prefix = "---\ntags: [gizli]\n---\n\n"
        note = prefix + sentence + "\n"
        cases = {name: note.encode(name) for name in ("utf8", "cp1254", "utf-16")}
        cases["stray byte"] = prefix.encode() + b"\xff" + sentence.encode() + b"\n"
        for name, content in cases.items():
            with self.subTest(encoding=name):
                (self.v / "Ozel.md").write_bytes(content)
                self.assertEqual(self.publish()["published"], 0)
                self.assertNotIn(sentence, self.page())
        (self.v / "Ozel.md").unlink()
        self.assertEqual(self.publish()["published"], 1)
    def test_daily_refresh_passes_an_undecodable_note(self):
        for name,raw in self.unreadable().items():
            with self.subTest(encoding=name):
                path=self.dir/'s.md'
                path.write_text('\n'+path.read_text('utf8'),encoding='utf8')
                (self.v/'liste.txt').write_bytes(raw)
                self.assertEqual(self.daily()['review'],dict(refreshed=1,blocked=0))
                self.assertEqual(self.inspect()['reason'],'fresh')
    def test_an_undecodable_source_or_rule_still_holds_the_card(self):
        source=self.dir/'s.md'
        kept=source.read_bytes()
        for name in ('utf-16','cp1254'):
            with self.subTest(source=name):
                source.write_bytes(self.refs['s']['text'].replace('iyi','ışıklı').encode(name))
                self.assertEqual(self.daily()['review'],dict(refreshed=0,blocked=1))
                self.assertEqual(self.inspect()['reason'],'source')
                self.assertFalse(self.call())
                self.assertNotIn('Fener',self.page())
                with self.assertRaises(ValueError):self.answer('uygula')
                refs=dict(self.refs,s=dict(self.refs['s'],source_hash=q.digest(source.read_bytes())))
                with self.c:result=q.publish(self.c,self.v,self.h,'r',[dict(self.card,target='Mercek bakımı')],refs)
                self.assertEqual(result['published'],0)
                source.write_bytes(kept)
        for rel in ('knowledge/Kurallar.md','Kurallar.md','notes/RULES.md'):
            for raw in self.unreadable().values():
                with self.subTest(rule=rel,raw=raw[:2]):
                    self.rest()
                    rule=self.v/rel
                    rule.parent.mkdir(exist_ok=True)
                    rule.write_bytes(raw)
                    self.assertFalse(self.call())
                    self.assertNotIn('Fener',self.page())
                    with self.assertRaises(ValueError):self.answer('uygula')
                    # An unread rule may not become the baseline of a new card either.
                    with self.assertRaises(ValueError):self.publish()
                    with self.assertRaises(ValueError):self.daily()
                    rule.unlink()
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
        with self.c:q.respond(self.c,self.v,self.h,'close',key,'reddet','Gereksiz', aliases=['ana pano kilit'])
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
        file=self.dir/'ledger.md'
        file.write_text('Fener kontrolü için biletler artık ayrı sayılıyor. Kıyı turu iptal.',encoding='utf8')
        result=self.inspect()
        self.assertEqual(result['reason'],'overlap')
        with self.c:q.record_review(self.c,self.v,self.h,self.k,result['token'],'unrelated')
        self.assertEqual(self.inspect()['reason'],'unrelated')
        self.assertFalse(self.call())
        with self.assertRaisesRegex(ValueError,'stale'):self.answer('uygula')
        file.write_text('Fener kontrolü için fişler artık ayrı sayılıyor.',encoding='utf8')
        self.assertEqual(self.inspect()['reason'],'overlap')
        with self.assertRaises(ValueError),self.c:
            q.record_review(self.c,self.v,self.h,self.k,result['token'],'unrelated')
        file.write_text('Fener kontrolü reddedildi.',encoding='utf8')
        self.assertEqual(self.inspect()['reason'],'refusal')
        file.write_text('Fener kontrolü için fişler artık ayrı sayılıyor.',encoding='utf8')
        (self.v/'.beyin-preferences.json').write_text('{}')
        self.assertEqual(self.inspect()['reason'],'source')
        (self.v/'.beyin-preferences.json').unlink()
        (self.dir/'s.md').write_text('Other text.')
        self.assertEqual(self.inspect()['reason'],'source')
    def test_blocked_card_text_stays_out_of_the_page(self):
        path=self.dir/'ledger.md'
        for text,reason,shown in (('Fener kontrolü için biletler artık ayrı sayılıyor.','overlap',True),
                                  ('Fener kontrolü reddedildi.','refusal',False),
                                  ('\n'.join(f'Fener kontrolü {i}. bilet artık ayrı.' for i in range(13)),'overflow',False)):
            with self.subTest(reason=reason):
                path.write_text(text,encoding='utf8')
                self.assertEqual(self.inspect()['reason'],reason)
                page=self.page()
                self.assertIn(self.k,page)
                self.assertEqual('Fener' in page,shown)
                self.assertNotIn('İki defa çalıştı',page)
                self.assertFalse(self.call())
    def test_refusal_under_an_existing_heading_and_new_project_rules(self):
        path=self.dir/'kararlar.md'
        path.write_text('# Fener kontrolü reddedildi\n',encoding='utf8')
        self.card.update(action='Mercekleri sil')
        key=self.publish()['ids'][0]
        path.write_text('# Fener kontrolü reddedildi\nKutular artık depoya taşınıyor.\n',encoding='utf8')
        self.assertEqual(self.inspect(key)['reason'],'refusal')
        (self.dir/'Kurallar.md').write_text('Yeni düzen.',encoding='utf8')
        path.write_text('# Fener kontrolü reddedildi\n',encoding='utf8')
        self.assertEqual(self.inspect(key)['reason'],'source')
    def test_review_record_needs_an_open_card_a_known_reason_and_a_real_group(self):
        self.card.update(action='Mercekleri sil')
        other=self.publish()['ids'][0]
        for reason,group in (('approve',''),('fresh',''),('duplicate',''),('duplicate',self.k),
                             ('duplicate','f'*16),('scope','f'*16)):
            with self.subTest(reason=reason,group=group),self.assertRaisesRegex(ValueError,'review (?:reason|group)'):
                self.review(reason,group=group)
        self.review('duplicate',group=other)
        self.assertIn(self.k+' · '+other,self.page())
        with self.c:self.c.execute("UPDATE cards SET state='closed' WHERE id=?",(other,))
        with self.assertRaisesRegex(ValueError,'not open'):self.review('scope',other)
    def test_changed_evidence_reopens_a_scope_review(self):
        path=self.dir/'ledger.md'
        path.write_text('Fener kontrolü için biletler artık ayrı sayılıyor.',encoding='utf8')
        self.review('scope')
        path.write_text('Biletler sayıldı.',encoding='utf8')
        self.assertEqual(self.inspect()['reason'],'changed')
        self.assertFalse(self.call())
    def test_review_is_not_a_decision_or_an_offer(self):
        self.review('recorded')
        page = self.page()
        self.assertFalse(self.call())
        self.assertFalse(self.call(room=1500, greeting=True))
        self.assertIn('Mevcut karar',page)
        self.assertEqual(self.c.execute('SELECT state,shown FROM cards').fetchone(),('ready',None))
        self.assertFalse(self.c.execute("SELECT 1 FROM delivery_log WHERE kind IN ('answer','feedback')").fetchall())
    def test_open_paraphrase_does_not_spend_second_offer(self):
        self.card.update(target='Kulübe kilidi',action='Metal kilidi kontrol et')
        self.assertTrue(self.publish()['ids'])
        self.card.update(action='Metal kilidi denetle')
        self.assertFalse(self.publish()['ids'])
        self.card.update(action='Metal kilidi kapat')
        self.assertTrue(self.publish()['ids'])
    def test_open_card_repeat_needs_the_same_objects_and_skill(self):
        self.card.update(kind='link',target='Kulübe kilidi',action='Kule çatı kapı metal kilidi kontrol et')
        self.assertTrue(self.publish()['ids'])
        # Four of five objects agree. Close wording alone does not merge two open actions.
        self.card.update(action='Kule çatı kapı metal kontrol et')
        self.assertTrue(self.publish()['ids'])
        self.card.update(kind='skill',target='Fener kontrolü',action='Önce sına')
        self.assertFalse(self.publish()['ids'])
        self.card['skill']=dict(self.card['skill'],steps=['Merceği denetle'])
        self.assertTrue(self.publish()['ids'])
    def test_comparison_bounds_keep_uncertain_text_uncertain(self):
        from semantic_review import compare
        item=dict(target='Fener',action='Bak')
        def score(*vectors,hits=1,line='Kısa satır.'):
            model=Mock()
            model.encode.return_value=[[1.,0.],*vectors]
            return compare(item,[('n.md',('',line,''))]*hits,model),model.encode.call_count
        self.assertEqual(score([.6,.8]),('distant',1))
        self.assertEqual(score([.9,.4358899]),('uncertain',1))
        self.assertEqual(score([0.,3.]),('uncertain',1))
        self.assertEqual((score(hits=9), score(line='Kısa cümle. ' * 201)), (('uncertain', 0), ('uncertain', 0)))
    def test_triage_stops_with_the_window_and_skips_fresh_cards(self):
        model = Mock()
        model.encode.return_value = [[1., 0.], [0., 1.]]
        def triage(*active):
            semantic_review.review_open(self.c,self.v,self.s,self.h,model,Mock(side_effect=active))
            return self.c.execute("SELECT COUNT(*) FROM delivery_log WHERE kind='review_only'").fetchone()[0]
        self.assertEqual(triage(True),0)
        model.encode.assert_not_called()
        for i in range(3):
            self.card.update(action=f'Mercek {i} sil')
            self.publish()
        (self.dir/'ledger.md').write_text('Fener kontrolü için biletler artık ayrı sayılıyor.',encoding='utf8')
        self.sync()
        self.assertEqual(triage(False),0)
        model.encode.assert_not_called()
        self.assertEqual((triage(True, False, False), model.encode.call_count), (0, 1))
        # Four cards overlap. One pass compares at most three.
        self.assertEqual((triage(*[True] * 9), model.encode.call_count), (3, 4))
    def test_offline_triage_and_conflict_reminder(self):
        path=self.dir/'calendar.md'
        model = Mock()
        model.encode.return_value = [[1., 0.], [0., 1.]]
        def cycle():
            semantic_review.review_open(self.c,self.v,self.s,self.h,model,lambda:True)
            return self.page()
        path.write_text('Fener kontrolü iptal edildi.',encoding='utf8')
        self.assertIn('Ret veya iptal',cycle())
        model.encode.assert_not_called()
        path.write_text('Fener kontrolü faturaları artık ayrı tutuluyor.',encoding='utf8')
        model.encode.side_effect=RuntimeError()
        self.assertIn('Anlamı doğrulanamadı',cycle())
        model.encode.side_effect=None
        calls=model.encode.call_count
        (self.s/'index.json').write_text('{"excluded_dirs":["Takvim"]}',encoding='utf8')
        (self.v/'Takvim').mkdir()
        path.rename(self.v/'Takvim/calendar.md')
        semantic_review.review_open(self.c,self.v,self.s,self.h,model,lambda:True)
        self.assertEqual(model.encode.call_count,calls)
        (self.v/'Takvim/calendar.md').rename(path)
        self.sync()
        self.assertIn('benzerliği düşük',cycle())
        self.assertNotIn('faturaları',cycle())
        path.write_text('Fener kontrolü artık kış planında yok.',encoding='utf8')
        raw, = self.c.execute("SELECT body FROM cards").fetchone()
        info = self.inspect()
        with self.c:q.record_review(self.c,self.v,self.h,self.k,info['token'],'conflict')
        self.assertIn('Hatırlatma',cycle())
        self.assertFalse(self.call())
        self.assertEqual(semantic_review.compare(json.loads(raw), info['hits'], Mock(encode=lambda *a,**k:[[1],[float('nan')]])),'uncertain')
    def test_long_local_comparison_and_expired_review(self):
        model=Mock()
        model.encode.side_effect=lambda texts,role:[[1.,0.]]+[[0.,1.] for _ in texts[1:]]
        path=self.dir/'archive.md'
        path.write_text('Günlük işlem tamamlandı. '*36+'Fener kontrolü artık ayrı izleniyor.',encoding='utf8')
        self.sync()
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
                mem.execute('DELETE FROM records')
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
    def test_turkish_dotted_and_dotless_i_note_aliases_detect_conflicts(self):
        cases = (('İstanbul.md', 'istanbul takvimi ertelendi.'), ('iletişim.md', 'İletişim kanalı ertelendi.'),
            ('Sınav-Planı.md', 'SINAV-PLANI ERTELENDİ.'),)
        for idx, (filename, update) in enumerate(cases):
            with self.subTest(filename=filename):
                self.rest()
                src = self.note(f'knowledge/{filename}', f'Kayıt numarası {idx} denemesi iyi sonuç verdi.')
                self.refs['s'] = dict(path=f'knowledge/{filename}', text=src.read_text('utf8'),
                                      start=1, end=1, source_hash=q.digest(src.read_bytes()))
                self.card.update(target=f'Mercek ayarı {idx}')
                self.k = self.publish()['ids'][0]
                daily = self.note(f'daily/2026-12-1{idx}.md', 'Bahçe sulaması tamamlandı.')
                self.assertEqual(self.inspect()['reason'], 'fresh')
                daily.write_text(update, encoding='utf8')
                self.assertEqual(self.inspect()['reason'], 'overlap')
                self.assertNotIn(f'Mercek ayarı {idx}', self.call())
                with self.assertRaisesRegex(ValueError, 'stale'):
                    self.answer('uygula')
                daily.unlink()
                src.unlink()
class Changes(unittest.TestCase):
    def test_new_or_changed_entries(self):
        original = "Fener kontrolü önceki konular arasında.\n\nBaşka bir karar.\n"
        cases = [("index.md", original + "Kitap incelemesi güncellendi.\n", True),
            ("index.md", "Fener kontrolü artık yasak.", False),
            ("index.md", "# İptal\n" + original, False),
            ("index.md", original + "Fener artık yasak.\n", False),
            ("index.md", "Fener kontrolü önceki konular arasında.\nİptal edildi.\n", False),
            ("index.md", original + "Bu da eskisini geçersiz kılmaz. Fener yasak.\n", False),
            ("index.md", original + "Okuma isteği bu testi geçersiz kılmaz. Fener açık.\n", True),
            ("index.md", original + "| Fener | iptal edildi |\n", False),
            ("new.md", "Fener bugün aydınlık.\n\nKayıt kontrolü sürüyor.", True),
            ("new.md", "## İptal edilenler\n\n```sh\n# kur\n```\n\nFener eski usulde.\n", False),
        ]
        for path, text, expected in cases:
            with self.subTest(text=text), ExitStack() as stack:
                fixture = DeliveryFixture()
                stack.callback(fixture.doCleanups)
                fixture.setUp()
                fixture.answer("reddet")
                (fixture.v / "index.md").write_text(original, encoding="utf8")
                fixture.card.update(kind="link")
                self.assertEqual(fixture.publish()["published"], 1)
                (fixture.v / path).write_text(text, encoding="utf8")
                self.assertEqual(bool(fixture.call()), expected)
    def test_a_condition_above_a_code_block_changes_the_evidence_below_it(self):
        from freshness import anchor
        lines=['---','# yorum','title: Sera','---','# Sera','','```sh','# kur','```','','Vana kapalı kalsın.']
        self.assertEqual(anchor(lines,11,11),anchor(['---','title: Sera','# baska','---',*lines[4:]],11,11))
        self.assertNotEqual(anchor(lines,11,11),anchor([*lines[:5],'Yalnız kışın geçerli.',*lines[5:]],12,12))
    def test_secondary_term_in_page_name(self):
        item=dict(names=['atlas-proje'],target='Fener kontrolü',terms=['atlas','fener','kontrol'])
        page='Atlas-rehberi.md'
        for line,expect in [('Bağımsız bir istisna gözden kaçabilir.',False),
                            ('Fener için istisna var.',True),('Atlas için istisna geçerli.',True),
                            ('Artık yasak.',True),('Bu dizindeki tüm eski kararlar iptal.',True)]:
            self.assertEqual(conflict(item,page,[('# Atlas',line,'')],True),expect)
    def test_timed_cancel_has_its_own_subject(self):
        item=dict(names=['atlas-tasarim'],target='Fener kontrolü',terms=['atlas','fener','kontrol'])
        page='Atlas-rapor.md'
        for line,expect in [('Fener çalıştı. Eski 11:30 randevusu iptal edildi.',False),
                            ('Fener çalıştı. Önceki 16.45 planı geçersiz.',False), ('Fener çalıştı. Artık yasak.',True),
                            ('Fener kontrolü için 12:30 planı iptal edildi.',True),
                            ('Saat 14.20 itibarıyla bu dizindeki tüm eski kararlar iptal.',True)]:
            self.assertEqual(conflict(item,page,[('# Atlas',line,'')],True),expect)
        item['target']='Güncel fener kontrolü'
        self.assertFalse(conflict(item,page,[('# Güncel çalışma','Önceki 16.45 planı geçersiz.','')],True))
        item['target']='Randevu takvimi'
        self.assertTrue(conflict(item,page,[('# Atlas','Önceki 16.45 planı geçersiz.','')],True))
        item['target']='Fener kontrolü'
        self.assertTrue(conflict(item,page,[('# Fener','Önceki 16.45 planı geçersiz.','')],True))
    def test_separate_log_entries_and_change_marker(self):
        entry = "0 yayın. 09.15 (Client 12abcdef) Takip sistemi eski girdileri artık yeni saymıyor."
        for name in ("Yayın takvimi","Artık dosya"):
            item=dict(names=[],target=name,terms=['yayin','takvimi'] if name.startswith('Y') else ['artik','dosya'])
            def blocked(text):return conflict(item,'log.md',[('# Test',text,'')],False)
            self.assertFalse(blocked(entry))
            self.assertTrue(blocked(name+" artık işlenmiyor."))
            self.assertTrue(blocked(name+". Artık yasak."))
            self.assertTrue(blocked(name+". 09.15 (Client 12abcdef) İptal edildi."))
