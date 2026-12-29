"""Synthetic read-only source and compare-and-swap tests for the local dashboard."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
sys.path.extend(map(str, (HERE, HERE.parents[1] / "ruya", HERE.parent / "research")))
import datetime as _dt
from copy import deepcopy
from datetime import timedelta
from unittest import TestCase
from unittest.mock import Mock
import center, monthly_auto as auto, ruya_settings, strategy, weekly_auto as w

def save(file, value):
    file.write_text(json.dumps(value), encoding="utf-8")

class CenterTests(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.private, self.vault, self.trial, self.project = (root / k for k in ("private", "vault", "trial", "project"))
        for p in (self.vault, self.private, self.trial, self.project):
            p.mkdir()
        self.now = datetime(2028, 12, 31, 17, tzinfo=timezone.utc)
        # The state folder is the trial folder in this suite.
        with closing(sqlite3.connect(self.trial / "memory.sqlite3")) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY, payload TEXT)")
        self.args = dict(vault=self.vault, private=self.private, trial=self.trial, state=self.trial,
                         project=self.project, now=self.now, first={"monthly": date(2029, 2, 1)})
        self.enterContext(patch.object(center, "_ENGINE", os.environ["BEYIN_ENGINE_ROOT"]))
        self.enterContext(patch.object(center.ozet, "tam_suzgec", return_value=True))
        self.enterContext(patch.object(center.ozet, "gizli_var", return_value=False))
    def all_pages(self):
        return "\n".join(center.render(**self.args).values())
    def source(self, rel, text="Yaprak ölçüldü.", **fields):
        """A real note with its V3 record."""
        file = self.vault / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        with closing(sqlite3.connect(self.trial / "memory.sqlite3")) as db, db:
            db.execute("INSERT OR REPLACE INTO records VALUES(?,?)",
                       (rel, json.dumps(dict(source=rel, kind="note", visibility="internal", **fields))))
        return file
    chat = "c" * 64  # The ID of a chat message, the only evidence of the topics below.
    def weekly(self, day="2028-12-31", status="ok", confidence="high", **counts):
        path = self.private / f"weekly-{day}"
        path.mkdir()
        summary = dict(proposals=1, open=1, uncertain=0, selected_messages=7, selected_notes=4)
        save(path / "status.json", dict(mode="weekly", scheduled_for=day, period_end=day,
             start=day + "T12:00:00+00:00", status=status, report="https://example.invalid", counts=summary | counts))
        save(path / "packet.json", dict(batch="a" * 64, notes={"secret": "PrivateNote"},
             automation=dict(messages=[self.chat], mapping={}),
             candidates=[dict(topic="Saksı", reason="PrivateReason", confidence=confidence,
                              kind="learning", source_ids=[self.chat]),
                         dict(topic="password: PrivateValue", confidence="high", kind="open", source_ids=[self.chat])]))
        save(path / "sources.json", {"n": "PrivateSource"})
        save(path / "coverage.json", dict(scope=dict(jev=dict(status="ok", eligible=7, attempted=6, scored=5,
             failed=1, flagged=2, astra=4, caught=2, missed=1, unmeasured=1, requests=2, usage={})),
             usage=[dict(input_tokens=17, cached_input_tokens=12, output_tokens=3)]))
        (path / "REPORT.md").write_text("PrivateReport")
        return path
    def record_packet(self, path, version, **counts):
        status = json.loads((path / "status.json").read_bytes())
        status["version"] = version
        status["counts"].update(counts, packet_sha256=sha256((path / "packet.json").read_bytes()).hexdigest())
        save(path / "status.json", status)
    def test_an_unreadable_note_is_named_where_every_text_turns_hidden(self):
        self.weekly()
        locked = self.source("knowledge/Kilitli.md")
        self.assertNotIn("tamamlanamadı", center.render(**self.args)[center.HOME])
        read = Path.read_bytes
        def guarded(path):
            if path == locked:
                raise PermissionError(13, "denied", str(path))
            return read(path)
        with patch.object(Path, "read_bytes", guarded):
            home = center.render(**self.args)[center.HOME]
        self.assertEqual(home.count("Gizlilik taraması tamamlanamadı"), 1)
        self.assertIn("knowledge/Kilitli.md", home)
    def test_report_link_tracks_its_sources_without_rewriting_an_old_report(self):
        path = self.weekly(selected_notes=1)
        report = path / "REPORT.md"
        rel = "knowledge/Sera.md"
        self.source(rel)
        save(path / "sources.json", dict(notes={"n": dict(path=rel)}))
        previous = {p: p.read_bytes() for p in path.iterdir()}
        self.assertIn(report.as_uri(), center.render(**self.args)[center.HOME])
        self.source(rel, remote_allowed=False)
        pages = self.all_pages()
        self.assertNotIn(report.as_uri(), pages)
        self.assertIn("Saksı", pages)  # Independent chat decision.
        self.assertEqual(previous, {p: p.read_bytes() for p in path.iterdir()})
    def report(self, *sources):
        """A finished monthly report over real notes."""
        folder = self.private / "monthly-2028-12-01"
        folder.mkdir()
        (folder / "REPORT.md").write_text("Damla hattı bitti, sırada gübre planı var.", encoding="utf-8")
        save(folder / "sources.json", dict(notes={f"n{i}": dict(
            path=rel, source_hash=sha256((self.vault / rel).read_bytes()).hexdigest()) for i, rel in enumerate(sources)}))
        save(folder / "status.json", dict(mode="monthly", scheduled_for="2028-12-01", period_end="2028-11-30",
             start="2028-12-01T12:00:00+00:00", status="ok", counts=dict(goals=2, stalled=1, patterns=0, lessons=1)))
        save(folder / "coverage.json", dict(usage=[]))
        return folder / "REPORT.md"
    def linked(self, report):
        """Refresh the center as the runner does. Says whether the report is linked, and proves it was not touched."""
        before = report.read_bytes()
        with self.edits():
            self.assertEqual(center.refresh(**self.args)["written"], 7)
        self.assertEqual(report.read_bytes(), before)
        page = center.render(**self.args)[center.MONTH]
        withheld = "Rapor yerinde duruyor: monthly-2028-12-01/REPORT.md" in page
        self.assertEqual(report.as_uri() in page, not withheld)
        return not withheld
    def test_a_report_is_withheld_only_while_a_source_is_private_and_never_changed(self):
        rel, text = "knowledge/Sera.md", "Damla hattı ölçüldü."
        file = self.source(rel, text)
        self.source("knowledge/Bahce.md")
        report = self.report(rel, "knowledge/Bahce.md")
        self.assertTrue(self.linked(report))
        for private in ("---\nremote_allowed: false\n---\n" + text, text + " [private]", "#gizli\n\n" + text, "---\ntags: [sera\n---\n" + text):
            with self.subTest(private=private):  # The last one is a frontmatter somebody is still typing.
                file.write_text(private, encoding="utf-8")
                self.assertFalse(self.linked(report))
                file.write_text(text, encoding="utf-8")
                self.assertTrue(self.linked(report))
    def test_what_the_user_does_with_a_report_or_an_ordinary_source_keeps_its_link(self):
        file = self.source("knowledge/Sera.md", "Damla hattı ölçüldü.")
        report = self.report("knowledge/Sera.md")
        sentence = report.read_text(encoding="utf-8")
        self.source("Gunluk.md", sentence, remote_allowed=False)  # Pasted into a private diary.
        self.assertTrue(self.linked(report))
        report.write_text(sentence + "\n\nKendi notum.", encoding="utf-8")
        self.assertTrue(self.linked(report))
        (self.vault / "Arsiv").mkdir()
        file.rename(self.vault / "Arsiv/Sera.md")
        self.assertTrue(self.linked(report))
        (self.vault / ".beyin-remote.json").write_text('{"local_only_folders":["Arsiv"]}', encoding="utf-8")
        self.assertFalse(self.linked(report))  # The same note under a new name, in a folder that stays local.
    def test_a_report_without_a_link_does_not_turn_counters_into_center_text(self):
        from corpus import Exclusions, remember_center
        self.source("knowledge/Sera.md", remote_allowed=False)
        report = self.report("knowledge/Sera.md")
        folder = self.vault / center.ROOT
        folder.mkdir()
        for gone in (False, True):
            with self.subTest(gone=gone):
                if gone:
                    report.unlink()
                pages = center.render(**self.args)
                self.assertIn("1 duraklama", pages[center.MONTH])
                for title in (center.HOME, center.MONTH):
                    (folder / f"{title}.md").write_text(pages[title], encoding="utf-8")
                remember_center(self.vault, self.trial)
                source = SimpleNamespace(vault=self.vault, history=self.trial, chosen=False, file_bytes=lambda rel: (
                    self.vault / rel).read_bytes())
                seen = Exclusions(source, center_only=True)
                self.assertFalse(seen.echoes("Bugün serada 1 duraklama var.", seen.center))
    def test_separation_links_rates_and_unknowns(self):
        path = self.weekly()
        pages = center.render(**self.args)
        self.assertEqual(len(pages), 7)
        merged = "\n".join(pages.values())
        for forbidden in ("Private", "example.invalid", "packet.json", "sources.json", "password"):
            self.assertNotIn(forbidden, merged)
        self.assertIn((path / "REPORT.md").as_uri(), pages["Rüya Merkezi"])
        self.assertIn("Saksı", pages["Bekleyen Öneriler"])
        self.assertIn("2029-02-01", pages["Rüya Merkezi"])
        for number in ("2/3", "2/5", "5/7", "17", "12", "3", "ölçülmedi"):
            self.assertIn(number, pages["Performans"])
        self.assertIn("ölçülemedi", center.rate(0, 0))
    def test_failed_attempt_packet_cannot_surface_in_later_success(self):
        path = self.weekly()
        status = json.loads((path / "status.json").read_text())
        status["version"] = "0.5.0"
        for marker in (None, "0"*64, sha256((path/"packet.json").read_bytes()).hexdigest()):
            status["counts"]["packet_sha256"] = marker
            save(path / "status.json", status)
            pages = center.render(**self.args)
            self.assertEqual("Saksı" in pages["Bekleyen Öneriler"], bool(marker and marker != "0"*64))
    def test_weekly_distinguishes_unclear_tasks_from_low_confidence_proposals(self):
        path = self.weekly(selected_messages=0)
        packet = json.loads((path / "packet.json").read_bytes())
        packet["audit"] = [dict(disposition=state) for state in ("uncertain", "tracked", "uncertain")]
        save(path / "packet.json", packet)
        self.record_packet(path, "0.5.3")
        save(path/"coverage.json", dict(scope=dict(chat_status="ok", messages_seen=0), usage=[]))
        page = center.render(**self.args)[center.WEEK]
        self.assertIn("0 belirsiz öneri", page)
        self.assertIn("Belirsiz iş satırı 2/3", page)
        self.assertIn("İncelemeye uygun sohbet iletisi yok", page)
        save(path/"packet.json", dict(packet, audit=[]))
        pages = center.render(**self.args)
        self.assertNotIn("Belirsiz iş satırı", pages[center.WEEK])
        self.assertIn("karar paketi doğrulanamadı", pages[center.PENDING])
        self.record_packet(path, "0.5.3")
        pages = center.render(**self.args)
        self.assertIn("Denetlenecek iş satırı yok", pages[center.WEEK])
        self.assertNotIn("karar paketi doğrulanamadı", pages[center.PENDING])
        self.record_packet(path, "0.5.3", audit_total=1, audit_uncertain=2)
        self.assertIn("Denetlenecek iş satırı yok", center.render(**self.args)[center.WEEK])
    def test_invalid_packet_bytes_are_not_an_empty_audit(self):
        path = self.weekly()
        for raw in (b"{", b'{"audit": []}'):
            (path/"packet.json").write_bytes(raw)
            self.record_packet(path, "0.5.3")
            pages = center.render(**self.args)
            self.assertIn("karar paketi doğrulanamadı", pages[center.PENDING])
            self.assertNotIn("Denetlenecek iş satırı yok", pages[center.WEEK])
    def test_weekly_chat_unknown_and_partial_coverage(self):
        path = self.weekly()
        status = json.loads((path/"status.json").read_text())
        status["counts"].update(selected_messages=2, chat_status="ok", audit_total=0, audit_uncertain=0)
        save(path/"status.json", status)
        for scope, expected in [(dict(messages_seen=5), "Seçilen ileti 2/5"),
                (dict(chat_status="ok"), "Sohbet kapsamı bilinmiyor"),
                (dict(chat_status="ok", messages_seen=0), "Sohbet kapsamı bilinmiyor"),
                (dict(chat_status="ok", messages_seen=2, skipped_links=1), "Sohbet kapsamı eksik"),
                (dict(chat_status="ok", messages_seen=5, skipped={"messages_budget":3}), "Bütçe dışında 3")]:
            save(path/"coverage.json", dict(scope=scope, usage=[]))
            page = center.render(**self.args)[center.WEEK]
            self.assertIn(expected, page)
            self.assertIn("Denetlenecek iş satırı yok", page)
        status["counts"].update(selected_messages=0, chat_status=None)
        save(path/"status.json", status)
        for scope, expected in [(dict(messages_seen=0), "Sohbet kapsamı bilinmiyor"),
                (dict(chat_status="ok", messages_seen=0, skipped_private=2), "Sohbet kapsamı eksik"),
                (dict(chat_status="ok", messages_seen=2, skipped={"messages_filtered":2}), "Filtrelenen 2"),
                (dict(chat_status="ok", messages_seen=2, skipped={"messages_assistant_only":2}), "Yalnız asistan")]:
            save(path/"coverage.json", dict(scope=scope, usage=[]))
            page = center.render(**self.args)[center.WEEK]
            self.assertIn(expected, page)
            self.assertNotIn("uygun sohbet iletisi yok", page)
    def test_notes_only_does_not_imply_empty_chat_window(self):
        path = self.weekly(audit_total=4, audit_uncertain=1)
        save(path/"coverage.json", dict(scope=dict(chat_status="PrivateError", messages_seen=0), usage=[]))
        (path/"packet.json").unlink()
        page = center.render(**self.args)[center.WEEK]
        self.assertIn("Sohbet kapsamı eksik", page)
        self.assertIn("Belirsiz iş satırı 1/4", page)
        self.assertNotIn("PrivateError", page)
        self.assertNotIn("ileti yok", page)
    def test_disabled_jev_and_partial_usage(self):
        row = dict(status="disabled",eligible=7,scored=0,flagged=0,astra=2,caught=0,missed=0,
                   unmeasured=2, usage={}, requests=0)
        self.assertIn("kapalı", center._jev(row))
        self.assertIn("yakalama ölçülemedi", center._jev(row))
        row.update(status="partial", requests=2, usage_reports={"input_tokens":1}, usage={"input_tokens":9999})
        self.assertNotIn("9999", center._jev(row))
        self.assertIn("kısmi", center._jev(row))
        row.update(usage_reports=None)
        self.assertNotIn("9999", center._jev(row))
    def test_low_confidence_repeat_does_not_hide_prior_pending_candidate(self):
        older = self.weekly("2028-12-24")
        self.record_packet(older, "0.5.4")
        self.record_packet(self.weekly(confidence="low"), "0.5.4")
        pages = center.render(**self.args)
        self.assertIn("2028-12-24](%s) · Saksı" % (older/"REPORT.md").as_uri(), pages[center.PENDING])
        self.assertEqual(pages[center.PENDING].count("Saksı"), 1)
    def test_failed_status_never_reads_report_or_packet(self):
        self.weekly(status="failed")
        merged = self.all_pages()
        self.assertNotIn("Saksı", merged)
        self.assertNotIn("REPORT.md", merged)
        self.assertIn("başarısız", merged)
    def test_a_run_nobody_finished_is_not_under_way_for_ever(self):
        self.trial_db()
        self.weekly(status="running")  # It started five hours before now.
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?)", ("a" * 16, self.now.timestamp() - 5 * 3600, "running", None))
        self.assertEqual(center.render(**self.args)[center.HOME].count("2028-12-31 12.00 · başarısız"), 1)
        self.assertNotIn("sürüyor", self.all_pages())
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:  # a long cycle that still logs its steps
            c.execute("INSERT INTO events VALUES(?,?,?,?)", (self.now.timestamp() - 3600, "a" * 16, "routing", "{}"))
        self.assertEqual(center.render(**self.args)[center.HOME].count("sürüyor"), 1)
        self.args["now"] = datetime(2028, 12, 31, 14, tzinfo=timezone.utc)
        self.assertEqual(self.all_pages().count("sürüyor"), 4)
    def test_history_only_and_closed_topics_not_pending(self):
        self.weekly()
        (self.private / "history").mkdir()
        weeks = [dict(closed_at="2028-12-31T13:00:00+00:00", batch="b"*64,
                      decisions=[dict(topic="Fidan", decision="accept", reason="Kökler hazır", source_ids=[self.chat]),
                                 dict(topic="Saksı", decision="reject", reason="Alan dar", source_ids=[self.chat]),
                                 dict(topic="Gübre", decision="defer", reason="Bahar", source_ids=[self.chat])])]
        with patch.object(center.weekly, "history", return_value=weeks) as h, \
                patch.object(center.weekly, "preview", side_effect=AssertionError):
            pages = center.render(**self.args)
            h.assert_called_once()
        self.assertNotIn("Saksı", pages["Bekleyen Öneriler"])
        self.assertIn("Bahar", pages["Bekleyen Öneriler"])
        self.assertIn("Kökler hazır", pages["Kabul Edilenler"])
        self.assertIn("Alan dar", pages["Reddedilenler"])
    def test_group_requires_two_exact_ranges_and_retains_different_actions(self):
        t=dict(path="note",source_hash="x",span="t",role="Hedef",start=1,end=1)
        p=dict(path="memo",source_hash="y",span="p",role="Dayanak",start=2,end=3)
        def entry(label,target=t,proof=p):
            return dict(title="Aynı konu",action=label,refs=[target,proof]),label
        result=center._review_groups([entry("Aç"),entry("Kapat"),entry("Farklı",proof=dict(p,start=1)),
                                      entry("Karşı",proof=dict(p,role="Karşı örnek")),
                                      entry("Eski",target=dict(t,source_hash="other"))])
        self.assertEqual(len(result),4)
        self.assertIn("Aç",result[0])
        self.assertIn("Kapat",result[0])
        self.assertEqual(result[1:],["Farklı","Karşı","Eski"])
        # Two ranges of one note are a single source, not independent support.
        self.assertFalse(center._shared_evidence(dict(refs=[t,dict(p,path=t["path"])])))
    def test_overlap_reason_recognizes_uppercase_turkish_markers(self):
        for line, expected in [("Sulama planı İPTAL EDİLDİ.", "iptal"),
                ("Eski takvim ARTIK GEÇERSİZ.", "artık / geçersiz"), ("Teslim tarihi DEĞİŞTİ.", "değişti"),
                ("Bu karar bir İSTİSNA.", "istisna"), ("Sulama planı IPTAL edildi.", "iptal"),
                ("Partikül ölçümü yenilendi.", "ortak başlık veya kaynak adı")]:
            with self.subTest(line=line):
                hits = [("private.md", ("", line, ""))]
                reason = center._overlap_reason({}, hits, None)
                self.assertTrue(reason.startswith(f"1 eşleşme · {expected} · "), reason)
                self.assertNotIn(line, reason)
                self.assertNotIn("private.md", reason)
    def test_overlap_reason_keeps_marker_order_and_limit_across_lines(self):
        hits = [("a.md", ("", "Takvim DEĞİŞTİ, önceki karar GEÇERSİZ.", "")),
                ("b.md", ("", "ARTIK uygulanmayacak, İPTAL edildi.", ""))]
        reason = center._overlap_reason({}, hits, None)
        self.assertTrue(reason.startswith("2 eşleşme · artık / iptal / geçersiz · "), reason)
        self.assertNotIn("değişti", reason)
    def test_readonly_comparison_shows_only_fixed_markers(self):
        from unittest.mock import Mock
        item=dict(target="Pano",action="Bak")
        hits=[("private.md",("","Saklı metin artık ayrıldı.",""))]
        model=Mock()
        model.encode.return_value=[[1.,0.],[0.,1.]]
        reason=center._overlap_reason(item,hits,model)
        self.assertIn("artık",reason)
        self.assertIn("benzerliği düşük",reason)
        self.assertNotIn("Saklı",reason)
        self.assertNotIn("private",reason)
        model.encode.side_effect=RuntimeError()
        self.assertIn("elle karşılaştır",center._overlap_reason(item,hits,model))
    def trial_db(self, cards=(), **meta):
        """cards are (state, title, kind) rows. Without an interval the window is a pre-0.5.7 one."""
        self.source("knowledge/Kart.md")
        start = meta.pop("start", self.now.timestamp() - 3600)
        meta = dict(mode="live", version="0.3.0", bind=[str(self.vault), str(self.trial)],
                    start=start, end=start + 604800) | meta
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.executescript("""
                CREATE TABLE meta(k TEXT,v TEXT);
                CREATE TABLE runs(id TEXT,started REAL,status TEXT,summary TEXT);
                CREATE TABLE cards(id TEXT,created REAL,state TEXT,body TEXT,snapshot TEXT,due REAL);
                CREATE TABLE delivery_log(at REAL,kind TEXT,data TEXT);
                CREATE TABLE events(at REAL,run TEXT,event TEXT,data TEXT);
            """)
            c.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
            c.executemany("INSERT INTO cards VALUES(?,?,?,?,'s',NULL)",
                          [(f"{i:016x}", start, state, json.dumps(dict(title=title, kind=kind, refs=[dict(path="knowledge/Kart.md")],
                            target="Vana", action="Bak", reason="PrivateFinding")))
                           for i, (state, title, kind) in enumerate(cards)])
        return start
    def guard(self, reasons, path="Gizli.md"):
        """A freshness guard whose verdict for each card is keyed by its title."""
        def check(item, snap):
            return reasons[item["title"]] == "fresh"
        hits = [(path, ("", "Saklı satır iptal edildi.", ""))]
        check.inspect = lambda key, item, snap: dict(reason=reasons[item["title"]], hits=hits, group="b" * 16)
        check.comparable = lambda found: center._Shown(self.vault, self.trial)([path for path, _ in found])
        return patch.object(center.delivery, "_ruya3_guard", return_value=check)
    def test_blocked_cards_never_show_their_title(self):
        blocked = dict(Kasımpatı="source", İncir="refusal", Yıldız="overflow")
        reviewed = dict(Örtüşme="overlap", Şerh="recorded")
        reasons = blocked | reviewed | dict(Güncel="fresh", Çelişki="fresh")
        self.trial_db([("ready", title, "conflict" if title == "Çelişki" else "link") for title in reasons])
        with self.guard(reasons):
            pages = center.render(**self.args)
        page, merged = pages[center.PENDING], "\n".join(pages.values())
        for i, title in enumerate(blocked):
            self.assertNotIn(title, merged)
            self.assertIn(f"{i:016x} · " + center.delivery._ruya3_labels()[blocked[title]], page)
        for title in reviewed:
            self.assertIn(f"{'b' * 16} · {title} · ", page)
        self.assertIn("1 eşleşme · iptal · Sözcük ortaklığı", page)
        self.assertNotIn("Saklı", merged)
        self.assertNotIn("Gizli", merged)
        self.assertIn("Hatırlatma · Plan çelişkisi · " + f"{6:016x} · Çelişki", page)
        self.assertNotIn("Plan çelişkisi · " + f"{5:016x}", page)
        self.assertIn("**2** güncel araştırma kartı · **3** kaynak kontrolü bekleyen kart · "
                      "**2** karar ve kapsam incelemesi", page)
    def test_local_comparison_is_capped_at_twelve_cards(self):
        from unittest.mock import Mock
        titles = [f"Kart {i}" for i in range(14)]
        self.trial_db([("ready", title, "link") for title in titles])
        model = Mock()
        model.encode.return_value = [[1., 0.], [0., 1.]]
        self.source("Kural.md")
        with self.guard(dict.fromkeys(titles, "overlap"), "Kural.md"):
            page = center.render(**self.args, encoder=model)[center.PENDING]
        self.assertEqual(model.encode.call_count, 12)
        self.assertEqual((page.count("benzerliği düşük"), page.count("Anlamı doğrulanamadı")), (12, 2))
        self.source("Kural.md", "---\nvisibility: private\n---\nSaklı satır iptal edildi.")
        with self.guard(dict.fromkeys(titles, "overlap"), "Kural.md"):
            center.render(**self.args, encoder=model)
        self.assertEqual(model.encode.call_count, 12)
    def test_next_research_time_follows_the_cadence_and_the_continuous_grant(self):
        old = self.now.timestamp() - 8 * 86400 - 3600
        later = "2029-01-02 16.00"
        for meta, granted, expected in [
            ({}, False, "2029-01-01 04.00"),  # No interval in the old format.
            (dict(interval_hours=48), False, later), (dict(interval_hours=48, continuous=True), False, later),
            (dict(start=old, interval_hours=48, continuous=True), True, later),
            (dict(start=old, interval_hours=48, continuous=True), False, "Plan yok"),
            (dict(start=old, interval_hours=48, continuous=False), True, "Plan yok"),
            (dict(start=old, interval_hours=48, continuous=None), True, "Plan yok"),]:
            with self.subTest(meta=meta, granted=granted):
                (self.trial / "trial.db").unlink(missing_ok=True)
                self.trial_db(**meta)
                with patch.object(ruya_settings, "SETTINGS", {"continuous": True}), \
                     patch.object(ruya_settings, "read", return_value={"continuous": granted}):
                    self.assertIn(f"| Araştırma | Kayıt yok | {expected} |", center.render(**self.args)[center.HOME])
                    if meta.get("continuous") and not granted and "start" not in meta:
                        later_args = dict(self.args, now=datetime(2029, 1, 6, 17, tzinfo=timezone.utc))
                        self.assertIn("| Araştırma | Kayıt yok | Plan yok |", center.render(**later_args)[center.HOME])
    def test_a_finished_run_does_not_make_stopped_or_expired_cards_current(self):
        start = self.trial_db([("ready", "Fidan", "link")])
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?)", ("a" * 16, start, "ok", "{}"))
        with self.guard({"Fidan": "fresh"}):
            self.assertIn("Fidan", center.render(**self.args)[center.PENDING])
            end = datetime.fromtimestamp(start + 604800, self.now.tzinfo)
            for reason, now in (("expired", end), ("stopped", self.now)):
                with self.subTest(reason=reason):
                    if reason == "stopped":
                        (self.trial / "DUR").touch()
                    pending = center.render(**dict(self.args, now=now))[center.PENDING]
                    self.assertIn("**0** güncel araştırma kartı · **1** kaynak kontrolü bekleyen kart", pending)
                    self.assertIn(f"{0:016x} · yanıt yok", pending)
                    self.assertNotIn("Fidan", pending)
    def test_research_read_only_outcomes_and_freshness(self):
        db = self.trial / "trial.db"
        states = ("accepted", "ready", "small", "stale", "rejected", "edited")
        when = self.trial_db((state, f"Leaf{i}", "link") for i, state in enumerate(states))
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?)", ("a" * 16, when, "ok", '{"published":1,"jev":4}'))
            for kind, num, choice, note in [("answer", 4, "reddet", "Geçersiz"), ("outcome", 0, "faydali", "Azaldı")]:
                c.execute("INSERT INTO delivery_log VALUES(?,?,?)", (when, kind,
                          json.dumps(dict(id=f"{num:016x}", choice=choice, note=note))))
        before = db.read_bytes()
        def guard(conn, vault, state):
            self.assertRaises(sqlite3.OperationalError, conn.execute, "UPDATE cards SET state='offered'")
            return lambda item, snap: item["title"] == "Leaf1"
        with patch.object(center.delivery, "_ruya3_guard", side_effect=guard), \
                patch.object(center.delivery, "take", side_effect=AssertionError):
            pages = center.render(**self.args)
        self.assertEqual(before, db.read_bytes())
        self.assertIn("Rüya 0.6.0", pages["Rüya Merkezi"])
        for i in (2,3):
            self.assertIn(f"{i:016x}", pages["Bekleyen Öneriler"])
        self.assertIn("**2** kaynak kontrolü bekleyen", pages["Rüya Merkezi"])
        self.assertIn("Leaf1", pages["Bekleyen Öneriler"])
        self.assertIn("Leaf0", pages["Kabul Edilenler"])
        self.assertIn("Geçersiz", pages["Reddedilenler"])
        self.assertIn("Azaldı", pages["Performans"])
        for forbidden in ("Leaf2", "Leaf3", "PrivateFinding"):
            self.assertNotIn(forbidden, "\n".join(pages.values()))
    def test_a_decided_card_loses_its_words_when_its_note_turns_private(self):
        notes = {"accepted": "knowledge/Kabul.md", "rejected": "knowledge/Ret.md", "edited": "knowledge/Taslak.md"}
        self.trial_db()
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            for i, (state, rel) in enumerate(notes.items()):
                self.source(rel)
                key = f"{i:016x}"
                c.execute("INSERT INTO cards VALUES(?,?,?,?,'s',NULL)", (key, 1., state, json.dumps(
                    dict(title=f"Kasımpatı{i}", kind="link", refs=[dict(path="knowledge/Kabul.md"), dict(path=rel)]))))
                for kind, choice in (("answer", "uygula"), ("outcome", "faydali")):
                    c.execute("INSERT INTO delivery_log VALUES(?,?,?)",
                              (1., kind, json.dumps(dict(id=key, choice=choice, note=f"Gerekçe{i}"))))
        merged = self.all_pages()
        for i in range(3):
            self.assertIn(f"Kasımpatı{i}", merged)
            self.assertIn(f"Gerekçe{i}", merged)
        # An applied change leaves the title. A private, excluded or deleted note takes it back.
        (self.vault / notes["rejected"]).write_text("Öneri uygulandı.", encoding="utf-8")
        self.assertIn("Kasımpatı1", self.all_pages())
        self.source(notes["rejected"], "---\ntag: sensitive\n---\nYaprak.")
        (self.vault / notes["edited"]).unlink()
        pages = center.render(**self.args)
        merged = "\n".join(pages.values())
        self.assertIn("Kasımpatı0", merged)
        for i in (1, 2):
            self.assertNotIn(f"Kasımpatı{i}", merged)
            self.assertNotIn(f"Gerekçe{i}", merged)
            self.assertIn(f"{i:016x} · " + center.HIDDEN, merged)
        self.assertIn("1 kabul · 1 ret · 3 sonuç bildirimi", merged)
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.execute("UPDATE cards SET state='closed' WHERE id=?", (f"{1:016x}",))
            c.execute("INSERT INTO delivery_log VALUES(?,?,?)", (2., "feedback", json.dumps(
                dict(id=f"{1:016x}", choice="kapsam", origin="card", note="Gerekçe1"))))
        merged = self.all_pages()
        self.assertIn(f"Kart {1:016x} · Kapsam dışı · " + center.HIDDEN, merged)
        self.assertNotIn("Gerekçe1", merged)
        (self.trial / "index.json").write_text('{"excluded_dirs":["Arşiv"]}', encoding="utf-8")
        self.assertIn("Kasımpatı0", self.all_pages())
        self.source("Arşiv/Kabul.md")
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.execute("UPDATE cards SET body=replace(body,'knowledge/Kabul.md','Arşiv/Kabul.md')")
        self.assertNotIn("Kasımpatı0", self.all_pages())
    def test_weekly_topics_follow_the_notes_they_came_from(self):
        path = self.weekly()
        self.source("tasks/Saksi.md")
        self.source("tasks/Vana.md")
        packet = dict(batch="a" * 64, notes={"n1": "x", "n2": "y"}, automation=dict(messages=["b" * 64], mapping={
            "n1": dict(path="tasks/Saksi.md"), "n2": dict(path="tasks/Vana.md")}), candidates=[
            dict(topic="Saksı", confidence="high", kind="open", source_ids=["n1"]),
            dict(topic="Vana", confidence="high", kind="open", source_ids=["n2", "b" * 64]),
            dict(topic="Sohbet", confidence="high", kind="open", source_ids=["b" * 64])])
        save(path / "packet.json", packet)
        page = center.render(**self.args)[center.PENDING]
        for topic in ("Saksı", "Vana", "Sohbet"):
            self.assertIn(topic, page)
        self.source("tasks/Vana.md", "---\nvisibility: private\n---\nVana.")
        page = center.render(**self.args)[center.PENDING]
        self.assertIn("Saksı", page)
        self.assertNotIn("Vana", page)
        self.assertIn(center.HIDDEN, page)
        self.assertIn("**3** haftalık inceleme adayı", page)
        decided = [dict(closed_at="2028-12-31T13:00:00+00:00", batch="a" * 64, decisions=[
            dict(topic="Vana", decision=decision, reason="VanaGerekçesi",
                 source_ids=[center.review.note_key("n2", "y"), "b" * 64])]) for decision in ("accept", "reject", "defer")]
        (self.private / "history").mkdir()
        with patch.object(center.weekly, "history", return_value=decided):
            merged = self.all_pages()
            self.assertNotIn("Vana", merged)
            self.source("tasks/Vana.md")
            self.assertEqual(self.all_pages().count("VanaGerekçesi"), 3)
    def closed_week(self):
        """A week closed by the real history: one decision from a note, one from the chat alone."""
        import review
        weekly = center.weekly
        self.enterContext(patch.object(center.ozet, "motor", return_value=None))
        at = "2028-12-30T10:00:00+00:00"
        (self.project / "oturum.jsonl").write_text(json.dumps(dict(
            type="user", timestamp=at, message=dict(content="Vana bakımı pazartesi yapılacak."))) + "\n", encoding="utf-8")
        state = self.private / "history"
        view = weekly.preview(self.project, state, enabled=True, now=self.now)
        chat, text = view["messages"][0]["id"], "Saksı toprağı değişti."
        file = self.source("tasks/Saksi.md", text)
        place = dict(path="tasks/Saksi.md", source_hash=sha256(file.read_bytes()).hexdigest(), start=1, end=1)
        topics = dict(Saksılar=["n1"], Vanalar=[chat], Fidanlar=[chat])
        packet = dict(batch=view["batch"], notes=dict(n1=text), automation=dict(messages=[chat], mapping=dict(n1=place)),
                      candidates=[dict(topic=topic, confidence="high", kind="learning", source_ids=ids) for topic, ids in topics.items()])
        folder = self.weekly()
        save(folder / "packet.json", packet)
        self.record_packet(folder, "0.6.0")
        def close():
            hashed = review.note_key("n1", text)
            decisions = [dict(topic=topic, kind="learning", decision=choice, reason=topic + " gerekçesi",
                              source_ids=[hashed if key == "n1" else key for key in topics[topic]])
                         for topic, choice in dict(Saksılar="accept", Vanalar="accept", Fidanlar="defer").items()]
            weekly.close(self.project, state, view["batch"], decisions, note_ids=[hashed], enabled=True, confirmed=True, now=self.now)
        return folder, close
    def words(self):
        merged = self.all_pages()
        return [topic for topic in ("Saksılar", "Vanalar", "Fidanlar") if topic in merged]
    def test_decided_topics_need_the_packet_that_names_their_notes(self):
        folder, close = self.closed_week()
        everything, chat = ["Saksılar", "Vanalar", "Fidanlar"], ["Vanalar", "Fidanlar"]
        self.assertEqual(self.words(), everything)
        close()
        self.assertEqual(self.words(), everything)
        packet = (folder / "packet.json").read_bytes()
        self.source("tasks/Saksi.md", "---\nvisibility: private\n---\nSaksı toprağı değişti.")
        self.assertEqual(self.words(), chat)
        self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
        self.assertEqual(self.words(), everything)
        path = folder / "packet.json"
        path.unlink()
        self.assertEqual(self.words(), chat)
        for content in (packet + b" ", b"{"):
            path.write_bytes(content)
            self.assertEqual(self.words(), chat)
        path.write_bytes(packet)
        self.assertEqual(self.words(), everything)
    def test_the_command_line_hides_what_the_center_hides(self):
        import notes_auto
        import ruya
        folder, close = self.closed_week()
        close()
        settings = self.root / "settings.json"
        save(settings, dict(private=str(self.private), vault=str(self.vault), state=str(self.trial)))
        self.enterContext(patch.dict(os.environ, RUYA_CONFIG=str(settings)))
        self.enterContext(patch.object(notes_auto, "_ENGINE", center._ENGINE))
        self.enterContext(patch.object(ruya, "_adapter", return_value=notes_auto))
        def words(command, state=self.private / "history"):
            args = SimpleNamespace(command=command, enable=True, show_local=True, allow_large=False,
                                   project=self.project, state=state)
            printed = json.dumps(ruya.run(args), ensure_ascii=False)
            for topic in ("Saksılar", "Vanalar", "Fidanlar"):
                self.assertEqual(topic in printed, topic + " gerekçesi" in printed)
            return [topic for topic in ("Saksılar", "Vanalar", "Fidanlar") if topic in printed]
        everything, chat = ["Saksılar", "Vanalar", "Fidanlar"], ["Vanalar", "Fidanlar"]
        # The clock of the fixture is ahead of the real one, so preview takes the time of the closed week.
        preview = center.weekly.preview
        self.enterContext(patch.object(center.weekly, "preview", side_effect=lambda *a, **k: preview(*a, now=self.now, **k)))
        for command in ("history", "preview"):
            with self.subTest(command=command):
                self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
                self.assertEqual(words(command), everything)
                self.source("tasks/Saksi.md", "---\nvisibility: private\n---\nSaksı toprağı değişti.")
                self.assertEqual(words(command), chat)
        self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
        settings.rename(self.root / "eski.json")
        self.assertEqual(words("history"), [])
        (self.root / "eski.json").rename(settings)
        folder.rename(self.root / "arsiv")
        self.assertEqual(words("history"), chat)
        settings.unlink()
        # Without the automation there is no vault to ask: the folder holds what the user typed in.
        shutil.copytree(self.private / "history", self.root / "el")
        self.assertEqual(words("history", self.root / "el"), everything)
    def test_a_topic_is_hidden_when_its_line_or_its_own_words_become_private(self):
        self.closed_week()
        self.source("tasks/Ozel.md", "---\nvisibility: private\n---\nBaşka bir konu yazıldı.")
        self.assertEqual(self.words(), ["Saksılar", "Vanalar", "Fidanlar"])
        self.source("tasks/Ozel.md", "---\nvisibility: private\n---\nSaksı toprağı değişti.")
        self.assertEqual(self.words(), ["Vanalar", "Fidanlar"])
        self.source("tasks/Ozel.md", "---\nvisibility: private\n---\nBaşka bir konu yazıldı.")
        path = self.private / "weekly-2028-12-31/packet.json"
        packet = json.loads(path.read_text())
        packet["candidates"][1]["topic"] = "Vanalar pazartesi satılacak"
        save(path, packet)
        self.record_packet(path.parent, "0.6.0")
        self.assertEqual(self.words(), ["Saksılar", "Vanalar", "Fidanlar"])
        self.source("tasks/Ozel.md", "---\nvisibility: private\n---\nVanalar pazartesi satılacak.")
        self.assertEqual(self.words(), ["Saksılar", "Fidanlar"])
    def test_a_decided_card_follows_the_origin_of_its_note(self):
        self.trial_db([("accepted", "Kasımpatı", "link")])
        self.source("300-Projects/Depo/Plan.md")
        self.source("knowledge/Kart.md", "---\nsources: [300-Projects/Depo/Plan.md]\n---\nYaprak.")
        def shown():
            return "Kasımpatı" in center.render(**self.args)[center.ACCEPT]
        self.assertTrue(shown())
        (self.trial / "index.json").write_text('{"excluded_dirs":["Depo"]}', encoding="utf-8")
        self.assertFalse(shown())
        (self.trial / "index.json").unlink()
        (self.vault / ".beyin-remote.json").write_text('{"local_only_folders":["Arşiv"]}', encoding="utf-8")
        # A hand-written list where V3 expects its own rows does not end the refresh, it is followed.
        self.source("knowledge/Kart.md", "---\nhomepage_dependencies: [300-Projects/Depo/Plan.md]\n---\nYaprak.")
        self.assertTrue(shown())
        (self.vault / ".beyin-remote.json").write_text('{"local_only_folders":["300-Projects/Depo"]}', encoding="utf-8")
        self.assertFalse(shown())
    def test_an_answer_without_a_card_shows_no_reason(self):
        self.trial_db([("closed", "Kasımpatı", "link")])
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            for number, origin in ((0, "card"), (7, "legacy")):
                c.execute("INSERT INTO delivery_log VALUES(1,'feedback',?)", (json.dumps(
                    dict(id=f"{number:016x}", choice="not", origin=origin, note=f"Gerekçe{number}")),))
        page = center.render(**self.args)[center.PERF]
        self.assertIn(f"Kart {0:016x} · Not alındı · Gerekçe0", page)
        self.assertIn(f"Arşiv {7:016x} · Not alındı · " + center.HIDDEN, page)
    def test_no_page_is_written_after_a_note_behind_it_became_private(self):
        self.trial_db([("accepted", "Kasımpatı", "link")])
        def revoke(count):
            if count == turn:
                self.source("knowledge/Kart.md", "---\nvisibility: private\n---\nYaprak.")
        for turn in (99, 1):
            with self.edits(revoke) as notes:
                result = center.refresh(**self.args)
            self.assertEqual("Kasımpatı" in "".join(notes.values()), turn == 99)
            self.assertEqual((len(notes), result.get("status")), (7, None) if turn == 99 else (1, "stopped"))
    def test_center_stops_between_two_edits_when_its_grant_goes(self):
        with self.edits() as notes:
            result = center.refresh(**self.args, permitted=lambda: len(notes) < 2)
        self.assertEqual((len(notes), result["status"], result["written"]), (2, "stopped", 2))
    @contextmanager
    def edits(self, after_write=None):
        """An in-memory vault with the CLI's compare-and-swap contract."""
        notes = {}
        def cli(vault, command, arg):
            if command == "note-read":
                body = notes.get(arg)
                return dict(source=arg, exists=body is not None, content=body,
                            sha256=sha256(body.encode()).hexdigest() if body else None)
            self.assertEqual(command, "note-edit")
            key = arg["source"]
            old = notes.get(key)
            self.assertEqual(arg["expected_sha256"], sha256(old.encode()).hexdigest() if old else None)
            if old is None:
                notes[key] = arg["content"]
            else:
                for change in arg["edits"]:
                    self.assertEqual(notes[key].count(change["old"]), 1)
                    notes[key] = notes[key].replace(change["old"], change["new"])
            if after_write:
                after_write(len(notes))
            return dict(status="written", source=key, sha256=sha256(notes[key].encode()).hexdigest())
        with patch.object(center, "_cli", side_effect=cli):
            yield notes
    def test_managed_block_preserves_human_text_and_conflicts(self):
        with self.edits() as notes:
            self.assertEqual(center.refresh(**self.args)["written"], 7)
            self.assertEqual(center.refresh(**self.args)["unchanged"], 7)
            key = center.ROOT + "/Rüya Merkezi.md"
            self.assertIn("visibility: private", notes[key])
            self.assertIn("remote_allowed: false", notes[key])
            notes[key] = "\ufeff" + notes[key].replace("\n", "\r\n") + "Özel ek\r\n"
            self.weekly()
            center.refresh(**self.args)
            self.assertTrue(notes[key].endswith("Özel ek\r\n"))
            self.assertIn("REPORT.md", notes[key])
            original = notes[key]
            for altered in [original.replace("REPORT.md", "Human"), original.replace("private", "public"),
                            original + center.START, "# Unmanaged"]:
                notes[key] = altered
                with self.assertRaises(ValueError):
                    center.refresh(**self.args)
                self.assertEqual(notes[key], altered)
    def test_reject_nested_or_linked_reports(self):
        with self.assertRaises(ValueError):
            center.render(**dict(self.args, private=self.vault / "private"))
        path = self.weekly()
        (path / "copy").hardlink_to(path / "REPORT.md")
        self.assertNotIn("REPORT.md", self.all_pages())
_M_END = "2026-12-31"
_M_EMPTY = dict(goals=[],events=[],patterns=[])

def _m_note(i, project, day, text):
    return dict(id=f"row{i}",project=project,date=day,text=text)

def _m_data():
    return [_m_note(1, "sera", "2026-11-12","Sera panellerini yerleştir."),
            _m_note(2, "sera", "2026-12-04","İlk panel yerleştirildi. Ayar bozuldu. Ölçüleri ayrı yaz."),
            _m_note(3, "sera", "2026-12-22","Yerleştirme ertelendi."),
            _m_note(4, "batı", "2026-12-12","Batı girişini düzelt. Ayar eksikti.")]

def _m_answer(prompt, schema):
    assert schema["additionalProperties"] is False
    rows = json.loads(prompt.splitlines()[-1])
    def key(text):
        return next(item["id"] for item in rows if text in item["text"])
    def goal(i,t):
        return dict(id=i,note=key(t),target=t)
    def event(i,t,kind,pattern=""):
        return dict(goal=i,fact=t,note=key(t),kind=kind,pattern=pattern)
    return dict(goals=[goal("a","Sera panellerini yerleştir."),goal("b","Batı girişini düzelt.")],
                events=[event("a","İlk panel yerleştirildi.","progress"), event("a","Ayar bozuldu.","error","r"),
                        event("a","Ölçüleri ayrı yaz.","lesson"), event("a","Yerleştirme ertelendi.","defer"),
                        event("b","Ayar eksikti.","problem","r")],
                patterns=[dict(id="r",relation="İki işte de ayar sorunları var.")])

class Monthly(TestCase):
    def setUp(self):
        self.enterContext(patch.object(auto.weekly.ozet, "motor", return_value=None))
    def test_strategy(self):
        diagnostics = {}
        source = auto.build(_m_data(),_M_END,_m_answer,diagnostics=diagnostics)
        report = strategy.build_report(source,as_of=_M_END,enabled=True)
        self.assertEqual(len(report["trajectory"]),2)
        self.assertEqual(report["stalled"][0]["days"],27)
        self.assertEqual(report["stalled"][0]["deferrals"],1)
        self.assertEqual(len(report["patterns"]),1)
        self.assertEqual((len(report['lessons']), diagnostics['unverified_lessons']), (0, 1))
        self.assertIn("notes/row2.md",strategy.render(report))
        self.assertIn("Öğrenimin arama kanıtı",strategy.render(report))
    def test_unassigned_is_not_a_second_project(self):
        info = {}
        notes = _m_data()
        notes[-1]["project"] = "r_abc"
        source = auto.build(notes, _M_END, _m_answer, diagnostics=info)
        self.assertEqual((info['verified_projects'], info['unassigned_sources'], len(source['goals'])), (1, 1, 2))
        self.assertFalse(source["patterns"])
        self.assertFalse(any("pattern" in e for e in source["events"]))
    def test_verified(self):
        for known in (True,False):
            source = auto.build(_m_data(),_dt.date.fromisoformat(_M_END),_m_answer,knowledge_check=lambda fact:known)
            report = strategy.build_report(source,as_of=_M_END,enabled=True)
            self.assertEqual(len(report["lessons"]),int(not known))
            self.assertFalse(report["uncertain"])
    def test_ineligible_skips_model(self):
        ask = Mock()
        missing = [_m_note(1,"sera","2027-01-01","Başka ay"), _m_note(2,"sera",_M_END,"[private] kurgusal"),
                   _m_note(3,"sera",_M_END,"parola: deneme"), _m_note(4,"sera",_M_END,"remote_allowed: false"),
                   _m_note(5,"sera",_M_END,"A"*4001)]
        info = {}
        self.assertEqual(auto.build(missing,_M_END,ask,diagnostics=info), _M_EMPTY)
        self.assertEqual((info['filtered'], info['future'], auto.build([], _M_END, ask)), (4, 1, _M_EMPTY))
        ask.assert_not_called()
    def test_unknown_sources_and_fabrication(self):
        def bad(prompt,schema):
            body = _m_answer(prompt,schema)
            body["goals"][0]["target"]="Yazılmamış cümle."
            body["events"][4].update(note="fake")
            return body
        info = {}
        source = auto.build(_m_data(),_M_END,bad,diagnostics=info)
        self.assertEqual((len(source['goals']), len(source['events']), info['invalid_goals']), (1, 0, 1))
        self.assertEqual(info["invalid_events"],5)
        self.assertFalse(source["patterns"])
    def test_cross_project_and_chronology(self):
        def bad(prompt,schema):
            body = _m_answer(prompt,schema)
            body["events"][0]["goal"]="b"
            body["goals"][0].update(note=body["events"][3]["note"],target=body["events"][3]["fact"])
            return body
        info = {}
        source = auto.build(_m_data(),_M_END,bad,diagnostics=info)
        self.assertEqual(info["invalid_events"],3)
        self.assertFalse(source["patterns"])
    def test_budget_and_private_aliases(self):
        snippets = [_m_note(i,"projectAlias",_M_END,"Sebze "*550) for i in range(100)]
        snippets.append(_m_note(170,"otherAlias",_M_END,"Başka proje."))
        mock = Mock(return_value=_M_EMPTY)
        info = {}
        auto.build(snippets,_M_END,mock,diagnostics=info)
        prompt = mock.call_args.args[0]
        self.assertLessEqual(len(prompt),auto.MAX_INPUT)
        self.assertIn("Başka proje.",prompt)
        self.assertNotIn("projectAlias",prompt)
        self.assertNotIn("row170",prompt)
        self.assertEqual((mock.call_count, info['sent'] + info['over_budget']), (1, len(snippets)))
        self.assertGreater(info["over_budget"],0)
    def test_model_failure_visible(self):
        with self.assertRaises(ValueError):
            auto.build(_m_data(),_M_END,Mock(return_value={"goals":[]}))
        with self.assertRaises(RuntimeError):
            auto.build(_m_data(),_M_END,Mock(side_effect=RuntimeError("unavailable")))
        with self.assertRaises(ValueError):
            auto.build(_m_data()+_m_data(),_M_END,Mock())
    def test_no_command_in_rendered_output(self):
        def bad(prompt, schema):
            body = _m_answer(prompt, schema)
            body["patterns"][0]["relation"] = "powershell -File kurgu.ps1"
            body["events"][0]["fact"] = "curl /deneme"
            return body
        notes = _m_data()
        notes[1]["text"] += " curl /deneme"
        info = {}
        result = auto.build(notes,_M_END,bad,diagnostics=info)
        self.assertEqual((info['invalid_patterns'], info['invalid_events']), (1, 1))
        rendered = strategy.render(strategy.build_report(result,as_of=_M_END,enabled=True))
        self.assertNotIn("curl",rendered)
        self.assertNotIn("powershell",rendered)
    def test_turkish_i_case_folding_deduplicates_goals_events_and_patterns(self):
        notes = [
            _m_note(0, "p1", "2026-12-02", "İstanbul ofisi kurulacak. İstanbul bileti alındı. istanbul bileti alındı."),
            _m_note(1, "p1", "2026-12-03", "istanbul ofisi kurulacak."),
            _m_note(2, "p2", "2026-12-04", "Ankara planı hazırlandı. istanbul bileti alındı."),]
        def model(prompt, schema):
            rows = json.loads(prompt.splitlines()[-1])
            key = lambda t: next(item["id"] for item in rows if t in item["text"])
            n0, n1, n2 = key("İstanbul ofisi"), key("istanbul ofisi"), key("Ankara planı")
            return {"goals": [{"id": "g1", "note": n0, "target": "İstanbul ofisi kurulacak"},
                    {"id": "g2", "note": n1, "target": "istanbul ofisi kurulacak"},
                    {"id": "g3", "note": n2, "target": "Ankara planı hazırlandı"},],
                "patterns": [{"id": "r1", "relation": "Aynı adım"}], "events": [
                    {"goal": "g1", "note": n0, "kind": "progress", "fact": "İstanbul bileti alındı", "pattern": "r1"},
                    {"goal": "g1", "note": n0, "kind": "progress", "fact": "istanbul bileti alındı", "pattern": ""},
                    {"goal": "g3", "note": n2, "kind": "progress", "fact": "istanbul bileti alındı", "pattern": "r1"},],
            }
        info = {}
        result = auto.build(notes, _M_END, model, diagnostics=info)
        self.assertEqual([g["target"] for g in result["goals"]], ["İstanbul ofisi kurulacak", "Ankara planı hazırlandı"])
        self.assertEqual([e["fact"] for e in result["events"]], ["İstanbul bileti alındı", "istanbul bileti alındı"])
        self.assertEqual((result['patterns'], info['invalid_goals'], info['invalid_events']), ([], 1, 1))
        self.assertEqual(info["invalid_patterns"], 1)

def _w_note(key,text):
    return dict(id=key,project="p777",date="2026-11-03",text=text)

def _w_msg(key,text,session="session_fiction"):
    return dict(id=key,at="2026-11-06T15:00:00+00:00",text=text,session=session,role="user")

def _w_candidate(kind="rule",refs=("m1","m2")):
    return dict(topic="Kule rengi",kind=kind,reason="İki ayrı oturumda istendi.",
                action="Projede sarı boyayı öner.",confidence="high",source_ids=list(refs))

def _w_answer(*items,audit=None):
    return dict(candidates=list(items),audit=audit or [])

class WeeklyAuto(unittest.TestCase):
    def setUp(self):
        self.view=dict(project="private_project",batch="private_batch",accepted=[],pending=[],rejected=[],
                       messages=[_w_msg("m1","Kule sarı olmalı."),_w_msg("m2","Kuleyi sarıya boyayın.","s_two")])
        self.enterContext(patch.object(w.weekly.ozet, "motor", return_value=None))
    def test_review_no_state_or_metadata_disclosure(self):
        self.view["rejected"]=[dict(topic="unshared_topic",reason="sensitive_reason")]
        self.view["messages"][0]["private_field"]="private_value"
        n=_w_note("n1","Depoda boya var.")
        n["file"]="internal_path"
        before=deepcopy(self.view)
        ask=Mock(return_value=_w_answer(_w_candidate()))
        with patch.object(w.weekly,"close",side_effect=AssertionError("no close")):
            packet,out=w.build(self.view,[n],ask)
        self.assertEqual(out["proposals"],[_w_candidate()])
        self.assertEqual((self.view, w.review.prepare(self.view, packet)[0]['review_id']), (before, out['review_id']))
        self.assertFalse(out["coverage"]["partial"])
        self.assertEqual(ask.call_count,1)
        prompt,schema=ask.call_args.args
        self.assertFalse(schema["additionalProperties"])
        for blocked in ("private_project","private_batch","unshared_topic","sensitive_reason",
                        "private_field","private_value","internal_path","session_fiction","s_two"):
            self.assertNotIn(blocked,prompt)
    def test_capped_retry(self):
        bad=_w_answer(_w_candidate(refs=["m1","invented"]))
        ask=Mock(side_effect=[bad,_w_answer(_w_candidate())])
        _,out=w.build(self.view,[],ask)
        self.assertEqual((out['coverage']['attempts'], out['coverage']['repair']), (2, 'unknown_evidence'))
        self.assertNotIn("invented",ask.call_args.args[0])
    def test_never_approve_unseen_or_malformed(self):
        for bad in (_w_answer(_w_candidate(refs=["m1","none"])),_w_answer(_w_candidate(refs=["m1"])),
            _w_answer(dict(_w_candidate(),topic="**sarı**")), _w_answer(dict(_w_candidate(),action="email@invalid.test")),
            dict(_w_answer(),decision="accept"),_w_answer(dict(_w_candidate(),source_ids=[["x"]])),
            _w_answer(dict(_w_candidate(),action="C:/Data/Deneme")),):
            ask=Mock(return_value=bad)
            with self.assertRaisesRegex(ValueError,"weekly_review_failed"):
                w.build(self.view,[],ask)
            self.assertEqual(ask.call_count,2)
    def test_a_decided_topic_is_dropped_and_the_rest_of_the_report_stays(self):
        notes=[_w_note("n1","- [ ] Kule boyasını iste.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="missing",topic="KULE rengi")
        for key in ("accepted","pending","rejected"):
            view=dict(self.view)
            view[key]=[_w_candidate()]
            ask=Mock(return_value=_w_answer(dict(_w_candidate("open",["n1"]),topic="KULE rengi"),
                                         dict(_w_candidate(),topic="Boya günü"),audit=[audit]))
            with self.subTest(key):
                _,out=w.build(view,notes,ask)
                self.assertEqual(ask.call_count,1)
                self.assertEqual([row["topic"] for row in out["proposals"]+out["open"]],["Boya günü"])
                self.assertEqual((out["audit"]["parked"],out["audit"]["missing"]),(1,0))
    def test_no_model_or_closure_without_usable_evidence(self):
        filtered = [_w_msg("m1", "password=mock_key"), _w_msg("m2", "[private] veri")]
        assistant = [dict(_w_msg("m1", "Kule bitti."), role="assistant")]
        for messages, notes, skipped in [
            (filtered, [_w_note("n", "remote_allowed: false")], dict(messages_filtered=2, notes_filtered=1)),
            (assistant, [], dict(messages_assistant_only=1)), ([], [], {}),]:
            ask = Mock(side_effect=AssertionError("no call"))
            meter = Mock()
            meter.measure.return_value = "empty"
            with self.subTest(skipped=skipped), patch.object(w.weekly, "close", side_effect=AssertionError):
                _, out = w.build(dict(self.view, messages=messages), notes, ask, jev=meter)
                coverage = out["coverage"]
                self.assertEqual(coverage["attempts"], 0)
                self.assertEqual(coverage["messages_used"], 0)
                self.assertEqual(coverage["skipped"], skipped)
                self.assertEqual(coverage["partial"], bool(skipped))
                self.assertEqual((coverage['evidence_dates'], coverage['jev']['status']), ({}, 'empty'))
                ask.assert_not_called()
    def test_partial_chat_reports_gap_without_sending_excluded_data(self):
        self.view["messages"]=[_w_msg("m1","password=mock_key")]
        notes=[_w_note("n1","Sarı boya kaldı.")]
        ask=Mock(return_value=_w_answer())
        _,out=w.build(self.view,notes,ask)
        self.assertIn("Sohbet kapsamı eksik",ask.call_args.args[0])
        self.assertNotIn("mock_key",ask.call_args.args[0])
        self.assertNotIn("messages_filtered",ask.call_args.args[0])
        self.assertTrue(out["coverage"]["chat_partial"])
        self.assertEqual(out["coverage"]["notes_used"],1)
    def test_budget_keeps_a_contiguous_suffix_of_valid_messages(self):
        self.view["messages"]=[_w_msg("old","Sarı."),_w_msg("middle","Mavi "*500+"olsun."),_w_msg("new","Tamam.")]
        with patch.object(w,"MAX_PROMPT",max(5000,len(w._instructions())+700)+550):
            rows,_,_,scope=w._select(self.view,[])
        self.assertEqual(([m['id'] for m in rows], scope['skipped']), (['new'], {'messages_budget': 2}))
    def test_input_metadata(self):
        ask=Mock(return_value=_w_answer())
        with self.assertRaises(ValueError):
            w.build(self.view,[_w_note("m1","Deneme")],ask)
        self.assertFalse(ask.called)
        rows=[_w_note("n1","- [ ] Fenerleri say\n\t- [ ] Kırık olanı ayır"),_w_note("n2","Fener \x1b say")]
        self.assertEqual(w._select(self.view,rows)[3]["skipped"],{"notes_filtered":1})
        notes=[dict(_w_note("n1","deneme"),date="date-unknown")]
        _,out=w.build(self.view,notes,ask)
        self.assertEqual(out["coverage"]["skipped"],{"notes_invalid":1})
    def test_clipped_evidence_cannot_be_cited(self):
        self.view["messages"]=[_w_msg("m0","gizli_kisim "+"örnek "*800),*self.view["messages"]]
        ask=Mock(return_value=_w_answer(_w_candidate(refs=["m0","m2"])))
        with self.assertRaisesRegex(ValueError,"unknown_evidence"):
            w.build(self.view,[],ask)
        self.assertNotIn("gizli_kisim",ask.call_args.args[0])
    def test_prompt_budget(self):
        self.view["messages"]=[_w_msg(f"m{i}","örnek "*400+"kurgu") for i in range(70)]
        ask=Mock(return_value=_w_answer())
        notes=[_w_note(f"n{i}","Not denemesi "*70+"ok") for i in range(100)]
        _,out=w.build(self.view,notes,ask)
        coverage=out["coverage"]
        self.assertLessEqual(len(ask.call_args.args[0]),w.MAX_PROMPT)
        self.assertTrue(coverage["partial"])
        self.assertGreater(coverage["messages_used"],0)
        self.assertGreater(coverage["notes_used"],0)
        self.assertIn('"m69"',ask.call_args.args[0])
    def test_open_item_recovery(self):
        notes=[_w_note("n1","- [ ] Kule boyasını iste.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="missing",topic="Kule rengi")
        ask=Mock(side_effect=[_w_answer(),_w_answer(_w_candidate("open",["n1"]),audit=[audit])])
        _,out=w.build(self.view,notes,ask)
        self.assertEqual(out["coverage"]["repair"],"incomplete_audit")
        self.assertEqual((out['audit']['missing'], out['open'][0]['source_ids']), (1, ['n1']))
    def test_closure_uses_configured_day(self):
        notes=[dict(_w_note("n1","- [ ] Boya al."),date="2026-12-20")]
        self.view["messages"]=[dict(_w_msg("m1","Boyayı aldım."),at="2026-12-19T22:10:00Z")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1","m1"],disposition="closed",topic="")
        ask=Mock(return_value=_w_answer(audit=[audit]))
        _,out=w.build(self.view,notes,ask,tz=timezone(timedelta(hours=3)))
        self.assertEqual((out['coverage']['evidence_dates']['m1'], ask.call_count), ('2026-12-20', 1))
        with self.assertRaisesRegex(ValueError,"closure_chronology"):
            w.build(self.view,notes,ask,tz=timezone.utc)
    def test_no_silent_closure(self):
        notes=[_w_note("n1","- [ ] Boya al.")]
        ident=w.task_audit.inventory({"n1":notes[0]["text"]})[0]["id"]
        audit=dict(id=ident,source_ids=["n1"],disposition="closed",topic="")
        with self.assertRaisesRegex(ValueError,"need_second_closing_source"):
            w.build(self.view,notes,Mock(return_value=_w_answer(audit=[audit])))
    def test_failed_ask_is_not_retried(self):
        ask=Mock(side_effect=RuntimeError("offline"))
        with self.assertRaisesRegex(RuntimeError,"offline"):
            w.build(self.view,[],ask)
        self.assertEqual(ask.call_count,1)
