"""Unit tests for unified session checkpoint handoff (Issue #767)."""
import unittest
import tempfile
import unicodedata
import hashlib
import itertools
import json
import os
import re
import runpy
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "template" / ".claude" / "scripts"))

import beyin_v3_checkpoint as checkpoint
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_companion import STARTERS, excerpt, headings
from beyin_v3_learning import list_candidates, open_candidates_summary, stage_candidate
from beyin_v3_parallel import receipt_session
from beyin_v3_secrets import health
from beyin_v3_sync import SyncEngine
import beyin_v3_chat_trace
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env
from v3_update_test import PreparedFolder


class CheckpointFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = ScratchDirectory(prefix="v3-checkpoint-")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.test_dir = cls._tmp.name
        cls.vault, cls.state = (Path(cls.test_dir) / name for name in ("vault", "state"))
        cls.state.mkdir()
        cls.comp = cls.vault / "🔮 850-Companion"
        cls.comp.mkdir(parents=True)
        cls.last, cls.threads = cls.comp / "Last-Session.md", cls.comp / "Threads.md"
        cls.archive = cls.comp / "Arşiv/Last-Session-2026-11.md"
        cls.last.write_text("# Last-Session\n\n## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart gövdesi\n", encoding="utf-8")
        cls.threads.write_text("# Threads\n\n### Aktif İşler\n- eski görev\n", encoding="utf-8")
        (cls.vault / "knowledge").mkdir()
        (cls.vault / "knowledge" / "test.md").write_text("Test knowledge content", encoding="utf-8")
        seed = SyncEngine(cls.vault, cls.state)
        try:
            seed.sync()
        finally:
            seed.store.close()
        cls._prepared = PreparedFolder(Path(cls.test_dir))

    def setUp(self):
        self._prepared.restore()
        self.sync = SyncEngine(self.vault, self.state)
        self.addCleanup(self.sync.store.close)

    def save(self, request, *args, **options):
        return run_checkpoint(self.sync, self.vault, self.state, request, *args, **options)

    def preview(self, request, **options):
        return run_checkpoint(None, self.vault, self.state, request, dry_run=True, **options)


class CheckpointTest(CheckpointFixture):
    def card_text(self):
        return self.last.read_text(encoding="utf-8")

    def write_card(self, session, body, now, label=None):
        request = {"card": {"label": label or session, "body": body}, "now": now}
        self.assertEqual(self.save(request, session=session)["steps"]["card"], "written")
        return self.card_text()

    def test_local_goal_is_filtered_once_and_shared_only_on_request(self):
        from beyin_v3_checkpoint import goal_setting, session_goal
        key = 'a' * 24
        goal_setting(self.state, 'on')
        goal = session_goal(self.sync.store, 'claude', key, 'A notunu düzelt')
        self.assertIsNone(session_goal(self.sync.store, 'claude', key, 'later prompt'))
        self.assertIsNone(session_goal(self.sync.store, 'codex', key))
        observations = {'notes': [{'source': 'notes/A.md'}, {'source': 'notes/B.md'}]}
        with patch('beyin_v3_checkpoint.touched', return_value=observations):
            card = {'body': 'running'}
            result = self.save({'card': card}, 'claude', key)
            self.assertEqual(result['goal']['other_named_sources'], ['notes/B.md'])
            self.assertNotIn(goal, self.card_text())
            card['include_goal'] = True
            self.save({'card': card}, 'claude', key)
            self.assertIn('Hedefte adı geçmeyen notlar: notes/B.md', self.card_text())
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        updated = session_goal(self.sync.store, 'claude', key, 'new goal ' + secret, replace=True)
        self.assertNotIn(secret, updated)
        self.assertEqual(session_goal(self.sync.store, 'claude', key, history=True), [goal, updated])

    def test_session_goal_honors_optout_when_goal_already_exists_and_on_reads(self):
        import beyin_v3_hook as hook
        from beyin_v3_checkpoint import goal_setting, session_goal
        from beyin_v3_writelog import session_key
        goal_setting(self.state, 'on')
        sid = 'sess-optout-after-goal'
        key = session_key(sid, self.vault, self.vault, state=self.state, harness='claude')
        session_goal(self.sync.store, 'claude', key, 'Sensitive goal', replace=True)
        hook.receipt_reminder({'session_id': sid, 'prompt': '[kaydetme] gizli'},
                              self.state, 'claude', 'UserPromptSubmit', vault=self.vault, gate=False)
        self.assertIsNone(session_goal(self.sync.store, 'claude', key))
        self.assertIsNone(session_goal(self.sync.store, 'claude', key, history=True))
        with self.assertRaisesRegex(ValueError, r'suppressed by \[kaydetme\]'):
            session_goal(self.sync.store, 'claude', key, 'New goal', replace=True)
        key2 = session_key('sess-no-optout', self.vault, self.vault, state=self.state, harness='claude')
        session_goal(self.sync.store, 'claude', key2, 'Keep goal', replace=True)
        self.assertEqual(session_goal(self.sync.store, 'claude', key2), 'Keep goal')

    def test_session_goal_rescreens_new_secret_patterns_on_read_and_fails_closed(self):
        from beyin_v3_checkpoint import goal_setting, session_goal
        goal_setting(self.state, 'on')
        key = 'b' * 24
        custom = 'KASA-YENI-SIR-7744'
        self.assertEqual(session_goal(self.sync.store, 'claude', key, f'Ship {custom} safely'), f'Ship {custom} safely')
        # Negative control: ordinary text stays intact before any matching pattern exists.
        self.assertEqual(session_goal(self.sync.store, 'claude', key), f'Ship {custom} safely')
        patterns = self.state / 'secret-patterns.txt'
        patterns.write_text(custom + '\n', encoding='utf-8')
        self.assertEqual(session_goal(self.sync.store, 'claude', key), 'Ship [REDACTED] safely')
        self.assertEqual(session_goal(self.sync.store, 'claude', key, history=True), ['Ship [REDACTED] safely'])
        result = self.save({'card': {'label': 'Ozet', 'body': 'Bitti', 'include_goal': True}}, 'claude', key)
        self.assertEqual(result['goal']['text'], 'Ship [REDACTED] safely')
        self.assertIn('Oturum hedefi: Ship [REDACTED] safely', self.card_text())
        self.assertNotIn(custom, self.card_text())
        # Damaged secret-patterns.txt fails closed rather than exposing an unscreened stored goal.
        patterns.write_text('abc\n', encoding='utf-8')
        for history in (False, True):
            with self.assertRaisesRegex(ValueError, 'secret literal'):
                session_goal(self.sync.store, 'claude', key, history=history)
        patterns.unlink()
        self.assertEqual(session_goal(self.sync.store, 'claude', key), f'Ship {custom} safely')

    def test_a_new_label_alone_keeps_the_text_of_the_card(self):
        def save(card):
            return self.save({"card": card}, session="kurs")["steps"]["card"]

        text = "Ayşe cuma sınava girecek.\n2. servisi ara."
        save({"label": "Kurs", "body": text})
        for card in ({"title": "Kurs saati"}, {"label": "Sınav", "body": "  "}):
            with self.subTest(card=card):
                self.assertEqual(save(card), "written")
                after = self.card_text()
                self.assertEqual((after.count(text), after.count("\n## ")), (1, 2))
                self.assertIn(card.get("label") or card["title"], after)
                self.assertEqual((save(card), save(dict(card, body=text))), ("unchanged", "unchanged"))
        edited = text.replace("cuma", "salı")
        self.last.write_text(after.replace(text, edited), encoding="utf-8")
        self.assertEqual(save({"label": "Yeni tarih"}), "written")
        self.assertIn(edited, self.card_text())

    def test_bad_requests_cannot_erase_an_existing_handoff(self):
        card = {"label": "iş", "body": "Devir notu."}
        session = "alan1234"

        def send(**request):
            return self.save(request, session=session)["steps"]["card"]

        for name in ("ilk", "başka"):
            self.assertEqual(send(card={"label": name, "body": None}), "written")
        self.assertEqual(send(card=card), "written")
        before = self.last.read_bytes(), self.threads.read_bytes()
        for label in ("iş", "başka"):
            self.assertIn("keeps its text", send(card={"label": label, "body": None})["message"])
            self.assertEqual(self.last.read_bytes(), before[0])
        cases = [
            {"card": "metin"}, {"card": {"label": 5, "body": "x"}}, {"threads": {"heading": "Kira"}},
            {"threads": ["Kira"]}, {"threads": [{"heading": 5, "next_step": "ara"}]},
            {"learn": {"candidate": "ders"}}, {"receipt": "ozet"}, {"chat_trace": 5},
            {"card": {"label": "iş", "text": "güncel"}}, {"receipts": {}},
            {"threads": [{"title": "Aktif İşler", "next_step": "y"}]},
        ]
        cases.extend({"card": dict(card, body=body)} for body in (5, 0, False, []))
        for bad in cases:
            for action in (self.save, self.preview):
                with self.subTest(bad=bad, action=action.__name__):
                    with self.assertRaises(ValueError):
                        action({"card": dict(card, body="yazılmamalı"), **bad}, session=session)
                    self.assertEqual((self.last.read_bytes(), self.threads.read_bytes()), before)

    def test_checkpoint_creates_all_steps_and_replays_via_cli(self):
        beyin_v3_chat_trace.configure(self.state, True)
        session_id = "123456789012345678901234"
        req = {
            "card": {"label": "yeni oturum", "body": "Harika ilerleme kaydedildi."},
            "threads": [{"heading": "Aktif İşler", "next_step": "yeni adım"}],
            "learn": [{"candidate": "Önemli ders", "source": "knowledge/test.md", "scope": "global"}],
            "receipt": {"event_id": "ev-001", "summary": "checkpoint testi", "refs": ["knowledge/test.md"]},
            "chat_trace": "Bugün checkpoint tamamlandı."
        }
        res = self.save(req, harness="antigravity", session=session_id)
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["receipt"], "succeeded")
        for key in ("threads", "card", "chat_trace"):
            self.assertEqual(res["steps"][key], "written")
        self.assertEqual(res["steps"]["learn"]["status"], "recorded")
        text = self.card_text()
        for part in ("12345678", "Harika ilerleme kaydedildi.", "Eski kart gövdesi"):
            self.assertIn(part, text)
        self.assertIn("yeni adım", self.thread_text())
        data = self.cli(req, "antigravity", "--session", session_id)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["steps"]["chat_trace"], "unchanged")
        self.assertEqual(data["steps"]["compact"], "skipped_within_limit")
        self.assertFalse(self.archive.parent.exists())

    def test_the_preview_names_the_error_the_save_would_stop_at(self):
        for step, data in (("threads", [{"old": "- olmayan satır", "new": "- yeni"}]), ("card", {"label": "iki\nsatır", "body": "x"})):
            with self.subTest(step=step):
                preview, saved = (self.save({step: data}, "claude", "s1", dry_run=dry) for dry in (True, False))
                self.assertEqual((preview["status"], preview["steps"][step]), ("failed", saved["steps"][step]))

    def test_no_false_success_for_empty_steps(self):
        before = self.last.read_bytes(), self.threads.read_bytes()
        for request in ({}, {"card": {}, "learn": []}, {"card": {"label": "  "}}, {"card": {"include_goal": True}},
                        {"card": {"title": "", "body": "\n"}}, {"threads": [{"heading": "Aktif İşler", "next_step": " "}]},
                        {"learn": [{"candidate": "  "}]}, {"learn": [{"text": "ders"}]}):
            with self.subTest(request=request):
                for dry in (True, False):
                    self.assertEqual(self.save(request, dry_run=dry)["status"], "failed")
                    self.assertEqual((self.last.read_bytes(), self.threads.read_bytes()), before)
        result = self.save({"card": {"label": "etiket"}, "learn": [{"text": "ders"}]})
        self.assertEqual((result["status"], result["steps"]["card"]), ("partial", "written"))
        result = self.save({"card": {"title": "başlık", "body": "gövde"},
                            "threads": [{"heading": "Aktif İşler", "next_step": "adım"}, {"heading": "eksik"}]})
        self.assertEqual((result["status"], result["steps"]["card"]), ("partial", "written"))
        self.assertIn("adım", self.thread_text())

    def test_an_item_left_out_is_named_while_the_others_are_written(self):
        step, lesson = {"heading": "Aktif İşler", "next_step": "ilk adım"}, {"candidate": "Birinci ders"}
        swap = {"old": "- ilk adım", "new": "- ilk adım bitti"}
        cases = [("learn", lesson, item) for item in ({"text": "B"}, {"candidate": "İkinci", "not": "B"}, {"source": "notes/b.md"})]
        cases += [("threads", step, item) for item in (
            {"next_step": "B"}, {"heading": "B"}, {"old": "- ilk adım"}, {"old": "- ilk adım", "new": None}, {**swap, "next_step": "B"},
            {"heading": "Kira", "next_step": "sor", "old": "B"})]
        for name, whole, item in cases:
            for dry in (True, False):
                with self.subTest(step=name, item=item, dry=dry):
                    result = self.save({name: [{}, whole, item]}, session="eksik", dry_run=dry)
                    self.assertEqual((result["status"], result["steps"][name]["status"]), ("partial", "needs_attention"))
                    self.assertIn(f"text in {name} item 3 was not saved: every {name} item needs", result["steps"][name]["message"])
        self.assertIn("- ilk adım bitti", self.thread_text())
        learned = (self.state / "learning-state.jsonl").read_text(encoding="utf-8")
        self.assertTrue("Birinci ders" in learned and "İkinci" in learned)
        # The corrected request adds only what was missing; an empty item or field holds nothing to lose.
        result = self.save({"learn": [lesson, {"candidate": "B"}, {"candidate": "", "text": " "}],
                            "threads": [step, {**swap, "heading": "Aktif İşler"}, {}]}, session="eksik")
        self.assertEqual((result["status"], result["steps"]["learn"]), ("succeeded", {"status": "recorded", "count": 1}))

    def test_an_empty_new_takes_the_text_out_as_in_note_edit(self):
        self.save({"threads": [{"heading": "Aktif İşler", "next_step": "bayat adım"}, {"heading": "Kira", "next_step": "sor"}]}, session="sil")
        request = {"threads": [{"old": "- bayat adım\n", "new": ""}, {"old": "- sor", "new": "- soruldu"}]}
        for _ in range(2):  # a retry changes nothing
            result = self.save(request, session="sil")
            self.assertEqual(result["status"], "succeeded", result)
            text = self.thread_text()
            self.assertNotIn("bayat adım", text)
            self.assertIn("### Aktif İşler", text)
            self.assertIn("- soruldu", text)
        self.assertEqual(self.save({"threads": [{"old": "hiç yok", "new": ""}]}, session="sil")["status"], "failed")

    def test_the_notes_hold_no_marks_and_the_record_no_text(self):
        import beyin_v3_checkpoint
        for number in range(6):
            self.save({"card": {"label": "Kira", "body": f"Gövde {number}"},
                       "threads": [{"heading": "Kira", "next_step": f"adım {number}"}]}, session="iz")
        text, record = self.thread_text(), self.state / "checkpoint-saved.json"
        self.assertNotIn("<!--", text + self.card_text())
        self.assertEqual([text.count(f"- adım {number}\n") for number in range(6)], [1] * 6)
        self.assertRegex(record.read_text(encoding="utf-8"), r'^\{("[0-9a-f]{64}": "([0-9a-f]{64})?"(, )?)+\}$')
        with patch.object(beyin_v3_checkpoint, "_SAVED_KEYS", 5):
            self.save({"threads": [{"heading": "Çok", "next_step": f"madde {number}"} for number in range(4)]}, session="iz")
        self.assertEqual(len(json.loads(record.read_text(encoding="utf-8"))), 5)

    def test_a_lost_or_damaged_record_costs_a_second_card_and_no_text(self):
        record = self.state / "checkpoint-saved.json"
        for number, damage in enumerate((lambda: record.unlink(), lambda: record.write_text('{"a": '), lambda: record.write_text("7"),
                                         lambda: record.write_bytes(b"\xff\xfe"), lambda: record.write_text('["x"]'))):
            with self.subTest(number=number):
                session = f"kayip-{number}"
                edits = {"threads": [{"heading": session, "next_step": "Ara"}, {"old": "- eski görev", "new": f"- eski görev\n- ek {number}"}]}
                self.save({"card": {"body": f"bir {number}"}, **edits}, session=session)
                damage()
                retry = self.save({"card": {"body": f"bir {number}"}, **edits}, session=session)
                self.assertEqual((retry["steps"]["card"], retry["steps"]["threads"]), ("unchanged", "unchanged"))
                damage()
                self.save({"card": {"body": f"iki {number}"}}, session=session)
                self.save({"card": {"body": f"üç {number}"}}, session=session)
                text = self.card_text()
                self.assertEqual([text.count(f"{word} {number}") for word in ("bir", "iki", "üç")], [1, 0, 1])
                self.assertEqual((self.thread_text().count(f"### {session}\n- Ara\n"), self.thread_text().count(f"- ek {number}\n")), (1, 1))

    def test_a_save_cut_off_before_or_after_the_note_leaves_one_card_and_one_step(self):
        import beyin_v3_checkpoint
        real, record = beyin_v3_checkpoint._update_note, self.state / "checkpoint-saved.json"
        edits = [{"old": "**Durum:** bekliyor", "new": "**Durum:** sürüyor"}, {"heading": "A", "next_step": "Ara"},
                 {"old": "### B\n", "new": "### B\n- Yeni kayıt.\n"}]

        class Killed(BaseException):
            pass

        def killed_before(*args):
            raise Killed

        def killed_after(*args):
            real(*args)
            raise Killed
        for name, kill, same_request in (("before", killed_before, True), ("before", killed_before, False),
                                         ("after", killed_after, True), ("after", killed_after, False)):
            with self.subTest(killed=name, same_request=same_request):
                session = f"{name}-{same_request}"
                send = lambda word: {"card": {"label": "iş", "body": f"{session} {word}"}}
                self.threads.write_text("# Threads\n\n### A\n**Durum:** bekliyor\n\n### B\n**Durum:** açık\n", encoding="utf-8")
                self.save(send("bir"), session=session)
                for request in (send("iki"), {"threads": edits}):
                    with patch.object(beyin_v3_checkpoint, "_update_note", kill), self.assertRaises(Killed):
                        self.save(request, session=session)
                if name == "after":  # meanwhile another topic gets the old text of the edit
                    self.threads.write_text(self.thread_text().replace("açık", "bekliyor"), encoding="utf-8")
                word = "iki" if same_request else "üç"
                result = self.save({**send(word), "threads": edits}, session=session)
                self.assertEqual(result["status"], "succeeded")
                text = self.thread_text()
                self.assertEqual([text.count(line) for line in ("- Ara\n", "- Yeni kayıt.\n", "**Durum:** sürüyor")], [1, 1, 1])
                self.assertEqual((self.card_text().count(session), self.card_text().count(f"{session} {word}\n")), (1, 1))

    def test_a_refused_step_is_written_when_it_is_sent_again(self):
        from beyin_v3_preferences import save
        save(self.vault, {"secret_filter": True})
        clean = self.thread_text()
        self.threads.write_text(clean + "\n### Modem\nŞifre: Qz7mKv2Lp9Wx\n", encoding="utf-8")
        request = {"threads": [{"old": "- eski görev", "new": "- görev bitti"}, {"heading": "Aktif İşler", "next_step": "Gönder"}]}
        self.assertEqual(self.save(request, session="s")["steps"]["threads"]["status"], "needs_attention")
        self.threads.write_text(clean + "\n### Modem\nYeni modem.\n", encoding="utf-8")  # the user took it out, as asked
        self.assertEqual(self.save(request, session="s")["steps"]["threads"], "written")
        self.assertIn("- görev bitti\n- Gönder\n", self.thread_text())

    def test_a_card_a_person_edited_is_known_when_its_request_is_repeated(self):
        request = {"card": {"label": "Teklif", "body": "Gövde."}, "now": "2026-11-22T10:00:00"}
        self.save(request, session="elle")
        self.last.write_text(self.card_text().replace("Gövde.\n", "Gövde.\nElle not.\n"), encoding="utf-8")
        before = self.card_text()
        self.assertEqual(self.save(request, session="elle")["steps"]["card"], "unchanged")
        self.assertEqual(self.card_text(), before)

    def test_a_first_card_cut_off_after_the_note_is_still_this_sessions_card(self):
        import beyin_v3_checkpoint
        real, writes = beyin_v3_checkpoint._saved_keys, []

        def killed_second(state, new=None):
            if new:
                writes.append(new)
                if len(writes) == 2:
                    raise KeyboardInterrupt
            return real(state, new)
        with patch.object(beyin_v3_checkpoint, "_saved_keys", killed_second), self.assertRaises(KeyboardInterrupt):
            self.save({"card": {"label": "Teklif", "body": "Bir."}}, session="ilk")
        self.last.write_text(self.card_text().replace("Bir.\n", "Bir.\nElle not.\n"), encoding="utf-8")
        text = self.write_card("ilk", "İki.", "2026-11-22T10:00:00", "Teklif")
        self.assertRegex(text, r"· Teklif \(önceki\) · [0-9a-f]{8}\nBir\.\nElle not\.\n")

    def _marked(self, session, label, body, now):
        """A card as 3.44 wrote it."""
        from beyin_v3_checkpoint import _step_key
        owner, revision = _step_key(session, "card-owner"), _step_key(session, "card", label, body)
        return (f"## {now} · {label} · {receipt_session(session)[:8]} <!-- beyin-checkpoint:{owner}:{revision} -->\n{body}\n"
                f"<!-- /beyin-checkpoint:{owner} -->\n\n")

    def test_marks_of_older_releases_are_known_and_leave_with_the_next_write(self):
        from beyin_v3_companion import companion_chars, size
        quoted = "```\n<!-- /beyin-checkpoint:" + "a" * 64 + " -->\n```"  # an example the user wrote stays
        old = [self._marked("eski", "Teklif", "Eski gövde.", "2026-11-22 10:00"),
               self._marked("eski", "Teklif", "Ara gövde.", "2026-11-22 09:30").replace("Ara", "<!-- beyin-checkpoint-replaced -->\nAra"),
               self._marked("komşu", "Sera", "Vana.", "2026-11-22 09:00"),
               self._marked("uzak", "Bahçe", "## Yapılan\nÇit.\n\n# Kalan\nKapı.\n" + quoted, "2026-11-22 08:00")]
        note = "# Son oturum\n\n" + "".join(old) + "## 2026-11-21 10:00 · elle · 12345678\nElle yazılan kart.\n"
        own, middle, near, far = (session[:8] for session in map(receipt_session, ("eski", "eski", "komşu", "uzak")))
        rest = (f"## 2026-11-22 09:30 · Teklif (önceki) · {middle}\nAra gövde.\n\n## 2026-11-22 09:00 · Sera · {near}\nVana.\n\n"
                f"## 2026-11-22 08:00 · Bahçe · {far}\n### Yapılan\nÇit.\n\n### Kalan\nKapı.\n{quoted}\n\n"
                "## 2026-11-21 10:00 · elle · 12345678\nElle yazılan kart.\n")
        for typed in ("", "\nElle not."):
            for newline in ("\n", "\r\n"):
                with self.subTest(typed=typed, newline=newline):
                    (self.state / "checkpoint-saved.json").unlink(missing_ok=True)
                    text = note.replace("Eski gövde.", "Eski gövde." + typed)
                    self.last.write_bytes(text.replace("\n", newline).encode())
                    shown = f"# Son oturum\n\n## 2026-11-22 10:00 · Teklif · {own}\nEski gövde.{typed}\n\n{rest}"
                    self.assertEqual(excerpt("Last-Session.md", text), shown)
                    self.assertEqual((companion_chars("Last-Session.md", text), size(self.last)),
                                     (len(shown), len(shown.replace("\n", newline))))
                    self.write_card("eski", "Yeni gövde.", "2026-11-22T11:00:00", "Teklif")
                    kept = f"## 2026-11-22 10:00 · Teklif (önceki) · {own}\nEski gövde.\nElle not.\n\n" if typed else ""
                    written = f"# Son oturum\n\n## 2026-11-22 11:00 · Teklif · {own}\nYeni gövde.\n\n{kept}{rest}"
                    self.assertEqual(self.last.read_bytes().decode(), written.replace("\n", newline))
                    # The neighbour's card lost its marks to that write. Its session still replaces it.
                    self.assertNotIn("Vana.", self.write_card("komşu", "Pompa.", "2026-11-22T12:00:00", "Sera"))

    def test_open_work_that_moves_with_an_archived_card_is_named(self):
        old = "".join(f"## 2026-12-{day:02d} 09:00 · iş {day} · {day:08x}\n{'Ayrıntı. ' * 60}\n**Açık:** iş {day} bekliyor.\n\n"
                      for day in range(9, 1, -1))
        self.last.write_text("# Son oturum\n\n" + old, encoding="utf-8")
        result = self.save({"card": {"label": "yeni", "body": "Bitti."}, "now": "2026-12-10T12:00:00"}, session="tasi")
        self.assertEqual(result["steps"]["compact"], "compacted")
        moved, text = result["moved_to_threads"], self.thread_text()
        self.assertTrue(moved and all(line in text.splitlines() for line in moved))
        self.assertIn("iş 2 bekliyor", "".join(moved))
        closed = next(line for line in moved if "iş 2 bekliyor" in line)
        again = self.save({"threads": [{"old": closed + "\n", "new": ""}]}, session="tasi")
        self.assertEqual((again["status"], again.get("moved_to_threads")), ("succeeded", None))
        self.assertNotIn("iş 2 bekliyor", self.thread_text())

    def test_a_card_never_drops_one_of_two_titles_in_silence(self):
        for title, status in ((" Etiket", "succeeded"), ("Başka başlık", "partial"), (5, "partial")):
            with self.subTest(title=title):
                result = self.save({"card": {"label": "Etiket", "title": title, "body": f"Gövde {title}"}}, session="baslik")
                self.assertEqual(result["status"], status)
                self.assertIn(f"Gövde {title}", self.card_text())
        self.assertIn('needs "label" (or "title", not both)', result["steps"]["card"]["message"])

    def test_a_dropped_learning_still_withholds_the_card_from_its_private_source(self):
        (self.vault / "notes").mkdir(exist_ok=True)
        (self.vault / "notes/ozel.md").write_text("---\nvisibility: private\n---\nSır\n", encoding="utf-8")
        for more in ([], [{"candidate": "Ders"}]):
            result = self.save({"card": {"label": "k", "body": "SIR_KART"},
                                "learn": [{"text": "x", "source": "notes/ozel.md"}, *more]}, session="ozel")
            self.assertEqual(result["steps"]["card"]["refs"], ["notes/ozel.md"])
            self.assertNotIn("SIR_KART", self.card_text())

    def test_a_card_interleaved_by_a_union_merge_is_not_overwritten(self):
        def card(text, label):
            return text[text.rindex("## ", 0, text.index(f"· {label} ·")):] + "\n"
        shared = "\n\n**Açık kalan**\n- yok\n\n**Kaynaklar**\n- knowledge/index.md\n\n"
        for session, other in (("is-pc", "ev-pc"), ("ev-pc", "is-pc")):
            with self.subTest(refreshed=session):
                self.last.write_text("# Last-Session\n", encoding="utf-8")
                text = self.write_card("is-pc", f"Rapor taslağı.{shared}Raporu gönder.", "2026-12-25T12:00:00")
                first = card(text, "is-pc")
                self.last.write_text("# Last-Session\n", encoding="utf-8")
                second = card(self.write_card("ev-pc", f"Fatura kesildi.{shared}Faturayı öde.", "2026-12-25T13:00:00"), "ev-pc")
                # What `git merge-file --union` writes: the shared lines appear once, inside both cards.
                a, b = first.splitlines(True), second.splitlines(True)
                merged = "# Last-Session\n\n" + "".join(a[:2] + b[:-2] + a[-2:-1] + b[-2:])
                self.last.write_text(merged, encoding="utf-8")
                text = self.write_card(session, "Bitti.", "2026-12-25T14:00:00")
                self.assertIn(merged.removeprefix("# Last-Session\n\n"), text.replace(" (önceki)", ""))
                self.assertLess(text.index("Bitti."), text.index("Rapor taslağı."))
                # The new card is whole, so the next save replaces it in place.
                text = self.write_card(session, "Yayınlandı.", "2026-12-25T15:00:00")
                self.assertNotIn("Bitti.", text)
                self.assertIn(merged.removeprefix("# Last-Session\n\n"), text.replace(" (önceki)", ""))

    def test_a_card_that_holds_the_end_of_the_card_above_it_is_not_replaced(self):
        # Both cards end alike, so a union merge writes that end once: the upper card has lost it to the lower one.
        end = "**Açık kalan**\n- yok\n\n"
        self.last.write_text("# Last-Session\n", encoding="utf-8")
        self.write_card("ev-pc", "Fatura kesildi.\n" + end, "2026-12-25T13:00:00")
        above = "## 2026-12-25 12:00 · is-pc · 12345678\nRapor taslağı.\n"
        written = self.card_text()
        for between in ("", "## 2026-12-25 13:30 · ev-pc iki · 87654321\nTeklif.\n\n"):  # or to the second card below it
            with self.subTest(between=between):
                self.last.write_text(written.replace("## 2026", above + between + "## 2026"), encoding="utf-8")
                text = self.write_card("ev-pc", "Bitti.", "2026-12-25T14:00:00")
                self.assertIn(above + between + "## 2026-12-25 13:00 · ev-pc (önceki) · ", text)
                self.assertIn("Fatura kesildi.\n" + end.rstrip(), text)
                self.assertNotIn("Bitti.", self.write_card("ev-pc", "Yayınlandı.", "2026-12-25T15:00:00"))

    def test_a_card_right_below_the_h1_title_is_replaced_in_place(self):
        for prefix in ("# Last-Session\n", "\ufeff# Last-Session\n"):
            with self.subTest(prefix=prefix):
                self.last.write_text(prefix, encoding="utf-8")
                self.write_card("h1-s", "İlk gövde.", "2026-12-25T12:00:00", "Teklif")
                self.last.write_text(self.card_text().replace("\n\n## ", "\n## ", 1), encoding="utf-8")
                text = self.write_card("h1-s", "İkinci gövde.", "2026-12-25T13:00:00", "Teklif")
                self.assertIn("İkinci gövde.", text)
                self.assertNotIn("İlk gövde.", text)
                self.assertNotIn("(önceki)", text)

    def test_only_a_card_that_changed_since_its_save_is_kept_beside_the_new_one(self):
        def checkpoint(body, now):
            return self.write_card("is-pc", body, now)
        other = "a" * 64
        quoted = (f"Örnek kart:\n\n```\n## 2026-12-24 10:00 · ev · 12345678 <!-- beyin-checkpoint:{other}:{other} -->\n"
                  f"metin\n<!-- /beyin-checkpoint:{other} -->\n```\n\n## Sonuç\n")
        self.last.write_text("# Last-Session\n", encoding="utf-8")
        for hour in range(12, 16):  # its own headings and a quoted marker add no copy
            text = checkpoint(quoted + f"Tur {hour}.", f"2026-12-25T{hour}:00:00")
            self.assertEqual(text.count("Örnek kart:"), 1)
        self.assertIn("Tur 15.", text)
        self.last.write_text(text.replace("Tur 15.", "Tur 15, elle düzeltildi."), encoding="utf-8")
        text = checkpoint("## Yapılan\n- bir\n\nTur 15.", "2026-12-25T15:20:00")
        self.assertEqual(text.count("Tur 15, elle düzeltildi."), 1)  # an edited card stays below the new one, once
        self.last.write_text(text.replace("- bir", "- [x] bir"), encoding="utf-8")
        text = checkpoint("## Yapılan\n- iki\n\nTur 15.", "2026-12-25T15:25:00")
        self.assertEqual((text.count("- [x] bir"), text.count("- iki")), (1, 1))
        # A union merge can leave a hand-written card inside this one; it has no marker.
        merged = text.replace("Tur 15.", "Tur 15.\n\n## 2026-12-25 15:30 · elle\nElle yazılan not.")
        self.last.write_text(merged, encoding="utf-8")
        text = checkpoint("Bitti.", "2026-12-25T16:00:00")
        self.assertIn("Elle yazılan not.", text)
        self.assertLess(text.index("Bitti."), text.index("Elle yazılan not."))
        text = checkpoint("Yayınlandı.", "2026-12-25T17:00:00")
        self.assertNotIn("Bitti.", text)
        # It can also leave two opening lines of this session around somebody's text.
        opening = next(line for line in text.splitlines(True) if line.startswith("## "))
        self.last.write_text(text.replace(opening, opening + "\n## Fikir\nElle yazılan fikir.\n\n" + opening, 1), encoding="utf-8")
        for hour in (18, 19):
            text = checkpoint(f"Tur {hour}.", f"2026-12-25T{hour}:00:00")
            self.assertIn("Elle yazılan fikir.", text)
        self.assertNotIn("Tur 18.", text)

    def test_a_card_edited_in_its_heading_or_with_an_open_fence_hides_no_card(self):
        for old, new in ((" · is · ", " (Ayşe 14:30 ara) · is · "), ("A bir", "A bir\n```\nkopya")):
            with self.subTest(new):
                self.last.write_text("# Last-Session\n", encoding="utf-8")
                send = lambda session, body: self.save({"card": {"label": "is", "body": body}}, session=session)
                send("bbb", "B bir")
                send("aaa", "A bir")
                self.last.write_text(self.card_text().replace(old, new, 1), encoding="utf-8")
                send("aaa", "A iki")
                send("bbb", "B iki")
                text = self.card_text()
                self.assertIn(new, text)
                self.assertNotIn("B bir", text)
                self.assertEqual(text.count("\n## "), 3)

    def test_fences_close_once_at_their_indent_and_leave_the_card_below_editable(self):
        cases = [("```\nTraceback", "\n```"), ("~~~~text\n~~~\nTraceback", "\n~~~~"),
                 ("```\nTraceback\n```", ""), ("- ```sh\n  echo hi\n  ```\n\nBitti.", ""),
                 ("1. ~~~\n   echo hi\n   ~~~", ""), ("~~~md\n- ```sh\n~~~\nBitti.", ""),
                 ("- ```sh\n  echo hi\n- sonraki", "")]
        cases.extend((f"- Hata:\n{indent}```\n{indent}Traceback", f"\n{indent}```") for indent in ("  ", "   ", "\t"))
        for i, (body, ending) in enumerate(cases):
            newline = "\r\n" if i % 2 else "\n"
            with self.subTest(body=body, newline=newline):
                self.last.write_bytes(("# Last-Session" + newline).encode())
                self.write_card("older", "İş sürüyor.", "2026-11-22T10:00:00")
                self.write_card("newer", body, "2026-11-22T10:10:00")
                saved = self.write_card("older", "İş bitti.", "2026-11-22T10:20:00")
                expected = f"\n{body}{ending}\n\n## "
                self.assertIn(expected.replace("\n", newline).encode(), self.last.read_bytes())
                self.assertNotIn("İş sürüyor.", saved)
                self.assertEqual(saved.count("· older ·"), 1)

    def test_a_step_is_not_written_into_a_code_block_that_threads_never_closes(self):
        self.threads.write_text("# Threads\n\n### Sera\n- eski adım\n\n### Hata\n```\nTraceback\n\n### Fatura\n- KDV\n", encoding="utf-8")
        before = self.threads.read_bytes()
        def step(heading, *edits, **options):
            return self.save({
                "threads": [*edits, {"heading": heading, "next_step": f"{heading} adımı"}]}, session="s", **options)["steps"]["threads"]
        for heading in ("Fatura", "Hata", "Yeni konu"):
            for options in ({}, {"dry_run": True}):
                with self.subTest(heading=heading, **options):
                    result = step(heading, **options)
                    self.assertEqual(result["status"], "needs_attention")
                    self.assertIn("never closed (```)", result["message"])
                    self.assertEqual(self.threads.read_bytes(), before)
        self.assertEqual(step("Sera"), "written")  # the block is below this topic
        self.assertEqual(step("Fatura", {"old": "Traceback\n", "new": "Traceback\n```\n"}), "written")
        text = self.thread_text()
        self.assertEqual(text.count("### Fatura"), 1)
        self.assertIn("### Fatura\n- KDV\n- Fatura adımı\n", text)

    def test_a_heading_and_step_copied_from_the_file_with_their_marks_find_the_topic(self):
        self.threads.write_text("# Threads\n\n## Active Threads\n### Fatura\n- KDV\n\n## Closed Threads\n", encoding="utf-8")
        for step in ("- Fatura adımı", "* [ ] Dekontu ekle", "#12 numaralı işi kapat"):
            self.save({"threads": [{"heading": "### Fatura", "next_step": step}]}, "claude", "s1")
        self.assertIn("### Fatura\n- KDV\n- Fatura adımı\n- [ ] Dekontu ekle\n- #12 numaralı işi kapat\n",
                      self.threads.read_text(encoding="utf-8"))

    def test_a_closed_block_on_the_line_of_a_list_item_or_below_a_bom_takes_no_step_away(self):
        topic = "### Fatura\n- eski adım\n"
        for name, text in (
                ("bullet", topic + "- ```sh\n  npm test\n  ```\n- bir adım daha\n"),
                ("number", topic + "1. ```sh\n   npm test\n   ```\n"),
                ("tab", topic + "-\t~~~\n\tnpm test\n\t~~~\n"),
                ("nested", topic + "- a\n  - ```sh\n    npm test\n    ```\n"),
                ("ends with its item", topic + "- ```sh\n  npm test\n"),
                ("example inside another block", topic + "  ~~~markdown\n- ```sh\n  ~~~\n"),
                ("ended above", "### Sera\n- ```sh\n  npm test\n\n" + topic),
                ("byte order mark", "\ufeff```\nörnek\n```\n" + topic)):
            with self.subTest(name):
                newline = "\r\n" if name in ("tab", "bullet", "byte order mark") else "\n"
                written = text.replace("\n", newline)
                for step in ("KDV'yi yatır", "Dekontu sakla"):
                    written = self.add_step(written, "Fatura", step)
                self.assertEqual(written.count("### Fatura"), 1)
                self.assertTrue(written.endswith(f"- KDV'yi yatır{newline}- Dekontu sakla{newline}"))

    def test_steps_find_topics_around_list_fences(self):
        body = "1. ```sh\n  pip install x\n  ```\n\n### Tez\n- ```sh\nmake tez\n```\n\n### Bütçe\nbekliyor\n"
        text = "# Threads\n\n### Kurulum\n" + body
        for heading in ("Kurulum", "Tez", "Bütçe", "Yeni konu"):
            text = self.add_step(text, heading, "ilk adım")
            self.assertEqual(text.count(f"### {heading}\n"), 1)
            self.assertIn("- ilk adım\n", text.partition(f"### {heading}\n")[2].partition("###")[0])

    def test_archiving_a_card_with_an_open_fence_keeps_an_active_card_below_it(self):
        from beyin_v3_parallel import touch
        self.last.write_text("# Last-Session\n", encoding="utf-8")
        now = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
        for session, body in (("open-session", "İş sürüyor."), ("other-session", "```\nTraceback"),
                              ("last-session", "x" * 3000)):
            touch(self.state, "claude", "open-session", now=now.timestamp(), vault=self.vault)
            result = self.save({"card": {"label": session, "body": body}, "now": now.isoformat()}, session=session)
            now += timedelta(hours=3)
        self.assertEqual(result["steps"]["compact"], "compacted")
        live = self.card_text()
        self.assertNotIn("Traceback", live)  # the finished session's card moved to the archive
        self.assertIn("İş sürüyor.", live)

    def test_first_card_creation_replay_and_update_preserve_bom_eol_and_sibling(self):
        sibling = b"\r\n## 2026-11-20 10:00 - sibling\r\nSibling body\r\n"
        for bom, other in ((b"", b""), (b"\xef\xbb\xbf", b""), (b"\xef\xbb\xbf", sibling)):
            with self.subTest(bom=bool(bom), sibling=bool(other)):
                self.last.write_bytes(bom)
                session = "first-card"
                self.write_card(session, "First body", "2026-11-22T10:00:00")
                first = self.last.read_bytes()
                self.assertTrue(first.startswith(bom + b"## 2026-11-22 10:00"))
                if other:
                    first = first.replace(b"\n", b"\r\n") + other
                    self.last.write_bytes(first)
                request = {"card": {"label": session, "body": "First body"}, "now": "2026-11-22T10:00:00"}
                self.assertEqual(self.save(request, session=session)["steps"]["card"], "unchanged")
                self.assertEqual(self.last.read_bytes(), first)
                self.write_card(session, "Second body", "2026-11-22T10:30:00", "Updated")
                raw = self.last.read_bytes()
                self.assertTrue(raw.startswith(bom + b"## 2026-11-22 10:30"))
                self.assertEqual(raw.count(b"## "), 1 + bool(other))
                self.assertNotIn(b"First body", raw)
                if other:
                    self.assertTrue(raw.endswith(other))
                    self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_bom_does_not_hide_the_just_written_card_from_compaction(self):
        session = "synthetic-leading-card"
        # The newer timestamp protects the sibling. Ownership must also protect our card.
        sibling = "## 2026-11-25 12:00 · future · ffffffff\r\nFUTURE " + "x" * 1300 + "\r\n"
        original = ("\ufeff" + sibling).encode()
        self.last.write_bytes(original)
        req = {"card": {"label": "fresh", "body": "FRESH " + "x" * 2000}, "now": "2026-11-21T10:05:00"}
        preview = self.preview(req, session=session)
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        self.assertEqual(self.last.read_bytes(), original)
        for action in ("written", "unchanged"):
            result = self.save(req, session=session)
            self.assertEqual(result["steps"]["card"], action)
            self.assertEqual(result["steps"]["compact"], "needs_rewrite")
            live = self.last.read_bytes()
            self.assertTrue(live.startswith(b"\xef\xbb\xbf## 2026-11-21"))
            self.assertIn(b"FRESH", live)
            self.assertTrue(live.endswith(sibling.encode()))

    def test_bom_stays_live_when_the_first_card_moves(self):
        from beyin_v3_compact import decisions, open_items, plan, relink_for_archive
        older = "## 2026-11-20 12:00 · [earlier](../note.md) · 11111111\r\n"
        body = "**Decision:** Keep\r\n**Open:** Follow up\r\n" + "x" * 500 + "\r\n"
        newer = "## 2026-11-21 12:00 · latest · 22222222\r\nLatest\r\n"
        text = "\ufeff" + older + body + newer
        result = plan(text, "Last-Session.md", 200, "pointer")
        self.assertTrue(result["live"].startswith("\ufeff" + newer))
        self.assertEqual(result["archive"], older + body)
        self.assertIn("[earlier](../../note.md)", relink_for_archive(result["archive"], text, "folder"))
        self.assertEqual(decisions(text, result["moved_lines"]), [(older.strip(), "**Decision:** Keep")])
        self.assertEqual(open_items(text, result["moved_lines"], datetime(2026, 11, 21)),
                         [(older.strip(), "Follow up")])

    def test_last_session_history_at_file_start_stays_out_of_the_opening_after_a_bom(self):
        for heading in ("## Previous Sessions", "## Önceki oturumlar"):
            for pointer in ("", "Arşiv: `Archive.md`\r\n"):
                with self.subTest(heading=heading, pointer=bool(pointer)):
                    text = heading + "\r\n" + pointer + "## 2026-11-01 12:00\r\nOLD_CARD\r\n"
                    plain = excerpt("Last-Session.md", text)
                    self.assertNotIn("OLD_CARD", plain)
                    self.assertEqual(excerpt("Last-Session.md", "\ufeff" + text), plain)

    def test_card_updates_only_its_session_with_shared_prefix(self):
        self.last.write_text("# Son oturum\n", encoding="utf-8", newline="\n")
        for session, label, body in (
            ("abcdabcd1111111111111111", "İstanbul", "birinci gövde"),
            ("abcdabcd2222222222222222", "ılık", "ikinci gövde"),
            ("abcdabcd1111111111111111", "Arşiv", "güncel gövde"),
        ):
            request = {"card": {"label": label, "body": body}}
            result = self.save(request, session=session)
            self.assertEqual(result["steps"]["card"], "written")
        content = self.card_text()
        self.assertTrue(content.startswith("# Son oturum\n"))
        self.assertIn("ikinci gövde", content)
        self.assertIn("güncel gövde", content)
        self.assertNotIn("birinci gövde", content)
        result = self.save(dict(request, now="2026-11-23T10:12:00"), session=session)
        self.assertEqual(result["steps"]["card"], "unchanged")
        self.assertEqual(self.card_text(), content)

    def test_without_one_companion_folder_the_reason_is_named_and_the_receipt_is_kept(self):
        request = {"card": {"body": "Kart"}, "threads": [{"heading": "Pompa", "next_step": "Ölç"}],
                   "receipt": {"event_id": "off", "summary": "Pompa denetlendi.", "refs": ["knowledge/test.md"]}}
        parts, second = self.vault / ".beyin-parts.json", self.vault / "Echo"
        second.mkdir()
        for reason in ("more than one folder", "seed/companion"):
            for dry in (True, False):
                with self.subTest(reason=reason, dry_run=dry):
                    result = self.save(request, "claude", "s1", dry_run=dry)
                    self.assertEqual((result["status"], result["steps"]["receipt"]), ("partial", "planned" if dry else "succeeded"))
                    for step in ("card", "threads"):
                        self.assertEqual(result["steps"][step]["status"], "needs_attention")
                        self.assertIn(reason, result["steps"][step]["message"])
            parts.write_text('{"version": 1, "parts": {"seed/companion": "off"}}', encoding="utf-8")
        self.assertNotIn("Kart", self.card_text())

    def test_unknown_field_error_never_repeats_a_value(self):
        token = "sk-" + "ant-api03-" + "Zq7Xw9Kt2Lm4Pv8Rb3Nc6Hd1"
        request = {"card": {"body": "x"}, token: 1, "Ayşe ile özel konu": 1, "k" * 5000: 1, "receipts": {}}
        with self.assertRaises(ValueError) as caught:
            self.save(request, session="alan1234")
        message = str(caught.exception)
        self.assertIn("unknown field: receipts, 3 more (known: ", message)
        self.assertNotIn("Zq7Xw9", message)
        self.assertNotIn("Ayşe", message)
        self.assertLess(len(message), 300)

    def test_a_misspelled_receipt_field_is_refused_before_anything_is_written(self):
        (self.vault / "notes").mkdir(exist_ok=True)
        (self.vault / "notes/pompa.md").write_text("# Pompa\n", encoding="utf-8")
        receipt = {"event_id": "pompa-1", "summary": "Vana takıldı.", "refs": ["notes/pompa.md"]}
        before = self.last.read_bytes()
        with self.assertRaisesRegex(ValueError, "receipt has unknown field: link "):
            self.save({"card": {"body": "Kart"}, "receipt": dict(receipt, link=["https://example.org/pr/1"])}, "claude", "s1")
        self.assertEqual((self.last.read_bytes(), (self.vault / "receipts").exists()), (before, False))
        receipt.update(links=["https://example.org/pr/1"], session="s1", harness="claude", client="claude")  # as in a receipt
        self.assertEqual(self.save({"receipt": receipt}, "claude", "s1")["steps"]["receipt"], "succeeded")

    def test_manual_edits_stay_below_the_new_card_through_replay_and_replacement(self):
        original = self.last.read_bytes()
        note = "Ayşe Hanım indirim istedi."
        edits = [("İlk gövde.", "İlk gövde.\n" + note), ("Teklif · taslak", "Teklif · taslak, " + note),
                 ("10:00 · Teklif", "10:00(öğlen) · Teklif"), ("Açık\nTeklif\n", f"Açık\nTeklif\n{note}\n"),
                 ("Açık\nTeklif\n", "Açık\nTeklif\n```sh\nls -la\n"), ("Açık\nTeklif\n", f"Açık\nTeklif\n\n{note}\n")]
        session = "typed-note"
        for old, new in edits:
            for end in ("\n", "\r\n"):
                with self.subTest(edit=new, newline=end):
                    self.last.write_bytes(original)
                    body = "## Durum\nİlk gövde.\n\n## Açık\nTeklif"
                    first = self.write_card(session, body, "2026-11-22T10:00:00", "Teklif · taslak")
                    self.assertIn(old, first)
                    self.last.write_bytes(first.replace(old, new).replace("\n", end).encode())
                    later = {"card": {"label": "Teklif", "body": "İkinci gövde."}, "now": "2026-11-22T10:30:00"}
                    for action in ("written", "unchanged"):
                        self.assertEqual(self.save(later, session=session)["steps"]["card"], action)
                        if action == "written":
                            raw = self.last.read_bytes()
                        self.assertEqual(self.last.read_bytes(), raw)
                    if end == "\r\n":
                        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                    kept = new.strip()
                    if "```sh" in new:
                        kept += "\n```\n\n## 2026-11-01"
                    text = self.card_text()
                    self.assertLess(text.index("İkinci gövde."), text.index(kept))
                    self.assertLess(text.index(kept), text.index("Eski kart gövdesi"))
                    live = self.write_card(session, "Üçüncü gövde.", "2026-11-22T11:00:00")
                    self.assertNotIn("İkinci gövde.", live)
                    self.assertEqual(live.count("Üçüncü gövde."), 1)
                    self.assertEqual(live.count(kept), 1)
                    self.assertIn("## Açık\nTeklif", live)

    def test_level_two_headings_in_a_card_body_do_not_end_it_in_the_opening(self):
        from beyin_v3_companion import context, handoff_card, own_card_span
        session = "123456789012345678901234"
        original = self.last.read_bytes()
        done = "".join(f"- Yapılan iş {i}: kaynak notu güncellendi ve doğrulandı.\n" for i in range(18))
        body = ("## Yapılanlar\n" + done + "\n```md\n<!-- /beyin-checkpoint:" + "a" * 64 + " -->\n## Örnek\n```\n"
                "\n## Açık kalanlar\n- KAPORA iste.\n\n## Sonraki adım\nAYSE aranacak.")
        self.threads.write_text("# Threads\n\n## Active Threads\n\n" + "".join(
            f"### Konu {i}\n**Durum:** Sürüyor, ayrıntı aşağıda.\n**Sonraki adım:** Belgeyi hazırla.\n\n"
            for i in range(12)), encoding="utf-8", newline="\n")
        for style in ("## ", "### "):
            with self.subTest(style=style):
                self.last.write_bytes(original)
                request = {"card": {"label": "Teklif", "body": body.replace("## ", style)}, "now": "2026-11-22T10:00:00"}
                self.save(request, session=session)
                # A line typed below the end mark still belongs to the card above it.
                written = self.card_text().replace("\n\n## 2026-11-01", "\nELLE satır.\n\n## 2026-11-01")
                self.last.write_text(written, encoding="utf-8", newline="\n")
                for rules in (60, 90):
                    (self.comp / "Kurallar.md").write_text("# Kurallar\n\n" + "".join(
                        f"- **kural:** Kural {i}: müşteri işlerinde kaynak notu yaz ve tarih ekle.\n" for i in range(rules)),
                        encoding="utf-8", newline="\n")
                    self.sync.sync()
                    opening = context(self.sync.store, 8000, "", "claude")
                    self.assertIn("KAPORA iste.", opening, rules)
                    self.assertIn("AYSE aranacak.", opening, rules)
                older = written.index("## 2026-11-01")
                self.assertEqual(handoff_card(written), written[:older].rstrip() + "\n")
                parallel = self.write_card("parallel", "Paralel not.", "2026-11-22T10:30:00")
                own = written[written.index("## 2026-11-22"):older].rstrip()
                self.assertEqual(own_card_span(parallel, session[:8]), own)

    def test_a_card_without_its_own_end_mark_ends_at_the_next_heading(self):
        from beyin_v3_companion import handoff_card
        first, other = ("## 2026-11-22 10:%02d · Teklif · 1234567%d <!-- beyin-checkpoint:%s:%s -->\n"
                        % (30 - i, i, mark * 64, "f" * 64) for i, mark in enumerate("ab"))
        end = "<!-- /beyin-checkpoint:%s -->\n"
        for rest in ("## Not\nB\n", "## Not\nB\n" + end % ("b" * 64), other + "B\n" + end % ("a" * 64)):
            with self.subTest(rest=rest):
                self.assertEqual(handoff_card(first + "A\n" + rest), first + "A\n")
                history = first + "A\n" + rest.replace("## Not", "## Önceki oturumlar")
                shown = re.sub(r" <!-- beyin\S+ -->|<!-- /beyin\S+ -->\n", "", history.partition("## Önceki")[0])
                self.assertEqual(excerpt("Last-Session.md", history), shown)

    def test_a_previous_heading_in_a_card_body_does_not_start_the_history(self):
        session = "123456789012345678901234"
        body = "Bitti.\n\n## Önceki oturumdan kalan\n- KAPORA iste.\n\n## Previous notes\nAYSE aranacak."
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.last.write_bytes("# Last-Session\n\n## Önceki oturumlar\nESKI_KART\n".replace("\n", newline).encode())
                self.save({"card": {"label": "Teklif", "body": body}}, session=session)
                written = self.last.read_bytes().decode()
                self.assertEqual(excerpt("Last-Session.md", written), written[:written.index("## Önceki oturumlar")])

    def test_a_card_sent_with_the_typed_line_leaves_no_second_copy(self):
        request = {"card": {"label": "Teklif", "body": "Gövde."}, "now": "2026-11-22T10:00:00"}
        self.save(request, session="typed-note")
        self.last.write_text(self.card_text().replace("Gövde.\n", "Gövde.\nElle not.\n"),
                        encoding="utf-8", newline="\n")
        request["card"]["body"] = "Gövde.\nElle not."
        result = self.save(request, session="typed-note")
        self.assertEqual(result["steps"]["card"], "unchanged")
        self.assertEqual(self.card_text().count("Elle not."), 1)
        self.write_card("typed-note", "Sonraki.", "2026-11-22T10:30:00", "Teklif")  # the session knew the line
        self.assertNotIn("Elle not.", self.card_text())

    def test_card_heading_uses_local_wall_time(self):
        local = datetime(2026, 11, 23, 12, 0).astimezone().utcoffset()
        other = timezone(local + timedelta(hours=-3 if local >= timedelta(0) else 3))
        stamp = datetime(2026, 11, 23, 12, 0, tzinfo=other)
        content = self.write_card("saat1234", "gövde", stamp.isoformat(), "saat")
        self.assertIn(f"## {stamp.astimezone():%Y-%m-%d %H:%M} · saat · ", content)
        utc_now = datetime(2026, 11, 23, 15, 35, tzinfo=timezone.utc)
        with patch("beyin_v3_checkpoint.datetime", wraps=datetime) as clock:
            clock.now.return_value = utc_now
            self.save({"card": {"label": "varsayılan", "body": "gövde"}}, session="vars1234")
        content = self.card_text()
        self.assertIn(f"## {utc_now.astimezone():%Y-%m-%d %H:%M} · varsayılan · ", content)

    def test_archived_cards_keep_equal_decisions_under_their_own_headings(self):
        body = "Özet.\n\n## Kararlar\n**Karar:** Yayın ertelendi.\n\n" + "Ayrıntı cümlesi burada duruyor. " * 40
        headings = []
        for day in range(20, 24):
            live = self.write_card(f"oturum-{day}", body, f"2026-12-{day}T10:00:00", f"proje {day}")
            headings.append(next(line for line in live.splitlines() if f"proje {day}" in line))
        ledger = (self.comp / "Kararlar.md").read_text(encoding="utf-8")
        recorded = [line for line in ledger.splitlines() if line.startswith("## ")]
        archived = [heading for heading in headings if heading not in live]
        self.assertGreaterEqual(len(archived), 2)
        self.assertCountEqual(recorded, archived)
        self.assertEqual(ledger.count("**Karar:** Yayın ertelendi."), len(archived))

    def _archive_checkpoint_card(self):
        old = {
            "card": {"label": "previous", "body": "Synthetic previous card. " * 35},
            "receipt": {"event_id": "checkpoint-previous", "summary": "Synthetic result",
                        "refs": ["knowledge/test.md"]},
            "now": "2026-11-18T12:00:00",
        }
        first = self.save(old, "claude", "archive-owner")
        self.assertEqual(first["steps"]["card"], "written")
        self.assertEqual(first["steps"]["receipt"], "succeeded")
        newer = {"card": {"body": "Synthetic filler. " * 128}, "now": "2026-11-18T14:01:00"}
        moved = self.save(newer, "claude", "other-owner")
        self.assertEqual(moved["steps"]["compact"], "compacted")
        self.assertIn(b"Synthetic previous card.", self.archive.read_bytes())
        self.assertNotIn("Synthetic previous card.", self.card_text())
        return old, self.archive

    def test_checkpoint_reports_its_different_archived_revision_without_card_text(self):
        old, archive = self._archive_checkpoint_card()
        retry = self.save(old, "claude", "archive-owner")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        self.assertEqual(retry["steps"]["receipt"], "succeeded")
        self.assertNotIn("previous_card_archived", retry)
        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T14:02:00"}
        other = self.save(new, "claude", "unrelated-owner")
        self.assertNotIn("previous_card_archived", other)
        before_archive = archive.read_bytes()
        resumed = self.save(new, "claude", "archive-owner")
        self.assertEqual(resumed["steps"]["card"], "written")
        self.assertIs(resumed.get("previous_card_archived"), True)
        self.assertNotIn("Synthetic previous card.", json.dumps(resumed))
        self.assertNotIn(archive.name, json.dumps(resumed))
        self.assertEqual(archive.read_bytes(), before_archive)
        script = Path(__file__).resolve().parents[1] / "scripts" / "beyin_entry.py"
        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(script))
        rendered = entry["human_result"](resumed, "checkpoint")
        self.assertIn("Bu oturumun \u00f6nceki devir kart\u0131 ar\u015fivde.", rendered)
        self.assertNotIn("Synthetic previous card.", rendered)
        repeated = self.save(new, "claude", "archive-owner")
        self.assertEqual(repeated["steps"]["card"], "unchanged")
        self.assertNotIn("previous_card_archived", repeated)

    def test_checkpoint_archive_notice_reads_a_leading_bom_before_a_card_or_fence(self):
        from beyin_v3_checkpoint import _prepare_card
        from beyin_v3_compact import _record
        old, archive = self._archive_checkpoint_card()
        source = self.last.relative_to(self.vault).as_posix()
        card, *_ = _prepare_card("", old["card"], "archive-owner", datetime.fromisoformat(old["now"]))
        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T14:02:00"}
        for fenced in (False, True):
            with self.subTest(fenced=fenced):
                self.last.write_bytes(b"# Last-Session\r\n")
                payload = "~~~md\n" + card + "~~~\n" if fenced else card
                record = _record("move", source, "example", "\ufeff" + payload, "\n")
                archive.write_bytes(record.encode())
                result = self.save(new, "claude", "archive-owner")
                self.assertEqual(result["steps"]["card"], "written")
                self.assertIs(result.get("previous_card_archived"), None if fenced else True)
                self.assertEqual(archive.read_bytes(), record.encode())

    def test_checkpoint_archive_notice_requires_verified_move_and_shareable_live_note(self):
        from beyin_v3_checkpoint import _prepare_card
        from beyin_v3_compact import _record
        old, archive = self._archive_checkpoint_card()
        card_path = self.comp / "Last-Session.md"
        live = card_path.read_text(encoding="utf-8")
        saved = archive.read_text(encoding="utf-8")
        source = card_path.relative_to(self.vault).as_posix()
        archived_card, *_ = _prepare_card("", old["card"], "archive-owner", datetime.fromisoformat(old["now"]))
        fenced = _record("move", source, "example", "```md\n" + archived_card + "```\n", "\n")
        corrupt = saved.replace("Synthetic previous card.", "Synthetic altered card.")
        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T14:02:00"}
        for label, prefix, content in (
            ("private", "---\nvisibility: private\n---\n", saved),
            ("remote disallowed", "---\nremote_allowed: false\n---\n", saved),
            ("remote disallowed, other case", "---\nRemote_allowed: false\n---\n", saved),
            ("corrupt move", "", corrupt),
            ("fenced example", "", fenced),
        ):
            with self.subTest(label=label):
                card_path.write_text(prefix + live, encoding="utf-8", newline="\n")
                archive.write_text(content, encoding="utf-8", newline="\n")
                result = self.save(new, "claude", "archive-owner")
                self.assertEqual(result["steps"]["card"], "written")
                self.assertNotIn("previous_card_archived", result)

    def test_disabled_compaction_limit_uses_characters_and_stays_off(self):
        limits = self.state / "companion-limits.json"
        limits.write_text(json.dumps({"Last-Session.md": 0, "Threads.md": 1000}), encoding="utf-8", newline="\n")
        self.last.write_text("a" * 5000, encoding="utf-8")
        self.threads.write_text("Ş" * 900, encoding="utf-8")
        result = self.save({})
        self.assertEqual(result["steps"]["compact"], "skipped_within_limit")
        self.assertFalse((self.comp / ".beyin-compact.lock").exists())

    def test_invalid_limits_report_partial_without_archiving(self):
        (self.state / "companion-limits.json").write_text('{"Last-Session.md": "yanlış"}', encoding="utf-8")
        result = self.save({"card": {"body": "İş tamamlandı"}})
        self.assertEqual(result["steps"]["compact"], "needs_attention")
        self.assertEqual(result["steps"]["card"], "written")
        self.assertEqual(result["status"], "partial")
        self.assertFalse((self.comp / "Arşiv").exists())

    def test_bad_receipt_leaves_the_card(self):
        request = {"card": {"body": "Kartım."},
                   "receipt": {"event_id": "bad", "summary": "bozuk ref", "refs": ["missing.md"]}}
        res = self.save(request, session="session-error")
        self.assertEqual((res["status"], res["steps"]["receipt"]["status"]), ("partial", "error"))
        self.assertIn("Kartım.", self.card_text())

    def test_a_parallel_save_between_read_and_write_costs_no_step(self):
        import beyin_v3_checkpoint as checkpoint
        apply, busy = checkpoint.note_apply, []
        def other_session_first(sync, request):
            if request['source'] not in busy:
                busy.append(request['source'])
                path = self.vault / request['source']
                path.write_text(path.read_text(encoding='utf-8') + '\n### Diğer oturum\n- satırı\n', encoding='utf-8')
            return apply(sync, request)
        request = {'card': {'label': 'kapanış', 'body': 'Kartım.'},
                   'threads': [{'heading': 'Aktif İşler', 'next_step': 'yeni adım'}]}
        with patch.object(checkpoint, 'note_apply', other_session_first):
            result = self.save(request, 'claude', 'a' * 24)
        self.assertEqual((result['status'], len(busy)), ('succeeded', 2))
        for name, mine in (('Last-Session.md', 'Kartım.'), ('Threads.md', '- yeni adım')):
            text = (self.comp / name).read_text(encoding='utf-8')
            self.assertEqual((text.count(mine), text.count('### Diğer oturum')), (1, 1))

    def edited_in_between(self, request, name, old, new, session='a' * 24):
        """Run the checkpoint while someone replaces old with new after its first read of the note."""
        import beyin_v3_checkpoint as checkpoint
        apply, path, edited = checkpoint.note_apply, self.comp / name, []
        def edit_first(sync, note_request):
            if not edited:
                text = path.read_bytes().decode('utf-8')
                newline = '\r\n' if '\r\n' in text else '\n'
                before, after = (part.replace('\r\n', '\n').replace('\n', newline) for part in (old, new))
                self.assertEqual(text.count(before), 1)
                path.write_bytes(text.replace(before, after).encode('utf-8'))
                edited.append(path.read_bytes())
            return apply(sync, note_request)
        with patch.object(checkpoint, 'note_apply', edit_first):
            steps = self.save(request, 'claude', session)['steps']
        return steps, path.read_bytes() == edited[0], path.read_text(encoding='utf-8')

    def test_an_edit_inside_the_own_card_is_a_conflict_and_stays(self):
        def card(body):
            return {'card': {'label': 'kapanış', 'body': body}}
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                self.last.write_text('## 2026-11-01 10:00 · eski · 12345678\nEski kart.\n', encoding='utf-8', newline=newline)
                self.save(card('v1'), 'claude', 'a' * 24)
                steps, untouched, text = self.edited_in_between(
                    card('v2'), 'Last-Session.md', 'v1\n', 'v1\nHukuk onayı gelmeden gönderme.\n')
                self.assertEqual(steps['card']['status'], 'error')
                self.assertIn('edited while', steps['card']['message'])
                self.assertTrue(untouched)
                # The next checkpoint has read the edit; one outside the card still costs nothing.
                steps, _, text = self.edited_in_between(card('v2, onay bekleniyor'), 'Last-Session.md', 'Eski kart.', 'Eski kart, düzeltildi.')
                self.assertEqual(steps['card'], 'written')
                self.assertIn('v2, onay bekleniyor', text)
                self.assertIn('Eski kart, düzeltildi.', text)

    def test_a_card_the_same_session_saved_in_between_is_replaced_only_by_the_same_text(self):
        from beyin_v3_checkpoint import _prepare_card
        request = {'card': {'label': 'kapanış', 'body': 'v2'}}
        for body, expected, newline in (('v2', 'unchanged', '\n'), ('v2', 'unchanged', '\r\n'),
                                        ('v3', 'error', '\n'), ('v3', 'error', '\r\n')):
            with self.subTest(body=body, newline=newline):
                self.last.write_text('# Last-Session\n\nSON\n', encoding='utf-8', newline=newline)
                session = f'{len(newline)}{body[1]}' * 12
                other = _prepare_card('', {'label': 'kapanış', 'body': body}, session, datetime(2026, 11, 2, 9))[0]
                steps, untouched, _ = self.edited_in_between(request, 'Last-Session.md', 'SON\n', other, session)
                status = steps['card'] if isinstance(steps['card'], str) else steps['card']['status']
                self.assertEqual((status, untouched), (expected, True))

    def test_an_edit_of_the_topic_a_step_changes_is_a_conflict_and_stays(self):
        step, swap = {'heading': 'Fatura', 'next_step': 'gönder'}, {'old': '- KDV', 'new': '- KDV ödendi'}
        for name, item, old, new, status in (
                ('a line in the topic', step, '- KDV\n', '- KDV\n- onay bekle\n', 'error'),
                ('the topic is gone', step, '### Fatura\n- KDV\n', 'Fatura işi bitti.\n', 'error'),
                ('the line to replace', swap, '- KDV\n', '- KDV (iptal)\n', 'error'),
                ('another topic', step, '- su\n', '- su, akşam\n', 'written'),
                ('another topic, a replacement', swap, '- su\n', '- su, akşam\n', 'written')):
            for newline in ('\n', '\r\n'):
                with self.subTest(name, newline=newline):
                    self.threads.write_text('# Threads\n\n### Fatura\n- KDV\n\n### Sera\n- su\n', encoding='utf-8', newline=newline)
                    steps, untouched, text = self.edited_in_between(
                        {'threads': [item]}, 'Threads.md', old, new, session=f'{name}-{len(newline)}')
                    self.assertEqual(steps['threads'] if status == 'written' else steps['threads']['status'], status)
                    self.assertEqual(untouched, status == 'error')
                    self.assertIn(new, text)

    def test_retry_after_interrupted_candidate_does_not_duplicate_writes(self):
        request = {
            "threads": [{"heading": "Aktif İşler", "next_step": "Şifreyi yenile"}],
            "learn": [{"candidate": "İstanbul ılık", "source": "knowledge/test.md"}],
        }
        def write_then_fail(*args, **kwargs):
            stage_candidate(*args, **kwargs)
            raise OSError("injected interruption after candidate append")
        with patch("beyin_v3_checkpoint.stage_candidate", side_effect=write_then_fail):
            result = self.save(request, session="checkpoint-retry")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertEqual(result["steps"]["learn"]["status"], "error")
        request["threads"][0]["next_step"] = " Şifreyi yenile "
        request["learn"][0]["candidate"] = " İstanbul ılık "
        retry = self.save(request, session="checkpoint-retry")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        threads = self.thread_text()
        records = [json.loads(line) for line in
                   (self.state / "learning-state.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((threads.count("Şifreyi yenile"), len(records)), (1, 1))
        self.assertEqual(records[0]["candidate"], "İstanbul ılık")

    def test_redacted_candidate_retry_counts_only_the_stored_entry(self):
        request = {"learn": [{"candidate": "OPENAI_API_KEY=sk-" + "x" * 32}]}
        first = self.save(request, session="redaction")
        self.assertEqual(first["steps"]["learn"], {"status": "recorded", "count": 1})
        self.assertEqual(health(self.state)["total"], 1)
        retry = self.save(request, session="redaction")
        self.assertEqual(health(self.state)["total"], 1)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})

    def test_retry_repairs_threads_projection_after_note_replacement(self):
        request = {"threads": [{"heading": "Aktif İşler", "next_step": "İndeks onarılsın"}]}
        with patch.object(self.sync, "sync", side_effect=OSError("injected failure during readback")):
            interrupted = self.save(request, session="repair")
        self.assertEqual(interrupted["steps"]["threads"]["status"], "error")
        note = self.comp / "Threads.md"
        committed = note.read_bytes()
        self.assertIn("İndeks onarılsın".encode(), committed)
        retry = self.save(request, session="repair")
        self.assertEqual(retry["steps"]["threads"], "unchanged")
        self.assertEqual(note.read_bytes(), committed)
        with self.sync.store._connect() as db:
            payload, = db.execute(
                "SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                (note.relative_to(self.vault).as_posix(),),
            ).fetchone()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(committed).hexdigest())

    def test_threads_matches_exact_headings_and_applies_a_batch(self):
        initial = "---\r\ntitle: İşler\r\n---\r\n# Threads\r\n\r\n### Müşteri Arşivi Eski\r\n- Eski\r\n"
        self.threads.write_bytes(initial.encode())
        request = {"threads": [
            # Only the final front matter has to parse.
            {"old": "title: İşler", "new": "İşler"},
            {"heading": "Müşteri Arşivi", "next_step": "İlk iş"},
            {"heading": "Müşteri Arşivi", "next_step": "Ilık"},
            {"old": "- Ilık", "new": "- ılık"},
            {"old": "İşler", "new": "title: İşler"},
        ]}
        first = self.save(request, session="threads")
        self.assertEqual(first["steps"]["threads"], "written")
        written = self.threads.read_bytes()
        self.assertTrue(written.startswith(initial.encode()))
        self.assertIn("### Müşteri Arşivi\r\n- İlk iş\r\n".encode(), written)
        self.assertEqual(written.count("- ılık\r\n".encode()), 1)
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
        second = self.save(request, session="threads")
        self.assertEqual(second["steps"]["threads"], "unchanged")
        self.assertEqual(self.threads.read_bytes(), written)

    sessions = itertools.count()  # a session that repeats a step whose line is gone does not write it again

    def thread_text(self):
        return self.threads.read_text(encoding="utf-8")

    def add_step(self, initial, heading="Deneme konusu", next_step="Sonraki adımı bitir"):
        self.threads.write_bytes(initial.encode())
        result = self.save({"threads": [{"heading": heading, "next_step": next_step}]}, session=f"section-{next(self.sessions)}")
        self.assertEqual(result["steps"]["threads"], "written")
        return self.threads.read_bytes().decode()

    def test_new_thread_goes_in_the_opening_and_preserves_user_text(self):
        active, closed, tail = STARTERS["Threads.md"].partition("## Closed Threads")
        starter = active.rstrip().splitlines()[-1]
        sentence = "  " + starter + " Bu haftaki not.  "
        block = "### Deneme konusu\n- Sonraki adımı bitir\n"
        for marker in (closed, "## Kapalı konular", "## Kapanan konular", ""):
            end = "\r\n" if marker == closed else "\n"
            with self.subTest(marker=marker):
                suffix = marker + tail + starter + "\n" if marker else ""
                initial = active.replace(starter, "  " + starter + "  ") + suffix
                written = self.add_step(initial.replace("\n", end))
                self.assertNotIn("\n", written.replace(end, ""))
                self.assertIn("- Sonraki adımı bitir", excerpt("Threads.md", written))
                self.assertTrue(written.replace("\r\n", "\n").endswith(block + ("\n" if suffix else "") + suffix))
                self.assertEqual(written.count(starter), int(bool(suffix)))
        initial = active.replace(starter, sentence) + "\n \t\n" + closed + tail
        self.assertIn(sentence + "\n\n" + block, self.add_step(initial))
    # Dated updates as a list, as paragraphs, as paragraphs whose date is not first, and as dated headings.
    _UPDATE_STYLES = {
        "list": "- 2026-12-{day:02d}: GUNCELLEME_{day:02d} {text}\n",
        "paragraph": "2026-12-{day:02d}: GUNCELLEME_{day:02d} {text}\n",
        "late date": "\nDurum 2026-12-{day:02d}, GUNCELLEME_{day:02d} {text}\n",
        "heading": "#### 2026-12-{day:02d}\nGUNCELLEME_{day:02d} {text}\n",
    }

    def _dated_topic(self, days, style="list", top="**Durum:** sürüyor\n", newline="\n", repeat=12):
        updates = "".join(self._UPDATE_STYLES[style].format(day=day, text="Ayrıntı cümlesi burada duruyor. " * repeat)
                          for day in days)
        text = f"# Threads\n\n## Active Threads\n### Fatura\n{top}{updates}\n## Closed Threads\n"
        return text.replace("\n", newline)

    def test_next_step_in_newest_first_topic_stays_live_when_the_topic_is_archived(self):
        import beyin_v3_companion
        request = {"now": "2026-12-24T10:00:00",
                   "threads": [{"heading": "Fatura", "next_step": "SONRAKI_ADIM KDV testini yaz."}]}
        fence = "```\n- 2026-01-01: CITTEKI_ORNEK\n- 2026-01-02: örnek\n```\n"
        tops = ("**Durum:** sürüyor\n", "", "\n", fence)
        cases = [(style, tops[(i + j) % 4], end) for i, style in enumerate(self._UPDATE_STYLES)
                 for j, end in enumerate(("\n", "\r\n"))]
        for number, (style, top, newline) in enumerate(cases):
            with self.subTest(style=style, top=top, newline=newline):
                shutil.rmtree(self.comp / "Arşiv", ignore_errors=True)
                self.threads.write_bytes(self._dated_topic(range(24, 0, -1), style, top, newline).encode())
                session = f"yeni-ustte-{number}"
                result = self.save(request, session=session)
                self.assertEqual(result["steps"], {"threads": "written", "compact": "compacted"})
                written = self.threads.read_bytes()
                live = written.decode("utf-8")
                archive = (self.comp / "Arşiv" / "Threads-2026-12.md").read_text(encoding="utf-8")
                self.assertTrue("SONRAKI_ADIM" in excerpt("Threads.md", live), "the step left the active section")
                self.assertNotIn("SONRAKI_ADIM", archive)
                self.assertNotIn("CITTEKI_ORNEK", archive)
                self.assertIn("GUNCELLEME_24", live)
                self.assertIn("GUNCELLEME_01", archive)
                self.assertLess(live.index("SONRAKI_ADIM"), live.index("GUNCELLEME_24"))
                if top == fence:
                    self.assertLess(live.index("örnek"), live.index("SONRAKI_ADIM"))
                if newline == "\r\n":
                    self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
                opening = beyin_v3_companion.context(self.sync.store, 12000, session, "claude")
                self.assertIn("SONRAKI_ADIM", opening)
                for key in (session, session + "-b"):
                    self.assertEqual(self.save(request, session=key)["steps"]["threads"], "unchanged")
                    self.assertEqual(self.threads.read_bytes(), written)

    def test_next_step_stays_live_when_a_newer_update_brings_its_own_next_step_field(self):
        # The topic's only field below the updates is live; with a second one it belongs to the oldest update.
        from beyin_v3_compact import plan
        initial = self._dated_topic((24, 23, 22)).replace("\n\n## Closed", "\n\n**Sonraki adım:** ESKI\n\n## Closed")
        self.assertIn("ESKI", initial)
        written = self.add_step(initial, "Fatura")
        later = written.replace("- 2026-12-24:", "2026-12-25: yeni\n\n**Sonraki adım:** YENI\n\n- 2026-12-24:", 1)
        result = plan(later, "Threads.md", 1000, "Arşivlenen metin: `x`")
        self.assertIn("**Sonraki adım:** ESKI", result["archive"])
        self.assertIn("- Sonraki adımı bitir\n", result["live"])

    def test_next_step_goes_above_the_structure_that_holds_the_newest_update(self):
        updates = ("2026-12-24: yeni", "2026-12-23: orta", "2026-12-22: eski")
        structures = {
            "callout": "> [!note] Güncellemeler\n" + "".join(f"> {text}\n" for text in updates),
            "nested list": "- Güncellemeler\n\n" + "\n".join(f"  - {text}\n" for text in updates),
            "comment": "<!--\n" + "".join(f"- {text}\n" for text in updates) + "-->\n",
            "details": "<details>\n<summary>Geçmiş</summary>\n\n" + "".join(
                f"- {text}\n" for text in updates) + "</details>\n",
        }
        updates = "- 2026-12-24: yeni\n- 2026-12-23: eski\n"
        indented = "\n  - 2026-12-24: yeni\n\n  - 2026-12-23: eski\n"
        cases = [(top, value) for value in structures.values() for top in ("**Durum:** sürüyor\n\n", "")]
        cases.extend([("```html\n<!-- başlık\n```\n", updates), ("~~~html\n<details>\n~~~\n", updates),
                      ("```\nkod\n```\n", indented), ("| A | B |\n|---|---|\n| 1 | 2 |\n", indented)])
        for i, (above, below) in enumerate(cases):
            with self.subTest(above=above, below=below):
                initial = "# Threads\n\n## Active Threads\n### Fatura\n" + above + below + "\n## Closed Threads\n"
                self.threads.write_bytes(initial.replace("\n", "\r\n" if i % 2 else "\n").encode())
                batch = [{"heading": "Fatura", "next_step": s} for s in ("Birinci", "İkinci")]
                self.assertEqual(self.save({"threads": batch}, session=f"yapi-{i}")["steps"]["threads"], "written")
                live = self.thread_text()
                self.assertIn("- Birinci\n- İkinci\n", live)
                if above:
                    self.assertLess(live.index(above.rstrip()), live.index("- Birinci\n"))
                self.assertLess(live.index("- İkinci\n"), live.index(below))

    def test_next_step_stays_below_a_heading_with_an_open_html_mark(self):
        for heading in ("Fatura <!-- not", "Fatura <details"):
            with self.subTest(heading=heading):
                initial = self._dated_topic((24, 23), repeat=1).replace("### Fatura", "### " + heading)
                written = self.add_step(initial, heading)
                self.assertEqual(written.count("### " + heading), 1)
                self.assertLess(written.index("### " + heading), written.index("- Sonraki adımı bitir"))
                self.assertLess(written.index("- Sonraki adımı bitir"), written.index("- 2026-12-24"))

    def test_steps_of_a_batch_keep_their_order_above_the_newest_update(self):
        steps = ["2026-12-25 öncesi hazırla", "Gönder", "Yanıtı bekle"]
        for newline in ("\n", "\r\n"):
            self.threads.write_bytes(self._dated_topic((24, 23), newline=newline, repeat=1).encode())
            request = {"threads": [{"heading": "Fatura", "next_step": step} for step in steps]}
            self.assertEqual(self.save(request, session=f"toplu-{len(newline)}")["steps"]["threads"], "written")
            block = "### Fatura\n**Durum:** sürüyor\n- " + "\n- ".join(steps) + "\n- 2026-12-24:"
            self.assertIn(block.replace("\n", newline).encode(), self.threads.read_bytes())

    def test_next_step_appends_unless_the_last_update_is_older(self):
        fence = "```\n- 2026-12-24: örnek\n- 2026-12-01: örnek\n```\n"
        topics = [self._dated_topic(days, repeat=1) for days in ((22, 23, 24), (24,), (24, 24), ())]
        topics.extend(self._dated_topic(days, top=fence, repeat=1) for days in ((), (23, 24)))
        topics.append(self._dated_topic((24, 23), repeat=1).replace("\n\n## Closed", "\n#### Notlar\n\n## Closed"))
        for initial in topics:
            for eol in ("\n", "\r\n"):
                with self.subTest(initial=initial[:96], eol=eol):
                    written = self.add_step(initial.replace("\n", eol), "Fatura")
                    expected = initial.replace("\n\n## Closed", "\n- Sonraki adımı bitir\n\n## Closed")
                    self.assertEqual(written, expected.replace("\n", eol))

    def test_next_step_outside_opening_section_is_refused(self):
        # #1407. Never claim a step was written if hidden under a closed heading.
        layouts = [("# Threads\n\n## Active Threads\n### Açık konu\n- açık adım\n\n"
                    f"{closed}\n### Eski iş\n- Bitti.\n") for closed in
                   ("## Closed Threads", "## Kapalı konular", "## Kapanan")]
        layouts.append("# Threads\n## Closed Threads\n### Eski iş\n- Bitti.\n## Active Threads\n### Açık\n")
        # #1412: a BOM right before the active heading must not hide that heading.
        layouts.append("\ufeff## Active Threads\n### Açık\n- a\n\n## Closed Threads\n### Eski iş\n- b\n")
        for initial in layouts:
            for dry in (True, False):
                with self.subTest(initial=initial, dry=dry):
                    self.threads.write_bytes(initial.encode())
                    batch = [{"heading": "Eski iş", "next_step": "Kapalı konuya adım"}]
                    if initial == layouts[0]:
                        batch.insert(0, {"heading": "Açık konu", "next_step": "Aktif konuya adım"})
                    step = self.save({"threads": batch}, session="thread-section", dry_run=dry)["steps"]["threads"]
                    self.assertEqual(step["status"], "needs_attention")
                    self.assertIn("Eski iş", step["message"])
                    self.assertEqual(self.threads.read_bytes(), initial.encode())

    def test_active_topics_survive_long_frontmatter_and_reversed_sections(self):
        front = "---\ntitle: Konular\ndescription: " + "Açık işler " * 32 + "\n---\n"
        active = "## Active Threads\n### Açık konu\n- açık adım\n\n"
        closed = "## Closed Threads\n### Eski iş\n- Bitti.\n"
        for prefix in ("", front):
            initial = prefix + "# Threads\n\n" + active + closed
            for end in ("\n", "\r\n"):
                text = self.add_step(initial.replace("\n", end), "Açık konu", "Güncelle")
                self.assertIn(f"- açık adım{end}- Güncelle{end}", text)
                self.assertIn("- Güncelle", excerpt("Threads.md", text))
                self.assertTrue(text.endswith(closed.replace("\n", end)))
        # Without the active heading the opening shows the whole file.
        written = self.add_step("# Threads\n### Açık konu\n" + closed, "Eski iş")
        self.assertIn("Sonraki adımı bitir", excerpt("Threads.md", written))
        for starter in ("", "Henüz açık bir konu kaydedilmedi.\n"):
            written = self.add_step("# Threads\n" + closed + "## Active Threads\n" + starter)
            self.assertIn("Sonraki adımı bitir", excerpt("Threads.md", written))
            self.assertIn(closed + "## Active Threads\n\n### Deneme konusu\n", written)

    def test_a_decorated_section_heading_is_that_section(self):
        # Triage and recap read these headings the same way: a new topic must not land among the closed ones.
        for active, closed, parked in (('🟢 Aktif Konular', '🔒 Kapalı Konular', '⏸️ Beklemede'),
                                       ('**Açık**', '**Kapanan konular**', '**Beklemede**'),
                                       ('1. Açık Konular', '2. Closed', '3. On hold'), ('1️⃣ Active', '2️⃣ Closed', '⏳ Beklemede')):
            for below in (closed, parked):
                with self.subTest(active=active, below=below):
                    rest = f'## {below}\n### Eski iş\n- Bitti.\n'
                    written = self.add_step(f'# Threads\n## {active}\n### Açık konu\n- açık adım\n\n' + rest)
                    self.assertLess(written.index('### Deneme konusu'), written.index(rest))
                    opening = excerpt('Threads.md', written)
                    self.assertIn('- Sonraki adımı bitir', opening)
                    self.assertNotIn('Eski iş', opening)

    def test_new_thread_preserves_fenced_example(self):
        example = "```text\nHenüz açık bir konu kaydedilmedi.\n## Closed Threads\n```\n"
        initial = "# Threads\n## Active Threads\n" + example + "\n## Closed Threads\nEski adım\n"
        written = self.add_step(initial)
        self.assertIn(example, written)
        self.assertLess(written.index(example) + len(example), written.index("### Deneme konusu"))
        self.assertLess(written.index("### Deneme konusu"), written.index("\n## Closed Threads\nEski adım"))
        opening = excerpt("Threads.md", written)
        self.assertIn("- Sonraki adımı bitir", opening)
        self.assertNotIn("Eski adım", opening)

    def test_checkpoint_and_excerpt_agree_on_first_closed_heading(self):
        preamble = "---\n## Closed is a frontmatter comment\n---\n# Threads\n## Active Threads\n"
        for heading in ("## cLoSeD-history", "## KAPANAN", "## KAPALI", "### Closed Threads",
                        " ## Closed Threads", "##  Closed Threads", "## Reopened", "## Geçmiş"):
            initial = preamble + f"Açık işler\n\n{heading}\nİçerik\n\n## Closed\nArşiv\n"
            written = self.add_step(initial)
            self.assertIn(preamble.split("---\n#")[0], written)
            boundary = heading if heading not in excerpt("Threads.md", initial) else "## Closed"
            self.assertIn("- Sonraki adımı bitir\n\n" + boundary, written, heading)

    def test_threads_can_create_missing_note(self):
        self.threads.unlink()
        result = self.save({"threads": [{"heading": "Müşteri Arşivi", "next_step": "İlk iş"}]}, session="threads")
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertIn("### Müşteri Arşivi\n- İlk iş\n", self.thread_text())

    def test_checkpoint_preserves_fenced_heading_examples(self):
        example = "```md\n## Örnek kart\n### Aktif İşler\n- örnek\n```\n"
        self.last.write_text("# Son oturum\n\n" + example, encoding="utf-8", newline="\n")
        self.threads.write_text("# Threads\n\n" + example + "\n### Aktif İşler\n- gerçek\n",
                           encoding="utf-8", newline="\n")
        result = self.save({
            "card": {"body": "Güncel kart."},
            "threads": [{"heading": "Aktif İşler", "next_step": "Güncel iş."}],
        }, session="example-session")
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(example, self.card_text())
        self.assertIn(example + "\n### Aktif İşler\n- gerçek\n- Güncel iş.\n", self.thread_text())

    def test_a_status_that_comes_back_in_the_same_session_is_written_again(self):
        initial = "# Threads\n\n### Bağlantı\n**Durum:** bekliyor\n\n### Fatura\n**Durum:** bitti\n"
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.threads.write_bytes(initial.replace("\n", newline).encode())
                for old, new in (("bekliyor", "sürüyor"), ("sürüyor", "bekliyor"), ("bekliyor", "sürüyor")):
                    request = {"threads": [{"old": "### Bağlantı\n**Durum:** " + old,
                                            "new": "### Bağlantı\n**Durum:** " + new}]}
                    result = self.save(request, session="status")
                    self.assertEqual(result["steps"]["threads"], "written")
                    written = self.threads.read_bytes().decode()
                    self.assertIn("**Durum:** " + new, written)
                    self.assertNotIn("**Durum:** " + old, written)
                    retry = self.save(request, session="status")
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertNotIn("threads_not_written", retry)
                    self.assertEqual(self.threads.read_bytes().decode(), written)

    def test_a_retried_edit_that_kept_its_old_text_is_not_applied_twice(self):
        batch = {"threads": [{"old": "- eski görev", "new": "- eski görev\n- ek görev"},
                             {"heading": "Aktif İşler", "next_step": "ara adım"},
                             {"old": "- ara adım", "new": "- son adım"}]}
        first = self.save(batch, session="append")
        self.assertEqual(first["steps"]["threads"], "written")
        written = self.threads.read_bytes()
        retry = self.save(batch, session="append")
        self.assertEqual(retry["steps"]["threads"], "unchanged")
        self.assertNotIn("threads_not_written", retry)  # this request itself reworded the step
        self.assertEqual(self.threads.read_bytes(), written)

    def test_a_retried_insert_is_not_added_again_when_its_place_changed(self):
        # The documented retry after a partial result: the same request again. An insert keeps its old text, so
        # that text says nothing about whether the edit is still there.
        initial = "# Threads\n\n### Fatura\n**Durum:** bekliyor\n- Belgeyi hazırla.\n"
        two = [{"old": "### Fatura\n", "new": "### Fatura\n- 2026-12-24: Teklif gitti.\n"},
               {"old": "### Fatura\n", "new": "### Fatura\n- 2026-12-25: Onay geldi.\n"}]
        after = [{"old": "**Durum:** bekliyor", "new": "**Durum:** bekliyor\n- Teklif gitti."},
                 {"old": "**Durum:** bekliyor", "new": "**Durum:** bekliyor\n- Onay geldi."}]
        between = [{"old": "**Durum:** bekliyor\n- Belgeyi", "new": "**Durum:** bekliyor\n- Teklif gitti.\n- Belgeyi"}]
        draft = [{"old": "### Fatura\n", "new": "### Fatura\n**Not:** taslak\n"}]
        cases = (("two inserts below one heading", two, None, None), ("two lines after one status", after, None, None),
                 ("another session wrote there too", two[:1], ("### Fatura\n", "### Fatura\n- Başka oturum.\n"), None),
                 ("only the text around it changed", after[:1], ("bekliyor", "bitti"), None),
                 ("inserted line reworded", draft, ("taslak", "kesin"), "**Not:** taslak"),
                 ("inserted line done and removed", between, ("- Teklif gitti.\n", ""), "- Teklif gitti."))
        for newline in ("\n", "\r\n"):
            for number, (name, edits, since, missing) in enumerate(cases):
                with self.subTest(case=name, newline=newline):
                    session = f"insert-{number}-{len(newline)}"
                    self.threads.write_bytes(initial.replace("\n", newline).encode())
                    first = self.save({"threads": edits}, session=session)
                    self.assertEqual(first["steps"]["threads"], "written")
                    if since:
                        self.threads.write_bytes(self.threads.read_bytes().replace(
                            *(part.replace("\n", newline).encode() for part in since), 1))
                    before = self.threads.read_bytes()
                    for _ in range(2):
                        retry = self.save({"threads": edits}, session=session)
                        self.assertEqual(retry["steps"]["threads"], "unchanged")
                        self.assertEqual(self.threads.read_bytes(), before)
                        named = retry.get("threads_not_written", [])
                        self.assertEqual([missing in text for text in named], [True] if missing else [])

    def test_a_retry_never_edits_another_topic_and_names_what_is_missing(self):
        a, b = "### A\n**Durum:** {}\n\n", "### B\n**Durum:** {}\n\n"
        status = [{"old": "**Durum:** bekliyor", "new": "**Durum:** sürüyor"}]
        swap = status + [{"old": "**Durum:** hazır", "new": "**Durum:** bekliyor"}]
        titled = [{"old": a.format("bekliyor"), "new": a.format("sürüyor")}]
        chain = status + [{"old": "**Durum:** sürüyor", "new": "**Durum:** bitti"}]
        step = [{"heading": "A", "next_step": "Rapor yaz"}]
        cases = (
            ("the old text is another topic's now", status, a.format("bekliyor"), a.format("bitti") + b.format("bekliyor"), 1),
            ("only the text is known, not the topic", status, a.format("bekliyor"), a.format("bekliyor"), 1),
            ("back in two places", status, a.format("bekliyor"), a.format("bekliyor") + b.format("bekliyor"), 1),
            ("replaced and then removed", titled, a.format("bekliyor"), "### A\n\n", 1),
            ("statuses that changed places", swap, a.format("bekliyor") + b.format("hazır"), None, 0),
            ("two edits of one line", chain, a.format("bekliyor"), None, 0),
            ("a step left in another topic only", step, a.format("açık") + b.format("açık") + "- Rapor yaz\n",
             a.format("açık") + b.format("açık") + "- Rapor yaz\n", 1),
            ("the topic is empty again", step, "### A\n### B\n- Rapor yaz\n", "### A\n### B\n- Rapor yaz\n", 1),
        )
        for newline in ("\n", "\r\n"):
            for number, (name, edits, start, since, missing) in enumerate(cases):
                with self.subTest(case=name, newline=newline):
                    self.threads.write_bytes(("# Threads\n\n" + start).replace("\n", newline).encode())
                    run = lambda: self.save({"threads": edits}, session=f"place-{number}-{len(newline)}")
                    self.assertEqual(run()["steps"]["threads"], "written")
                    if since is not None:
                        self.threads.write_bytes(("# Threads\n\n" + since).replace("\n", newline).encode())
                    before = self.threads.read_bytes()
                    retry = run()
                    self.assertEqual(self.threads.read_bytes(), before)
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertEqual(len(retry.get("threads_not_written", [])), missing)

    def test_a_removed_step_that_is_asked_for_again_is_named(self):
        request = {"threads": [{"heading": "Aktif İşler", "next_step": "Raporu gönder"}]}
        for session in ("weekly", None):
            with self.subTest(session=session):
                self.threads.write_text("# Threads\n\n### Aktif İşler\n- eski görev\n", encoding="utf-8", newline="\n")
                first = self.save(request, session=session)
                self.assertEqual(first["steps"]["threads"], "written")
                self.assertNotIn("threads_not_written", first)
                retry = self.save(request, session=session)
                self.assertNotIn("threads_not_written", retry)
                self.threads.write_text(self.thread_text().replace("- Raporu gönder\n", ""),
                                   encoding="utf-8", newline="\n")
                removed = self.threads.read_bytes()
                for dry_run in (True, False):
                    again = self.save(request, session=session, dry_run=dry_run)
                    self.assertEqual(again["threads_not_written"], ["Raporu gönder"])
                    self.assertEqual(again["steps"]["threads"], "planned" if dry_run else "unchanged")
                    self.assertEqual(self.threads.read_bytes(), removed)
        entry = runpy.run_path(str(ROOT / "scripts/beyin_entry.py"))
        self.assertIn("Raporu gönder", entry["human_result"](again, "checkpoint"))

    def test_marks_of_older_releases_above_the_topics_are_not_shown_and_move_to_the_record(self):
        import beyin_v3_companion
        from beyin_v3_checkpoint import _step_key
        topic = "### Vergi\n**Durum:** Belgeler hazır.\n"
        for number, (head, newline) in enumerate((head, newline) for newline in ("\n", "\r\n") for head in (
                "# Konular\n\n## Devam eden konular\n\n", "# Konular\n\n", "")):
            with self.subTest(head=head, newline=newline):
                session, title = f"mark-{number}", head.partition("\n")[0] + "\n" if head else ""
                marks = "".join(f"<!-- beyin-checkpoint-thread:{_step_key(session, 'thread-next-step', 'Vergi', step)} -->\n"
                                for step in ("Adım 0", "Silinen adım"))
                visible = (head + topic + "- Adım 0\n").replace("\n", newline)
                written = (title + marks + head.removeprefix(title) + topic + "- Adım 0\n").replace("\n", newline)
                self.threads.write_bytes(written.encode())
                self.assertEqual(excerpt("Threads.md", written), visible)
                self.sync.sync()
                opening = beyin_v3_companion.context(self.sync.store, 12000, session, "claude")
                self.assertIn("- Adım 0", opening)
                self.assertNotIn("beyin-checkpoint-thread", opening)
                send = lambda step: self.save({"threads": [{"heading": "Vergi", "next_step": step}]}, session=session)
                self.assertEqual(send("Adım 1")["steps"]["threads"], "written")
                visible += f"- Adım 1{newline}"
                self.assertEqual(self.threads.read_bytes().decode(), visible)
                # The person took that step out while the file had its marks: a retry still knows it.
                self.assertEqual(send("Silinen adım")["threads_not_written"], ["Silinen adım"])
                self.assertEqual(self.threads.read_bytes().decode(), visible)

    def test_threads_retry_keeps_replacement_key_after_closed_threads_are_compacted(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Threads.md": 0}', encoding="utf-8")
        self.threads.write_text("# Threads\n\n## Active Threads\n### Açık iş\n- önceki adım\n"
                           "\n## Closed Threads\n" + "- eski not\n" * 1000,
                           encoding="utf-8", newline="\n")
        request = {"threads": [{"old": "- önceki adım", "new": "- güncel adım"}]}
        first = self.save(request, session="archive")
        self.assertEqual(first["steps"]["threads"], "written")
        limits.unlink()
        retry = self.save(request, session="archive")
        self.assertEqual(retry["steps"]["compact"], "compacted")
        self.assertEqual(retry["steps"]["threads"], "unchanged")

    def test_trace_retry_across_month_boundary(self):
        beyin_v3_chat_trace.configure(self.state, True)
        request = {"chat_trace": "Sohbet özeti"}
        for day in (datetime(2026, 10, 31, 12), datetime(2026, 11, 1, 12)):
            with patch("beyin_v3_chat_trace.datetime") as clock:
                clock.now.return_value = day
                result = self.save(request, session="123456789012345678901234")
            self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"]["chat_trace"], "unchanged")
        traces = sorted((self.vault / "knowledge" / "conversations").glob("*.md"))
        self.assertEqual([path.name for path in traces], ["2026-10.md"])
        self.assertEqual(traces[0].read_text(encoding="utf-8").count("Sohbet özeti"), 1)

    def test_a_password_already_in_the_file_is_not_blamed_on_a_clean_card(self):
        from beyin_v3_preferences import save
        save(self.vault, {"secret_filter": True})
        card = lambda body: {"card": {"label": "Teklif", "body": body}}
        self.assertEqual(self.save(card("Bir."), session="s")["steps"]["card"], "written")
        clean = self.card_text()
        self.last.write_text(clean.replace("Bir.", "Bir.\n**Şifre:** Qz7mKv2Lp9Wx"), encoding="utf-8")
        step = self.save(card("İki."), session="s")["steps"]["card"]
        self.assertEqual(step["status"], "needs_attention")
        self.assertIn("Last-Session.md already holds", step["message"])
        self.assertNotIn("Qz7m", step["message"])
        self.last.write_text(clean, encoding="utf-8")
        step = self.save(card("**Şifre:** Qz7mKv2Lp9Wx"), session="s")["steps"]["card"]
        self.assertNotIn("already holds", str(step))
        titled = {"card": {"title": "Sifre: Qz7mKv2Lp9Wx", "body": "b"}}
        step = self.save(titled, session="s")["steps"]["card"]
        self.assertNotIn("already holds", str(step))
        self.assertEqual(self.save(card("İki."), session="s")["steps"]["card"], "written")

    def test_a_password_already_in_the_file_is_not_blamed_on_a_clean_topic_or_a_project_folder(self):
        from beyin_v3_preferences import save
        request = {"card": {"label": "Teklif", "body": "Temiz."}, "threads": [{"heading": "Teklif", "next_step": "Gönder"}]}
        for path in (self.last, self.threads):
            path.write_text(path.read_text(encoding="utf-8") + "\n## Modem\nŞifre: Qz7mKv2Lp9Wx\n", encoding="utf-8")
        for policy in ("mask", "refuse"):  # refuse: from a project folder while the filter is off
            save(self.vault, {"secret_filter": policy == "mask"})
            self.sync.secret_policy = policy
            steps = self.save(request, session="s")["steps"]
            for step, name in (("card", "Last-Session.md"), ("threads", "Threads.md")):
                with self.subTest(policy=policy, step=step):
                    self.assertEqual(steps[step]["status"], "needs_attention")
                    self.assertIn(name + " already holds", steps[step]["message"])
                    self.assertNotIn("Qz7m", steps[step]["message"])
            for heading, step in (("Teklif", "Şifre: Qz7mKv2Lp9Wx"), ("Modem şifresi", "Qz7mKv2Lp9Wx")):
                dirty = {"threads": [{"heading": heading, "next_step": step}]}
                self.assertNotIn("already holds", str(self.save(dirty, session="s")["steps"]["threads"]))

    def test_an_edit_that_brings_a_password_is_named_whatever_the_file_already_holds(self):
        from beyin_v3_preferences import save
        clean = self.threads.read_text(encoding="utf-8")
        for policy in ("mask", "refuse"):
            save(self.vault, {"secret_filter": policy == "mask"})
            self.sync.secret_policy = policy
            for held in ("", "\n### Banka\nŞifre: Aa1Bb2Cc3Dd4\n"):
                for topic, old, new in (("### Modem şifresi\n- bekliyor\n", "- bekliyor", "- Qz7mKv2Lp9Wx"),
                                        ("### Modem\nŞifre: yok\n", "yok", "Qz7mKv2Lp9Wx")):
                    with self.subTest(policy=policy, held=held, topic=topic):
                        self.threads.write_text(clean + held + "\n" + topic, encoding="utf-8")
                        step = self.save({"threads": [{"old": old, "new": new}]}, session="s")["steps"]["threads"]
                        self.assertRegex(step["message"], "secret_filter rejected|^refused: ")

    def test_learning_rejects_direct_indirect_and_hidden_sources_before_sync(self):
        private = "---\nvisibility: private\n---\n# Hidden"
        sources = {"Müşteri Kayıtları/not.md": "# Sensitive", "knowledge/özel not.md": private,
                   ".hidden/topic.md": "# Hidden", "private-note.txt": private, "private-note.md": private}
        for name, text in sources.items():
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        receipt = self.sync.receipt("restricted", "Synthetic", ["private-note.md"], "claude")
        for name in [*sources, receipt["source"]]:
            with self.subTest(name=name):
                result = self.save({"learn": [{"candidate": "SENTINEL", "source": name}]}, "claude", "check")
                self.assertEqual(result["steps"]["learn"]["status"], "error")
                shown = json.dumps(result, ensure_ascii=False)
                self.assertNotIn(name, shown)
                self.assertNotIn("SENTINEL", shown)
                self.assertFalse((self.state / "learning-state.jsonl").exists())

    def test_learning_without_source_is_rejected_when_checkpoint_cites_private_ref(self):
        private_path = self.vault / "Kasa" / "banka.md"
        private_path.parent.mkdir(exist_ok=True)
        private_path.write_text("---\nvisibility: private\n---\nGizli banka bilgisi.\n", encoding="utf-8")
        cases = (
            ("full", False, {
                "card": {"label": "banka", "body": "SENTINEL_CARD"},
                "threads": [{"heading": "Banka", "next_step": "SENTINEL_THREAD"}],
                "chat_trace": "SENTINEL_TRACE",
                "receipt": {"event_id": "evt-kasa-1", "summary": "Banka notu.", "refs": ["Kasa/banka.md"]},
                "learn": [{"candidate": "SENTINEL_BANKA"}],
            }),
            ("receipt_and_learn", False, {
                "receipt": {"event_id": "evt-kasa-2", "summary": "Banka notu.", "refs": ["Kasa/banka.md"]},
                "learn": [{"candidate": "SENTINEL_ONLY"}],
            }),
            ("receipt_and_learn_dry", True, {
                "receipt": {"event_id": "evt-kasa-3", "summary": "Banka notu.", "refs": ["Kasa/banka.md"]},
                "learn": [{"candidate": "SENTINEL_DRY"}],
            }),
        )
        for name, dry, request in cases:
            with self.subTest(name=name):
                result = self.save(request, "claude", f"sess-{name}", dry_run=dry)
                self.assertEqual(result["steps"]["learn"]["status"], "error")
                self.assertNotIn("Kasa/banka.md", json.dumps(result["steps"]["learn"], ensure_ascii=False))
                self.assertNotIn("SENTINEL", json.dumps(result, ensure_ascii=False))
                self.assertFalse((self.state / "learning-state.jsonl").exists())
                self.assertEqual(open_candidates_summary(self.state, vault=self.vault)[0], 0)

    def test_a_card_does_not_repeat_a_private_note_that_is_large_or_cited_through_a_receipt(self):
        private, filler = '---\nvisibility: private\n---\n# Not', '\n' + 'x' * (8 * 1024 * 1024)
        texts = {'büyük-gizli.md': private + filler, 'büyük-açık.md': '# Not' + filler, 'açık.md': '# Not',
                 'gizli.md': private, 'taşınan.md': private, 'sonradan.md': '# Not'}
        for name, text in texts.items():
            (self.vault / name).write_text(text, encoding='utf-8')
        cited = {name: self.sync.receipt(name, 'İş', [name], 'claude')['source'] for name in list(texts)[2:]}
        (self.vault / 'taşınan.md').rename(self.vault / 'yeni yeri.md')
        (self.vault / 'sonradan.md').write_text(private, encoding='utf-8')
        for name, open_ in (('büyük-gizli.md', False), ('büyük-açık.md', True), ('açık.md', True),
                            ('gizli.md', False), ('taşınan.md', False), ('sonradan.md', False)):
            with self.subTest(name):
                result = self.save({'card': {'body': 'SÖZ ' + name}, 'receipt': {
                    'event_id': 'yeni ' + name, 'summary': 'Bitti.', 'refs': [cited.get(name, name)]}},
                    harness='claude', session='s')
                self.assertEqual(result['steps']['receipt'], 'succeeded')
                self.assertEqual(('SÖZ ' + name) in self.last.read_text(encoding='utf-8'), open_, result)

    def test_private_and_excluded_refs_with_turkish_dotted_i_withhold_checkpoint_text(self):
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes' / 'İlaçlar.md').write_text('---\nvisibility: private\n---\n# İlaçlar\nGizli.\n', encoding='utf-8')
        (self.vault / 'notes' / 'istanbul-alt.md').write_text('---\nvisibility: private\n---\n# Alt\nGizli.\n', encoding='utf-8')
        (self.vault / 'notes' / 'kır.md').write_text('---\nvisibility: private\n---\n# Kır\nGizli.\n', encoding='utf-8')
        (self.vault / 'notes' / 'kir.md').write_text('# Kir\nAçık not.\n', encoding='utf-8')
        (self.vault / 'Günlük').mkdir(exist_ok=True)
        (self.vault / 'Günlük' / 'İstanbul.md').write_text('# İstanbul\nGünlük notu.\n', encoding='utf-8')
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': ['Günlük']}), encoding='utf-8')
        for idx, ref in enumerate(('[[ilaçlar]]', '[[istanbul]]', '[[İstanbul-Alt]]', '[[notes/ilaçlar]]',
                                   'notes/ilaçlar.md', '[[günlük/istanbul]]')):
            with self.subTest(ref=ref):
                canary = f'TURKISH_PRIVACY_CANARY_{idx}'
                result = self.save({
                    'card': {'label': 'Gizli', 'body': canary},
                    'threads': [{'heading': 'Gizli', 'next_step': canary}],
                    'chat_trace': canary,
                    'learn': [{'candidate': canary}],
                    'receipt': {'event_id': f'tr-priv-{idx}', 'summary': 'Bitti.', 'refs': [ref]},
                }, harness='claude', session=f'tr-s-{idx}')
                self.assertEqual(result['steps']['card']['status'], 'needs_attention')
                self.assertEqual(result['steps']['threads']['status'], 'needs_attention')
                self.assertEqual(result['steps']['chat_trace']['status'], 'needs_attention')
                self.assertEqual(result['steps']['learn']['status'], 'error')
                self.assertNotIn(canary, self.card_text())
        # Negative control: dotless ı stays distinct from dotted i ([[kir]] does not match private notes/kır.md).
        ok = self.save({
            'card': {'label': 'Acik', 'body': 'OPEN_KIR_CANARY'},
            'receipt': {'event_id': 'tr-open-kir', 'summary': 'Bitti.', 'refs': ['[[kir]]']},
        }, harness='claude', session='tr-open')
        self.assertEqual(ok['steps']['card'], 'written')
        self.assertIn('OPEN_KIR_CANARY', self.card_text())

    def test_any_spelling_of_a_private_note_is_withheld_and_its_dotless_twin_is_not(self):
        from beyin_v3_checkpoint import _withheld_refs
        vault = self.vault.resolve()
        (vault / 'notes').mkdir(exist_ok=True)
        for name in ('Sınav', 'İlaç', 'kır'):
            (vault / f'notes/{name}.md').write_text('---\nvisibility: private\n---\nGizli.\n', encoding='utf-8')
        (vault / 'proje').mkdir()
        (vault / 'proje/kir.md').write_text('Açık.\n', encoding='utf-8')
        withheld = ['[[SINAV]]', '[[sınav]]', '[[sinav#Konu|not]]', '[[notes/SINAV]]', 'notes/SINAV.md', './notes/sınav.md',
                    'notes/sınav', str(vault / 'notes/sınav.md'), unicodedata.normalize('NFD', '[[İLAÇ]]'), '[[ILAÇ]]',
                    'NOTES/ilaç.md', '[[kır]]']
        shown = ['[[kir]]', '[[Kir]]', 'proje/kir.md', '[[yok]]', 'notes/kir-yok.md', 'https://ornek.com/kır']
        self.assertEqual(_withheld_refs(vault, self.state, withheld + shown), withheld)

    def test_quickstart_checkpoint_example(self):
        quickstart = Path(__file__).resolve().parents[1] / "docs" / "v3" / "QUICKSTART.md"
        section = quickstart.read_text(encoding="utf-8").split("### Oturum kontrol noktası", 1)[1]
        payload = json.loads(section.split("```json\n", 1)[1].split("\n```", 1)[0])
        (self.vault / payload["receipt"]["refs"][0]).write_text("# Kaynak\n", encoding="utf-8")
        result = self.save(payload, harness="claude", session="123456789012345678901234")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"]["receipt"], "succeeded")

    def test_a_checkpoint_receipt_resolves_only_earlier_candidates_even_on_retry(self):
        session, source = "1" * 24, "knowledge/test.md"
        prior = stage_candidate(self.state, session, "Önceki ders", source=source)
        req = {"learn": [{"candidate": "Yeni ders", "source": source}],
               "receipt": {"event_id": "first", "summary": "Not doğrulandı.", "refs": [source]}}
        for status, count in (("recorded", 1), ("unchanged", 0)):
            result = self.save(req, "claude", session)
            self.assertEqual(result["steps"]["learn"], {"status": status, "count": count})
            self.assertEqual(result["steps"]["receipt"], "succeeded")
            self.assertEqual([r["candidate"] for r in list_candidates(self.state, status="candidate")], ["Yeni ders"])
            self.assertEqual(open_candidates_summary(self.state)[0], 1)
            resolved, = list_candidates(self.state, status="distilled")
            self.assertEqual(resolved["id"], prior["id"])
        later = self.sync.receipt("later", "Yeni ders nota damıtıldı.", [source], "claude", session=session)
        self.assertEqual(later["candidates_resolved"], 1)
        self.assertEqual(list_candidates(self.state, status="candidate"), [])

    def test_later_checkpoint_receipt_distills_learning_for_invalid_short_session(self):
        source = "knowledge/test.md"
        for raw in ("a:b", " ab "):
            with self.subTest(session=raw):
                candidate = f"Lesson for {raw!r}"
                learn = {"learn": [{"candidate": candidate, "source": source}]}
                result = self.save(learn, "hermes", raw)
                self.assertEqual(result["steps"]["learn"], {"status": "recorded", "count": 1})
                row = next(r for r in list_candidates(self.state, status="candidate") if r["candidate"] == candidate)
                receipt = {"receipt": {"event_id": f"cp-learn-{raw!r}",
                                       "summary": "Lesson recorded in the note.", "refs": [source]}}
                result = self.save(receipt, "hermes", raw)
                self.assertEqual(result["steps"]["receipt"], "succeeded")
                updated = next(r for r in list_candidates(self.state, status=None) if r["id"] == row["id"])
                self.assertEqual(updated["status"], "distilled")

    def test_legacy_invalid_learning_key_matches_raw_lookup_and_checkpoint_receipt(self):
        from beyin_v3_learning import LEARNING_STATE_FILE, has_candidates
        raw, source, candidate = "a:b", "knowledge/test.md", "Legacy lesson"
        key = hashlib.sha256(raw.encode()).hexdigest()[:24]
        identity = json.dumps(["checkpoint-learn", raw, candidate, source, "global"], ensure_ascii=False)
        row = {"id": hashlib.sha256(identity.encode()).hexdigest()[:16],
               "created_at": datetime.now(timezone.utc).isoformat(), "session": raw,
               "candidate": candidate, "source": source, "scope": "global", "status": "candidate"}
        ledger = self.state / LEARNING_STATE_FILE
        ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")
        learn = {"learn": [{"candidate": candidate, "source": source}]}
        retry = self.save(learn, "hermes", raw)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        self.assertEqual(list_candidates(self.state), [row])
        for lookup in (raw, key):
            with self.subTest(lookup=lookup):
                self.assertEqual(list_candidates(self.state, lookup, include_cli_fallback=False), [row])
                self.assertTrue(has_candidates(self.state, lookup))
        receipt = {"receipt": {"event_id": "cp-learn-legacy", "summary": "Legacy lesson distilled.", "refs": [source]}}
        result = self.save(receipt, "hermes", raw)
        self.assertEqual(result["steps"]["receipt"], "succeeded")
        updated, = list_candidates(self.state, status=None)
        self.assertEqual((updated["id"], updated["session"], updated["status"]), (row["id"], raw, "distilled"))
        before_retry = ledger.read_bytes()
        self.assertEqual(self.save(receipt, "hermes", raw)["steps"]["receipt"], "succeeded")
        self.assertEqual(ledger.read_bytes(), before_retry)

    def test_padded_learning_lookup_does_not_alias_valid_stripped_key(self):
        row = stage_candidate(self.state, "ab", "Valid-session lesson", source="knowledge/test.md")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])
        self.assertEqual(list_candidates(self.state, " ab ", include_cli_fallback=False), [])
        receipt = {"receipt": {"event_id": "cp-learn-padded", "summary": "Separate session.",
                               "refs": ["knowledge/test.md"]}}
        result = self.save(receipt, "hermes", " ab ")
        self.assertEqual(result["steps"]["receipt"], "succeeded")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])

    def test_hermes_card_hook_and_receipt_agree_on_the_session(self):
        # #1415. Hermes supplies local- followed by 64 hex digits.
        from beyin_v3_hook import _get_session_receipt
        accepted = "3f2a9c1e-8b7d-4e2f-9a1b-0c5d6e7f8a9b"
        for i, raw in enumerate(("local-" + "ab" * 32, "kisa.kimlik", accepted)):
            key = raw if raw == accepted else hashlib.sha256(raw.encode()).hexdigest()[:24]
            event = f"ev-1415-{i}"
            req = {"card": {"label": "hermes", "body": "uzun kimlik"},
                   "receipt": {"event_id": event, "summary": "uzun kimlik", "refs": ["knowledge/test.md"]}}
            self.assertEqual(self.save(req, "hermes", raw)["status"], "succeeded")
            with self.sync.store._connect() as db:
                row, = db.execute("SELECT payload FROM receipts WHERE id=?", (event,)).fetchone()
            self.assertEqual(json.loads(row)["session"], key)
            if i == 0:
                self.assertIsNotNone(_get_session_receipt(self.state / "memory.sqlite3", "hermes", key, 0))
                self.assertIn(" · hermes · " + key[:8] + "\n", self.card_text())

    def cli(self, request, harness, *args, **env):
        from v3_in_process import run_here
        args = ["--vault", self.vault, "--state", self.state, "checkpoint", "--file", "-", "--harness", harness, *args]
        proc = run_here(ROOT / "scripts/beyin_v3.py", args, self.vault, inherited_env(**env), request)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_cli_checkpoint_uses_client_session(self):
        data = self.cli({"card": {"label": "cli", "body": "CLI testi."}}, "claude",
                        CLAUDE_CODE_SESSION_ID="checkpoint-test-session")
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["session"], hashlib.sha256(b"checkpoint-test-session").hexdigest()[:24])

    def test_two_agents_that_copy_a_placeholder_keep_both_cards(self):
        hook_key = receipt_session("unknown")  # printed for a client that sends no session ID
        for number, name in enumerate(("SESSION", "unknown", "<oturum kimliği>", "OTURUM_KİMLİĞİ", "$SESSION_ID", "...", hook_key)):
            with self.subTest(session=name):
                for agent in ("bir", "iki"):
                    result = self.cli({"card": {"label": "iş", "body": f"{agent} {number}."}}, "claude", "--session", name)
                    self.assertEqual((result["steps"]["card"], result["session"]), ("written", name if name == hook_key else "cli"))
                self.assertEqual([self.card_text().count(f"{agent} {number}.") for agent in ("bir", "iki")], [1, 1])
        # The shell knows the session better than the copied word, and a real ID stays one.
        for args, shell in ((["--session", "SESSION"], {"CLAUDE_CODE_SESSION_ID": "gercek"}), (["--session", "session-7"], {})):
            for body in ("ilk hali", "son hali"):
                self.cli({"card": {"label": "iş", "body": body}}, "claude", *args, **shell)
        self.assertEqual((self.card_text().count("ilk hali"), self.card_text().count("son hali")), (0, 2))

    def test_every_placeholder_the_guides_show_is_known(self):
        engine = runpy.run_path(str(ROOT / "scripts/beyin_v3.py"))["placeholder_session"]
        files = [ROOT / "template/.claude/scripts/beyin_v3_rehber.py", *(ROOT / "docs/v3").glob("*.md"),
                 *(path for path in (ROOT / "template").rglob("*.md"))]
        shown = {word for path in files for word in re.findall(r"--session[ =]([A-ZÇĞİÖŞÜ_]{2,}|<[^>]+>)", path.read_text(encoding="utf-8"))}
        self.assertLessEqual({"SESSION", "OTURUM_KIMLIGI", "HAM_KİMLİK"}, shown)
        self.assertEqual([word for word in sorted(shown) if not engine(word)], [])
        for real in ("ab" * 12, "0199c1f2-7d1e-7f10-a3c4-5a7f3d9b2e61", "ses_4f1c", "session-7", "gercek-oturum"):
            self.assertFalse(engine(real), real)

    def test_a_receipt_with_a_placeholder_takes_the_session_of_the_shell(self):
        from v3_in_process import run_here
        for shell, stored in (({"CLAUDE_CODE_SESSION_ID": "gercek"}, receipt_session("gercek")), ({}, None)):
            args = ["--vault", self.vault, "--state", self.state, "receipt", "--harness", "claude", "--session", "SESSION",
                    "--event-id", f"yer-{len(shell)}", "--ref", "knowledge/test.md", "--summary", "Bitti."]
            proc = run_here(ROOT / "scripts/beyin_v3.py", args, self.vault, inherited_env(**shell))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = next(path.read_text(encoding="utf-8") for path in (self.vault / "receipts").glob("*.md")
                        if f"yer-{len(shell)}" in path.read_text(encoding="utf-8"))
            self.assertNotIn('"SESSION"', text)
            self.assertEqual(f'"session": "{stored}"' in text, bool(stored))

    def test_a_folder_in_the_place_of_the_record_costs_one_card_not_one_per_save(self):
        record = self.state / "checkpoint-saved.json"
        self.write_card("engel", "sıfır.", "2026-11-22T10:00:00")
        record.unlink()
        record.mkdir()
        (record / "yabanci.txt").write_text("dursun", encoding="utf-8")
        for word in ("bir.", "iki.", "üç."):
            text = self.write_card("engel", word, "2026-11-22T10:10:00")
        self.assertEqual([text.count(word) for word in ("sıfır.", "bir.", "iki.", "üç.")], [1, 0, 0, 1])
        self.assertEqual([path.read_text(encoding="utf-8") for path in self.state.glob("checkpoint-saved.json.*/yabanci.txt")], ["dursun"])

    @unittest.skipIf(sys.platform == "win32" or getattr(os, "geteuid", int)() == 0, "needs POSIX permissions")
    def test_an_unreadable_record_costs_one_card_not_one_per_save(self):
        self.write_card("izin", "sıfır.", "2026-11-22T10:00:00")
        (self.state / "checkpoint-saved.json").chmod(0)
        for word in ("bir.", "iki.", "üç."):
            text = self.write_card("izin", word, "2026-11-22T10:10:00")
        self.assertEqual([text.count(word) for word in ("sıfır.", "bir.", "iki.", "üç.")], [1, 0, 0, 1])

    def test_dry_run_leaves_entire_tree_unchanged(self):
        root = Path(self.test_dir)
        source = ROOT
        installed_scripts = self.vault / ".claude" / "scripts"
        shutil.copytree(source / "template" / ".claude" / "scripts", installed_scripts,
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(source / "scripts" / "beyin_v3.py", installed_scripts / "beyin_v3_cli.py")
        entry = self.vault / "beyin.py"
        shutil.copyfile(source / "scripts" / "beyin_entry.py", entry)
        scratch = root / "temp"
        scratch.mkdir()
        payload = {
            "card": {"body": "Müşteri notu"},
            "threads": [{"heading": "Aktif İşler", "next_step": "Şifreyi yenile"}],
            "learn": [{"candidate": "İstanbul ılık"}],
            "receipt": {"event_id": "dry", "summary": "deneme", "refs": ["knowledge/test.md"]},
            "chat_trace": "Sohbet özeti",
        }
        def snapshot():
            entries = {}
            for path in [root, *root.rglob("*")]:
                stat = path.stat()
                digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                entries[path.relative_to(root)] = (stat.st_size, stat.st_mtime_ns, digest)
            return entries
        empty_state = root / "Boş durum"
        empty_state.mkdir()
        for state in (root / "missing", empty_state, self.state):
            with self.subTest(state=state.name):
                (self.vault / ".beyin-runtime.json").write_text(
                    json.dumps({"state": str(state)}), encoding="utf-8", newline="\n")
                for command in ([str(entry), "--json"], [
                    str(installed_scripts / "beyin_v3_cli.py"), "--vault", str(self.vault), "--state", str(state)
                ]):
                    with self.subTest(entry=command[0]):
                        before = snapshot()
                        proc = subprocess.run(
                            [sys.executable, *command, "checkpoint", "--dry-run"], cwd=self.vault,
                            input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                            env=inherited_env(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch)),
                            timeout=30,
                        )
                        self.assertEqual(proc.returncode, 0, proc.stderr)
                        steps = json.loads(proc.stdout)["steps"]
                        self.assertTrue(all(steps[key] == "planned" for key in payload))
                        self.assertEqual(snapshot(), before)

    def check_compaction(self, path, initial, request, expected, *, session="post-write-952"):
        path.write_bytes(initial.encode())
        before = self.archive.read_bytes() if self.archive.exists() else None
        preview = self.preview(request, session=session)
        status = "partial" if expected == "needs_rewrite" else "succeeded"
        self.assertEqual(preview["steps"]["compact"], "planned" if expected == "compacted" else expected)
        self.assertEqual(preview["status"], status)
        self.assertEqual(path.read_bytes(), initial.encode())
        self.assertEqual(self.archive.read_bytes() if self.archive.exists() else None, before)
        res = self.save(request, harness="claude", session=session)
        self.assertEqual(res["status"], status, res)
        self.assertEqual(res["steps"]["compact"], expected)
        for key in ("card", "threads"):
            if key in request:
                self.assertEqual(res["steps"][key], "written")
        return path.read_text(encoding="utf-8")

    def test_card_limit_and_replay_issue_952(self):
        initial = ("# Last-Session\n\n## 2026-11-02 10:00 · eski b · bbbbbbbb\nESKI_B " + "not satırı. " * 90 +
                   "\n\n## 2026-11-01 10:00 · eski a · aaaaaaaa\nESKI_A " + "detay satırı. " * 78 + "\n")
        req = {"card": {"body": "YENI_KART_952 " + "güncel çalışma özeti. " * 68}, "now": "2026-11-21T10:00:00"}
        live = self.check_compaction(self.last, initial, req, "compacted")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("YENI_KART_952", live)
        self.assertNotIn("ESKI_A", live)
        self.assertIn("ESKI_A", self.archive.read_text(encoding="utf-8"))
        with self.sync.store._connect() as db:
            payload, = db.execute("SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                                  (self.last.relative_to(self.vault).as_posix(),)).fetchone()
        compacted = self.last.read_bytes()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(compacted).hexdigest())
        retry = self.save(req, harness="claude", session="post-write-952")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["steps"], {"card": "unchanged", "compact": "skipped_within_limit"})
        self.assertEqual(self.last.read_bytes(), compacted)

    def test_oversize_card_stays_live_with_backup_even_after_partial_move(self):
        from beyin_v3_compact import compact
        with self.assertRaises(ValueError):
            compact(self.vault, self.state, dry_run=False, overrides={"Last-Session.md": "x"})
        old = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART_MOVE " + "eski not. " * 100 + "\n"
        for session, history in (("alone", ""), ("mixed", old)):
            with self.subTest(session=session):
                body = session + " çok uzun kart içeriği. " * 145
                req = {"card": {"body": body}, "now": "2026-11-21T10:00:00"}
                live = self.check_compaction(self.last, "# Last-Session\n\n" + history, req, "needs_rewrite",
                                             session=session)
                backup = self.archive.read_text(encoding="utf-8")
                self.assertIn(body.strip(), live)
                self.assertIn(body.strip(), backup)
                if history:
                    self.assertNotIn("ESKI_KART_MOVE", live)
                    self.assertIn("ESKI_KART_MOVE", backup)

    def test_compaction_protects_parallel_sessions_but_moves_inactive_cards(self):
        from beyin_v3_compact import compact
        from beyin_v3_parallel import receipt_session, touch
        now = datetime(2026, 11, 21, 10, tzinfo=timezone.utc)

        def active(session):
            touch(self.state, "claude", session, now=now.timestamp(), vault=self.vault)
            return receipt_session(session)[:8]

        def compact_last(dry):
            return compact(self.vault, self.state, dry_run=dry, now=now)["files"]["Last-Session.md"]

        peer = active("peer")
        self.last.write_bytes((f"# Last-Session\n\n## 2026-11-21 09:50 · paralel · {peer}\nPEER " + "a" * 2000).encode())
        req = {"card": {"body": "MINE " + "b" * 1300}, "now": now.isoformat()}
        for action in (self.preview, self.save):
            result = action(req, session="second")
            self.assertEqual(result["steps"]["compact"], "deferred_active_sessions")
            self.assertEqual(result["status"], "succeeded")
        self.assertFalse(self.archive.exists())
        active("second")
        self.assertEqual(compact_last(True)["protected_cards"], 2)
        active("third")
        with self.last.open("ab") as handle:
            handle.write("\n\n## Önceki oturumlar\n\nArşivlenen metin: `Companion/Arşiv/Last-Session-2026-11.md`\n".encode())
        self.write_card("third", "THIRD " + "c" * 700, now.isoformat())
        self.assertEqual(compact_last(False)["status"], "deferred_active_sessions")
        live = self.card_text()
        self.last.write_bytes(live.replace("## Önceki", "## 2026-10-01 · old\nOLD_CARD\n\n## Önceki").encode())
        for dry in (True, False):
            entry = compact_last(dry)
            self.assertEqual(entry["status"], "planned" if dry else "compacted")
            self.assertEqual(entry["protected_cards"], 3)
            self.assertFalse(entry["within_limit_after"])
            self.assertNotIn("backup", entry)
        for tag in (b"MINE", b"THIRD", b"PEER"):
            self.assertIn(tag, self.last.read_bytes())
            self.assertNotIn(tag, self.archive.read_bytes())
        self.assertNotIn(b"OLD_CARD", self.last.read_bytes())
        self.assertIn(b"OLD_CARD", self.archive.read_bytes())
        self.last.write_bytes(("# Last-Session\n" + "X" * 3100 + "\n" + live).encode())
        self.assertEqual(compact_last(True)["status"], "needs_rewrite")

    def test_active_cards_after_bom_defer_without_a_backup(self):
        from beyin_v3_compact import compact as companion_compact
        from beyin_v3_parallel import receipt_session, touch
        now = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc)
        parts = []
        for session in ("first", "second"):
            touch(self.state, "claude", session, now=now.timestamp(), vault=self.vault)
            parts.append(f"## 2026-11-21 09:50 · active · {receipt_session(session)[:8]}\n"
                         "### 2026-11-20 09:00 · quoted heading\n" + "detail " * 250)
        original = ("\ufeff" + "\n\n".join(parts) + "\n").encode()
        self.last.write_bytes(original)
        for dry in (True, False):
            result = companion_compact(self.vault, self.state, dry_run=dry, now=now)
            entry = result["files"]["Last-Session.md"]
            self.assertEqual(entry["status"], "deferred_active_sessions")
            self.assertEqual(entry["protected_cards"], 2)
            self.assertNotIn("backup", entry)
            self.assertEqual(self.last.read_bytes(), original)
            self.assertFalse((self.comp / "Arşiv").exists())

    def test_post_write_compaction_when_threads_update_pushes_over_limit(self):
        from beyin_v3_companion import companion_chars
        active_block = "# Threads\n\n## Active Threads\n### Aktif İşler\n" + ("- aktif ayrıntı satırı burada yer alır.\n" * 115)
        closed_block = "\n## Closed Threads\n" + ("- kapanan eski iş kaydı ayrıntısı.\n" * 80)
        initial = active_block + closed_block
        new_step = "YENI_THREAD_ADIMI " + ("uzun yeni görev açıklaması " * 40).strip()
        req = {"threads": [{"heading": "Aktif İşler", "next_step": new_step}], "now": "2026-11-21T10:00:00"}
        live = self.check_compaction(self.threads, initial, req, "compacted", session="threads-952")
        self.assertLessEqual(companion_chars("Threads.md", live), 8000)
        self.assertIn("YENI_THREAD_ADIMI", live)
        self.assertNotIn("kapanan eski iş kaydı", live)
        archive = (self.comp / "Arşiv" / "Threads-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("kapanan eski iş kaydı", archive)
        # No movable entry to make room for the update.
        fixed = "# Threads\n\n## Active Threads\n### Aktif İşler\n" + "- aktif sabit madde satırı burada.\n" * 215
        self.check_compaction(self.threads, fixed, req, "needs_rewrite", session="threads-952-over")

    def test_dry_run_recognizes_already_archived_card_replay(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
        old = {"card": {"body": "Eski arşivlik kart.\n" * 190}, "now": "2026-11-18T12:00:00"}
        self.save(old, session="archived-replay")
        self.save({"card": {"body": "Güncel kısa kart."}, "now": "2026-11-19T12:00:00"}, session="newer-short")
        limits.unlink()
        # First live retry compacts the old oversized card into Arşiv.
        first = self.save(dict(old, now="2026-11-21T12:00:00"), session="archived-replay")
        self.assertEqual(first["steps"]["compact"], "compacted")
        self.assertEqual(first["steps"]["card"], "unchanged")
        # Subsequent dry-run and live replay recognize the archived card without over-limit false alarms.
        replay_req = dict(old, now="2026-11-21T13:00:00")
        content = self.card_text()
        self.assertIn("Güncel kısa kart.", content)
        self.assertNotIn("Eski arşivlik kart.", content)
        for action in (self.preview, self.save):
            replay = action(replay_req, session="archived-replay")
            self.assertEqual(replay["steps"]["compact"], "skipped_within_limit")
            self.assertEqual(replay["status"], "succeeded")
        self.assertEqual(replay["steps"]["card"], "unchanged")

    def _own_card(self, req, session):
        """The heading and the text of the card this request writes."""
        from beyin_v3_checkpoint import _prepare_card
        heading, _, text = _prepare_card("", req["card"], session, datetime.fromisoformat(req["now"]))[0].partition("\n")
        return heading, text.strip()

    def _archive_moves(self, name="Last-Session.md", vault=None):
        from beyin_v3_compact import _records
        comp = (vault or self.vault) / self.comp.name
        payloads = []
        for path in (comp / "Arşiv").glob(f"{Path(name).stem}-*.md"):
            moves, *_ = _records(path.read_text(encoding="utf-8"), f"{comp.name}/{name}")
            payloads.extend(moves.values())
        return payloads

    def test_retry_after_needs_rewrite_keeps_own_card_live(self):
        # A retry of the same request finds its card live and still leading the file. Compaction
        # must protect it again; otherwise the ahead-clock card stays and the handoff leaves.
        future_card = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + ("ileri saat notu. " * 75) + "\n"
        self.last.write_text("# Last-Session\n\n" + future_card, encoding="utf-8", newline="\n")
        req = {"card": {"label": "taze", "body": "TAZE_KART " + ("yeni detay. " * 165)}, "now": "2026-11-21T10:05:00"}
        marker, end = self._own_card(req, "retry-own-card")
        first = self.save(req, session="retry-own-card")
        self.assertEqual(first["steps"]["compact"], "needs_rewrite")
        preview = self.preview(req, session="retry-own-card")
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        retry = self.save(req, session="retry-own-card")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        self.assertEqual(retry["steps"]["compact"], "needs_rewrite")
        live = self.card_text()
        self.assertIn("ILERI_KART", live)
        self.assertIn("TAZE_KART", live)
        self.assertIn(marker, live)
        self.assertIn(end, live)
        self.assertFalse(any(marker in moved for moved in self._archive_moves()))

    def test_retry_after_interrupted_compaction_reuses_the_committed_move(self):
        import beyin_v3_compact
        future_card = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + ("ileri saat notu. " * 60) + "\n"
        old_card = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + ("eski kayıt. " * 40) + "\n"
        self.last.write_text("# Last-Session\n\n" + future_card + "\n" + old_card, encoding="utf-8", newline="\n")
        req = {"card": {"label": "taze", "body": "TAZE_KART " + ("yeni detay. " * 170)}, "now": "2026-11-21T10:05:00"}
        marker, end = self._own_card(req, "interrupted")
        real_write = beyin_v3_compact._write
        def crash_before_live_replace(path, text):
            if Path(path).name == "Last-Session.md":
                raise OSError("simulated interruption after the archive append")
            return real_write(path, text)
        with patch.object(beyin_v3_compact, "_write", crash_before_live_replace):
            first = self.save(req, session="interrupted")
        self.assertEqual(first["steps"]["card"], "written")
        self.assertEqual(first["steps"]["compact"]["status"], "error")
        self.assertEqual(len(self._archive_moves()), 1)
        retry = self.save(req, session="interrupted")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        moves = self._archive_moves()
        self.assertEqual(len(moves), 1, "the retry must reuse the interrupted run's archive move")
        self.assertIn("ESKI_KART", moves[0])
        self.assertNotIn(marker, moves[0])
        live = self.card_text()
        self.assertIn(marker, live)
        self.assertIn(end, live)
        self.assertNotIn("ESKI_KART", live)

    def test_a_retry_is_known_after_compaction_moved_the_edited_thread(self):
        # #877: compaction runs after the Threads write.
        closed = "\n## Closed Threads\n" + "".join(
            f"### Eski iş {i}\n- 2026-10-{i + 1:02d} kapanan eski iş kaydı {i}.\n" for i in range(20))
        self.threads.write_text("# Threads\n\n## Active Threads\n### Aktif İşler\n"
                           + ("- aktif ayrıntı satırı burada yer alır.\n" * 110) + closed
                           + ("- kapanan dolgu satırı.\n" * 60), encoding="utf-8", newline="\n")
        step = "YENI_ADIM " + ("uzun yeni görev açıklaması " * 40).strip()
        req = {"threads": [{"heading": "Aktif İşler", "next_step": step},
                           {"old": "### Eski iş 3\n", "new": "### Eski iş 3 (taşındı)\n"}],
               "now": "2026-11-21T10:00:00"}
        first = self.save(req, session="threads-877")
        self.assertEqual(first["steps"], {"threads": "written", "compact": "compacted"})
        live = self.thread_text()
        self.assertNotIn("Eski iş 3 (taşındı)", live)
        for _ in range(2):
            retry = self.save(req, session="threads-877")
            self.assertEqual(retry["steps"], {"threads": "unchanged", "compact": "skipped_within_limit"})
            self.assertEqual(self.thread_text(), live)

    def test_own_card_stays_live_and_every_unrelated_line_is_recoverable(self):
        # Cross all card counts and sizes. Include both new and returning sessions
        # with and without an existing history section.
        from itertools import product
        futures = ([], [("2026-11-25 12:00", 300)], [("2026-11-26 09:00", 1400), ("2026-11-25 12:00", 300)])
        olds = ([], [("2026-11-02 10:00", 600)], [("2026-11-03 10:00", 600), ("2026-11-02 10:00", 1200)])
        def card_text(stamp, size, tag):
            return f"## {stamp} · {tag} · {tag[:8]:0<8}\n{tag.upper()}_GOVDE " + ("x" * size) + "\n"
        for index, (future, old, size) in enumerate(product(futures, olds, (80, 1200, 3300))):
            history = index % 2 == 0
            prior = index % 4 < 2
            with self.subTest(future=len(future), old=len(old), history=history, prior=prior, size=size):
                vault = Path(self.test_dir) / f"grid-{index}" / "vault"
                state = vault.parent / "state"
                comp = vault / self.comp.name
                comp.mkdir(parents=True)
                state.mkdir()
                sync = SyncEngine(vault, state)
                session = f"grid-{index}"
                parts = ["# Last-Session\n\n"]
                parts += [card_text(stamp, n, f"ileri{i}") + "\n" for i, (stamp, n) in enumerate(future)]
                parts += [card_text(stamp, n, f"eski{i}") + "\n" for i, (stamp, n) in enumerate(old)]
                if history:
                    parts.append("## Önceki oturumlar\n- 2026-10-01 GECMIS_SATIRI " + ("y" * 200) + "\n")
                live_path = comp / "Last-Session.md"
                live_path.write_text("".join(parts), encoding="utf-8", newline="\n")
                limits = state / "companion-limits.json"
                if prior:
                    limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
                    run_checkpoint(sync, vault, state,
                                   {"card": {"label": "önceki", "body": "ONCEKI_SURUM " + ("z" * 400)},
                                    "now": "2026-11-20T09:00:00"}, session=session)
                    limits.unlink()
                before = live_path.read_text(encoding="utf-8")
                req = {"card": {"label": "taze", "body": "TAZE_GOVDE " + ("t" * size)}, "now": "2026-11-21T10:00:00"}
                marker, end = self._own_card(req, session)
                for attempt in ("call", "retry"):
                    res = run_checkpoint(sync, vault, state, req, session=session)
                    self.assertIn(res["steps"]["compact"], ("compacted", "needs_rewrite", "skipped_within_limit"),
                                  (attempt, res))
                    live = live_path.read_text(encoding="utf-8")
                    self.assertIn(marker, live, attempt)
                    self.assertIn(end, live, attempt)
                    self.assertIn("TAZE_GOVDE " + ("t" * size), live, attempt)
                    moved = self._archive_moves(vault=vault)
                    self.assertFalse(any(marker in payload for payload in moved), attempt)
                    kept = set(live.splitlines()) | {line for payload in moved for line in payload.splitlines()}
                    lost = [line for line in before.splitlines()
                            if line.strip() and "ONCEKI_SURUM" not in line and marker[-8:] not in line
                            and line not in kept]
                    self.assertEqual(lost, [], attempt)


SEP = "\u2028"


class CheckpointLineSeparatorTest(CheckpointFixture):
    def run_request(self, request, session="123456789012345678901234"):
        self.sync.sync()
        return self.save(request, harness="claude", session=session)

    def test_next_step_does_not_promote_a_pseudo_closed_heading(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- eski adım" + SEP
                                  + "## Closed Threads kuyruk\n\n### USERTOPIC\n**Durum:** sürüyor.\n\n"
                                  "## Closed Threads\n").encode())
        result = self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        self.assertIn("threads", result["steps"])
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- eski adım" + SEP + "## Closed Threads kuyruk\n- yeni adım\n", text)
        self.assertEqual([line for line in text.split("\n") if line.startswith("## Closed")], ["## Closed Threads"])
        self.assertIn("USERTOPIC", excerpt("Threads.md", text))

    def test_next_step_does_not_attach_to_a_pseudo_topic_heading(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Diğer\n- not" + SEP + "### Konu\n\n"
                                  "### Sonraki\n- iş\n\n## Closed Threads\n").encode())
        self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- not" + SEP + "### Konu\n\n### Sonraki\n", text, "the pseudo line stays whole")
        self.assertIn("\n### Konu\n- yeni adım\n", text)

    def test_new_card_is_not_inserted_at_a_pseudo_heading_in_the_preamble(self):
        self.last.write_bytes(("# Son oturum\nönsöz" + SEP + "## Sahte başlık\n\n"
                               "## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart\n").encode())
        self.run_request({"card": {"label": "yeni oturum", "body": "Yeni gövde."}})
        text = self.last.read_bytes().decode("utf-8")
        self.assertIn("önsöz" + SEP + "## Sahte başlık\n", text)
        self.assertNotIn("\n## Sahte", text)
        self.assertLess(text.index("Yeni gövde."), text.index("Eski kart"))

    def test_card_with_unicode_line_separator_before_fence_does_not_inject_unclosed_fence(self):
        self.last.write_bytes(("# Son oturum\n\n## 2026-11-01 10:00 · eski oturum · 12345678\n"
                               "Eski kart\n\n## Önceki oturumlar\n- ozet\n").encode())
        self.run_request({"card": {"label": "yeni oturum", "body": "satir" + SEP + "```python"}})
        text = self.last.read_bytes().decode("utf-8")
        self.assertIn("satir" + SEP + "```python\n", text)
        self.assertNotIn("\n```\n", text)
        self.assertEqual(len(headings(text, 2, lf_only=True)), 3)
        self.assertEqual(len(headings(text, 2)), 3)
        shown = excerpt("Last-Session.md", text)
        self.assertIn("Eski kart", shown)
        self.assertNotIn("## Önceki oturumlar", shown)
        self.assertIn("## Önceki oturumlar", text)

    def test_threads_with_unicode_line_separator_before_fence_is_not_refused(self):
        self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- not" + SEP
                                  + "```python\n\n## Closed Threads\n").encode())
        result = self.run_request({"threads": [{"heading": "Konu", "next_step": "yeni adım"}]})
        self.assertIn("threads", result["steps"])
        text = self.threads.read_bytes().decode("utf-8")
        self.assertIn("- yeni adım\n", text)

    def test_a_fence_behind_a_line_separator_does_not_hide_the_topics_below_it(self):
        for newline in ("\n", "\r\n"):
            for sep in (SEP, "\x0c", "\x85"):
                with self.subTest(newline=newline, sep=sep):
                    self.threads.write_bytes(("# Threads\n\n## Active Threads\n### Konu\n- not" + sep + "```python\n\n"
                                              "### Alt\n- alt iş\n\n## Closed Threads\n### Bitti\n- biten iş\n")
                                             .replace("\n", newline).encode())
                    self.run_request({"threads": [{"heading": "Konu", "next_step": "bir adım"},
                                                  {"heading": "Alt", "next_step": "iki adım"}]}, session=repr(newline + sep))
                    text = self.threads.read_bytes().decode("utf-8")
                    self.assertIn(f"```python{newline}- bir adım{newline}", text)
                    self.assertEqual(text.count("### Alt"), 1)
                    self.assertLess(text.index("- iki adım"), text.index("## Closed Threads"))
                    self.assertNotIn("biten iş", excerpt("Threads.md", text))


class CheckpointThreadsHeadingNfdTest(unittest.TestCase):
    def test_edit_finds_the_existing_nfd_topic_and_keeps_its_spelling(self):
        heading = "Türkçe işler"
        nfd = unicodedata.normalize("NFD", heading)
        content = f"# Threads\n\n## Active Threads\n\n### {nfd}\n- İlk adım\n"
        steps = [{"heading": heading, "next_step": "İkinci adım"}]
        updated, _, replayed, _ = checkpoint._prepare_threads(content, steps, "session-nfd-test")
        self.assertFalse(replayed)
        self.assertEqual(updated.count("### "), 1)
        self.assertIn(f"### {nfd}\n- İlk adım\n- İkinci adım", updated)
        topic, = checkpoint._changed_topics(content, steps)
        self.assertIn(nfd, topic)

    def test_a_topic_the_old_release_split_in_two_still_takes_steps(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        for closed in ("", "## Kapanan Konular\n\n"):
            with self.subTest(closed=bool(closed)):
                content = f"# Threads\n\n## Aktif Konular\n\n### {heading}\n- yeni\n\n{closed}### {nfd}\n- eski\n"
                steps = [{"heading": heading, "next_step": "sonraki"}, {"heading": "Başka", "next_step": "ayrı"}]
                updated, *_ = checkpoint._prepare_threads(content, steps, "session-split-test")
                self.assertIn(f"### {heading}\n- yeni\n- sonraki\n", updated)
                self.assertIn(f"### {nfd}\n- eski\n", updated)
                self.assertIn("### Başka\n- ayrı\n", updated)
                self.assertIn("- yeni", checkpoint._changed_topics(content, steps)[0])

    def test_an_exact_closed_topic_is_not_opened_by_its_other_spelling(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        content = f"# Threads\n\n## Aktif Konular\n\n### {nfd}\n- a\n\n## Kapanan Konular\n\n### {heading}\n- b\n"
        with self.assertRaises(checkpoint.HiddenThread):
            checkpoint._prepare_threads(content, [{"heading": heading, "next_step": "c"}], "session-closed-test")


if __name__ == "__main__":
    unittest.main()
