"""Synthetic acceptance of local coverage and outward evidence boundaries."""
import hashlib
import os
import re
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import corpus
from corpus import Corpus
from tools_read import ToolsRead
import ranking
import research
from broker import Broker
from concurrent.futures import ThreadPoolExecutor
ENGINE = Path(os.environ.get("BEYIN_ENGINE_ROOT", Path.cwd()/"template"/".claude"/"scripts"))

class VaultFixture(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"create table {table}(id text primary key, payload text)")
    def note(self, path, content, *, record_id=None, **fields):
        file = self.vault / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.encode("utf-8"))
        payload = dict(source=path, kind="note", visibility="internal",
                       source_sha256=hashlib.sha256(file.read_bytes()).hexdigest(), **fields)
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("insert or replace into records values(?, ?)", (record_id or path, json.dumps(payload)))
        return file

class TestCorpus(VaultFixture):
    def setUp(self):
        super().setUp()
        self.corpus = self.enterContext(closing(
            Corpus(self.vault, self.state, self.base / "test-index.sqlite3", engine_root=ENGINE)))
    def key(self, name):
        return self.corpus.search(name, 4)[0]
    def test_code_marks_never_move_later_paragraphs_into_the_wrong_section(self):
        for name, code in (("Satirici", "```npm test``` ile dene"),
                           ("Dortlu", "````md\n```\n# Ornek\n```\n````"),
                           ("Tilde", "~~~text\n```\n# Ornek\n~~~~"),
                           ("Olagan", "```sh\n# Ornek\n```"),
                           ("Liste", "1. ```bash\n   # Ornek\n   ```"),
                           ("Her satir madde", "- ```\n- npm i\n- ```"),
                           ("Kapanmamis madde", "1. ```bash\n   # Ornek\n2. Sonra"),
                           ("Ustu cizili", "- ~~~Eski~~~ kalkti"),
                           ("Kutulu", "- [ ] ```bash\n  # Ornek\n  ```")):
            with self.subTest(name=name):
                self.note(f"knowledge/{name}.md", f"# Kurulum\n{code}\n\n# Sera\nVana{name} kapalı.\n")
                self.corpus.refresh()
                self.assertEqual(self.corpus.get_chunk(self.key(f"Vana{name}").id).section, "Sera")
                sections = {r[0] for r in self.corpus.db.execute(
                    "SELECT section FROM fragments JOIN docs ON docs.id=doc_id WHERE path=?", (f"knowledge/{name}.md",))}
                self.assertEqual(sections, {"Kurulum", "Sera"})
    def test_an_index_from_before_the_section_fix_is_read_again_without_touching_the_note(self):
        def old_ranges(lines, body_start):  # 3.33.0: one line of ```code``` left every later heading unread
            yield "Kurulum", body_start, 2, 0, None
            yield "Kurulum", 3, len(lines), 0, None
        self.note("knowledge/Eski.md", "# Kurulum\n```npm test``` ile dene\n\n# Sera\nVanaeski kapalı.\n")
        with patch.object(corpus, "block_ranges", old_ranges), patch.object(corpus, "INDEX_POLICY", 11):
            self.corpus.refresh()
        self.assertEqual(self.corpus.get_chunk(self.key("Vanaeski").id).section, "Kurulum")
        self.corpus.refresh()
        self.assertEqual(self.corpus.get_chunk(self.key("Vanaeski").id).section, "Sera")
    def test_a_comment_in_code_is_not_the_title_of_the_note(self):
        self.note("knowledge/Kur.md", "```bash\n# bagimliliklari kur\n```\n\n# Sera kurulumu\n\nVanakur kapalı.\n")
        self.note("knowledge/Adsiz.md", "```bash\n# bagimliliklari kur\n```\n\nVanaadsiz kapalı.\n")
        self.corpus.refresh()
        self.assertEqual([self.corpus.get_chunk(self.key(word).id).title for word in ("Vanakur", "Vanaadsiz")],
                         ["Sera kurulumu", "Adsiz"])
    def test_links_to_turkish_and_dotted_names_and_from_a_table_are_followed(self):
        import unicodedata
        self.note("knowledge/Çalışma Özeti.md", "# Plan\n\nSulama planı.\n")
        self.note(unicodedata.normalize("NFD", "knowledge/Ölçüm.md"), "# Tablo\n\nÖlçüm tablosu.\n")
        self.note("knowledge/v1.2 Sürüm.md", "# Notlar\n\nSürüm notları.\n")
        for name in ("Pano.canvas", "Liste.txt", "Eski.markdown"):  # the full name of a file in another folder
            self.note("daily/" + name, "{}")
        self.note("knowledge/Dosyalar.md", "# Dosyalar\n\nVanapano [[Pano.canvas|a]].\n\nVanaliste [[Liste.txt|b]].\n\n"
                  "Vanaeski [[Eski.markdown|c]].\n", sources=["[[Pano.canvas]]"])
        lines = ("Ayrıntı [[Çalışma Özeti|özet]] içinde.", "Ayrıntı [[knowledge/Çalışma Özeti|özet]] içinde.",
                 "Ayrıntı [[Ölçüm|tablo]] içinde.", "Ayrıntı [[knowledge/v1.2 Sürüm|sürüm]] içinde.",
                 "| Ayrıntı | [[Çalışma Özeti\\|özet]] |")
        self.note("knowledge/Kaynak.md", "# Kaynak\n\n" + "\n\n".join(lines) + "\n\nAyrıntı [[Olmayan Özet]] içinde.\n")
        self.corpus.refresh()
        files = [c.text for c in self.corpus.chunks(remote=True) if c.title == "Dosyalar" and "Vana" in c.text]
        self.assertEqual(files, ["Vanapano a.", "Vanaliste b.", "Vanaeski c."])
        shown = [c.text for c in self.corpus.chunks(remote=True) if c.title == "Kaynak" and "yrıntı" in c.text]
        self.assertEqual(shown, ["Ayrıntı özet içinde."] * 2 + ["Ayrıntı tablo içinde.", "Ayrıntı sürüm içinde.",
                                                                 "| Ayrıntı | özet |"])
    def test_ranking_follows_a_link_to_the_folder_it_names_and_no_web_address(self):
        import ranking
        self.note("Gun/Odak.md", "# Odak\n\n[[Projeler/ev/Kararlar]] [[A/Karar]] [GitHub](https://github.com) "
                  "[[Gun/24.12.2026 Ekip]]\n")
        for path in ("Projeler/ev/Kararlar", "Projeler/is/Kararlar", "Gun/A/Karar", "Araclar/GitHub",
                     "Gun/24.12.2026 Ekip", "Gun/24.12.2026 Rapor"):
            self.note(path + ".md", "# Not\n\nAyrıntı yazıldı.\n")
        self.note("A/Karar.md", "")  # without a passage; [[A/Karar]] can still mean this one
        self.corpus.refresh()
        chunks = {chunk.id: chunk.path for chunk in self.corpus.chunks()}
        focus = [ident for ident, path in chunks.items() if path == "Gun/Odak.md"]
        lanes = ranking._local(self.corpus, None, focus, ())[1]
        self.assertEqual({chunks[ident] for lane in lanes.values() for ident in lane["links"]},
                         {"Projeler/ev/Kararlar.md", "Gun/24.12.2026 Ekip.md"})
    def test_ranking_resolves_note_links_like_the_reader(self):
        import ranking
        self.note("Gun/Odak.md", "# Odak\n\n[[izmir]]\n\n| [[Ölçüm\\|etiket]] |\n\n"
                  "[plan](Yeni%20Plan.md#ilk)\n\n[[inceleme]]\n")
        for path in ("İzmir", "Ölçüm", "Yeni Plan", "A/İnceleme", "B/inceleme"):
            self.note("Notlar/" + path + ".md", "# Not\n\nKayıt burada.\n")
        self.corpus.refresh()
        chunks = {chunk.id: chunk.path for chunk in self.corpus.chunks()}
        focus = [ident for ident, path in chunks.items() if path == "Gun/Odak.md"]
        lanes = ranking._local(self.corpus, None, focus, ())[1]
        self.assertEqual({chunks[i] for lane in lanes.values() for i in lane["links"]},
                         {"Notlar/İzmir.md", "Notlar/Ölçüm.md", "Notlar/Yeni Plan.md"})
    def test_full_file_links_also_work_in_reverse(self):
        self.note("knowledge/Plan.md", "# Plan\n\nSulamapano [[Sera.txt]] [[Bahce.markdown]].")
        self.note("knowledge/Sera.txt", "Fidekontrol sabah yapılacak.")
        self.note("knowledge/Bahce.markdown", "# Haftalık\n\nHasatkontrol akşam yapılacak.")
        self.note("knowledge/Bahce.md", "Digerkontrol yarın yapılacak.")
        self.corpus.refresh()
        tools = ToolsRead(self.corpus)
        plan = self.key("Sulamapano").doc_id
        def links(doc_id):
            return [(hit["doc_id"], hit["relation"])
                    for hit in tools.call("related", {"doc_id": doc_id})["hits"]]
        forward = links(plan)
        for marker in ("Fidekontrol", "Hasatkontrol"):
            with self.subTest(marker=marker):
                target = self.key(marker).doc_id
                self.assertIn((target, "linked"), forward)
                self.assertIn((plan, "backlink"), links(target))
        self.assertNotIn((plan, "backlink"), links(self.key("Digerkontrol").doc_id))
    def test_policy_rebuild_keeps_ids_and_rolls_back_on_error(self):
        c = self.corpus
        self.note("knowledge/Orchard.md","Kayısıormanı için sulama kararı onaylandı.")
        c.refresh()
        before = c.candidate_ids()
        self.assertTrue(before)
        with c.db:
            c.db.execute("UPDATE settings SET value='old' WHERE name='policy'")
            c.db.execute("INSERT INTO terms VALUES('obsolete', 'old', 'OldCanary')")
        with patch.object(c, "_store", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                c.refresh()
        self.assertFalse(c.candidate_ids())
        self.assertEqual(c.db.execute("SELECT count(*) FROM terms WHERE id='obsolete'").fetchone()[0], 1)
        c.refresh()
        self.assertEqual(before,c.candidate_ids())
        self.assertEqual(c.db.execute("SELECT count(*) FROM terms WHERE id='obsolete'").fetchone()[0], 0)
        self.assertTrue(c.search("Kayısıormanı"))
    def test_full_coverage_packets_and_tools(self):
        self.note("knowledge/Outside.md", "# Örnek yöntem\n\n" +
                  "\n\n".join(f"ordinary block {i}" for i in range(150)) +
                  "\n\n## Eşik\n\nBenzersiz denemeşablonu ve karşı örnek.\n\n## Ek bağlantılar\n\n[[GizliKayıt]]\n\n[[Diğer]]")
        self.note("knowledge/Diğer.md", "# Followup\n\nikinci öğrenim")
        self.note("knowledge/GizliKayıt.md", "---\nVisibility: PRIVATE\n---\n# GizliKayıt\n\nkratercanary")
        self.note("🛠️ 600-Arsenal/Mixed.md", "# Karışık\n\nmerhabacanary\n\naddress@example.invalid")
        self.note("daily/2026-01-01.md", "---\nremote_allowed: false\n---\n# Günlük\n\ntakvimcanary")
        self.note("daily/2026-01-02.md", "# Deneme\n\nserbestgünlük")
        self.note("🔮 850-Companion/Core.md", "# Companion\n\nyöncanary")
        self.note("tasks/task.md", "# Yerel görev\n\ngörevcanary", project="Fixture independent scope")
        receipt_file = self.vault / "receipts" / "r.md"
        receipt_file.parent.mkdir()
        receipt_file.write_text("---\nevent_id: fixture-event\n---\n# Makbuz\n\nmakbuzcanary",
                                encoding="utf-8")
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("insert into receipts values('receipt-1', ?)",
                       (json.dumps(dict(event_id="fixture-event", summary="shadow-duplicate")),))
        report = self.corpus.refresh()
        self.assertEqual(report["areas"]["receipt"]["v3_records_mapped"], 1)
        self.assertEqual(report["areas"]["receipt"]["searchable"], 1)
        self.assertEqual(len(self.corpus.search("shadow-duplicate")), 0)
        outside = self.key("denemeşablonu")
        self.assertGreater(outside.start, 300)
        self.assertEqual((outside.section, outside.evidence['path']), ('Eşik', 'knowledge/Outside.md'))
        private = self.key("kratercanary")
        tools = ToolsRead(self.corpus, semantic_search=lambda *a, **kw: [(private.id, .9999), (outside.id, .8)])
        safe_part = self.key("merhabacanary")
        packet = tools.packet([private.id, outside.id, safe_part.id])
        self.assertEqual([item["id"] for item in packet], [outside.id, safe_part.id])
        sensitive_page = tools.call("read", {"doc_id": safe_part.doc_id})
        self.assertNotIn("example.invalid", json.dumps(sensitive_page))
        self.assertTrue(any(row.get("withheld") for row in sensitive_page["lines"]))
        self.assertNotIn(outside.source_hash, json.dumps(packet))
        self.assertNotIn("path", packet[0]["evidence"])
        results = tools.call("search", {"query": "denemeşablonu", "mode": "hybrid"})
        self.assertEqual(results["hits"][0]["id"], outside.id)
        self.assertFalse(any(hit["id"] == private.id for hit in results["hits"]))
        self.assertEqual(tools.call("read", {"doc_id": private.doc_id}), {"error": "unavailable"})
        self.assertEqual(tools.call("read", {"doc_id": "d_" + "0" * 32}), {"error": "unavailable"})
        seen_lines = []
        start = 1
        while start:
            page = tools.call("read", {"doc_id": outside.doc_id, "start": start, "limit": 27})
            seen_lines.extend(page["lines"])
            start = page["next_start"]
        self.assertEqual(len(seen_lines), page["total_lines"])
        self.assertTrue(any(row.get("withheld") for row in seen_lines))
        self.assertNotIn("GizliKay", json.dumps(seen_lines, ensure_ascii=False))
        self.assertNotIn("GizliKayıt", json.dumps(seen_lines, ensure_ascii=False))
        self.assertTrue(any("karşı örnek" in row.get("text", "") for row in seen_lines))
        related = tools.call("related", {"doc_id": outside.doc_id})
        self.assertEqual([item["doc_id"] for item in related["hits"]], [self.key("ikinci").doc_id])
        self.assertTrue(tools.call("nearby", {"chunk_id": outside.id})["hits"])
        compared = tools.call("compare", {"left_doc_id": outside.doc_id, "right_doc_id": self.key("ikinci").doc_id})
        self.assertEqual(compared["left"]["evidence"]["version"], packet[0]["evidence"]["version"])
        for token in ("takvimcanary", "yöncanary", "görevcanary", "makbuzcanary"):
            self.assertTrue(self.corpus.search(token))
            self.assertFalse(tools.call("search", {"query": token, "mode": "text"})["hits"])
        self.assertTrue(tools.call("search", {"query": "serbestgünlük", "mode": "text"})["hits"])
    def test_incremental_live_policy_revocation_move_and_removal(self):
        rel = "knowledge/Scope.md"
        source = self.note(rel, "# İş\n\nscopefixture\n\nlongpagepartial " + "a" * 11000)
        self.corpus.refresh()
        chunk = self.key("scopefixture")
        tools = ToolsRead(self.corpus)
        self.assertTrue(tools.packet([chunk.id]))
        long_page = tools.call("read", {"doc_id": chunk.doc_id, "start": 5})
        self.assertGreater(long_page["next_offset"], 0)
        again = tools.call("read", {"doc_id": chunk.doc_id, "start": long_page["next_start"],
                                    "offset": long_page["next_offset"]})
        self.assertEqual(again["lines"][0]["offset"], long_page["next_offset"])
        self.assertEqual(self.corpus.refresh()["operations"], {"unchanged": 1})
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            record = json.loads(db.execute("select payload from records").fetchone()[0])
            record["remote_allowed"] = False
            db.execute("update records set payload=?", (json.dumps(record),))
        self.assertFalse(tools.packet([chunk.id]))
        self.assertTrue(self.corpus.get_chunk(chunk.id))
        self.assertEqual(self.corpus.refresh()["operations"], {"changed": 1})
        self.note(rel, "# İş\n\nscopefixture")
        self.assertIsNone(self.corpus.get_chunk(chunk.id))
        self.assertFalse(tools.packet([chunk.id]))
        self.assertEqual(self.corpus.refresh()["operations"], {"changed": 1})
        new_chunk = self.key("scopefixture")
        self.assertEqual(new_chunk.id, chunk.id)
        self.assertTrue(tools.packet([chunk.id]))
        policy = self.vault / ".beyin-remote.json"
        policy.write_text('{"local_only_folders":["Knowledge"]}', encoding="utf-8")
        self.assertFalse(tools.packet([chunk.id]))
        policy.write_text('{invalid}', encoding="utf-8")
        self.assertFalse(tools.packet([chunk.id]))
        policy.unlink()
        self.assertTrue(tools.packet([chunk.id]))
        self.note("knowledge/Moved.md", source.read_text(encoding="utf-8"))
        source.unlink()
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("delete from records where id=?", (rel,))
        self.assertIsNone(self.corpus.get_chunk(chunk.id))
        self.assertEqual(self.corpus.refresh()["operations"], {"added": 1, "removed": 1})
        self.assertNotEqual(self.key("scopefixture").doc_id, chunk.doc_id)
    def test_broker_citations_guard_and_thread_handoff(self):
        first = self.note("knowledge/Methods.md", "# Bilgi\n\nörnekolay\n\nprivate@example.invalid")
        self.note("knowledge/Counter.md", "# Örnek\n\nkarşıkanıt")
        self.note("knowledge/Local.md", "---\nremote_allowed: false\n---\nyerelkanıt")
        self.corpus.refresh()
        example, counter, local = (self.key(term) for term in ("örnekolay", "karşıkanıt", "yerelkanıt"))
        service = Broker(self.corpus, ToolsRead(self.corpus))
        self.assertEqual([item["id"] for item in service.packet([example.id, local.id])], [example.id])
        packet = service.call("compare", {"doc_id": example.doc_id, "other_id": counter.doc_id})
        self.assertNotIn("private@example.invalid", json.dumps(packet))
        for key in ("left", "right"):
            citation = packet[key]["citations"][0]
            ref = service.refs[citation["id"]]
            self.assertEqual((ref["doc_id"], ref["start"], ref["end"], ref["text"]),
                             tuple(citation[field] for field in ("doc_id", "start", "end", "text")))
            self.assertNotIn("path", citation)
        self.assertEqual(service.call("read", {"doc_id": local.doc_id}), {"error": "unavailable"})
        with ThreadPoolExecutor(1) as executor:
            self.assertTrue(executor.submit(service.guard).result())
            self.assertTrue(executor.submit(service.tools.fresh_packet, [example.id]).result())
            first.write_text("# Still here\n\nEdited", encoding="utf-8")
            self.assertFalse(executor.submit(service.guard).result())
    def test_identity_paths_urls_and_private_derivatives_are_withheld(self):
        (self.base / "remote-identities.json").write_text(
            '{"hard":["Synthetic Accountperson"],"aliases":["FictitiousName"]}', encoding="utf-8")
        self.note("knowledge/MixedSafe.md",
                  "# Evidence\n\nFictitiousName developed useful method\n\nSynthetic Accountperson: handle\n\n"
                  "An unread URL https://example.invalid/private-query\n\nA path F:/unshared/local\n\n"
                  "A named account @fixtureuser\n\nkan tahlili örnek\n\nreliable other line")
        self.note("knowledge/PrivateBase.md", "---\nvisibility: private\n---\n# Base\n\nprivatecanary")
        self.note("knowledge/connections/Derivative.md", "---\nsources: ['[[PrivateBase]]']\n---\n"
                  "# Derived\n\nprivatecanaryderived")
        self.corpus.refresh()
        tools = ToolsRead(self.corpus)
        shared = self.key("reliable")
        answer = tools.call("read", {"doc_id": shared.doc_id})
        safe = json.dumps(answer, ensure_ascii=False)
        for value in ("Synthetic Accountperson", "FictitiousName", "example.invalid", "unshared",
                      "@fixtureuser", "kan tahlili"):
            self.assertNotIn(value, safe)
        self.assertIn("[operator] developed useful method", safe)
        derivative = self.key("privatecanaryderived")
        self.assertEqual(tools.call("read", {"doc_id": derivative.doc_id}), {"error": "unavailable"})
    def test_names_and_personal_words_with_split_letters_are_withheld(self):
        from unicodedata import normalize
        (self.base / "remote-identities.json").write_text(  # the list itself can be pasted with split letters too
            '{"hard":["Ayşe"],"aliases":["%s"]}' % normalize("NFD", "Gülşen"), encoding="utf-8")
        self.note(normalize("NFD", "knowledge/Ayşe görüşmesi.md"), normalize("NFD", (
            "Ayşe kanaryabir.\n\nGülşen fide getirdi.\n\nSağlık kayıtları kanaryaiki.\n\ndoğum tarihim: kanaryaüç")))
        self.note(normalize("NFD", "knowledge/Aile bilgileri/doğum belgesi.md"), "kanaryadört")
        sent = normalize("NFC", self.packets())
        self.assertIn("[operator] fide getirdi.", sent)
        for word in ("Ayşe", "Gülşen", "kanarya"):
            self.assertNotIn(word, sent)
    def remote_text(self):
        self.corpus.refresh()
        return " ".join(chunk.text for chunk in self.corpus.chunks(remote=True))
    def test_phone_numbers_stay_local_including_pasted_spaces_and_country_codes(self):
        numbers = ("+90 532 123 45 67", "+905321234567", "+90 (532) 123-45-67", "0532 123 45 67",
            "0090 532 123 45 67", "00905321234567",
            "+90\u00a0532\u00a0123\u00a045\u00a067", "0532\u00a0123\u00a045\u00a067",)
        for i, number in enumerate(numbers):
            self.note(f"knowledge/Usta{i}.md", f"Bahçe ustasına {number} üzerinden ulaşılır.\n\nVana kapalı kalır.")
        self.note("knowledge/Derece.md", "Sera sıcaklığı +90 dakika sonra 1234 adımda ölçülür.")
        self.note("knowledge/Olcum.md", "Depo kodu 0090 olan rafta 12 kutu ve 2026 etiketi var.")
        sent = self.remote_text()
        self.assertNotIn("532", sent)
        self.assertIn("Vana kapalı kalır.", sent)
        self.assertIn("+90 dakika", sent)
        self.assertIn("Depo kodu 0090", sent)
    def test_an_index_from_before_the_phone_fix_drops_the_number_without_touching_the_note(self):
        before = corpus.re.compile(corpus.PERSONAL.pattern.replace(r"(?:(?:\+|\b00)90|\b0)", r"\b(?:\+90|0)"))
        self.assertNotEqual(before.pattern, corpus.PERSONAL.pattern)
        self.note("knowledge/Usta.md", "Bahçe ustasına +90 532 123 45 67 üzerinden ulaşılır.\n\nVana kapalı kalır.")
        stored = lambda: " ".join(row["body"] for row in self.corpus.db.execute("SELECT body FROM remote_terms"))
        with patch.object(corpus, "PERSONAL", before), patch.object(corpus, "INDEX_POLICY", 12):
            self.corpus.refresh()
        self.assertIn("532", stored())
        self.corpus.refresh()
        self.assertNotIn("532", stored())
        self.assertIn("vana", stored())
    def test_access_and_finance_not_in_labels_terms_or_remote_body(self):
        self.note("tasks/Mixed.md", "# Maaşım 45200 lira oldu.\n\nGüvenilir komşu metni.\n\n"
                  "Bu ay maaşım 45200 lira oldu.\n\n## Erişim kodum 594823\n\n"
                  "API anahtarım gizliyumurta.\n\nBakiye 30241 TL.")
        for _ in range(2):
            self.corpus.refresh()
            local = self.key("45200")
            self.assertTrue(local)
            self.assertFalse(self.corpus._fts_ids("45200",10,True))
            self.assertFalse(self.corpus.search("45200",remote=True))
            self.assertTrue(self.corpus.search("komşu",remote=True))
            tools = ToolsRead(self.corpus)
            output = str((tools.call("read",dict(doc_id=local.doc_id)), tools.packet(self.corpus.candidate_ids())))
            for value in ("45200","594823","gizliyumurta","30241"):
                self.assertNotIn(value,output)
    def test_inline_opt_out_and_sensitive_tag_stay_local(self):
        self.note("knowledge/Shared.md", "# Paylaşım\n\nortakkanarya Müşteri Arşiv")
        self.note("knowledge/Inline.md", "# Şifre\n\nsatirkanarya [private] Müşteri")
        self.note("knowledge/Tagged.md", "---\ntags: [sensitive]\n---\n# Arşiv\n\netiketkanarya",
                  tags=["sensitive"])
        self.corpus.refresh()
        self.assertTrue(self.corpus.search("ortakkanarya", remote=True))
        for word in ("satirkanarya", "etiketkanarya"):
            self.assertTrue(self.corpus.search(word, 4))
            self.assertFalse(self.corpus.search(word, remote=True))
    def test_case_and_turkish_frontmatter_keys_block_capture_receipt_and_project(self):
        blocked = ("Kind: receipt", "Type: capture", "TYPE: CAPTURE",
            "tür: yakala", "Tur: yakala-web", "Project: gizli-proje", "Type: capture\ntype: note",)
        allowed = ("Type: note", "Kind: knowledge", "tür: not", "Project:")
        for i, front in enumerate(blocked + allowed):
            self.note(f"knowledge/Alan{i}.md", f"---\n{front}\n---\n# Not {i}\n\nalankanarya{i}son Müşteri")
        sent = self.packets()
        for i, front in enumerate(blocked + allowed):
            self.assertEqual(f"alankanarya{i}son" in sent, front in allowed, front)
        # A vault with project folders reads the field the same way.
        (self.vault / ".beyin-projects.json").write_text('{"folders": {"projects/sera": "sera"}}', encoding="utf-8")
        sent = self.packets()
        self.assertNotIn(f"alankanarya{blocked.index('Project: gizli-proje')}son", sent)
        self.assertIn(f"alankanarya{len(blocked)}son", sent)
    def packets(self):
        """Every passage a prompt or a Jev request could carry now, as one text."""
        self.corpus.refresh()
        return json.dumps(ToolsRead(self.corpus).packet(sorted(self.corpus.candidate_ids())), ensure_ascii=False)
    def test_private_tags_and_other_owner_marks_stay_local(self):
        private = (
            "tag: sensitive", "Tags: [sensitive]", "TAG: Gizli", "tags: sera, Kisisel", "tags: 'sera #private'",
            "tags: ['#Sensitive/aile']", "Tags:\n  - sera\n  - KİŞİSEL", "etiketler: [hassas]", "tag: local-only",
            "tags: [mahrem]", "tags: sera, Sır", "tags: '#aile'", "tags: [Confidential]", "etiket: embargo", "tags: [remote-disabled]", "hassas: true",
            "workspace: aile", "Embargo: 2027-01-01", "kisisel: evet", "sensitivity: high",
            "remote_allowed: bazen", "type: Person", "tags: [untrusted]", "review_only: true",)
        public = ("tags: [sera, sulama]", "tags: [sırlar, ailece]", "sensitivity: internal", "hassas: false", "Hassas:", "hassas: hayır")
        for i, line in enumerate(private + public):
            self.note(f"knowledge/Not{i}.md", f"---\n{line}\n---\n# Not {i}\n\nkanarya{i}son Müşteri")
        sent = self.packets()
        for i, line in enumerate(private + public):
            self.assertEqual(f"kanarya{i}son" in sent, line in public, line)
    def test_nested_frontmatter_privacy_tags_stay_local(self):
        private = ("tags: [proje/gizli]", "tags: [iş/kişisel]", "tags: [ev/aile]",
            "tags: [not/hassas]", "tags: [kaynak/untrusted]", "tags: ['#proje/KİŞİSEL']",
        )
        public = ("tags: [sera/sulama]", "tags: [proje/ailece]", "tags: [iş/sırlar]")
        for i, line in enumerate(private + public):
            self.note(f"knowledge/IcEtiket{i}.md", f"---\n{line}\n---\n# Not {i}\n\nicetiket{i}son Müşteri")
        sent = self.packets()
        for i, line in enumerate(private + public):
            self.assertEqual(f"icetiket{i}son" in sent, line in public, line)
    def test_a_private_tag_in_the_text_keeps_its_paragraph_local(self):
        for i, tag in enumerate(("özel", "GİZLİ", "hassas/aile", "iş/kişisel", "yayınlama")):
            self.note(f"knowledge/Satir{i}.md", f"# Sera\n\n- Serbestnane ekildi.\n\n- Gizliorkide satıldı.\n- Lale açtı. #{tag}\n")
            self.note(f"knowledge/Butun{i}.md", f"# Sera\n\n#sera #{tag}\n\n## Durum\nGizlilale açtı.\n")
        self.note("knowledge/Baslik.md", "# Gizliad #gizli\n\nSerbestfide.\n\n## Gizlibölüm #özel\n\nSerbestnane.\n")
        file = self.note("knowledge/Acik.md", "# Sera\n\nSerbestfide geldi. #sera\n\nVana bekliyor. #blocked\n\nGizlinane soldu. #özel")
        sent = self.packets()
        self.assertEqual(set(re.findall(r"Gizli\w+", sent)), set())
        for text in ("Serbestnane", "Serbestfide", "#blocked"):
            self.assertIn(text, sent)
        ref = dict(path="knowledge/Acik.md", source_hash=hashlib.sha256(file.read_bytes()).hexdigest())
        self.assertEqual([self.survey().allows([dict(ref, start=n, end=n)]) for n in (3, 5, 7)], [True, True, False])
    def test_a_note_kept_by_a_tag_on_its_own_line_is_private_like_any_other(self):
        self.note("knowledge/Klinik.md", "# Klinik\n\n#gizli\n\nOrkide salı günü doktora götürülecek.")
        self.note("knowledge/Plan.md", "# Plan\n\nOrkide salı günü doktora götürülecek.\n\nSerbestnane ekildi.\n\n"
                                       "Gizlifide solgun.\n\nKaynak: [[Klinik]]")
        sent = self.packets()
        self.assertIn("Serbestnane", sent)
        for word in ("Orkide", "Gizlifide"):
            self.assertNotIn(word, sent)
        self.assertFalse(self.survey().shareable("knowledge/Klinik.md"))
    def assert_list_visibility(self, text, expected):
        rel = "knowledge/Sera.md"
        file = self.note(rel, text)
        sent = self.packets()
        survey = self.survey()
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        for number, word, visible in expected:
            ref = dict(path=rel, start=number, end=number, source_hash=digest)
            self.assertEqual(survey.allows([ref]), visible, number)
            if word:
                self.assertEqual(word in sent, visible, word)
    def test_lazy_continuation_of_private_item_stays_local_until_a_block_boundary(self):
        self.note("knowledge/Ek.md", "# Ek", remote_allowed=False)
        self.assert_list_visibility("- [[Ek]]\n  Gizliorkide büyüdü.\nGizlilale de büyüdü.\n"
            "- Serbestnane ekildi.\n- [[Ek]]\nGizlisümbül satıldı.\n\nSerbestpapatya satıldı.",
            [(3, "Gizlilale", False), (4, "Serbestnane", True), (6, "Gizlisümbül", False), (8, "Serbestpapatya", True)],
        )
    def test_private_list_item_keeps_its_children_but_not_its_siblings_local(self):
        self.note("knowledge/Ek.md", "# Ek", remote_allowed=False)
        for marker in ("-", "+", "*", "2.", "3)", "- [ ]", "- [x]"):
            with self.subTest(marker=marker):
                self.assert_list_visibility(
                    f"# Sera\n\n- Serbestvanalar açıldı.\n{marker} [[Ek]]\n"
                    "    Gizliorkideler açtı.\n\n\t- Gizlilaleler satıldı.\n- Serbestfideler ekildi.",
                    [(3, "Serbestvanalar", True), (4, None, False), (5, "Gizliorkideler", False),
                     (7, "Gizlilaleler", False), (8, "Serbestfideler", True)],)
    def test_a_private_list_link_still_covers_what_its_list_hangs_from(self):
        self.note("knowledge/Ek.md", "# Ek", remote_allowed=False)
        hidden, open_line = "Gizliorkide satılacak.", "Serbestnane ekildi."
        shapes = (  # The entry or paragraph above the link, or a line glued below it, may retell the private note.
            f"- {hidden}\n  - [[Ek]]\n- {open_line}", f"- {hidden}\n\t- [[Ek|not]]\n\n\t  {hidden}\n- {open_line}",
            f"- {hidden}\n  - {hidden}\n    - [not](Ek.md)\n  - {open_line}", f"{hidden}\n\n- [[Ek]]\n- {open_line}",
            f"{hidden}\n\n1. Kaynak: [[Ek]]\n   {hidden}\n\n   {hidden}\n\n# Yeni\n\n{open_line}",
            f"- {hidden}\n- Kaynak: [[Ek]]\n\n# Yeni\n\n{open_line}",
            f"- [[Ek]]\n> {hidden}\n\n# Yeni\n\n{open_line}",
            f"- [[Ek]]\n\n{hidden}\n\n{open_line}", f"- Serbestlale ekildi.\n- [/] [[Ek]]\n  {hidden}\n- {open_line}",)
        for shape in shapes:
            with self.subTest(shape=shape):
                self.note("knowledge/Sera.md", "# Sera\n\n" + shape)
                sent = self.packets()
                self.assertNotIn("Gizliorkide", sent)
                for word in ("Serbestnane", "Serbestlale"):
                    self.assertEqual(word in sent, word in shape)
    def test_a_sentence_of_a_private_note_stays_local_in_its_copy(self):
        self.note("knowledge/Kayit.md", "# Beş\n\nLacivert çan çiçeği balkonda açtı.", tags=["sensitive"])
        private = {
            "knowledge/Etiket.md": "---\ntags: [sensitive]\n---\n# Bir\n\nMor menekşe saksısı satıldı. Kırmızı lale soğanı kuzey rafta duruyor.",
            "knowledge/Tur.md": "---\ntype: person\n---\n# İki\n\nSarı papatya tarlası güneyde kaldı.",
            "knowledge/Ic.md": "# Üç\n\nBeyaz zambak fidesi pazartesi gelecek. [private]\n\nTuruncu kadife çiçeği herkese açık.",
            "Müşteriler/Ada.md": "# Dört\n\nEflatun leylak dalı salonda kurutuldu."}
        for path, text in private.items():
            self.note(path, text)
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("delete from records where id like 'Müşteriler/%'")  # V3 indexes nothing below such a folder.
        self.note("knowledge/Dis.md", "---\nkind: capture\n---\n# Dış\n\nPembe sardunya yayını herkese açık bir kaynak.")
        self.note("knowledge/Kopya.md", "# Kopya\n\nKırmızı lale soğanı kuzey rafta duruyor.\n\n"
                  "Not: Sarı papatya tarlası güneyde kaldı.\n\nBeyaz zambak fidesi pazartesi gelecek.\n\n"
                  "Eflatun leylak dalı salonda kurutuldu.\n\nLacivert çan çiçeği balkonda açtı.\n\nTuruncu kadife çiçeği herkese açık.\n\n"
                  "Pembe sardunya yayını herkese açık bir kaynak.\n\nYeşil nane saksısı mutfakta büyüyor.")
        sent = self.packets()
        for word in ("lale", "papatya", "zambak", "leylak", "menekşe", "çan çiçeği"):
            self.assertNotIn(word, sent)
        for word in ("kadife", "sardunya", "nane"):  # Not private: another paragraph, a public source, own text.
            self.assertIn(word, sent)
    def test_a_link_to_a_name_with_turkish_capitals_is_resolved(self):
        for name in ("Şehir Planı", "Ölçüm", "knowledge/İş Akışı", "İstanbul Gezisi"):
            self.note(f"{name}.md", "# Taşınma adımları\nKoliler salı günü gelir.\n")
        self.note("knowledge/Ana.md", "Ayrıntı [[Şehir Planı]] notunda.\n\nTartım [[ölçüm]] notunda.\n\n"
                  "Sıra [[İş Akışı]] notunda.\n\nYol [[istanbul gezisi]] notunda.\n\nEksik [[Çatı Planı]] notunda.")
        self.note("knowledge/Kaynakli.md", "Vapur saatleri kaynağından alınır.", sources=["[[istanbul gezisi]]"])
        sent = self.remote_text()
        for word in ("Ayrıntı", "Tartım", "Sıra", "Yol", "Vapur"):
            self.assertIn(word, sent)
        self.assertNotIn("Eksik", sent)
        with self.corpus.read_only() as current:
            self.assertIn("Ayrıntı", " ".join(chunk.text for chunk in current.chunks(remote=True)))
    def test_trash_does_not_compete_with_a_live_source_by_name_or_title(self):
        self.note("knowledge/reference/Source.md", "# Defter\n\nSulama planı açık.")
        self.note("knowledge/Sera.md", "Papatyalar çoğaldı.", sources=["Source.md"])
        self.note("knowledge/Bahce.md", "Menekşeler çoğaldı.", sources=["Defter"])
        self.corpus.refresh()
        trash = self.vault / ".trash"
        trash.mkdir()
        (trash/"Source.md").write_text("---\nvisibility: private\n---\n# Defter\n\nKuzey raftaki orkide satılacak.",
                                       encoding="utf8")
        survey = self.survey()
        self.assertTrue(survey.allows(["knowledge/Sera.md"]))
        self.assertTrue(survey.allows(["knowledge/Bahce.md"]))
        self.assertFalse(survey.allows([], "Kuzey raftaki orkide satılacak."))
        self.assertTrue(self.corpus.search("Papatyalar", remote=True))
    def test_trash_is_compared_only_for_privacy(self):
        sentence = "Kuzey raftaki orkide satılacak."
        self.note("knowledge/Sera.md", "# Sera\n\n" + sentence + "\n\nYeşil nane büyüyor.")
        self.corpus.refresh()
        self.assertTrue(self.corpus.search("orkide", remote=True))
        trash = self.vault / ".trash" / "nested"
        trash.mkdir(parents=True)
        (trash / "Ek.md").write_text("---\nvisibility: private\n---\n" + sentence + "\n\nsilinmişkanarya", encoding="utf8")
        self.assertFalse(self.corpus.search("orkide", remote=True))
        self.assertFalse(self.survey().allows([], sentence))
        self.assertIn("nane", self.packets())
        self.assertFalse(self.corpus.search("silinmişkanarya"))
    def test_unreadable_note_closes_the_current_survey_even_on_the_second_read(self):
        sentence = "Kuzey raftaki orkide satılacak."
        self.note("knowledge/Sera.md", "# Sera\n\n" + sentence)
        self.corpus.refresh()
        hidden = self.vault / "Ek.md"
        hidden.write_text("---\nvisibility: private\n---\n" + sentence, encoding="utf8")
        read = Path.read_bytes
        for fail_after in (0, 1):
            with self.subTest(fail_after=fail_after):
                calls = []
                def guarded(path):
                    if path == hidden:
                        calls.append(path)
                        if len(calls) > fail_after:
                            raise PermissionError()
                    return read(path)
                with patch.object(Path, "read_bytes", guarded):
                    self.assertFalse(self.corpus.search("orkide", remote=True))
                    self.assertFalse(self.survey().allows([], sentence))
        hidden.unlink()
        self.assertTrue(self.corpus.search("orkide", remote=True))
    def test_links_of_an_ordinary_vault_do_not_stop_sharing(self):
        # SETUP.md itself links AGENTS.md and .agents/skills. A link is not entered, and that is no reason to stop.
        self.note("knowledge/Sera.md", "# Sera\n\nKuzey raftaki orkide satılacak.")
        links = [self.vault / name for name in (".agents/skills", "Projeler/kod", "AGENTS.md")]
        for link in links[:2]:
            link.mkdir(parents=True)
            (link / "Ek.md").write_text("Bağın ardındaki not.", encoding="utf8")
        links[2].write_text("Yönlendirici.", encoding="utf8")
        linked, alias, read = [link.lstat() for link in links], corpus.is_alias, Path.read_bytes
        def guarded(path):
            self.assertFalse({path, path.parent} & set(links))
            return read(path)
        with patch.object(corpus, "is_alias", lambda info: any(
                os.path.samestat(info, link) for link in linked) or alias(info)), \
                patch.object(Path, "read_bytes", guarded):
            self.assertIn("orkide", self.packets())
            self.assertTrue(self.survey().allows(["knowledge/Sera.md"], "Kuzey raftaki orkide satılacak."))
    def test_an_ordinary_note_stays_ordinary_in_the_trash(self):
        sentence = "Kuzey raftaki orkide satılacak."
        self.note("knowledge/Sera.md", "# Sera\n\n" + sentence)
        old = self.vault / ".trash" / "Sera eski.md"
        old.parent.mkdir()
        for content, private in (("# Sera\n\n" + sentence, False), (sentence + " [private]", True),
                                 ("---\ntags: [gizli]\n---\n" + sentence, True),
                                 ("---\ntags: [gizli\n---\n" + sentence, True)):
            with self.subTest(content=content):
                old.write_text(content, encoding="utf8")
                self.assertEqual("orkide" in self.packets(), not private)
        old.write_text("x", encoding="utf8")
        body = self.vault / ".trash" / "💪 700-Body" / "Not.md"  # Deleted together with its folder.
        body.parent.mkdir()
        body.write_text(sentence, encoding="utf8")
        self.assertNotIn("orkide", self.packets())
    def test_a_folder_nobody_can_list_closes_the_survey_and_is_named(self):
        sentence = "Kuzey raftaki orkide satılacak."
        self.note("knowledge/Sera.md", "# Sera\n\n" + sentence)
        closed = self.vault / "Kapalı"
        closed.mkdir()
        listing = os.scandir
        def guarded(path):
            if Path(path) == closed:
                raise PermissionError(13, "denied", str(path))
            return listing(path)
        self.assertTrue(self.survey().allows([], sentence))
        with patch.object(os, "scandir", guarded):
            survey = self.survey()
            self.assertNotIn("orkide", self.packets())
        self.assertFalse(survey.allows([], sentence))
        self.assertEqual(survey.unread, "Kapalı")
    def test_a_sentence_in_a_status_field_or_below_a_name_field_stays_local(self):
        self.note("knowledge/Durum.md", "---\nvisibility: private\ndurum: Nergis soğanı gizlice söküldü\n---\nx")
        self.note("knowledge/Cizgi.md", "---\nproject: Bahçe\nSümbül saksısı gizlice taşındı\n---\nx [private]")
        self.note("knowledge/Kopya.md", "# Kopya\n\nNergis soğanı gizlice söküldü.\n\nSümbül saksısı gizlice taşındı.\n\n"
                  "Yeşil nane saksısı mutfakta büyüyor.")
        sent = self.packets()
        for word in ("Nergis", "Sümbül"):
            self.assertNotIn(word, sent)
        self.assertIn("nane", sent)
    def test_folder_exclusions_count_before_the_next_sync(self):
        self.note("300-Projects/Sera/Plan.md", "# Sera\n\nserakanarya sulama")
        self.note("300-Projects/Depo/Plan.md", "# Depo\n\ndepokanarya sayım")
        self.corpus.refresh()
        chunk = self.key("depokanarya")
        service = Broker(self.corpus, ToolsRead(self.corpus))
        self.assertTrue(service.packet([chunk.id]))
        self.assertTrue(service.guard())
        for name, content in (("index.json", {"excluded_dirs": ["depo"]}),
                              ("index-root.json", {"root_excluded_dirs": ["300-Projects"]})):
            with self.subTest(setting=name):
                file = self.state / name
                file.write_text(json.dumps(content), encoding="utf-8")
                self.assertFalse(ToolsRead(self.corpus).packet([chunk.id]))
                self.assertFalse(service.guard())
                self.assertNotIn("depokanarya", self.packets())
                file.unlink()
        self.assertIn("depokanarya", self.packets())
    def test_a_link_to_a_name_with_a_dot_is_resolved(self):
        self.note("26.12 toplantısı.md", "# Gündem\nKoliler salı günü gelir.")
        self.note("knowledge/v3.2 planı.md", "# Sürüm\nEşik haftalık ölçülür.")
        self.note("knowledge/Ana.md", "Karar [[26.12 toplantısı]] notunda.\n\n"
                  "Ayrıntı [[knowledge/v3.2 planı]] notunda.\n\nEksik [[27.12 toplantısı]] notunda.")
        self.note("knowledge/Kaynakli.md", "Sulama eşiği kaynağından alınır.", sources=["[[knowledge/v3.2 planı]]"])
        sent = self.remote_text()
        for word in ("Karar", "Ayrıntı", "Sulama"):
            self.assertIn(word, sent)
        self.assertNotIn("Eksik", sent)
    def test_a_dot_in_a_link_never_leads_to_a_note_titled_with_its_first_half(self):
        self.note("knowledge/Yirmi.md", "# 27\nKoliler salı günü gelir.")
        self.note("knowledge/Gun.md", "# 28.12 toplantısı\nEşik haftalık ölçülür.")
        self.note("knowledge/Ana.md", "Eksik [[27.12 toplantısı]] notunda.\n\nKarar [[28.12 toplantısı]] notunda.")
        sent = self.remote_text()
        self.assertNotIn("Eksik", sent)
        self.assertIn("Karar", sent)
    def test_a_file_beside_the_note_of_the_same_name_does_not_withhold_the_line(self):
        self.note("knowledge/Rapor.md", "# Rapor\nKoliler salı günü gelir.")
        self.note("knowledge/Ana.md", "Karar ![[Rapor.pdf]] dosyasında.\n\nEksik [[Rapor.12 taslağı]] notunda.")
        self.note("knowledge/Kaynakli.md", '---\nsources: ["Rapor.pdf"]\n---\nVana kapalı kalır.')
        sent = self.remote_text()
        self.assertIn("Karar", sent)
        self.assertIn("Vana kapalı kalır.", sent)
        self.assertNotIn("Eksik", sent)
    def test_a_link_meets_a_file_name_written_with_split_letters(self):
        from unicodedata import normalize
        self.note(normalize("NFD", "projects/Gümüş Şehir.md"), "# Gündem\nKoliler salı günü gelir.")
        self.note("knowledge/Ana.md", "Karar [[Gümüş Şehir]] notunda.\n\n"
                  "Ayrıntı [[projects/Gümüş Şehir]] notunda.\n\nEksik [[Gümüş Çatı]] notunda.")
        sent = self.remote_text()
        for word in ("Karar", "Ayrıntı"):
            self.assertIn(word, sent)
        self.assertNotIn("Eksik", sent)
    def test_a_stored_title_follows_its_note(self):
        self.note("knowledge/Lale.md", "# Lale\n\nSoğan dikildi.")
        self.note("knowledge/Kayitsiz.md", "# Kayıtsız\n\nSoğan.")
        def shown(rel="knowledge/Lale.md"):
            return self.survey().allows([rel])
        self.assertTrue(shown())
        (self.vault / "knowledge/Lale.md").write_text("# Lale\n\nÖneri uygulandı.", encoding="utf-8")
        self.assertTrue(shown())  # An applied suggestion changes its note.
        for text in ("---\nvisibility: private\n---\nx", "---\ntag: sensitive\n---\nx", "x [kaydetme]", "---\n: [\n---\nx"):
            with self.subTest(text=text):
                (self.vault / "knowledge/Lale.md").write_text(text, encoding="utf-8")
                self.assertFalse(shown())
        self.note("knowledge/Lale.md", "# Lale", remote_allowed=False)
        self.assertFalse(shown())
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("delete from records where id='knowledge/Kayitsiz.md'")
        self.assertFalse(shown("knowledge/Kayitsiz.md"))
        self.assertFalse(shown(None))
    def survey(self, **kwargs):
        return corpus.Permissions(self.vault, self.state, engine_root=ENGINE).survey(**kwargs)
    def test_a_hand_written_homepage_list_is_followed_instead_of_ending_the_run(self):
        (self.vault / ".beyin-remote.json").write_text('{"local_only_folders":["Depo"]}', encoding="utf-8")
        self.note("Depo/Plan.md", "# Plan\n\ndepokanarya sayım")
        self.note("knowledge/Vana.md", "# Vana\n\nvanakanarya sulama")
        for name, value in dict(Yerel="[Depo/Plan.md]", Acik="[knowledge/Vana.md]", Bozuk="[Yok.md]", Bos="").items():
            self.note(f"knowledge/{name}.md", f"---\nhomepage_dependencies: {value}\n---\n# {name}\n\n{name}kanarya sulama")
        sent = self.packets()
        self.assertEqual([name for name in ("Yerel", "Acik", "Bozuk", "Bos") if name + "kanarya" in sent], ["Acik", "Bos"])
        survey = self.survey()
        self.assertEqual([survey.allows([f"knowledge/{name}.md"]) for name in ("Yerel", "Acik", "Bozuk")], [False, True, False])
    def test_a_stored_sentence_needs_a_known_place_and_open_origins(self):
        self.note("knowledge/Kok.md", "# Kök\n\nSoğan dikildi.")
        self.note("knowledge/Dal.md", "# Dal\n\nFide büyüdü.\n\nRafta [[Kok]] duruyor.", sources=["Kok.md"])
        self.note("knowledge/Halka1.md", "# Bir", sources=["Halka2.md"])
        self.note("knowledge/Halka2.md", "# İki", sources=["Halka1.md"])
        self.note("knowledge/Kayip.md", "# Kayıp", sources=["https://example.invalid/x"])
        def shown(refs, *texts, **kwargs):
            return self.survey().allows(refs, *texts, **kwargs)
        self.assertTrue(shown(["knowledge/Dal.md"], "Fide büyüdü"))
        self.assertTrue(shown([], "Yalnız sohbetten gelen konu"))
        for refs in (None, [None], ["knowledge/Yok.md"], ["knowledge/Halka1.md"], ["knowledge/Kayip.md"], [{}], ["../dis.md"]):
            with self.subTest(refs=refs):
                self.assertFalse(shown(refs, "Fide büyüdü"))
        self.note("knowledge/Ozel.md", "---\nvisibility: private\n---\nKuzey raftaki orkide satılacak.")
        self.assertFalse(shown([], "Karar: kuzey raftaki orkide satılacak"))
        self.assertTrue(shown([], "Kuzey raftaki lale satılacak"))
        self.note("850-Companion/Core.md", "- Şehir · Lüleburgaz merkez")
        self.assertTrue(shown([], "Lüleburgaz merkez gezisi"))
        self.assertFalse(shown([], "Lüleburgaz merkez gezisi", outward=True))
        self.note("knowledge/Kok.md", "# Kök\n\nSoğan dikildi. [private]")
        self.assertFalse(shown(["knowledge/Dal.md"], "Fide büyüdü"))
        (self.vault / ".beyin-remote.json").write_text("{", encoding="utf-8")
        self.assertFalse(shown([], "Yalnız sohbetten gelen konu"))
    def test_a_line_withheld_since_the_refresh_does_not_answer_a_search(self):
        self.note("knowledge/Sera.md", "# Sera\n\nKuzey raftaki orkide satılacak.\nVana iki kez kontrol edildi.")
        self.corpus.refresh()
        self.assertTrue(self.corpus.search("orkide", remote=True))
        self.note("knowledge/Ozel.md", "---\nvisibility: private\n---\nKuzey raftaki orkide satılacak.")
        self.assertFalse(self.corpus.search("orkide", remote=True))
        hit, = self.corpus.search("vana orkide", remote=True)
        self.assertNotIn("orkide", hit.text)
    def test_only_the_lines_that_were_read_decide_over_a_stored_sentence(self):
        rel = "knowledge/Sera.md"
        file = self.note(rel, "# Sera\n\nVana iki kez kontrol edildi.\nKuzey raftaki orkide satılacak.\nRafta [[Ek]] duruyor.")
        self.note("knowledge/Ek.md", "# Ek")
        ref = dict(path=rel, start=3, end=5, source_hash=hashlib.sha256(file.read_bytes()).hexdigest())
        ways = dict(all=ref, sent=dict(ref, sent=[0]), text=dict(ref, text="Vana iki kez kontrol edildi."),
                    link=dict(ref, sent=[0, 2]), changed=dict(ref, source_hash="0" * 64))
        def answers():
            survey = self.survey()
            return {name: survey.allows([value]) for name, value in ways.items()}
        self.assertEqual(answers(), dict.fromkeys(ways, True))
        self.note("knowledge/Ozel.md", "---\nvisibility: private\n---\nKuzey raftaki orkide satılacak.")
        self.assertEqual(answers(), dict(all=False, sent=True, text=True, link=True, changed=True))
        self.note("knowledge/Ek.md", "# Ek", remote_allowed=False)
        self.assertEqual(answers(), dict(all=False, sent=True, text=True, link=False, changed=True))
    def test_a_line_beside_a_private_or_lost_link_decides_over_a_stored_sentence(self):
        rel = "knowledge/Sera.md"
        file = self.note(rel, "# Sera\n\nRafta [[Defter]] duruyor.\n\nVana iki kez kontrol edildi.\n\nKaynak: [[Ek]]")
        ek, defter = self.note("knowledge/Ek.md", "# Ek"), self.note("knowledge/Defter.md", "# Defter")
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        paragraph, shelf = (dict(path=rel, start=n, end=n, source_hash=digest) for n in (5, 3))
        def answers():
            survey = self.survey()
            return [survey.allows([ref]) for ref in (paragraph, shelf)]
        self.assertEqual(answers(), [True, True])
        self.note("knowledge/Ek.md", "# Ek", remote_allowed=False)
        self.assertEqual(answers(), [False, True])
        self.note("knowledge/Ek.md", "# Ek")
        defter.unlink()
        self.assertEqual(answers(), [True, False])
    def test_a_kept_sentence_and_a_second_name_of_a_file_are_asked_too(self):
        rel = "knowledge/Sera.md"
        file = self.note(rel, "# Sera\n\nYeni metin.")
        old = dict(path=rel, start=3, end=3, source_hash="0" * 64, text="Kuzey raftaki orkide satılacak.")
        self.assertTrue(self.survey().allows([old]))
        self.note("knowledge/Ozel.md", "---\nvisibility: private\n---\nKuzey raftaki orkide satılacak.")
        self.assertFalse(self.survey().allows([old]))
        self.assertTrue(self.survey().allows([rel]))
        os.link(file, self.base / "ikinci.md")
        self.assertFalse(self.survey().allows([rel]))
    def test_a_file_written_a_moment_ago_is_read_again(self):
        from dataclasses import replace
        self.note("knowledge/Saat.md", "# Saat")
        source = corpus.Permissions(self.vault, self.state, engine_root=ENGINE)
        key = str(source.vault / "knowledge/Saat.md")
        self.assertFalse(source.note("knowledge/Saat.md").settled)
        corpus._NOTES[key] = replace(corpus._NOTES[key], title="Eski")
        self.assertEqual(source.note("knowledge/Saat.md").title, "Saat")
        with patch.object(corpus.time, "time_ns", return_value=corpus.time.time_ns() + 10**10):
            source.note("knowledge/Saat.md")
        corpus._NOTES[key] = replace(corpus._NOTES[key], title="Bellek")
        self.assertEqual(source.note("knowledge/Saat.md").title, "Bellek")
        self.note("knowledge/Saat.md", "# Yeni saat")
        self.assertEqual(source.note("knowledge/Saat.md").title, "Yeni saat")
    def test_status_counters_and_navigation_edges_are_not_derivatives(self):
        perf = "🌙 860-Ruya/Performans.md"
        center = "🌙 860-Ruya/Bekleyen Öneriler.md"
        self.note(perf,"- 2026-03-12 10.20 · 0.3.0 · tamamlandı · kart 5 · Jev istekleri 41")
        self.note(center,"- b9371661463e1adc · Portakalbahçesi yeni çiçek açtı")
        self.note("tasks/Mirror.md","Portakalbahçesi yeni çiçek açtı")
        self.note("tasks/Extract.md","Mevsimliközet yazıldı.\n\nKaynak: [[Mirror]]")
        self.note("knowledge/Index.md","# Katılımcılar\n\n[[Mirror]]\n[[Extract]]\n[[New]]")
        self.note("knowledge/New.md","Meşruduyuru raporu tamamlandı.\n\n[[Index]]")
        self.note("tasks/Sibling.md","Kataloggüncellemesi tamamlandı. [[Index]] ile devam.")
        self.note("daily/2026-01-01.md","Sabahgünlüğü tamamlandı. [[Index]] açık.")
        self.note("receipts/abcd.md","Raporluörnek tamamlandı.",refs=["tasks/Sibling.md"])
        self.note("850-Companion/Threads.md","Farklı konular tamamlandı. [[Index]]")
        self.note("tasks/Meta.md","Gerçektürev alındı.",sources=["tasks/Mirror.md"])
        self.note("tasks/Chain.md","Zincirtürev alındı.",source_note="tasks/Meta.md")
        self.corpus.history = self.base/"history"
        corpus.remember_center(self.vault,self.corpus.history)
        # Legacy installations before the fix stored the generic status as a fingerprint.
        signal = corpus.sha("tamamlandı".encode())
        with closing(sqlite3.connect(self.corpus.history/"center-fingerprints.sqlite3")) as db,db:
            db.execute("INSERT OR IGNORE INTO phrases VALUES(?,?,?)",(signal,1,signal))
        for _ in range(2):
            self.corpus.refresh()
            for word in ("Portakalbahçesi","Mevsimliközet","Gerçektürev","Zincirtürev"):
                self.assertFalse(self.corpus.search(word))
            for word in ("Meşruduyuru","Kataloggüncellemesi","Sabahgünlüğü","Raporluörnek","Katılımcılar","Farklı"):
                self.assertTrue(self.corpus.search(word))
            self.assertTrue(self.corpus.search("Meşruduyuru",remote=True))
    def test_existing_reader_opens_during_writer_transaction(self):
        self.note("knowledge/Current.md", "# Test\n\ntransactionfixture")
        self.corpus.refresh()
        self.corpus.db.execute("BEGIN IMMEDIATE")
        # A second process would similarly get the last committed snapshot.
        self.addCleanup(self.corpus.db.rollback)
        with closing(Corpus(self.vault, self.state, self.base / "test-index.sqlite3", engine_root=ENGINE)) as reader:
            self.assertTrue(reader.search("transactionfixture"))
    def test_like_wildcards_in_links_never_match_other_notes(self):
        self.note("knowledge/proje-a.md", "# Plan\n\nHalka açık proje notu.\n")
        self.note("knowledge/gercek_not.md", "# Gerçek\n\nAlt çizgili açık not.\n")
        self.note("knowledge/Ozet.md", "# Özet\n\n"
                  "Eksik [[proje_a|GIZLI_ALT_CIZGI]] özeti.\n\n"
                  "Eksik [[proje%a|GIZLI_YUZDE]] özeti.\n\n"
                  "Açık [[proje-a|ACIK_TIRE]] özeti.\n\n"
                  "Açık [[gercek_not|ACIK_ALT_CIZGI]] özeti.\n")
        self.corpus.refresh()
        sent = self.remote_text()
        for leaked in ("GIZLI_ALT_CIZGI", "GIZLI_YUZDE"):
            self.assertNotIn(leaked, sent)
        for allowed in ("ACIK_TIRE", "ACIK_ALT_CIZGI"):
            self.assertIn(allowed, sent)
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/Ozet.md'").fetchone()
        self.assertEqual(self.corpus._link_targets(doc, "proje_a"), [])
        self.assertEqual(self.corpus._link_targets(doc, "proje%a"), [])
        self.assertEqual([r["path"] for r in self.corpus._link_targets(doc, "gercek_not")], ["knowledge/gercek_not.md"])
class RelatedLimit(VaultFixture):
    def setUp(self):
        super().setUp()
        self.corpus = self.enterContext(closing(
            Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE)))
        self.broker = Broker(self.corpus, ToolsRead(self.corpus))
        self.note("knowledge/Plan.md", "Sulamatakvimi için [[Sera]] ve [[Bahce]] kayıtlarına bak.")
        self.note("knowledge/Sera.md", "Serada sulama sabah yapılacak.")
        self.note("knowledge/Bahce.md", "Bahçede program haftalık.")
        self.corpus.refresh()
        self.doc_id = self.corpus.search("Sulamatakvimi", 1)[0].doc_id
    def related(self, limit):
        request = dict(tool="related", doc_id=self.doc_id, limit=limit, question="Hangi bağlantılar var?",
                       query="", other_id="", start=0, offset=0, mode="hybrid")
        state = research._ArchiveState(log=lambda *a, **kw: None, stop=lambda: False,
                                       budgets=research._resolve_budgets({}))
        result, = research._execute_tool_requests([request], role=research.RESEARCHER_A, phase="independent", turn=1,
            tool=self.broker.call, state=state,)
        self.assertTrue(result["ok"], result)
        return result
    def test_only_the_requested_number_of_links_is_shown(self):
        self.assertEqual((len(self.related(2)['data']['hits']), len(self.related(1)['data']['hits'])), (2, 1))
        self.assertTrue(self.broker.guard())
    def test_default_and_oversized_requests_remain_usable(self):
        for limit in (0, -1, 100):
            with self.subTest(limit=limit):
                result = self.related(limit)
                self.assertEqual(len(result["data"]["hits"]), 2)
                if limit <= 0:
                    self.assertNotIn("limit", result["args"])
                else:
                    self.assertEqual(result["args"]["limit"], 30)
        self.assertTrue(self.broker.guard())
    def test_revalidation_repeats_the_limited_query(self):
        hit, = self.related(1)["data"]["hits"]
        self.assertTrue(self.broker.guard())
        name = "Sera" if hit["doc_id"] == self.corpus.search("sabah", 1)[0].doc_id else "Bahce"
        self.note(f"knowledge/{name}.md", "Program değişti.")
        self.assertFalse(self.broker.guard())

class RelativeLinks(VaultFixture):
    def setUp(self):
        super().setUp()
        self.corpus = self.enterContext(closing(
            Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE)))
    def linked_paths(self, source):
        chunks = {chunk.id: chunk.path for chunk in self.corpus.chunks()}
        focus = [ident for ident, path in chunks.items() if path == source]
        lanes = ranking._local(self.corpus, None, focus, ())[1]
        self.assertTrue(lanes)
        return {chunks[ident] for lane in lanes.values() for ident in lane["links"]}
    def test_sibling_file_takes_precedence_over_distant_namesakes(self):
        self.note("Sera/Odak.md", "# Odak\n\nGüncel [plan](Plan.md#ilk) burada.")
        for folder in ("Sera", "Bostan"):
            self.note(f"{folder}/Plan.md", "# Takvim\n\nSulama sabah yapılacak.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Sera/Plan.md"})
        self.assertEqual(self.linked_paths("Sera/Plan.md"), {"Sera/Odak.md"})
        self.assertEqual(self.linked_paths("Bostan/Plan.md"), set())
    def test_explicit_relative_paths_disambiguate_both_directions(self):
        self.note("Sera/Gun/Odak.md", "# Odak\n\n[plan](../Yeni%20Plan.md#ilk) ve [saat](./Saat.md)")
        for folder in ("Sera", "Bostan"):
            self.note(f"{folder}/Yeni Plan.md", "# Takvim\n\nSulama sabah yapılacak.")
            self.note(f"{folder}/Gun/Saat.md", "# Saatler\n\nKontrol saati belirlendi.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Gun/Odak.md"), {"Sera/Yeni Plan.md", "Sera/Gun/Saat.md"})
        self.assertEqual(self.linked_paths("Sera/Yeni Plan.md"), {"Sera/Gun/Odak.md"})
        self.assertEqual(self.linked_paths("Bostan/Yeni Plan.md"), set())
    def test_exact_folder_beats_a_suffix_but_two_exact_paths_stay_ambiguous(self):
        self.note("Sera/Odak.md", "# Odak\n\n[[Program/Saat]] ve [[Program/Plan]] kayıtları.")
        for path in ("Program/Saat", "Arsiv/Program/Saat", "Program/Plan", "Sera/Program/Plan"):
            self.note(path + ".md", "# Kayıt\n\nProgram güncellendi.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Program/Saat.md"})
    def test_missing_relative_target_does_not_fall_back_to_a_distant_basename(self):
        self.note("Sera/Gun/Odak.md", "# Odak\n\nTakvim kaydı.\n\n[plan](../Plan.md)")
        self.note("Bostan/Plan.md", "# Program\n\nSulama akşam yapılacak.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Bostan/Plan.md"), set())
