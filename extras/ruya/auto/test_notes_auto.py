"""Synthetic V3 send-boundary regression tests. Never open the real memory DB."""
from contextlib import closing, ExitStack
from pathlib import Path
from unittest.mock import patch
import hashlib
import os
import json
import sqlite3
import tempfile
import unittest

import notes_auto as n


class NoteBoundary(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.base/"Synthetic"
        self.state = self.base/"State"
        self.work = self.base/"secure"
        self.vault.mkdir()
        self.state.mkdir()
        self.identity = self.base/"remote-identities.json"
        self.identity.write_text(json.dumps(dict(hard=["TangoSim"],aliases=["TestFixture"])),encoding="utf8")
        stack.enter_context(patch.object(n, "IDENTITIES", self.identity))
        stack.enter_context(patch.object(n, "EXPANDED", False))
        stack.enter_context(patch.object(n, "HISTORY", None))
        stack.enter_context(patch.object(n.weekly.ozet, "motor", return_value=None))
        stack.enter_context(patch.object(n,"_ENGINE",Path(os.environ.get("BEYIN_ENGINE_ROOT", Path.cwd()/"template"/".claude"/"scripts"))))
        self.db = self.state/"memory.sqlite3"
        with closing(sqlite3.connect(self.db)) as db,db:
            for t in ("receipts","records"):
                db.execute(f"CREATE TABLE {t}(id TEXT PRIMARY KEY,payload TEXT)")
        self.args=(self.vault,self.state,self.work)

    def add(self, name, text, **meta):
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
        notes,links,_=self.collect()
        self.assertTrue(n.guard(*self.args,notes,links))
        self.add(key,body,remote_allowed=False)
        self.assertFalse(n.guard(*self.args,notes,links))
        self.assertEqual(self.collect()[0],[])
        self.add(key,body)
        notes,links,_=self.collect()
        self.assertTrue(n.guard(*self.args,notes,links))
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

    def test_chat_filters(self):
        self.add("tasks/Tower.md","Kol uzunluğu ölçümü gerekli.")
        bad=["Parola: benim", "Adresim: Sokak No 2", "TangoSim başvurdu", "example@invalid.test",
             "Dosya /home/test/sample.md", "private içerik", "[[Not]] açıklama", "remote_allowed: false",
             "gönderme [nosave]", "anahtarım gizli", "00007771234567"]
        msgs=[dict(id=f"{i:064x}",session="a"*20,role="user",at="2026-12-15T12:00:00+00:00",
                   text=text,extra="raw path")
              for i,text in enumerate(bad+["TestFixture kutuyu üç kez kontrol etti."])]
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
                notes,links,_=self.collect(mode)
                self.assertNotIn(code,str(notes))
                self.assertIn("Lacivertkedi",str(notes))
                self.assertTrue(n.guard(*self.args,notes,links))
            msgs=[dict(id=f"{i:064x}",session="b"*20,at="2026-12-15T12:00:00+00:00",
                       role="user",text=text) for i,text in enumerate((body,"Rüya Merkezi","Sera açıldı."))]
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
                notes,links,_=self.collect(mode)
                self.assertTrue(n.guard(*self.args,notes,links))
                self.assertFalse(any(body in str(notes) for body in center_clones+core_clones))
                self.assertIn("Erik",str(notes))
            msgs = [dict(id=f"{i:064x}",session="b"*20,at="2026-12-15T12:00:00+00:00",
                         role="user",text=text) for i,text in enumerate(center_clones+core_clones)]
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
                notes,links,_=self.collect()
                self.assertEqual({row["text"] for row in notes},
                                 {"Depo sayımı için karar bekliyor.","Limon ağacı için karar bekliyor."})
                self.assertTrue(n.guard(*self.args,notes,links))
                file=self.state/"index.json"
                file.write_text('{"excluded_dirs":["Depo"]}',encoding="utf8")
                self.assertFalse(n.guard(*self.args,notes,links))
                self.assertEqual([row["text"] for row in self.collect()[0]],["Limon ağacı için karar bekliyor."])
                file.unlink()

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
            notes,links,_=self.collect()
            self.assertEqual([row["text"] for row in notes],["Sadece liman içindeki kayıklar."])
            self.assertTrue(n.guard(*self.args,notes,links))

    def test_new_frontmatter_restriction_before_refresh(self):
        text = "Limonluk bakımı haftaya ertelendi."
        self.add("tasks/One.md",text)
        msg = dict(id="a"*64,session="b"*20,at="2026-12-15T12:00:00+00:00",
                   role="user",text=text)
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
