"""Synthetic read-only source and compare-and-swap tests for the local dashboard."""
from contextlib import closing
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
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.extend(map(str, (HERE, HERE.parents[1] / "ruya", HERE.parent / "research")))
import center
import notes_auto
import review
import ruya
import ruya_settings
from corpus import Exclusions, remember_center

PRIVATE = "---\nvisibility: private\n---\n"
TOPICS = ["Saksılar", "Vanalar", "Fidanlar"]
CHAT_TOPICS = ["Vanalar", "Fidanlar"]


def save(file, value):
    file.write_text(json.dumps(value), encoding="utf-8")


class CenterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name).resolve()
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

    def weekly(self):
        path = self.private / "weekly-2028-12-31"
        path.mkdir()
        save(path / "status.json", dict(mode="weekly", scheduled_for="2028-12-31", period_end="2028-12-31",
             start="2028-12-31T12:00:00+00:00", status="ok", report="https://example.invalid",
             counts=dict(proposals=1, open=1, uncertain=0, selected_messages=7, selected_notes=4)))
        save(path / "packet.json", dict(batch="a" * 64, notes={"secret": "PrivateNote"},
             automation=dict(messages=[self.chat], mapping={}),
             candidates=[dict(topic="Saksı", reason="PrivateReason", confidence="high", kind="learning", source_ids=[self.chat]),
                         dict(topic="password: PrivateValue", confidence="high", kind="open", source_ids=[self.chat])]))
        save(path / "sources.json", {"n": "PrivateSource"})
        save(path / "coverage.json", dict(scope=dict(jev=dict(status="ok", eligible=7, attempted=6, scored=5,
             failed=1, flagged=2, astra=4, caught=2, missed=1, unmeasured=1, requests=2, usage={})),
             usage=[dict(input_tokens=17, cached_input_tokens=12, output_tokens=3)]))
        (path / "REPORT.md").write_text("PrivateReport")
        return path

    def update(self, folder, version=None, packet=None, sign=True, **counts):
        """Change the finished run as the runner writes it: packet, then a status that names its digest."""
        if packet is not None:
            save(folder / "packet.json", packet)
        status = json.loads((folder / "status.json").read_text())
        status["counts"].update(counts)
        if version:
            status["version"] = version
        if sign:
            status["counts"]["packet_sha256"] = sha256((folder / "packet.json").read_bytes()).hexdigest()
        save(folder / "status.json", status)

    def page(self, name):
        return center.render(**self.args)[name]

    def merged(self):
        return "\n".join(center.render(**self.args).values())

    def trial_rows(self, statement, *rows):
        with closing(sqlite3.connect(self.trial / "trial.db")) as c, c:
            c.executemany(statement, rows)

    def new_pages(self, written=lambda arg: None):
        """The vault command over a vault without center pages. Each written page is shown to the given function."""
        def cli(vault, command, arg):
            if command == "note-read":
                return dict(source=arg, exists=False, content=None, sha256=None)
            written(arg)
            return dict(status="written", source=arg["source"], sha256="0")
        return patch.object(center, "_cli", side_effect=cli)
    def test_an_unreadable_note_is_named_where_every_text_turns_hidden(self):
        self.weekly()
        locked = self.source("knowledge/Kilitli.md")
        self.assertNotIn("tamamlanamadı", self.page(center.HOME))
        read = Path.read_bytes
        def guarded(path):
            if path == locked:
                raise PermissionError(13, "denied", str(path))
            return read(path)
        with patch.object(Path, "read_bytes", guarded):
            home = self.page(center.HOME)
        self.assertEqual(home.count("Gizlilik taraması tamamlanamadı"), 1)
        self.assertIn("knowledge/Kilitli.md", home)

    def test_report_link_tracks_its_sources_without_rewriting_an_old_report(self):
        path = self.weekly()
        report = path / "REPORT.md"
        rel = "knowledge/Sera.md"
        self.source(rel)
        self.update(path, sign=False, selected_notes=1)
        save(path / "sources.json", dict(notes={"n": dict(path=rel)}))
        previous = {p: p.read_bytes() for p in path.iterdir()}
        self.assertIn(report.as_uri(), self.page(center.HOME))
        self.source(rel, remote_allowed=False)
        pages = self.merged()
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
        with self.new_pages():
            self.assertEqual(center.refresh(**self.args)["written"], 7)
        self.assertEqual(report.read_bytes(), before)
        page = self.page(center.MONTH)
        withheld = "Rapor yerinde duruyor: monthly-2028-12-01/REPORT.md" in page
        self.assertEqual(report.as_uri() in page, not withheld)
        return not withheld

    def test_a_report_is_withheld_only_while_a_source_is_private_and_never_changed(self):
        rel, text = "knowledge/Sera.md", "Damla hattı ölçüldü."
        file = self.source(rel, text)
        self.source("knowledge/Bahce.md")
        report = self.report(rel, "knowledge/Bahce.md")
        self.assertTrue(self.linked(report))
        for private in ("---\nremote_allowed: false\n---\n" + text, text + " [private]", "---\ntags: [sera\n---\n" + text):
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
                seen = object.__new__(Exclusions)
                source = SimpleNamespace(vault=self.vault, history=self.trial, chosen=False, file_bytes=lambda rel: (
                    self.vault / rel).read_bytes())
                seen.__init__(source, center_only=True)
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
        for marker in (None, "0"*64, sha256((path/"packet.json").read_bytes()).hexdigest()):
            self.update(path, "0.5.0", sign=False, packet_sha256=marker)
            pages = center.render(**self.args)
            self.assertEqual("Saksı" in pages["Bekleyen Öneriler"], bool(marker and marker != "0"*64))

    def test_weekly_distinguishes_unclear_tasks_from_low_confidence_proposals(self):
        path = self.weekly()
        packet = json.loads((path/"packet.json").read_text())
        packet["audit"] = [dict(disposition=state) for state in ("uncertain", "tracked", "uncertain")]
        self.update(path, "0.5.3", packet, selected_messages=0)
        save(path/"coverage.json", dict(scope=dict(chat_status="ok", messages_seen=0), usage=[]))
        page = self.page(center.WEEK)
        self.assertIn("0 belirsiz öneri", page)
        self.assertIn("Belirsiz iş satırı 2/3", page)
        self.assertIn("İncelemeye uygun sohbet iletisi yok", page)
        save(path/"packet.json", dict(packet, audit=[]))
        pages = center.render(**self.args)
        self.assertNotIn("Belirsiz iş satırı", pages[center.WEEK])
        self.assertIn("karar paketi doğrulanamadı", pages[center.PENDING])
        self.update(path)
        pages = center.render(**self.args)
        self.assertIn("Denetlenecek iş satırı yok", pages[center.WEEK])
        self.assertNotIn("karar paketi doğrulanamadı", pages[center.PENDING])
        self.update(path, audit_total=1, audit_uncertain=2)
        self.assertIn("Denetlenecek iş satırı yok", self.page(center.WEEK))

    def test_invalid_packet_bytes_are_not_an_empty_audit(self):
        path = self.weekly()
        for raw in (b"{", b'{"audit": []}'):
            (path/"packet.json").write_bytes(raw)
            self.update(path, "0.5.3")
            pages = center.render(**self.args)
            self.assertIn("karar paketi doğrulanamadı", pages[center.PENDING])
            self.assertNotIn("Denetlenecek iş satırı yok", pages[center.WEEK])

    def test_weekly_chat_unknown_and_partial_coverage(self):
        path = self.weekly()
        for selected, status, scope, expected in (
                (2, "ok", dict(messages_seen=5), "Seçilen ileti 2/5"),
                (2, "ok", dict(chat_status="ok"), "Sohbet kapsamı bilinmiyor"),
                (2, "ok", dict(chat_status="ok", messages_seen=0), "Sohbet kapsamı bilinmiyor"),
                (2, "ok", dict(chat_status="ok", messages_seen=2, skipped_links=1), "Sohbet kapsamı eksik"),
                (2, "ok", dict(chat_status="ok", messages_seen=5, skipped={"messages_budget":3}), "Bütçe dışında 3"),
                (0, None, dict(messages_seen=0), "Sohbet kapsamı bilinmiyor"),
                (0, None, dict(chat_status="ok", messages_seen=0, skipped_private=2), "Sohbet kapsamı eksik"),
                (0, None, dict(chat_status="ok", messages_seen=2, skipped={"messages_filtered":2}), "Filtrelenen 2"),
                (0, None, dict(chat_status="ok", messages_seen=2, skipped={"messages_assistant_only":2}),
                 "Yalnız asistan")):
            with self.subTest(selected=selected, scope=scope):
                self.update(path, sign=False, selected_messages=selected, chat_status=status, audit_total=0,
                            audit_uncertain=0)
                save(path/"coverage.json", dict(scope=scope, usage=[]))
                page = self.page(center.WEEK)
                self.assertIn(expected, page)
                self.assertIn("Denetlenecek iş satırı yok", page)
                self.assertNotIn("uygun sohbet iletisi yok", page)

    def test_notes_only_does_not_imply_empty_chat_window(self):
        path = self.weekly()
        save(path/"coverage.json", dict(scope=dict(chat_status="PrivateError", messages_seen=0), usage=[]))
        self.update(path, sign=False, audit_total=4, audit_uncertain=1)
        (path/"packet.json").unlink()
        page = self.page(center.WEEK)
        self.assertIn("Sohbet kapsamı eksik", page)
        self.assertIn("Belirsiz iş satırı 1/4", page)
        self.assertNotIn("PrivateError", page)
        self.assertNotIn("ileti yok", page)

    def test_disabled_jev_and_partial_usage(self):
        row = dict(status="disabled",eligible=7,scored=0,flagged=0,astra=2,caught=0,missed=0,
                   unmeasured=2, usage={}, requests=0)
        self.assertIn("kapalı", center._jev(row))
        self.assertIn("yakalama ölçülemedi", center._jev(row))
        row.update(status="partial", requests=2, usage_reports={"input_tokens":1},
                   usage={"input_tokens":9999})
        self.assertNotIn("9999", center._jev(row))
        self.assertIn("kısmi", center._jev(row))

        row.update(usage_reports=None)
        self.assertNotIn("9999", center._jev(row))

    def test_low_confidence_repeat_does_not_hide_prior_pending_candidate(self):
        newer = self.weekly()
        older = shutil.copytree(newer, self.private/"weekly-2028-12-24")
        for path, day, level in ((newer, "31", "low"), (older, "24", "high")):
            packet = json.loads((path/"packet.json").read_text())
            packet["candidates"][0]["confidence"] = level
            status = json.loads((path/"status.json").read_text().replace("2028-12-31", "2028-12-"+day))
            save(path/"status.json", status)
            self.update(path, "0.5.4", packet)
        pages = center.render(**self.args)
        self.assertIn("2028-12-24](%s) · Saksı" % (older/"REPORT.md").as_uri(), pages[center.PENDING])
        self.assertEqual(pages[center.PENDING].count("Saksı"), 1)

    def test_failed_status_never_reads_report_or_packet(self):
        path = self.weekly()
        status = json.loads((path / "status.json").read_text())
        save(path / "status.json", dict(status, status="failed"))
        merged = self.merged()
        self.assertNotIn("Saksı", merged)
        self.assertNotIn("REPORT.md", merged)
        self.assertIn("başarısız", merged)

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

    def test_readonly_comparison_shows_only_fixed_markers(self):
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

    def trial_db(self, cards, **meta):
        """cards are (state, title, kind) rows with the IDs 0, 1, ... Without an interval the window is an old one."""
        self.source("knowledge/Kart.md")
        start = self.now.timestamp() - 3600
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
                            target="Vana", action="Bak"))) for i, (state, title, kind) in enumerate(cards)])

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
        titles = [f"Kart {i}" for i in range(14)]
        self.trial_db([("ready", title, "link") for title in titles])
        model = self.args["encoder"] = Mock()
        model.encode.return_value = [[1., 0.], [0., 1.]]
        self.source("Kural.md")
        with self.guard(dict.fromkeys(titles, "overlap"), "Kural.md"):
            page = self.page(center.PENDING)
        self.assertEqual(model.encode.call_count, 12)
        self.assertEqual((page.count("benzerliği düşük"), page.count("Anlamı doğrulanamadı")), (12, 2))
        self.source("Kural.md", "---\nvisibility: private\n---\nSaklı satır iptal edildi.")
        with self.guard(dict.fromkeys(titles, "overlap"), "Kural.md"):
            self.page(center.PENDING)
        self.assertEqual(model.encode.call_count, 12)

    def test_next_research_time_follows_the_cadence_of_the_window(self):
        for hours, expected in ((None, "2029-01-01 04.00"), (48, "2029-01-02 16.00")):
            with self.subTest(hours=hours):
                (self.trial / "trial.db").unlink(missing_ok=True)
                self.trial_db([], **({"interval_hours": hours} if hours else {}))
                self.assertIn(f"| Araştırma | Kayıt yok | {expected} |", self.page(center.HOME))

    def test_only_a_continuous_window_shows_a_next_run_after_the_first_week(self):
        start = self.now.timestamp() - 8 * 86400 - 3600
        for chosen, granted, expected in ((True, True, "2029-01-02 16.00"), (True, False, "Plan yok"),
                                          (False, True, "Plan yok"), (None, True, "Plan yok")):
            with self.subTest(chosen=chosen, granted=granted):
                (self.trial / "trial.db").unlink(missing_ok=True)
                self.trial_db([], start=start, end=start + 604800, interval_hours=48, continuous=chosen)
                with patch.object(ruya_settings, "SETTINGS", {"continuous": True}), \
                     patch.object(ruya_settings, "read", return_value={"continuous": granted}):
                    self.assertIn(f"| Araştırma | Kayıt yok | {expected} |", self.page(center.HOME))

    def test_revoking_continuous_keeps_first_week_but_hides_the_next_week(self):
        start = self.now.timestamp() - 3600
        self.trial_db([], start=start, end=start + 604800, interval_hours=48, continuous=True)
        with patch.object(ruya_settings, "SETTINGS", {"continuous": True}), \
             patch.object(ruya_settings, "read", return_value={"continuous": False}):
            self.assertIn("| Araştırma | Kayıt yok | 2029-01-02 16.00 |", self.page(center.HOME))
            self.args["now"] = datetime(2029, 1, 6, 17, tzinfo=timezone.utc)
            self.assertIn("| Araştırma | Kayıt yok | Plan yok |", self.page(center.HOME))

    def test_research_read_only_outcomes_and_freshness(self):
        db = self.trial / "trial.db"
        when = self.now.timestamp() - 3600
        states = ("accepted", "ready", "small", "stale", "rejected", "edited")
        self.trial_db([(state, f"Leaf{i}", "link") for i, state in enumerate(states)])
        self.trial_rows("""UPDATE cards SET body=replace(body,'"target": "Vana"','"reason": "PrivateFinding"')""", ())
        self.trial_rows("INSERT INTO runs VALUES(?,?,?,?)", ("a" * 16, when, "ok", '{"published":1,"jev":4}'))
        self.trial_rows("INSERT INTO delivery_log VALUES(?,?,?)", *(
            (when, kind, json.dumps(dict(id=f"{number:016x}", choice=choice, note=note))) for kind, number, choice, note
            in (("answer", 4, "reddet", "Geçersiz"), ("outcome", 0, "faydali", "Azaldı"))))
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
        self.trial_db([])
        for i, (state, rel) in enumerate(notes.items()):
            self.source(rel)
            key, refs = f"{i:016x}", [dict(path="knowledge/Kabul.md"), dict(path=rel)]
            self.trial_rows("INSERT INTO cards VALUES(?,?,?,?,'s',NULL)",
                            (key, 1., state, json.dumps(dict(title=f"Kasımpatı{i}", kind="link", refs=refs))))
            self.trial_rows("INSERT INTO delivery_log VALUES(?,?,?)", *(
                (1., kind, json.dumps(dict(id=key, choice=choice, note=f"Gerekçe{i}")))
                for kind, choice in (("answer", "uygula"), ("outcome", "faydali"))))
        merged = self.merged()
        for i in range(3):
            self.assertIn(f"Kasımpatı{i}", merged)
            self.assertIn(f"Gerekçe{i}", merged)
        # An applied change leaves the title. A private, excluded or deleted note takes it back.
        (self.vault / notes["rejected"]).write_text("Öneri uygulandı.", encoding="utf-8")
        self.assertIn("Kasımpatı1", self.merged())
        self.source(notes["rejected"], "---\ntag: sensitive\n---\nYaprak.")
        (self.vault / notes["edited"]).unlink()
        merged = self.merged()
        self.assertIn("Kasımpatı0", merged)
        for i in (1, 2):
            self.assertNotIn(f"Kasımpatı{i}", merged)
            self.assertNotIn(f"Gerekçe{i}", merged)
            self.assertIn(f"{i:016x} · " + center.HIDDEN, merged)
        self.assertIn("1 kabul · 1 ret · 3 sonuç bildirimi", merged)
        key = f"{1:016x}"
        self.trial_rows("UPDATE cards SET state='closed' WHERE id=?", (key,))
        self.trial_rows("INSERT INTO delivery_log VALUES(?,?,?)", (2., "feedback", json.dumps(
            dict(id=key, choice="kapsam", origin="card", note="Gerekçe1"))))
        merged = self.merged()
        self.assertIn(f"Kart {1:016x} · Kapsam dışı · " + center.HIDDEN, merged)
        self.assertNotIn("Gerekçe1", merged)
        (self.trial / "index.json").write_text('{"excluded_dirs":["Arşiv"]}', encoding="utf-8")
        self.assertIn("Kasımpatı0", self.merged())
        self.source("Arşiv/Kabul.md")
        self.trial_rows("UPDATE cards SET body=replace(body,'knowledge/Kabul.md','Arşiv/Kabul.md')", ())
        self.assertNotIn("Kasımpatı0", self.merged())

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
        page = self.page(center.PENDING)
        for topic in ("Saksı", "Vana", "Sohbet"):
            self.assertIn(topic, page)
        self.source("tasks/Vana.md", PRIVATE + "Vana.")
        page = self.page(center.PENDING)
        self.assertIn("Saksı", page)
        self.assertNotIn("Vana", page)
        self.assertIn(center.HIDDEN, page)
        self.assertIn("**3** haftalık inceleme adayı", page)
        decided = [dict(closed_at="2028-12-31T13:00:00+00:00", batch="a" * 64, decisions=[
            dict(topic="Vana", decision=decision, reason="VanaGerekçesi",
                 source_ids=[center.review.note_key("n2", "y"), "b" * 64])]) for decision in ("accept", "reject", "defer")]
        (self.private / "history").mkdir()
        with patch.object(center.weekly, "history", return_value=decided):
            self.assertNotIn("Vana", self.merged())
            self.source("tasks/Vana.md")
            self.assertEqual(self.merged().count("VanaGerekçesi"), 3)

    def closed_week(self):
        """A week closed by the real history: one decision from a note, one from the chat alone."""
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
        self.update(folder, "0.6.0", packet)

        def close():
            hashed = review.note_key("n1", text)
            decisions = [dict(topic=topic, kind="learning", decision=choice, reason=topic + " gerekçesi",
                              source_ids=[hashed if key == "n1" else key for key in topics[topic]])
                         for topic, choice in dict(Saksılar="accept", Vanalar="accept", Fidanlar="defer").items()]
            weekly.close(self.project, state, view["batch"], decisions, note_ids=[hashed], enabled=True, confirmed=True, now=self.now)
        return folder, close

    def words(self):
        merged = self.merged()
        return [topic for topic in TOPICS if topic in merged]

    def test_decided_topics_need_the_packet_that_names_their_notes(self):
        folder, close = self.closed_week()
        self.assertEqual(self.words(), TOPICS)
        close()
        self.assertEqual(self.words(), TOPICS)
        packet = (folder / "packet.json").read_bytes()
        self.source("tasks/Saksi.md", PRIVATE + "Saksı toprağı değişti.")
        self.assertEqual(self.words(), CHAT_TOPICS)
        self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
        self.assertEqual(self.words(), TOPICS)
        for name, content in dict(archived=None, edited=packet + b" ", broken=b"{").items():
            with self.subTest(packet=name):
                (folder / "packet.json").unlink()
                if content is not None:
                    (folder / "packet.json").write_bytes(content)
                self.assertEqual(self.words(), CHAT_TOPICS)
                if content is None:
                    (folder / "packet.json").touch()
        # Restored: the words come back. Nothing was lost.
        (folder / "packet.json").write_bytes(packet)
        self.assertEqual(self.words(), TOPICS)

    def test_the_command_line_hides_what_the_center_hides(self):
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
            for topic in TOPICS:
                self.assertEqual(topic in printed, topic + " gerekçesi" in printed)
            return [topic for topic in TOPICS if topic in printed]
        # The clock of the fixture is ahead of the real one, so preview takes the time of the closed week.
        preview = center.weekly.preview
        self.enterContext(patch.object(center.weekly, "preview",
                                       side_effect=lambda *a, **k: preview(*a, now=self.now, **k)))
        for command in ("history", "preview"):
            with self.subTest(command=command):
                self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
                self.assertEqual(words(command), TOPICS)
                self.source("tasks/Saksi.md", PRIVATE + "Saksı toprağı değişti.")
                self.assertEqual(words(command), CHAT_TOPICS)
        self.source("tasks/Saksi.md", "Saksı toprağı değişti.")
        settings.rename(self.root / "eski.json")
        self.assertEqual(words("history"), [])
        (self.root / "eski.json").rename(settings)
        folder.rename(self.root / "arsiv")
        self.assertEqual(words("history"), CHAT_TOPICS)
        settings.unlink()
        # Without the automation there is no vault to ask: the folder holds what the user typed in.
        shutil.copytree(self.private / "history", self.root / "el")
        self.assertEqual(words("history", self.root / "el"), TOPICS)

    def test_a_topic_is_hidden_when_its_line_or_its_own_words_become_private(self):
        folder, _ = self.closed_week()
        self.source("tasks/Ozel.md", PRIVATE + "Başka bir konu yazıldı.")
        self.assertEqual(self.words(), TOPICS)
        self.source("tasks/Ozel.md", PRIVATE + "Saksı toprağı değişti.")
        self.assertEqual(self.words(), CHAT_TOPICS)
        self.source("tasks/Ozel.md", PRIVATE + "Başka bir konu yazıldı.")
        packet = json.loads((folder / "packet.json").read_text())
        packet["candidates"][1]["topic"] = "Vanalar pazartesi satılacak"
        self.update(folder, packet=packet)
        self.assertEqual(self.words(), TOPICS)
        self.source("tasks/Ozel.md", PRIVATE + "Vanalar pazartesi satılacak.")
        self.assertEqual(self.words(), ["Saksılar", "Fidanlar"])

    def test_a_decided_card_follows_the_origin_of_its_note(self):
        self.trial_db([("accepted", "Kasımpatı", "link")])
        self.source("300-Projects/Depo/Plan.md")
        self.source("knowledge/Kart.md", "---\nsources: [300-Projects/Depo/Plan.md]\n---\nYaprak.")

        def shown():
            return "Kasımpatı" in self.page(center.ACCEPT)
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
        self.trial_rows("INSERT INTO delivery_log VALUES(1,'feedback',?)", *(
            (json.dumps(dict(id=f"{number:016x}", choice="not", origin=origin, note=f"Gerekçe{number}")),)
            for number, origin in ((0, "card"), (7, "legacy"))))
        page = self.page(center.PERF)
        self.assertIn(f"Kart {0:016x} · Not alındı · Gerekçe0", page)
        self.assertIn(f"Arşiv {7:016x} · Not alındı · " + center.HIDDEN, page)

    def test_no_page_is_written_after_a_note_behind_it_became_private(self):
        self.trial_db([("accepted", "Kasımpatı", "link")])
        written = []

        def note(arg):
            written.append(arg["content"])
            if len(written) == turn:
                self.source("knowledge/Kart.md", PRIVATE + "Yaprak.")
        for turn in (99, 1):
            written.clear()
            with self.new_pages(note):
                result = center.refresh(**self.args)
            self.assertEqual("Kasımpatı" in "".join(written), turn == 99)
            self.assertEqual((len(written), result.get("status")), (7, None) if turn == 99 else (1, "stopped"))

    def test_center_stops_between_two_edits_when_its_grant_goes(self):
        edited = []
        with self.new_pages(edited.append):
            result = center.refresh(**self.args, permitted=lambda: len(edited) < 2)
        self.assertEqual((len(edited), result["status"], result["written"]), (2, "stopped", 2))

    def test_managed_block_preserves_human_text_and_conflicts(self):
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
            return dict(status="written", source=key, sha256=sha256(notes[key].encode()).hexdigest())

        with patch.object(center, "_cli", side_effect=cli):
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
        self.assertNotIn("REPORT.md", self.merged())


if __name__ == "__main__":
    unittest.main()
