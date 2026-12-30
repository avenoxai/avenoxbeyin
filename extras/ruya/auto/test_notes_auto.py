"""Synthetic V3 send-boundary regression tests. Never open the real memory DB."""
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import hashlib
import os
import json
import sqlite3
import tempfile
import unittest

import notes_auto as n


def messages(*texts):
    return [dict(id=f"{i:064x}", session="b"*20, at="2026-12-15T12:00:00+00:00",
                 role="user", text=text) for i, text in enumerate(texts)]


class NoteBoundary(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.base/"Synthetic"
        self.state = self.base/"State"
        self.work = self.base/"secure"
        self.vault.mkdir()
        self.state.mkdir()
        self.identity = self.base/"remote-identities.json"
        self.identity.write_text(json.dumps(dict(hard=["TangoSim"],aliases=["TestFixture"])),encoding="utf8")
        engine = Path(os.environ.get("BEYIN_ENGINE_ROOT", Path.cwd()/"template"/".claude"/"scripts"))
        self.enterContext(patch.multiple(n, IDENTITIES=self.identity, EXPANDED=False,
                                         CHOSEN=False, HISTORY=None, _ENGINE=engine))
        self.enterContext(patch.object(n.weekly.ozet, "motor", return_value=None))
        self.db = self.state/"memory.sqlite3"
        with closing(sqlite3.connect(self.db)) as db,db:
            for t in ("receipts","records"):
                db.execute(f"CREATE TABLE {t}(id TEXT PRIMARY KEY,payload TEXT)")
        self.args=(self.vault,self.state,self.work)

    def add(self, name, text, /, **meta):
        file=self.vault/name
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_text(text,encoding="utf8")
        row=dict(source=name,kind="note",visibility="internal",modified="2026-12-15",
                 source_sha256=hashlib.sha256(file.read_bytes()).hexdigest())
        row.update(meta)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("INSERT OR REPLACE INTO records VALUES(?,?)",(name,json.dumps(row)))
        return file

    def collect(self, mode="weekly"):
        return n.collect(*self.args,"2026-12-16",mode)

    def test_note_permission_freshness_no_body_copy(self):
        file=self.add("300-Projects/Example/One.md","TestFixture düzeltmesi tekrarlandı.")
        self.add("300-Projects/Example/Two.md","- [ ] Açık iş olarak gözden geçir.")
        self.add("300-Projects/Example/Hidden.md","Asla çıkmamalı değer",remote_allowed=False)
        self.add("300-Projects/Example/Secret.md","TangoSim görünmemeli")
        self.add("300-Projects/Example/Other.md","[[Hidden]] görünmemeli")
        self.add("300-Projects/Example/Bad.md","yerel veri\n\nGizli olmayan içerik.",visibility="private")
        self.add("300-Projects/Example/Stale.md","İzinsiz not güncel değil",source_sha256="000")
        self.add("850-Companion/Core.md","Kişi tanımı dışlanmalı")
        self.add("daily/2026-12-20.md","Gelecek tarih görünmemeli",modified="2026-12-20")
        self.add("daily/NoDate.md","Tarihsiz veri görünmemeli",modified="")
        before=self.db.read_bytes()
        notes,links,stats=self.collect()
        self.assertEqual(len(notes),2)
        self.assertEqual(len(set(x["project"] for x in notes)),1)
        self.assertTrue(all(set(x)=={"text","id","date","project"} for x in notes))
        self.assertIn("[operator]",str(notes))
        self.assertNotIn("TestFixture",str(notes))
        self.assertNotIn("Example",str(notes))
        self.assertEqual(stats["selected_markers"],1)
        self.assertTrue(n.guard(*self.args,notes,links))
        self.assertFalse(n.guard(*self.args,[dict(notes[0],text="wrong")],links))
        self.assertEqual(before,self.db.read_bytes())
        with closing(sqlite3.connect(self.work/"ruya04.sqlite3")) as db:
            for t in ("terms","remote_terms"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {t}").fetchone()[0],0)
        file.write_text("başka içerik",encoding="utf8")
        self.assertFalse(n.guard(*self.args,notes,links))

    def test_authorization_changes(self):
        key="tasks/Tower.md"
        body="Çatı yenileme işi tamamlanacak."
        self.add(key,body)
        _, notes, links = self.sent()
        self.add(key,body,remote_allowed=False)
        self.assertFalse(n.guard(*self.args,notes,links))
        self.assertEqual(self.collect()[0],[])
        self.add(key,body)
        _, notes, links = self.sent()
        (self.vault/".beyin-remote.json").write_text('{"local_only_folders":["tasks"]}', encoding="utf8")
        self.assertFalse(n.guard(*self.args,notes,links))

    def test_dates_and_selection(self):
        self.add("300-Projects/One/Plan.md","Sera çerçevesini önce prova et.",modified="2026-12-02")
        self.add("300-Projects/Two/Plan.md","Karar bekliyor. Kutuya kopya eklenecek.",modified="2026-11-01")
        self.add("300-Projects/Two/Old.md","Karar çok eski durumda.",modified="2025-11-01")
        self.add("300-Projects/Two/No.md","Tarih hatalı.",modified="2026-02-31")
        weekly=self.collect()[0]
        self.assertEqual([r["date"] for r in weekly],["2026-11-01"])
        monthly=self.collect("monthly")[0]
        self.assertEqual(sorted(r["date"] for r in monthly),["2026-11-01","2026-12-02"])

    def test_what_was_written_after_the_sunday_run_is_in_the_next_one(self):
        self.add("daily/2026-12-20.md","Sera için damla sulamaya geçildi.",modified="2026-12-20")
        self.add("daily/2026-12-19.md","Sera için yağmurlama denendi.",modified="2026-12-19")
        for sunday,expected in (("2026-12-20",["2026-12-19"]),("2026-12-27",["2026-12-20"]),("2027-01-03",[])):
            with self.subTest(sunday):  # every note is news in exactly one report
                self.assertEqual([r["date"] for r in n.collect(*self.args,sunday,"weekly")[0]],expected)
        self.add("daily/2026-12-18.md","Sera için gübre denendi.",modified="2026-12-18",remote_allowed=False)
        self.add("daily/2026-12-17.md","Sera için gölgelik denendi.",modified="2026-12-17",visibility="private")
        both=n.collect(*self.args,"2026-12-27","weekly",days=14)[0]  # the report of the 20th failed
        self.assertEqual(sorted(r["date"] for r in both),["2026-12-19","2026-12-20"])

    def test_a_private_tag_keeps_a_chat_message_here_too(self):
        import corpus
        self.add("tasks/Tower.md","Kol uzunluğu ölçümü gerekli.")
        tags=["-".join(words) for words in corpus.LOCAL_TAGS]+["GİZLİ","özel","kişisel","sır","yayınlama","iş/hassas","gizli/iş"]
        kept=messages("Orkide geldi. #sera","Orkide satıldı. #blocked","Gizlilik kuralı yazıldı. #gizlilik")
        self.assertEqual(n.filter_messages(*self.args,messages(*(f"Orkide satılacak. #{tag}" for tag in tags))),[])
        self.assertEqual([m["text"] for m in n.filter_messages(*self.args,kept)],[m["text"] for m in kept])

    def test_a_paragraph_of_tag_lines_stays_here(self):
        for i,tag in enumerate("kişiye-özel özel-hayat gizli_not çokgizli mahremiyet terapi sera".split()):
            self.add(f"300-Projects/P{i}/Plan.md",f"#{tag} Vana kararı bekliyor.\n\n#{tag} #okuma")
            self.add(f"300-Projects/Q{i}/Plan.md",f"##{tag} Vana kararı bekliyor.")
        self.assertEqual(self.collect()[0],[])

    def test_a_line_that_starts_with_a_tag_ends_no_dated_section(self):
        self.add("850-Companion/Journal.md","## 2026-12-15\n#sera Çerçeve kararı tamamlandı.\n```sh\n# kur\n```\n"
                 "Tohum teslimi iptal edildi.",modified="")
        with patch.object(n,"EXPANDED",True):
            rows={r["text"]:r["date"] for r in self.collect()[0]}
        self.assertEqual(rows.get("Tohum teslimi iptal edildi."),"2026-12-15")

    def test_a_private_tag_in_the_text_keeps_it_here(self):
        for i,tag in enumerate("hassas kisisel KİŞİSEL personal sensitive nosave yayinlama yayınlama özel aile embargo "
                               "hassas/aile iş/hassas".split()):
            for j,text in enumerate(("#{} Vana kararı bekliyor.","Vana kararı bekliyor. #{}","#{}\nVana kararı bekliyor.",
                                     "- Vana kararı bekliyor.\n- Tohum geldi (#{})","#sera #{}\n\n## Durum\nVana kararı bekliyor.")):
                self.add(f"300-Projects/P{i}/N{j}.md",text.format(tag))
            self.add(f"850-Companion/N{i}.md",f"## 2026-12-15\n#{tag}\nVana kararı bekliyor.")
        self.add("300-Projects/One/Plan.md","Boya kararı bekliyor. #sera\n\nCam kararı bekliyor. #özel")
        for expanded in (False,True):
            with self.subTest(expanded=expanded),patch.object(n,"EXPANDED",expanded):
                self.assertEqual([r["text"] for r in self.collect()[0]],["Boya kararı bekliyor. #sera"])
        self.add("300-Projects/Two/Plan.md","- [ ] Kapı kararı bekliyor. #blocked")  # the state of a task
        self.assertTrue(any("#blocked" in r["text"] for r in self.collect()[0]))

    def test_matching_monthly_goals_stay_with_each_project(self):
        import monthly_auto
        import strategy
        goal = "Hedef teslimden önce kutuları saymak."
        for path in ("Kuzey/Plan", "Kuzey/Kopya", "Guney/Plan"):
            self.add("300-Projects/" + path + ".md", goal)
        notes, links, _ = self.collect("monthly")
        self.assertTrue(n.guard(*self.args, notes, links))

        def answer(prompt, schema):
            rows = json.loads(prompt.splitlines()[-1])
            return dict(goals=[dict(id=row["id"], note=row["id"], target=goal) for row in rows],
                        events=[], patterns=[])

        data = monthly_auto.build(notes, "2026-12-16", answer)
        report = strategy.build_report(data, as_of="2026-12-16", enabled=True)
        self.assertEqual(len({row["project"] for row in report["trajectory"]}), 2)
        self.assertEqual(len(notes), 2)  # Still only one copy in the northern project.
        self.assertEqual(len(self.collect("weekly")[0]), 1)

    def test_monthly_project_anchor(self):
        self.add("300-Projects/T1/Summary.md","Karar bekliyor, uygulama tamamlanamadı.",generated=True)
        self.add("300-Projects/T1/First.md","Karar bekliyor, teslimat tamamlanamadı.")
        self.add("300-Projects/T1/Second.md","Karar bekliyor, hazırlık tamamlanamadı.")
        self.add("tasks/One.md","İkinci kutu için değişiklik gerekiyor.")
        self.add("tasks/Two.md","İkinci kutuya fazla stok girmiş.")
        self.add("daily/2026-12-14.md","Yeniden derlenen tekrar görünmemeli.")
        self.add("knowledge/Digest.md","İki projeden ortak konu iddiası var.")
        notes, links, stats = self.collect("monthly")
        self.assertEqual(len(notes),4)
        self.assertEqual(stats["selected_projects"],1)
        self.assertEqual(len(set(m["project"] for m in notes if m["project"].startswith("r_"))),2)
        self.assertTrue(n.guard(*self.args,notes,links))

    def test_incomplete_survey_holds_chat_only_requests_too(self):
        self.add("tasks/Tower.md","Kol uzunluğu ölçümü gerekli.")
        message, = messages("Kuzey raftaki orkide satılacak.")
        self.assertTrue(n.guard(*self.args, [], {}, [message]))
        hidden = self.add("tasks/Ek.md", message["text"], remote_allowed=False)
        read = Path.read_bytes
        def guarded(path):
            if path == hidden:
                raise PermissionError()
            return read(path)
        with patch.object(Path, "read_bytes", guarded):
            self.assertFalse(n.guard(*self.args, [], {}, [message]))
            self.assertFalse(n.filter_messages(*self.args, [message]))

    def test_chat_filters(self):
        self.add("tasks/Tower.md","Kol uzunluğu ölçümü gerekli.")
        bad=["Parola: benim", "Adresim: Sokak No 2", "TangoSim başvurdu", "example@invalid.test",
             "Dosya /home/test/sample.md", "private içerik", "[[Not]] açıklama", "remote_allowed: false",
             "gönderme [nosave]", "anahtarım gizli", "00007771234567"]
        msgs = messages(*bad, "TestFixture kutuyu üç kez kontrol etti.")
        for message in msgs:
            message["extra"] = "raw path"
        keep=n.filter_messages(*self.args,msgs)
        self.assertEqual(len(keep),1)
        self.assertEqual(keep[0]["text"],"[operator] kutuyu üç kez kontrol etti.")
        self.assertNotIn("extra",keep[0])
        self.assertTrue(n.guard(*self.args,[],{},keep))
        self.assertFalse(n.guard(*self.args,[],{},msgs))
        self.identity.write_text('{"hard":["kutuyu"]}',encoding="utf8")
        self.assertFalse(n.guard(*self.args,[],{},keep))

    def test_no_self_discovery_on_refresh_or_in_chat(self):
        import corpus
        from delivery import _ruya3_inventory
        center = "🌙 860-Ruya/Rüya Merkezi.md"
        code = "ZirconquartzMerkez"
        body = code + " için toplam veri hazır."
        self.add(center, body)
        self.add("knowledge/Mirror.md", body)
        self.add("tasks/Indirect.md", code + " çekildi", sources=["[[Rüya Merkezi]]"])
        self.add("tasks/Deep.md", code + " aktarıldı\n\n[[Indirect]]")
        self.add("receipts/hash.md", code + " raporu\n\n[merkez](../🌙%20860-Ruya/Merkez.md)")
        self.add("daily/2026-12-15.md", code + " özeti\n\n[[receipts/hash.md]]")
        self.add("tasks/Neighbor.md", "Lacivertkedi üretim kararı onaylandı.")
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("INSERT INTO receipts VALUES (?,?)",
                       ("rtest",json.dumps(dict(refs=[center],summary=code))))
        index = self.work/"research.db"
        with closing(corpus.Corpus(self.vault,self.state,index,engine_root=n._ENGINE)) as c:
            # Simulate a pre-upgrade cache entry with both lexical projections.
            key = c.opaque("d_", "file:"+center)
            old = c.opaque("p_", "obsolete")
            with c.db:
                c.db.execute("INSERT INTO docs(id,locator,path) VALUES(?,?,?)",(key,"file:"+center,center))
                c.db.execute("INSERT INTO fragments VALUES(?,?,?,?,?,?,?)",(old,key,"",0,1,0,None))
                for table in ("terms","remote_terms"):
                    c.db.execute("INSERT INTO "+table+" VALUES(?,?,?)",(old,code,code))
            for _ in range(2):
                c.refresh()
                self.assertFalse(c.search(code))
                self.assertFalse(c.get_chunk(old))
                self.assertNotIn(old,c.candidate_ids())
                self.assertNotIn(code,str(list(c.chunks())))
                self.assertTrue(c.search("Lacivertkedi"))
                tools=n.ToolsRead(c,semantic_search=lambda *a,**kw:[(old,1)])
                self.assertFalse(tools.call("search",dict(query=code))["hits"])
                self.assertFalse(tools.packet([old]))
        self.assertNotIn(center,_ruya3_inventory(self.vault))
        with patch.object(n,"EXPANDED",True):
            for mode in ("weekly","monthly"):
                _, notes, _ = self.sent(mode)
                self.assertNotIn(code,str(notes))
                self.assertIn("Lacivertkedi",str(notes))
            msgs = messages(body, "Rüya Merkezi", "Sera açıldı.")
            self.assertEqual(n.filter_messages(*self.args,msgs),msgs[-1:])

    def test_astra_only_expansion_and_live_revocation(self):
        private = "Bilincmavisi gizemli renk doğrulaması."
        self.add("850-Companion/Core.md",private)
        self.add("300-Projects/Y/Copy.md","Kopya içerik\n\n"+private)
        self.add("300-Projects/Y/Quote.md","Bir gün önce: "+private+" Ek karar.")
        self.add("archive/Core-backup.md","Sakligolge ileri tarihli oyun.")
        self.add("300-Projects/Y/Derived.md","Sakligolge türevi oluşturuldu.",sources=["[[Core]]"])
        self.add("800-Mind/Reader.md","Bonsai renginde düzeltme gerekli.")
        self.add("850-Companion/Journal.md","## 2026-12-15\nSeracılık süreci tamamlandı.",modified="")
        self.add("850-Companion/Threads.md","15.12.2026 · Tohum üretim kararı bekliyor.\n"
                 "16.12.2026 · 860-Ruya merkezi onaylandı.",modified="")
        self.add("850-Companion/Last-Session.md","## 2026-12-15\nKamış teslimi iptal edildi.",modified="")
        self.add("850-Companion/Kurallar.md","Seramik sırları daima kurutulmalıdır.")
        self.add("850-Companion/Hidden.md","Sakligolge kuralı bekliyor.",remote_allowed=False)
        self.add("850-Companion/Limit.md","Sakligolge yasaklı veri.",visibility="private")
        self.add("850-Companion/Finance.md","Maaşım bu ay 45200 lira.")
        self.add("300-Projects/Pool/Plan.md","Yeni havuz projesi düzeltildi.",project="Pool")
        self.assertNotIn("Seracılık",str(self.collect()[0]))
        with patch.object(n,"EXPANDED",True):
            for mode in ("weekly","monthly"):
                notes,links,stats=self.collect(mode)
                for word in ("Seracılık","Tohum","Kamış","Seramik","Bonsai","havuz"):
                    self.assertIn(word,str(notes))
                for word in ("Sakligolge","Bilincmavisi","45200","860-Ruya"):
                    self.assertNotIn(word,str(notes))
                self.assertTrue(n.guard(*self.args,notes,links))
                self.assertEqual(stats["selected_projects"],1)
        self.assertFalse(n.guard(*self.args,notes,links))
        with patch.object(n,"EXPANDED",True):
            self.add("850-Companion/Core.md","Yeni havuz projesi düzeltildi.")
            self.assertFalse(n.guard(*self.args,notes,links))

    def test_weekly_focus_matches_dotted_capital_i_in_notes_and_messages(self):
        self.add("850-Companion/Journal.md","10.03.2026 · İncir hasadı ertelendi.",modified="")
        self.add("850-Companion/Threads.md","10.03.2026 · Kiraz hasadı tamamlandı.",modified="")
        with patch.object(n,"EXPANDED",True):
            for question,expected in (("incir hasadı ne oldu?","10.03.2026 · İncir hasadı ertelendi."),
                                      ("KİRAZ hasadı ne oldu?","10.03.2026 · Kiraz hasadı tamamlandı.")):
                with self.subTest(question=question):
                    notes,links,_=n.collect(*self.args,"2026-12-16","weekly",messages=messages(question))
                    self.assertEqual([row["text"] for row in notes],[expected])
                    self.assertTrue(n.guard(*self.args,notes,links))

    def test_focused_evidence_preserves_permission_boundaries(self):
        import corpus
        self.add("850-Companion/Journal.md","10.03.2026 · Oyunvitrini patates üretimi reddedildi.",modified="")
        self.add("850-Companion/Threads.md","10.03.2026 · Bahçesera tasarımı reddedildi.",modified="")
        self.add("300-Projects/P/Goal.md","Hedef mevsiminde fındık toplama.",project="P")
        self.add("tasks/Hidden.md","---\nremote_allowed: false\n---\nOyunvitrini saklandı.")
        self.add("tasks/HiddenCopy.md","Yanlış öneri tekrarlandı.",sources=["[[Hidden]]"])
        msgs=[dict(role="user", text="Oyunvitrini patates yeniden üretilecek."),
              dict(role="assistant", text="Bahçesera tasarımı tekrar bekliyor.")]
        with patch.object(n,"EXPANDED",True):
            notes,links,stats=n.collect(*self.args,"2026-12-16","weekly",messages=msgs)
            self.assertIn("reddedildi",str(notes))
            self.assertNotIn("Bahçesera",str(notes))
            self.assertNotIn("Yanlış",str(notes))
            self.assertNotIn("saklandı",str(notes))
            self.assertTrue(n.guard(*self.args,notes,links))
            self.assertEqual(stats["relevant_passages"],1)
            # Same scope and vault, but the daily shared index cannot use that permission.
            with closing(corpus.Corpus(self.vault,self.state,self.work/"d.db",engine_root=n._ENGINE)) as c:
                c.refresh()
                self.assertFalse(c.candidate_ids().intersection({chunk.id for chunk in c.chunks()
                                  if chunk.path.endswith(("Journal.md","Goal.md"))}))
                self.assertFalse(c.search("Oyunvitrini",remote=True))
                self.assertFalse(c.search("fındık",remote=True))
            self.add("300-Projects/P/Goal.md","Hedef mevsiminde fındık toplama.",project="P",modified="2026-12-16")
            self.assertFalse(n.guard(*self.args,notes,links))

    def test_project_context_survives_many_reference_sources(self):
        for number in range(64):
            self.add(f"900-Archive/{number}.md",f"Karar {number}: Depolama alanı değişti.")
        self.add("300-Projects/T1/Goal.md","Hedef ilk serayı tamamlamak.",modified="2026-11-01")
        self.add("300-Projects/T1/Hold.md","İlk sera hazırlığı ertelendi.")
        with patch.object(n,"EXPANDED",True):
            notes,_,stats=self.collect("monthly")
            self.assertIn("Hedef ilk serayı",str(notes))
            self.assertIn("ertelendi",str(notes))
            self.assertEqual(stats["multi_passage_projects"],1)
            self.assertEqual(stats["selected_projects"],1)
            self.assertEqual(stats["omitted_passages"],2)

    def test_fragments_survive_punctuation_but_not_privacy_filter(self):
        import corpus
        center = "🌙 860-Ruya/Bekleyen Öneriler.md"
        self.add(center, "- 0123abcd0123abcd · Zümrütçizgi\n"
                 "- Zaman · Atlas modeli için öneri · Maviçadır deneyi başarısız oldu.\n"
                 "- 2026-12-16 · puanlanan 5 · Astra tokenları 1337\n"
                 "## Özel raporları aç\n\n## Kişisel notlar")
        self.add("850-Companion/Core.md","- Profil · Bakırtaşı\n"
                 "Başlangıç metni. Sinyalsizbalık kışın yalnız dala konar. Dikkatli ol.")
        center_clones = ["Kayıt: “Zümrütçizgi”.", "Sonuç: maviçadır deneyi başarısız oldu!",
                         "**Atlas modeli için öneri**"]
        core_clones = ["Dünün kararı: Bakırtaşı.", "Sinyalsizbalık kışın yalnız dala konar"]
        for ncopy, body in enumerate(center_clones+core_clones):
            self.add(f"tasks/Copy{ncopy}.md", body)
        for number, body in enumerate(["Zümrütçizgiler - bir kokteyl", "Atlas modeli farklıydı.",
                                       "Kişisel notlar\n\nErik ağacı yetiştirildi.",
                                       "Astra tokenları 1337", "Bir kişisel notlar dosyası."]):
            self.add(f"tasks/Neighbor{number}.md", body)
        with closing(corpus.Corpus(self.vault,self.state,self.work/"d.db",engine_root=n._ENGINE)) as c:
            c.refresh()
            for _ in range(2):
                c.refresh()
                texts = "\n".join(chunk.text for chunk in c.chunks())
                self.assertFalse(any(body in texts for body in center_clones))
                self.assertEqual(len({chunk.path for chunk in c.chunks() if "Neighbor" in chunk.path}),5)
                self.assertTrue(c.search("Erik"))
                items = n.ToolsRead(c).packet(c.candidate_ids())
                self.assertFalse(any(body in str(items) for body in center_clones+core_clones))
        with patch.object(n,"EXPANDED",True):
            for mode in ("weekly","monthly"):
                _, notes, _ = self.sent(mode)
                self.assertFalse(any(body in str(notes) for body in center_clones+core_clones))
                self.assertIn("Erik",str(notes))
            msgs = messages(*center_clones, *core_clones)
            self.assertFalse(n.filter_messages(*self.args,msgs))

    def test_restricted_note_echoes_and_adjacent_citations(self):
        text = "Kızıldut toplama tarihi kesinleşti."
        self.add("tasks/Local.md",text,remote_allowed=False)
        self.add("tasks/Copy.md","Hatırla: "+text)
        self.add("tasks/Linked.md","Birinci bahçe için karar alındı.\n\nKaynak: [[Local]]")
        self.add("850-Companion/Journal.md","Birinci bahçe için karar alındı.\n\n[[Core]]")
        self.add("tasks/Allowed.md","İkinci bahçe için karar alındı.")
        self.add("850-Companion/Core.md","Yerel çalışma alışkanlığı.")
        with patch.object(n,"EXPANDED",True):
            notes,links,_=self.collect()
            self.assertEqual([row["text"] for row in notes],["İkinci bahçe için karar alındı."])
            self.assertTrue(n.guard(*self.args,notes,links))
            msg = dict(id="a"*64,session="b"*20,at="2026-12-15T12:00:00+00:00",
                       role="user",text=text)
            self.assertFalse(n.filter_messages(*self.args,[msg]))

    def test_weekly_prompt_leaves_out_tags_copies_and_excluded_folders(self):
        self.add("tasks/Etiket.md","---\ntag: sensitive\n---\nKaranfil siparişi için karar bekliyor.")
        self.add("tasks/Asil.md","---\ntags: [sensitive]\n---\nKiraz fidanı için karar bekliyor.")
        self.add("tasks/Kopya.md","Kiraz fidanı için karar bekliyor.")
        self.add("300-Projects/Depo/Plan.md","Depo sayımı için karar bekliyor.")
        self.add("tasks/Acik.md","Limon ağacı için karar bekliyor.")
        for expanded in (False,True):
            with self.subTest(expanded=expanded),patch.object(n,"EXPANDED",expanded):
                _, notes, links = self.sent()
                self.assertEqual({row["text"] for row in notes},
                                 {"Depo sayımı için karar bekliyor.","Limon ağacı için karar bekliyor."})
                file=self.state/"index.json"
                file.write_text('{"excluded_dirs":["Depo"]}',encoding="utf8")
                self.assertFalse(n.guard(*self.args,notes,links))
                self.assertEqual([row["text"] for row in self.collect()[0]],["Limon ağacı için karar bekliyor."])
                file.unlink()

    def sent(self, mode="weekly"):
        """Return the prompt text only after the send check agrees."""
        notes,links,_=self.collect(mode)
        self.assertTrue(n.guard(*self.args,notes,links))
        return "\n".join(row["text"] for row in notes),notes,links

    def forget(self,rel):
        """V3 drops the rows of a folder it leaves out."""
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("DELETE FROM records WHERE id=?",(rel,))

    def test_a_copy_is_recognised_by_the_private_note_on_disk(self):
        copy="Lale tarlası için sulama kararı bekliyor."
        def excluded():
            self.add("300-Projects/Depo/Plan.md","# Depo\n\n"+copy)
            (self.state/"index.json").write_text('{"excluded_dirs":["Depo"]}',encoding="utf8")
            self.forget("300-Projects/Depo/Plan.md")
        def unsynced():
            self.add("tasks/Gizli.md","---\ntags: [hassas]\n---\n"+copy)
            self.forget("tasks/Gizli.md")
        def edited():
            self.add("tasks/Gizli.md","---\nvisibility: private\n---\nEski metin burada duruyordu.",
                     visibility="private",text="Eski metin burada duruyordu.")
            (self.vault/"tasks/Gizli.md").write_text("---\nvisibility: private\n---\n"+copy,encoding="utf8")
        def unreadable():
            self.add("tasks/Gizli.md","---\nvisibility: private\n  : [\n---\n"+copy)
            self.forget("tasks/Gizli.md")
        for change in (excluded,unsynced,edited,unreadable):
            for expanded in (False,True):
                for rel in ("300-Projects/Depo/Plan.md","tasks/Gizli.md"):
                    (self.vault/rel).unlink(missing_ok=True)
                    self.forget(rel)
                (self.state/"index.json").unlink(missing_ok=True)
                with self.subTest(source=change.__name__,expanded=expanded),patch.object(n,"EXPANDED",expanded):
                    self.add("tasks/Kopya.md",copy)
                    self.add("tasks/Acik.md","Limon ağacı için karar bekliyor.")
                    text,notes,links=self.sent()
                    self.assertIn("Lale",text)
                    change()
                    self.assertFalse(n.guard(*self.args,notes,links))
                    self.assertEqual(self.sent()[0],"Limon ağacı için karar bekliyor.")
                    self.assertFalse(n.filter_messages(*self.args, messages(copy)))
                    if change is edited:
                        self.add("tasks/Kopya.md","Eski metin burada duruyordu. Karar bekliyor.")
                        self.assertNotIn("Eski",self.sent()[0])

    def test_a_copy_is_recognised_in_another_layout(self):
        self.add("tasks/Gizli.md","---\nvisibility: private\nozet: Orkide siparişi yarın iptal edilecek\n---\n"
                 "# Zambak bahçesi satış görüşmesi\n\nKırmızı lale soğanı kuzey rafta duruyor ve salı günü satılacak.\n\n"
                 "| Sümbül fidesi güney serada | 14 |\n\nIhlamur fidanı\nılık odada kurutulmalı.",visibility="private")
        self.add("300-Projects/Cizim/Pano.canvas",'{"nodes":[{"text":"Pano\\nMenekşe tohumu depoda bekletiliyor.\\nSon"}]}',remote_allowed=False)
        copies=dict(wrapped="Karar: kırmızı lale soğanı kuzey\nrafta duruyor ve salı günü satılacak.",
                    joined="Karar: ıhlamur fidanı ılık odada kurutulmalı.",
                    capitals="KARAR: IHLAMUR FİDANI ILIK ODADA KURUTULMALI.",
                    letters="Karar: kirmizi lale sogani kuzey rafta duruyor ve sali gunu satilacak.",
                    drawing="Karar: menekşe tohumu depoda bekletiliyor.",
                    heading="## Zambak bahçesi satış görüşmesi",
                    prose="Karar bekliyor: zambak bahçesi satış görüşmesi.",
                    cell="| Sümbül fidesi güney serada | karar bekliyor |",
                    property="Karar: orkide siparişi yarın iptal edilecek.")
        for name,text in copies.items():
            self.add(f"300-Projects/{name}/Not.md",f"Komşu {name} için karar bekliyor.\n\n{text}")
        text=self.sent()[0].casefold()
        for name in copies:
            self.assertIn(f"komşu {name} için",text)
        for word in ("lale","rafta","fidan","ihlamur","zambak","sümbül","orkide","menekşe"):
            self.assertNotIn(word,text)

    def test_a_private_note_that_only_names_a_project_costs_nothing(self):
        name="İkinci Beyin Kurulumu"
        private="---\nvisibility: private\n"
        forms=dict(
            group=f"{private}project: {name}\n---\nHava güzeldi.",
            grouplist=f"{private}related:\n  - \"[[{name}]]\"\n---\nHava güzeldi.",
            title=f"{private}title: {name}\n---\nHava güzeldi.",
            heading=f"{private}---\n## {name}\n\nHava güzeldi.",
            cell=f"{private}---\n| {name} | 3 saat |",
            label=f"{private}---\n{name}: bugün üç saat.",
            quote=f"{private}---\nBugün \"{name}\" işine baktım.",
            link=f"{private}---\n- [[{name}]]",
            bullet=f"{private}---\n- {name}",
            spacedkey=f"---\nSon Tarih: 3 Ocak\nproject: {name}\n---\n# {name}\n\nHava güzeldi.",
            looselist=f"---\nproject: {name}\ntags:\n- a\n---\n# {name}\n\nHava güzeldi.",
            rule=f"---\n# {name}\n\nHava güzeldi.")
        plan=f"{name} için vana kararı bekliyor."
        # What a note belongs to is no text of its own, also when no ordinary note is called that.
        self.add("tasks/Vana.md",plan)
        _,notes,links=self.sent()
        for form in ("group","grouplist"):
            with self.subTest(bearer=None,form=form):
                self.add("daily/2026-12-09.md",forms[form])
                self.assertTrue(n.guard(*self.args,notes,links))
                self.assertEqual(self.sent()[0],plan)
        for rel in ("tasks/Vana.md","daily/2026-12-09.md"):
            (self.vault/rel).unlink()
            self.forget(rel)
        note="<!-- Bu bölüm kendiliğinden güncellenir -->\n\n"  # Two notes of one template are no copies.
        forms={form:body.replace("Hava güzeldi.",note+"Hava güzeldi.") for form,body in forms.items()}
        ordinary=dict(folder=f"300-Projects/12 {name}/Plan.md",file=f"300-Projects/beyin/{name}.md",
                      property="300-Projects/beyin/Plan.md",alias="300-Projects/beyin/Plan.md")
        for bearer,rel in ordinary.items():
            head=dict(property=f"---\ntitle: {name}\n---\n",alias=f"---\naliases: [{name}]\n---\n").get(bearer,"")
            self.add(rel,head+note+plan)
            self.add("300-Projects/Sera/Not.md",f"Sera için fide kararı bekliyor.\n\nRafta [[{Path(rel).stem}]] duruyor, karar bekliyor.")
            for expanded in (False,True):
                with patch.object(n,"EXPANDED",expanded):
                    text,notes,links=self.sent()
                    self.assertIn(plan,text)
                    self.assertIn("Rafta",text)
                    for form,body in forms.items():
                        if form=="bullet" and bearer!="folder":
                            continue  # A whole line can be a statement. Only a folder name never is.
                        with self.subTest(bearer=bearer,form=form,expanded=expanded):
                            file=self.add("daily/2026-12-09.md",body)
                            self.forget("daily/2026-12-09.md")
                            self.assertTrue(n.guard(*self.args,notes,links))
                            self.assertEqual(self.sent()[0],text)
                            file.unlink()
            (self.vault/rel).unlink()
            self.forget(rel)

    def test_a_name_that_private_notes_alone_bear_stays_private(self):
        name,other="Zambak bahçesi satış görüşmesi","Orkide siparişi iptal kararı"
        self.add("300-Projects/Sera/Not.md",f"Komşu karar bekliyor.\n\nKarar bekliyor {name}.\n\nKarar bekliyor {other}.")
        def hidden():
            text=self.sent()[0]
            self.assertIn("Komşu",text)
            return "Zambak" not in text,"Orkide" not in text
        self.assertEqual(hidden(),(False,False))
        # The project is known from its private folder. Its notes name it only as their group.
        (self.state/"index.json").write_text(json.dumps(dict(excluded_dirs=[name])),encoding="utf8")
        self.add(f"300-Projects/{name}/Plan.md",f"---\nproject: {name}\n---\nVana.")
        self.assertEqual(hidden(),(True,False))
        self.add("tasks/Gizli.md",f"---\nvisibility: private\n---\n# {other}\n\nMenekşe tohumu depoda bekletiliyor.",visibility="private")
        self.assertEqual(hidden(),(True,True))
        # A first heading, or a copy that repeats a private statement, does not make the name ordinary.
        self.add("tasks/Kopya.md",f"# {other}\n\nFide.")
        self.assertEqual(hidden(),(True,True))
        self.add(f"tasks/{other}.md",f"---\ntitle: {other}\n---\nMenekşe tohumu depoda bekletiliyor.")
        self.assertEqual(hidden(),(True,True))
        self.add(f"receipts/{other}.md","Fide.")
        self.assertEqual(hidden(),(True,True))
        self.add(f"tasks/{other}.md","Fide.")
        self.assertEqual(hidden(),(True,False))
        self.add("tasks/Gizli.md",f"---\nvisibility: private\n---\n{other}.\n\n# {other}",visibility="private")
        self.assertEqual(hidden(),(True,True))
        self.add("tasks/Gizli.md",f"---\nvisibility: private\n---\n# {other}",visibility="private")
        self.assertEqual(hidden(),(True,False))
        self.add(f"tasks/{other}.md","Fide.\n\nSaksı. [private]")
        self.assertEqual(hidden(),(True,True))

    def test_a_copy_is_recognised_without_the_marks_of_its_line(self):
        said="Kırmızı lale soğanı kuzey rafta duruyor"
        marked=(said+". ^ab12cd",said+" #bahce/lale","- [ ] "+said+" 📅 2026-12-20","- [x] "+said+" ⏳ 2026-12-20 🔺",
                "- 14:30 "+said,"> [!note] "+said,"3) "+said,"<!-- not --> "+said,said+" [due:: 2026-12-20]",
                "Kırmızı [lale soğanı](https://a.example/x-y) kuzey rafta duruyor.","Kırmızı <b>lale</b> soğanı kuzey rafta duruyor.",
                "Kırmızı [[Bitkiler/Lale|lale soğanı]] kuzey rafta duruyor.","Kırmızı lale[^1] soğanı kuzey rafta duruyor.",
                "Baktım… "+said+".","Baktım — "+said+".","Baktım – "+said+".","Baktım ("+said+") ve döndüm.")
        tag="lale-soganlari iptal edildi"  # Here the tag is part of what is said.
        for private,copy in [pair for line in marked for pair in ((line,said+"."),(said+".",line))]+[(tag,"Karar #"+tag),("#"+tag,"Karar "+tag)]:
            with self.subTest(private=private,copy=copy):
                self.add("tasks/Gizli.md","---\nvisibility: private\n---\n"+private,visibility="private")
                self.add("tasks/Kopya.md",copy+"\n\nFide için karar bekliyor.")
                self.assertEqual(self.sent()[0],"Fide için karar bekliyor.")

    def test_properties_nested_beyond_reach_hold_back_only_their_note(self):
        self.add("tasks/Derin.md","---\nsources: "+"["*3000+"]"*3000+"\n---\nDerin not için karar bekliyor.")
        self.add("tasks/Acik.md","Limon ağacı için karar bekliyor.")
        self.assertEqual(self.sent()[0],"Limon ağacı için karar bekliyor.")

    def test_what_was_written_from_a_private_note_stays_private_in_a_copy(self):
        self.add("300-Projects/Depo/Plan.md","Depo sayımı bitti.")
        self.add("knowledge/Ozet.md","Sayım farkı üç kasa olarak bulundu.",sources=["[[300-Projects/Depo/Plan.md]]"])
        self.add("knowledge/Zincir.md","Farkın nedeni sevkiyat hatası çıktı.",derived_from="knowledge/Ozet.md")
        self.add("knowledge/Kayip.md","Kaynağı silinmiş not karar bekliyor.",sources=["Silindi.md"])
        for number,line in enumerate(("Sayım farkı üç kasa olarak bulundu.","Farkın nedeni sevkiyat hatası çıktı.",
                                      "Kaynağı silinmiş not karar bekliyor.")):
            self.add(f"tasks/Kopya{number}.md",line+f" Karar {number}.")
        self.assertIn("üç kasa",self.sent()[0])
        (self.state/"index.json").write_text('{"excluded_dirs":["Depo"]}',encoding="utf8")
        text=self.sent()[0]
        self.assertNotIn("üç kasa",text)
        self.assertNotIn("sevkiyat",text)
        # Nobody knows whose the lost source was. The note itself stays, a sentence it shares is no secret.
        self.assertEqual(text,"Kaynağı silinmiş not karar bekliyor. Karar 2.")

    def test_a_personal_folder_is_private_only_outside_the_expanded_scope(self):
        self.add("tasks/Acik.md","Limon ağacı için karar bekliyor.")
        self.add("tasks/Kopya.md","Nabız ölçümü akşam yürüyüşünden sonra yapıldı. Karar bekliyor.")
        for rel in ("700-Body/Olcum.md","850-Companion/Journal.md"):
            with self.subTest(note=rel):
                file=self.add(rel,"Nabız ölçümü akşam yürüyüşünden sonra yapıldı.")
                self.assertEqual(self.sent()[0],"Limon ağacı için karar bekliyor.")
                with patch.object(n,"EXPANDED",True):
                    self.assertIn("Nabız",self.sent()[0])
                file.unlink()
                self.forget(rel)
                self.assertIn("Nabız",self.sent()[0])

    def test_a_namesake_of_a_private_note_does_not_hold_back_an_ordinary_link(self):
        self.add("300-Projects/Depo/Plan.md","Depo planı.",remote_allowed=False)
        self.add("300-Projects/Sera/Plan.md","Sera planı için karar bekliyor.")
        self.add("300-Projects/Sera/Not.md","Sera için vana kararı bekliyor.\n\nKaynak: [[Plan]]")
        self.add("300-Projects/Sera/Dis.md","Depo için sayım kararı bekliyor.\n\nKaynak: [[300-Projects/Depo/Plan]]")
        text=self.sent()[0]
        self.assertIn("vana kararı",text)
        self.assertNotIn("sayım kararı",text)

    def test_a_deleted_private_note_still_covers_the_paragraph_above_its_link(self):
        file=self.add("tasks/Gizli.md","Depo.",remote_allowed=False)
        self.add("300-Projects/Sera/Not.md","Sera için vana kararı bekliyor.\n\nKaynak: [[Gizli]]")
        self.add("300-Projects/Sera/Acik.md","Sera için fide kararı bekliyor.")
        self.assertEqual(self.sent()[0],"Sera için fide kararı bekliyor.")
        file.unlink()
        self.assertEqual(self.sent()[0],"Sera için fide kararı bekliyor.")

    def test_a_packet_outlives_an_older_index_and_a_new_v3_row(self):
        body="Çatı yenileme işi karar bekliyor."
        self.add("tasks/Tower.md",body)
        _,notes,links=self.sent()
        with closing(sqlite3.connect(self.work/"ruya04.sqlite3")) as db,db:
            db.execute("UPDATE settings SET value='[10,false,\"_Index\"]' WHERE name='policy'")
        self.assertFalse(n.guard(*self.args,notes,links))
        n.renew(*self.args,links)
        self.assertTrue(n.guard(*self.args,notes,links))
        self.add("tasks/Tower.md",body,indexer="next release")
        self.assertFalse(n.guard(*self.args,notes,links))
        n.renew(*self.args,links)
        self.assertTrue(n.guard(*self.args,notes,links))
        # The center page now lists the topic of this packet in the words of its own note.
        self.add("🌙 860-Ruya/Bekleyen Öneriler.md","- [Hafta](file:///x) · Çatı yenileme işi")
        msg, = messages(body)
        self.assertEqual((self.collect()[0],n.guard(*self.args,notes,links),n.filter_messages(*self.args,[msg])),([],False,[]))
        with patch.object(n,"CHOSEN",True):
            n.renew(*self.args,links)
            self.assertTrue(n.guard(*self.args,notes,links,[msg]))
            self.add("tasks/Tower.md",body,remote_allowed=False)
            n.renew(*self.args,links)
            self.assertFalse(n.guard(*self.args,notes,links))

    def test_old_center_and_private_structured_copies(self):
        import corpus
        center = "🌙 860-Ruya/Rüya Merkezi.md"
        old = "Sislikıyı için liman açıklaması bekleniyor."
        self.add(center,"- abcdef1234567890 · "+old)
        self.add("tasks/Former.md", old)
        self.add("850-Companion/Core.md","---\ntitle: Gecekıyısı gizli renk\n---\n"
                 "# Gelincikmerkezi değiştirildi.\n| Erikçizgisi | onaylandı |")
        self.add("tasks/First.md","Gecekıyısı gizli renk")
        self.add("tasks/Second.md","Gelincikmerkezi değiştirildi.")
        self.add("tasks/Third.md","| Erikçizgisi | onaylandı |")
        self.add("tasks/Closed.md","---\nremote_allowed: false\n---\nMetrelerce ipek kumaş gerekiyor.")
        self.add("tasks/Copy.md","Metrelerce ipek kumaş gerekiyor.")
        self.add("tasks/Valid.md","Sadece liman içindeki kayıklar.")
        history = self.base/"history"
        corpus.remember_center(self.vault,history)
        self.add(center,"- abcdef1234567890 · Yeni renkler bulundu.")
        corpus.remember_center(self.vault,history)
        self.assertNotIn(old.encode(),(history/"center-fingerprints.sqlite3").read_bytes())
        with closing(corpus.Corpus(self.vault,self.state,self.work/"d.db",
                                   engine_root=n._ENGINE,history=history)) as c:
            c.refresh()
            self.assertFalse(c.search("Sislikıyı"))
            self.assertTrue(c.search("kayıklar"))
        with patch.object(n,"EXPANDED",True),patch.object(n,"HISTORY",history):
            self.assertEqual(self.sent()[0], "Sadece liman içindeki kayıklar.")

    def test_new_frontmatter_restriction_before_refresh(self):
        text = "Limonluk bakımı haftaya ertelendi."
        self.add("tasks/One.md",text)
        msg, = messages(text)
        with patch.object(n,"EXPANDED",True):
            notes,links,_=self.collect()
            self.assertTrue(n.guard(*self.args,notes,links,[msg]))
            self.add("tasks/Hidden.md","---\nremote_allowed: false\n---\n"+text)
            self.assertFalse(n.guard(*self.args,notes,links,[msg]))
            with patch.object(n,"HISTORY",self.base/"separate"):
                self.assertFalse(n.filter_messages(self.vault,self.state,self.base/"cold",[msg]))

    def test_unsafe_index_denied(self):
        with self.assertRaises(ValueError):
            n.collect(self.vault,self.state,self.vault/"x","2026-12-16","weekly")
        self.assertFalse(n.guard(*self.args,[],{}))


if __name__=="__main__":
    unittest.main()
