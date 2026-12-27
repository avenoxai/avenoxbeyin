"""Unit tests for unified session checkpoint handoff (Issue #767)."""
import unittest
import tempfile
import hashlib
import json
import re
import runpy
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "template" / ".claude" / "scripts"))

from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_companion import STARTERS, excerpt
from beyin_v3_learning import list_candidates, open_candidates_summary, stage_candidate
from beyin_v3_secrets import health
from beyin_v3_sync import SyncEngine
import beyin_v3_chat_trace
from tests.v3_package_helpers import inherited_env

class CheckpointTest(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.vault = Path(self.test_dir) / "vault"
        self.vault.mkdir()
        self.state = Path(self.test_dir) / "state"
        self.state.mkdir()

        # Initialize companion folder & files
        self.comp = self.vault / "🔮 850-Companion"
        self.comp.mkdir()
        (self.comp / "Last-Session.md").write_text("# Last-Session\n\n## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart gövdesi\n", encoding="utf-8")
        (self.comp / "Threads.md").write_text("# Threads\n\n### Aktif İşler\n- eski görev\n", encoding="utf-8")

        # Initialize test source for receipt
        (self.vault / "knowledge").mkdir()
        (self.vault / "knowledge" / "test.md").write_text("Test knowledge content", encoding="utf-8")

        self.sync = SyncEngine(self.vault, self.state)
        self.sync.sync()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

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
            result = run_checkpoint(self.sync, self.vault, self.state, {'card': card}, 'claude', key)
            self.assertEqual(result['goal']['other_named_sources'], ['notes/B.md'])
            self.assertNotIn(goal, (self.comp / 'Last-Session.md').read_text(encoding='utf-8'))
            card['include_goal'] = True
            run_checkpoint(self.sync, self.vault, self.state, {'card': card}, 'claude', key)
            self.assertIn('Hedefte adı geçmeyen notlar: notes/B.md', (self.comp / 'Last-Session.md').read_text(encoding='utf-8'))
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        updated = session_goal(self.sync.store, 'claude', key, 'new goal ' + secret, replace=True)
        self.assertNotIn(secret, updated)
        self.assertEqual(session_goal(self.sync.store, 'claude', key, history=True), [goal, updated])

    def test_wrong_json_types_are_refused_before_anything_is_written(self):
        before = (self.comp / "Last-Session.md").read_bytes(), (self.comp / "Threads.md").read_bytes()
        card = {"label": "tur", "body": "yazilmamali"}
        cases = (({"card": "duz metin"}, "card must be an object"),
                 ({"card": card, "threads": {"heading": "Kira", "next_step": "ara"}}, "threads must be a list"),
                 ({"card": card, "threads": ["Kira: ara"]}, "threads must be a list"),
                 ({"card": card, "learn": {"candidate": "ders"}}, "learn must be a list"),
                 ({"card": card, "receipt": "ozet"}, "receipt must be an object"),
                 ({"card": {"label": 5, "body": "yazilmamali"}}, "card label must be a text"),
                 ({"card": {"label": "tur", "body": 5}}, "card body must be a text"),
                 ({"card": card, "threads": [{"heading": 5, "next_step": "ara"}]}, "threads item heading must be a text"),
                 ({"card": card, "chat_trace": 5}, "chat_trace must be a text"))
        for request, expected in cases:
            for dry_run in (False, True):
                with self.subTest(expected=expected, dry_run=dry_run):
                    with self.assertRaisesRegex(ValueError, expected):
                        run_checkpoint(None if dry_run else self.sync, self.vault, self.state, request,
                                       dry_run=dry_run)
        self.assertEqual(((self.comp / "Last-Session.md").read_bytes(), (self.comp / "Threads.md").read_bytes()), before)
        # An empty value still means "no such step", but a request of nothing else saved nothing.
        empty = {"card": None, "threads": [], "learn": "", "receipt": {}, "chat_trace": None}
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, empty)["status"], "failed")
        # A number in a field nobody reads, or one that is recorded as text, stops nothing.
        (self.vault / "notes").mkdir(exist_ok=True)
        (self.vault / "notes/A.md").write_text("# A\n", encoding="utf-8")
        self.sync.sync()
        result = run_checkpoint(self.sync, self.vault, self.state, {
            **empty, "card": {**card, "title": 2026}, "learn": [{"candidate": 1984, "source": "notes/A.md"}]})
        self.assertNotIn("error", str(result["steps"]["learn"]))
        result = run_checkpoint(self.sync, self.vault, self.state, {**empty, "card": {"label": "bos", "body": None}})
        self.assertEqual((result["status"], result["steps"]["card"]), ("succeeded", "written"))
        result = run_checkpoint(self.sync, self.vault, self.state, {**empty, "card": card})
        self.assertEqual(result["status"], "succeeded")

    def test_a_null_body_does_not_empty_the_card_of_its_session(self):
        session = "123456789012345678901234"
        send = lambda card: run_checkpoint(self.sync, self.vault, self.state, {"card": card},
                                           harness="claude", session=session)["steps"]["card"]
        path = self.comp / "Last-Session.md"
        self.assertEqual(send({"label": "tur", "body": None}), "written")
        self.assertEqual(send({"label": "yeni ad", "body": None}), "written")  # an empty card loses nothing
        self.assertEqual(send({"label": "tur", "body": "Fatura gönderildi."}), "written")
        before = path.read_bytes()
        for label in ("tur", "başka"):
            with self.subTest(label=label):
                answer = send({"label": label, "body": None})
                self.assertEqual(path.read_bytes(), before)
                self.assertIn("keeps its text", answer["message"])

    def test_a_new_label_alone_keeps_the_text_of_the_card(self):
        path = self.comp / "Last-Session.md"

        def save(card):
            return run_checkpoint(self.sync, self.vault, self.state, {"card": card}, session="kurs")["steps"]["card"]

        text = "Ayşe cuma sınava girecek.\n2. servisi ara."
        save({"label": "Kurs", "body": text})
        for card in ({"title": "Kurs saati"}, {"label": "Sınav", "body": "  "}):
            with self.subTest(card=card):
                self.assertEqual(save(card), "written")
                after = path.read_text(encoding="utf-8")
                self.assertEqual((after.count(text), after.count("<!-- beyin-checkpoint:")), (1, 1))
                self.assertIn(card.get("label") or card["title"], after)
                self.assertEqual((save(card), save(dict(card, body=text))), ("unchanged", "unchanged"))
        edited = text.replace("cuma", "salı")
        path.write_text(after.replace(text, edited), encoding="utf-8")
        self.assertEqual(save({"label": "Yeni tarih"}), "written")
        self.assertIn(edited, path.read_text(encoding="utf-8"))

    def test_single_checkpoint_creates_and_updates(self):
        beyin_v3_chat_trace.configure(self.state, True)
        session_id = "123456789012345678901234"

        req = {
            "card": {"label": "yeni oturum", "body": "Harika ilerleme kaydedildi."},
            "threads": [{"heading": "Aktif İşler", "next_step": "yeni adım"}],
            "learn": [{"candidate": "Önemli ders", "source": "knowledge/test.md", "scope": "global"}],
            "receipt": {
                "event_id": "ev-001",
                "summary": "checkpoint testi",
                "refs": ["knowledge/test.md"]
            },
            "chat_trace": "Bugün checkpoint tamamlandı."
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session=session_id)
        self.assertEqual(res["status"], "succeeded")
        self.assertIn("card", res["steps"])
        self.assertIn("threads", res["steps"])
        self.assertIn("learn", res["steps"])
        self.assertIn("receipt", res["steps"])
        self.assertIn("chat_trace", res["steps"])

        last_session_text = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
        self.assertIn("12345678", last_session_text)
        self.assertIn("Harika ilerleme kaydedildi.", last_session_text)
        self.assertIn("Eski kart gövdesi", last_session_text)

        threads_text = (self.comp / "Threads.md").read_text(encoding="utf-8")
        self.assertIn("yeni adım", threads_text)

    def test_non_text_body_cannot_erase_an_existing_handoff(self):
        def save(body):
            return run_checkpoint(self.sync, self.vault, self.state,
                                  {"card": {"label": "Bülten", "body": body}}, session="bulten")

        self.assertEqual(save("Yarın onay al.")["status"], "succeeded")
        path = self.comp / "Last-Session.md"
        before = path.read_bytes()
        for body in (0, False, []):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "card body"):
                    save(body)
                self.assertEqual(path.read_bytes(), before)

    def test_a_checkpoint_that_saves_nothing_does_not_say_it_succeeded(self):
        session = "123456789012345678901234"
        run_checkpoint(self.sync, self.vault, self.state,
                       {"card": {"label": "asıl", "body": "KORUNACAK gövde."}}, harness="claude", session=session)
        before = {path.name: path.read_bytes() for path in self.comp.glob("*.md")}
        for request in (
                {},
                {"card": {}, "learn": []},
                {"card": {"label": "  "}},
                {"card": {"title": "", "body": "\n"}},
                {"card": {"include_goal": True}},
                {"threads": [{"heading": "Aktif İşler", "next_step": " "}]},
                {"threads": [{"heading": "Aktif İşler"}]},
                {"learn": [{"candidate": "  "}]},
                {"learn": [{"text": "ders"}]}):
            for dry_run in (True, False):
                with self.subTest(request=request, dry_run=dry_run):
                    result = run_checkpoint(self.sync, self.vault, self.state, request, harness="claude",
                                            session=session, dry_run=dry_run)
                    self.assertEqual(result["status"], "failed", result)
                    self.assertIn("Nothing of this session was saved", result["message"])
                    self.assertEqual({path.name: path.read_bytes() for path in self.comp.glob("*.md")}, before)

        # What can be saved still is.
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "card": {"title": "başlık", "body": "gövde"},
            "threads": [{"heading": "Aktif İşler", "next_step": "gerçek adım"}, {"heading": "eksik"}]},
            harness="claude", session=session)
        self.assertEqual((result["status"], result["steps"]["card"], result["steps"]["threads"]),
                         ("succeeded", "written", "written"))
        self.assertNotIn("message", result)
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "card": {"label": "yalnız etiket"}, "learn": [{"text": "ders"}]}, harness="claude", session=session)
        self.assertEqual((result["status"], result["steps"]["card"], result["steps"]["learn"]["status"]),
                         ("partial", "written", "needs_attention"))

        result = run_checkpoint(self.sync, self.vault, self.state, {})
        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/beyin_entry.py"))
        human = entry["human_result"](result, "checkpoint")
        self.assertIn("hiçbir şey kaydedilmedi", human)

    def test_second_checkpoint_replaces_sibling_card(self):
        session_id = "123456789012345678901234"
        req1 = {
            "card": {"label": "ilk durum", "body": "İlk gövde."},
        }
        run_checkpoint(self.sync, self.vault, self.state, req1, harness="claude", session=session_id)

        req2 = {
            "card": {"label": "ikinci durum", "body": "Güncellenmiş gövde."},
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req2, harness="claude", session=session_id)
        self.assertEqual(res["status"], "succeeded")

        last_session_text = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
        self.assertIn("Güncellenmiş gövde.", last_session_text)
        self.assertNotIn("İlk gövde.", last_session_text)
        self.assertIn("12345678", last_session_text)

    def test_a_card_interleaved_by_a_union_merge_is_not_overwritten(self):
        path = self.comp / "Last-Session.md"

        def checkpoint(session, body, now):
            result = run_checkpoint(self.sync, self.vault, self.state, {
                "card": {"label": session, "body": body}, "now": now}, session=session)
            self.assertEqual(result["steps"]["card"], "written")
            return path.read_text(encoding="utf-8")

        def card(text, label):
            start = text.rindex("## ", 0, text.index(f"· {label} ·"))
            return text[start:text.index("\n", text.index("<!-- /beyin-checkpoint:", start)) + 1]

        shared = "\n\n**Açık kalan**\n- yok\n\n**Kaynaklar**\n- knowledge/index.md\n\n"
        for session, other in (("is-pc", "ev-pc"), ("ev-pc", "is-pc")):
            with self.subTest(refreshed=session):
                path.write_text("# Last-Session\n", encoding="utf-8")
                text = checkpoint("is-pc", f"Rapor taslağı.{shared}Raporu gönder.", "2026-12-25T12:00:00")
                first = card(text, "is-pc")
                path.write_text("# Last-Session\n", encoding="utf-8")
                second = card(checkpoint("ev-pc", f"Fatura kesildi.{shared}Faturayı öde.", "2026-12-25T13:00:00"), "ev-pc")
                # What `git merge-file --union` writes: the shared lines appear once, inside both cards.
                a, b = first.splitlines(True), second.splitlines(True)
                merged = "# Last-Session\n\n" + "".join(a[:2] + b[:-2] + a[-2:] + b[-2:])
                path.write_text(merged, encoding="utf-8")
                text = checkpoint(session, "Bitti.", "2026-12-25T14:00:00")
                self.assertIn(merged.removeprefix("# Last-Session\n\n"), text)
                self.assertLess(text.index("Bitti."), text.index("Rapor taslağı."))
                # The new card is whole, so the next save replaces it in place.
                text = checkpoint(session, "Yayınlandı.", "2026-12-25T15:00:00")
                self.assertNotIn("Bitti.", text)
                self.assertIn(merged.removeprefix("# Last-Session\n\n"), text)
                # Compaction can archive the half that holds the end marker; the session still saves its card.
                rest = "".join((a if session == "is-pc" else b)[:3])
                path.write_text("# Last-Session\n\n" + rest, encoding="utf-8")
                self.assertIn(rest, checkpoint(session, "Sonraki iş.", "2026-12-25T16:00:00"))

    def test_only_a_card_that_changed_since_its_save_is_kept_beside_the_new_one(self):
        path = self.comp / "Last-Session.md"

        def checkpoint(body, now):
            run_checkpoint(self.sync, self.vault, self.state, {
                "card": {"label": "is-pc", "body": body}, "now": now}, session="is-pc")
            return path.read_text(encoding="utf-8")

        other = "a" * 64
        quoted = (f"Örnek kart:\n\n```\n## 2026-12-24 10:00 · ev · 12345678 <!-- beyin-checkpoint:{other}:{other} -->\n"
                  f"metin\n<!-- /beyin-checkpoint:{other} -->\n```\n\n## Sonuç\n")
        path.write_text("# Last-Session\n", encoding="utf-8")
        for hour in range(12, 16):  # its own headings and a quoted marker add no copy
            text = checkpoint(quoted + f"Tur {hour}.", f"2026-12-25T{hour}:00:00")
            self.assertEqual(text.count("Örnek kart:"), 1)
        self.assertIn("Tur 15.", text)
        path.write_text(text.replace("Tur 15.", "Tur 15, elle düzeltildi."), encoding="utf-8")
        text = checkpoint("## Yapılan\n- bir\n\nTur 15.", "2026-12-25T15:20:00")
        self.assertEqual(text.count("Tur 15, elle düzeltildi."), 1)  # an edited card stays below the new one, once
        path.write_text(text.replace("- bir", "- [x] bir"), encoding="utf-8")
        text = checkpoint("## Yapılan\n- iki\n\nTur 15.", "2026-12-25T15:25:00")
        self.assertEqual((text.count("- [x] bir"), text.count("- iki")), (1, 1))
        # A union merge can leave a hand-written card inside this one; it has no marker.
        merged = text.replace("Tur 15.", "Tur 15.\n\n## 2026-12-25 15:30 · elle\nElle yazılan not.")
        path.write_text(merged, encoding="utf-8")
        text = checkpoint("Bitti.", "2026-12-25T16:00:00")
        self.assertIn("Elle yazılan not.", text)
        self.assertLess(text.index("Bitti."), text.index("Elle yazılan not."))
        text = checkpoint("Yayınlandı.", "2026-12-25T17:00:00")
        self.assertNotIn("Bitti.", text)
        # It can also leave two opening lines of this session around somebody's text.
        opening = next(line for line in text.splitlines(True) if line.startswith("## "))
        path.write_text(text.replace(opening, opening + "\n## Fikir\nElle yazılan fikir.\n\n" + opening, 1), encoding="utf-8")
        for hour in (18, 19):
            text = checkpoint(f"Tur {hour}.", f"2026-12-25T{hour}:00:00")
            self.assertIn("Elle yazılan fikir.", text)
        self.assertNotIn("Tur 18.", text)

    def test_a_card_whose_closing_line_is_gone_stays_and_the_new_one_is_saved(self):
        path = self.comp / "Last-Session.md"
        path.write_text("# Last-Session\n", encoding="utf-8")

        def checkpoint(body, now):
            result = run_checkpoint(self.sync, self.vault, self.state, {
                "card": {"label": "is-pc", "body": body}, "now": now}, session="is-pc")
            self.assertEqual(result["steps"]["card"], "written")
            return path.read_text(encoding="utf-8")

        text = checkpoint("Eski metin.", "2026-12-25T12:00:00")
        end = next(line for line in text.splitlines(True) if line.startswith("<!-- /beyin-checkpoint:"))
        path.write_text(text.replace(end, ""), encoding="utf-8")
        checkpoint("Tur 13.", "2026-12-25T13:00:00")
        text = checkpoint("Tur 14.", "2026-12-25T14:00:00")
        self.assertNotIn("Tur 13.", text)
        self.assertLess(text.index("Tur 14."), text.index("Eski metin."))

    def test_a_line_added_by_hand_to_a_card_survives_the_next_checkpoint(self):
        path = self.comp / "Last-Session.md"

        def checkpoint(body):
            result = run_checkpoint(self.sync, self.vault, self.state,
                                    {"card": {"label": "tez · 2", "body": body}}, session="open-session")
            self.assertEqual(result["steps"]["card"], "written")
            return path.read_bytes().decode("utf-8")

        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                path.write_bytes(f"# Last-Session{newline}".encode())
                for body in ("", "Rapor sürüyor.\n\n- a\n  ```\n  kod", "Rapor bitti."):
                    text = checkpoint(body)
                    self.assertEqual(text.count("## 20"), 1)  # an untouched card is replaced
                added = "Ayşe 14:30'da arasın."
                path.write_bytes(text.replace("Rapor bitti.", f"Rapor bitti.{newline}{added}").encode("utf-8"))
                text = checkpoint("Rapor gönderildi.")
                self.assertLess(text.index("Rapor gönderildi."), text.index(f"Rapor bitti.{newline}{added}{newline}"))
                self.assertEqual(text.count("<!-- beyin-checkpoint:"), 2)  # the kept card has a mark of its own
                self.assertEqual(text.count("<!-- beyin-checkpoint-replaced -->"), 1)
                text = checkpoint("Kapandı.")
                self.assertNotIn("Rapor gönderildi.", text)
                self.assertEqual((text.count(added), text.count("## 20")), (1, 2))

    def test_a_card_edited_in_its_heading_or_with_an_open_fence_hides_no_card(self):
        path = self.comp / "Last-Session.md"
        for old, new in ((" · is · ", " (Ayşe 14:30 ara) · is · "), ("A bir", "A bir\n```\nkopya")):
            with self.subTest(new):
                path.write_text("# Last-Session\n", encoding="utf-8")
                send = lambda session, body: run_checkpoint(self.sync, self.vault, self.state, {
                    "card": {"label": "is", "body": body}}, session=session)
                send("bbb", "B bir")
                send("aaa", "A bir")
                path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
                send("aaa", "A iki")
                send("bbb", "B iki")
                text = path.read_text(encoding="utf-8")
                self.assertIn(new, text)
                self.assertNotIn("B bir", text)
                self.assertEqual(text.count("<!-- beyin-checkpoint:"), 3)

    def test_open_code_fence_in_a_card_does_not_hide_the_cards_below(self):
        path = self.comp / "Last-Session.md"
        original = path.read_bytes().replace(b"\r\n", b"\n")  # Windows writes the fixture with CRLF
        cases = (("```\nTraceback", "```\nTraceback\n```\n"),
                 ("~~~~text\n~~~\nTraceback", "~~~~text\n~~~\nTraceback\n~~~~\n"),
                 ("```\nTraceback\n```", "```\nTraceback\n```\n"))  # already closed: unchanged
        for newline in ("\n", "\r\n"):
            for body, closed in cases:
                with self.subTest(body=body, newline=newline):
                    path.write_bytes(original.replace(b"\n", newline.encode()))

                    def checkpoint(session, text, now):
                        result = run_checkpoint(self.sync, self.vault, self.state, {
                            "card": {"label": session, "body": text}, "now": now}, session=session)
                        self.assertEqual(result["steps"]["card"], "written")
                        return path.read_bytes().decode("utf-8")

                    checkpoint("open-session", "İş sürüyor.", "2026-11-22T10:00:00")
                    text = checkpoint("other-session", body, "2026-11-22T10:10:00")
                    self.assertIn((closed + "<!-- /beyin-checkpoint:").replace("\n", newline), text)
                    # The session below still finds its own card and replaces it.
                    text = checkpoint("open-session", "İş bitti.", "2026-11-22T10:20:00")
                    self.assertNotIn("İş sürüyor.", text)
                    self.assertEqual(text.count("· open-session ·"), 1)

    def test_an_open_code_fence_in_a_list_item_is_closed_at_its_own_indent(self):
        path = self.comp / "Last-Session.md"
        for indent in ("  ", "   ", "\t"):
            with self.subTest(indent=indent):
                path.write_text("# Last-Session\n", encoding="utf-8")
                for session, text in (("open-session", "İş sürüyor."), ("open-session", "İş bitti.")):
                    run_checkpoint(self.sync, self.vault, self.state, {
                        "card": {"label": session, "body": text}}, session=session)
                    run_checkpoint(self.sync, self.vault, self.state, {
                        "card": {"label": "other", "body": f"- Hata:\n{indent}```\n{indent}Traceback"}}, session="other")
                text = path.read_text(encoding="utf-8")
                self.assertIn(f"\n{indent}Traceback\n{indent}```\n<!-- /beyin-checkpoint:", text)
                self.assertNotIn("İş sürüyor.", text)
                self.assertEqual(text.count("· open-session ·"), 1)

    def test_a_closed_block_on_the_line_of_a_list_item_gets_no_second_closing_line(self):
        path = self.comp / "Last-Session.md"
        for body in ("- ```sh\n  echo hi\n  ```\n\nBitti.", "1. ~~~\n   echo hi\n   ~~~",
                     "~~~md\n- ```sh\n~~~\nBitti.", "- ```sh\n  echo hi\n- sonraki"):
            with self.subTest(body=body):
                path.write_text("# Last-Session\n", encoding="utf-8")
                for session, text in (("older", "İş sürüyor."), ("newer", body), ("older", "İş bitti.")):
                    run_checkpoint(self.sync, self.vault, self.state, {
                        "card": {"label": session, "body": text}}, session=session)
                saved = path.read_text(encoding="utf-8")
                self.assertIn(f" -->\n{body}\n<!-- /beyin-checkpoint:", saved)
                # The card below it is still found and replaced.
                self.assertNotIn("İş sürüyor.", saved)
                self.assertEqual(saved.count("· older ·"), 1)

    def test_a_step_is_not_written_into_a_code_block_that_threads_never_closes(self):
        path = self.comp / "Threads.md"
        path.write_text("# Threads\n\n### Sera\n- eski adım\n\n### Hata\n```\nTraceback\n\n### Fatura\n- KDV\n", encoding="utf-8")
        before = path.read_bytes()

        def step(heading, *edits, **options):
            return run_checkpoint(self.sync, self.vault, self.state, {
                "threads": [*edits, {"heading": heading, "next_step": f"{heading} adımı"}]}, session="s", **options)["steps"]["threads"]

        for heading in ("Fatura", "Hata", "Yeni konu"):
            for options in ({}, {"dry_run": True}):
                with self.subTest(heading=heading, **options):
                    result = step(heading, **options)
                    self.assertEqual(result["status"], "needs_attention")
                    self.assertIn("never closed (```)", result["message"])
                    self.assertEqual(path.read_bytes(), before)
        self.assertEqual(step("Sera"), "written")  # the block is below this topic
        self.assertEqual(step("Fatura", {"old": "Traceback\n", "new": "Traceback\n```\n"}), "written")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("### Fatura"), 1)
        self.assertIn("### Fatura\n- KDV\n- Fatura adımı\n", text)

    def test_a_closed_block_on_the_line_of_a_list_item_or_below_a_bom_takes_no_step_away(self):
        path = self.comp / "Threads.md"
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
            for newline in ("\n", "\r\n"):
                with self.subTest(name, newline=newline):
                    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
                    for step in ("KDV'yi yatır", "Dekontu sakla"):
                        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, {
                            "threads": [{"heading": "Fatura", "next_step": step}]}, session="s")["steps"]["threads"], "written")
                    saved = path.read_bytes().decode("utf-8")
                    self.assertEqual(saved.count("### Fatura"), 1)
                    self.assertTrue(saved.endswith(f"- KDV'yi yatır{newline}- Dekontu sakla{newline}"), saved)

    def test_a_step_finds_its_topic_below_a_block_on_the_line_of_a_list_item(self):
        path = self.comp / "Threads.md"
        text = "# Threads\n\n### Kurulum\n- ```sh\n  npm test\n  ```\n\n### Fatura\n- KDV\n"
        for heading in ("Fatura", "Kurulum", "Yeni konu"):
            with self.subTest(heading):
                path.write_text(text, encoding="utf-8")
                for step in ("ilk adım", "ikinci adım"):
                    self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, {
                        "threads": [{"heading": heading, "next_step": step}]}, session="s")["steps"]["threads"], "written")
                saved = path.read_text(encoding="utf-8")
                self.assertEqual(saved.count(f"### {heading}\n"), 1)
                self.assertIn("- ilk adım\n- ikinci adım\n", saved.partition(f"### {heading}\n")[2].partition("###")[0])

    def test_a_block_indented_less_than_its_list_item_hides_no_topic(self):
        path = self.comp / "Threads.md"
        text = ("# Threads\n\n### Kurulum\n1. ```sh\n  pip install x\n  ```\n\n### Tez\n- ```sh\nmake tez\n```\n\n"
                "### Bütçe\nbekliyor\n")
        for heading in ("Kurulum", "Tez", "Bütçe"):
            with self.subTest(heading):
                path.write_text(text, encoding="utf-8")
                run_checkpoint(self.sync, self.vault, self.state, {
                    "threads": [{"heading": heading, "next_step": "yeni adım"}]}, session="s")
                saved = path.read_text(encoding="utf-8")
                self.assertEqual(saved.count(f"### {heading}\n"), 1)
                self.assertIn("- yeni adım\n", saved.partition(f"### {heading}\n")[2].partition("###")[0])

    def test_archiving_a_card_with_an_open_fence_keeps_an_active_card_below_it(self):
        from beyin_v3_parallel import touch
        path = self.comp / "Last-Session.md"
        path.write_text("# Last-Session\n", encoding="utf-8")
        now = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
        for session, body in (("open-session", "İş sürüyor."), ("other-session", "```\nTraceback"),
                              ("last-session", "x" * 3000)):
            touch(self.state, "claude", "open-session", now=now.timestamp(), vault=self.vault)
            result = run_checkpoint(self.sync, self.vault, self.state, {
                "card": {"label": session, "body": body}, "now": now.isoformat()}, session=session)
            now += timedelta(hours=3)
        self.assertEqual(result["steps"]["compact"], "compacted")
        live = path.read_text(encoding="utf-8")
        self.assertNotIn("Traceback", live)  # the finished session's card moved to the archive
        self.assertIn("İş sürüyor.", live)

    def test_first_card_updates_in_place_after_a_bom(self):
        path = self.comp / "Last-Session.md"
        session = "123456789012345678901234"
        first = {"card": {"label": "Original", "body": "First body"}, "now": "2026-11-22T10:00:00"}
        updated = {"card": {"label": "Updated", "body": "Second body"}, "now": "2026-11-22T10:30:00"}
        for bom in (b"", b"\xef\xbb\xbf"):
            with self.subTest(bom=bool(bom)):
                path.write_bytes(bom)
                result = run_checkpoint(self.sync, self.vault, self.state, first, session=session)
                self.assertEqual(result["steps"]["card"], "written")
                first_bytes = path.read_bytes()
                self.assertTrue(first_bytes.startswith(bom + b"## 2026-11-22 10:00"))

                result = run_checkpoint(self.sync, self.vault, self.state, first, session=session)
                self.assertEqual(result["steps"]["card"], "unchanged")
                self.assertEqual(path.read_bytes(), first_bytes)

                result = run_checkpoint(self.sync, self.vault, self.state, updated, session=session)
                self.assertEqual(result["steps"]["card"], "written")
                result_bytes = path.read_bytes().removeprefix(bom)
                self.assertTrue(result_bytes.startswith(b"## 2026-11-22 10:30"))
                self.assertEqual(result_bytes.count(b"<!-- beyin-checkpoint:"), 1)
                self.assertNotIn(b"First body", result_bytes)
                if bom:
                    self.assertEqual(result_bytes, expected)
                else:
                    expected = result_bytes

    def test_existing_first_card_and_sibling_keep_bom_and_crlf(self):
        path = self.comp / "Last-Session.md"
        session = "123456789012345678901234"
        request = {"card": {"label": "Original", "body": "First body"}, "now": "2026-11-22T10:00:00"}
        path.write_bytes(b"")
        run_checkpoint(self.sync, self.vault, self.state, request, session=session)
        sibling = b"\r\n## 2026-11-20 10:00 - sibling\r\nSibling body\r\n"
        original = b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n") + sibling
        path.write_bytes(original)

        result = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
        self.assertEqual(result["steps"]["card"], "unchanged")
        self.assertEqual(path.read_bytes(), original)

        request["card"]["body"] = "Replacement body"
        result = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
        self.assertEqual(result["steps"]["card"], "written")
        content = path.read_bytes()
        self.assertTrue(content.startswith(b"\xef\xbb\xbf## 2026-11-22 10:00"))
        self.assertTrue(content.endswith(sibling))
        self.assertNotIn(b"\n", content.replace(b"\r\n", b""))
        self.assertNotIn(b"First body", content)
        self.assertEqual(content.count(b"<!-- beyin-checkpoint:"), 1)

    def test_bom_does_not_hide_the_just_written_card_from_compaction(self):
        path = self.comp / "Last-Session.md"
        session = "synthetic-leading-card"
        # The newer timestamp protects the sibling. Ownership must also protect our card.
        sibling = "## 2026-11-25 12:00 · future · ffffffff\r\nFUTURE " + "x" * 1300 + "\r\n"
        original = ("\ufeff" + sibling).encode()
        path.write_bytes(original)
        req = {"card": {"label": "fresh", "body": "FRESH " + "x" * 2000}, "now": "2026-11-21T10:05:00"}
        preview = run_checkpoint(None, self.vault, self.state, req, session=session, dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        self.assertEqual(path.read_bytes(), original)
        for action in ("written", "unchanged"):
            result = run_checkpoint(self.sync, self.vault, self.state, req, session=session)
            self.assertEqual(result["steps"]["card"], action)
            self.assertEqual(result["steps"]["compact"], "needs_rewrite")
            live = path.read_bytes()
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
        card = self.comp / "Last-Session.md"
        card.write_text("# Son oturum\n", encoding="utf-8", newline="\n")
        for session, label, body in (
            ("abcdabcd1111111111111111", "İstanbul", "birinci gövde"),
            ("abcdabcd2222222222222222", "ılık", "ikinci gövde"),
            ("abcdabcd1111111111111111", "Arşiv", "güncel gövde"),
        ):
            request = {"card": {"label": label, "body": body}}
            result = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
            self.assertEqual(result["steps"]["card"], "written")
        content = card.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("# Son oturum\n"))
        self.assertIn("ikinci gövde", content)
        self.assertIn("güncel gövde", content)
        self.assertNotIn("birinci gövde", content)
        result = run_checkpoint(self.sync, self.vault, self.state, dict(request, now="2026-11-23T10:12:00"),
                                session=session)
        self.assertEqual(result["steps"]["card"], "unchanged")
        self.assertEqual(card.read_text(encoding="utf-8"), content)

    def test_misspelled_field_is_refused_before_any_write(self):
        card = self.comp / "Last-Session.md"
        session = "alan1234"
        run_checkpoint(self.sync, self.vault, self.state, {"card": {"label": "iş", "body": "Devir notu."}},
                       session=session)
        threads = self.comp / "Threads.md"
        before = card.read_bytes(), threads.read_bytes()
        for request, name in (
            ({"card": {"label": "iş", "text": "Güncel durum."}}, "text"),
            ({"card": {"label": "iş", "body": "x"}, "receipts": {"event_id": "a"}}, "receipts"),
            ({"card": {"label": "iş", "body": "x"}, "threads": [{"title": "Aktif İşler", "next_step": "y"}]}, "title"),
        ):
            for dry_run in (True, False):
                with self.subTest(name=name, dry_run=dry_run):
                    with self.assertRaisesRegex(ValueError, f"unknown field: {name} "):
                        run_checkpoint(self.sync, self.vault, self.state, request, session=session, dry_run=dry_run)
                    self.assertEqual((card.read_bytes(), threads.read_bytes()), before)

    def test_unknown_field_error_never_repeats_a_value(self):
        token = "sk-" + "ant-api03-" + "Zq7Xw9Kt2Lm4Pv8Rb3Nc6Hd1"
        request = {"card": {"body": "x"}, token: 1, "Ayşe ile özel konu": 1, "k" * 5000: 1, "receipts": {}}
        with self.assertRaises(ValueError) as caught:
            run_checkpoint(self.sync, self.vault, self.state, request, session="alan1234")
        message = str(caught.exception)
        self.assertIn("unknown field: receipts, 3 more (known: ", message)
        self.assertNotIn("Zq7Xw9", message)
        self.assertNotIn("Ayşe", message)
        self.assertLess(len(message), 300)

    def test_a_line_typed_into_the_live_card_survives_the_next_checkpoint(self):
        from beyin_v3_compact import LINE, _checkpoint_ranges
        path = self.comp / "Last-Session.md"
        original = path.read_bytes()
        note = "Benim notum: Ayşe Hanım indirim istedi."
        first = {"card": {"label": "Teklif · taslak", "body": "## Durum\nİlk gövde.\n\n## Açık\nTeklif"},
                 "now": "2026-11-22T10:00:00"}
        second = {"card": {"label": "Teklif", "body": "İkinci gövde."}, "now": "2026-11-22T10:30:00"}
        third = {"card": {"label": "Teklif", "body": "Üçüncü gövde."}, "now": "2026-11-22T11:00:00"}
        edits = {
            "in the body": lambda text, end: text.replace("İlk gövde.", "İlk gövde.\n" + note),
            "above the end mark": lambda text, end: text.replace(end, note + "\n" + end),
            "in the heading": lambda text, end: text.replace("Teklif · taslak", "Teklif · taslak, " + note),
        }
        for newline in ("\n", "\r\n"):
            for name, edit in edits.items():
                with self.subTest(edit=name, newline=newline):
                    path.write_bytes(original)
                    run_checkpoint(self.sync, self.vault, self.state, first, session="typed-note")
                    _, _, end = self._own_card_marks(first, "typed-note")
                    typed = edit(path.read_text(encoding="utf-8"), end)
                    self.assertEqual(typed.count(note), 1)
                    path.write_bytes(typed.replace("\n", newline).encode("utf-8"))

                    result = run_checkpoint(self.sync, self.vault, self.state, second, session="typed-note")
                    self.assertEqual(result["steps"]["card"], "written")
                    raw = path.read_bytes().decode("utf-8")
                    self.assertNotIn("\n", raw.replace("\r\n", "") if newline == "\r\n" else "")
                    live = raw.replace("\r\n", "\n")
                    self.assertEqual(live.count(note), 1)
                    # The edited card stays whole below the new one, as a card no session owns.
                    self.assertLess(live.index("İkinci gövde."), live.index("## 2026-11-22 10:00 · Teklif · taslak"))
                    self.assertLess(live.index(note), live.index("Eski kart gövdesi"))
                    self.assertEqual(live.count(end), 1)
                    lines = LINE.findall(live)
                    cards = ["".join(lines[start:stop + 1]) for start, (stop, _, _) in _checkpoint_ranges(lines, 0).items()]
                    self.assertEqual(len(cards), 2)
                    self.assertIn(note, cards[1])
                    self.assertIn("## Açık\nTeklif\n", cards[1])

                    again = run_checkpoint(self.sync, self.vault, self.state, second, session="typed-note")
                    self.assertEqual(again["steps"]["card"], "unchanged")
                    self.assertEqual(path.read_bytes().decode("utf-8"), raw)
                    # The new card is the agent's own text, so the next update leaves no copy of it.
                    run_checkpoint(self.sync, self.vault, self.state, third, session="typed-note")
                    live = path.read_text(encoding="utf-8")
                    self.assertNotIn("İkinci gövde.", live)
                    self.assertEqual(live.count("Üçüncü gövde."), 1)
                    self.assertEqual(live.count(note), 1)

    def test_a_word_typed_beside_the_time_of_the_card_survives(self):
        path = self.comp / "Last-Session.md"
        for body in ("İlk.", "İkinci."):
            request = {"card": {"label": "Teklif", "body": body}, "now": "2026-11-22T10:00:00"}
            run_checkpoint(self.sync, self.vault, self.state, request, session="typed-time")
            if body == "İlk.":
                path.write_text(path.read_text(encoding="utf-8").replace("10:00 · Teklif", "10:00(öğlen) · Teklif"),
                                encoding="utf-8", newline="\n")
        self.assertIn("10:00(öğlen) · Teklif", path.read_text(encoding="utf-8"))

    def test_a_code_block_typed_open_into_the_card_does_not_take_the_cards_below(self):
        from beyin_v3_compact import LINE, _checkpoint_ranges
        path = self.comp / "Last-Session.md"
        original = path.read_bytes().replace(b"\r\n", b"\n")
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                path.write_bytes(original.replace(b"\n", newline.encode()))
                request = {"card": {"label": "Teklif", "body": "Gövde."}, "now": "2026-11-22T10:00:00"}
                run_checkpoint(self.sync, self.vault, self.state, request, session="open-fence")
                path.write_bytes(path.read_bytes().replace("Gövde.".encode(), f"Gövde.{newline}```sh{newline}ls -la".encode()))
                request["card"]["body"] = "Yeni gövde."
                run_checkpoint(self.sync, self.vault, self.state, request, session="open-fence")
                lines = LINE.findall(path.read_bytes().decode("utf-8"))
                kept = ["".join(lines[a:b + 1]) for a, (b, _, _) in _checkpoint_ranges(lines, 0).items()]
                self.assertEqual(len(kept), 2)
                self.assertIn(f"```sh{newline}ls -la{newline}```{newline}<!--", kept[1])
                self.assertNotIn("Eski kart gövdesi", kept[1])
                self.assertTrue(all(line.endswith(newline) for line in lines))

    def test_level_two_headings_in_a_card_body_do_not_end_it_in_the_opening(self):
        from beyin_v3_companion import context, handoff_card, own_card_span
        session = "123456789012345678901234"
        path = self.comp / "Last-Session.md"
        original = path.read_bytes()
        done = "".join(f"- Yapılan iş {i}: kaynak notu güncellendi ve doğrulandı.\n" for i in range(18))
        body = ("## Yapılanlar\n" + done + "\n```md\n<!-- /beyin-checkpoint:" + "a" * 64 + " -->\n## Örnek\n```\n"
                "\n## Açık kalanlar\n- KAPORA iste.\n\n## Sonraki adım\nAYSE aranacak.")
        (self.comp / "Threads.md").write_text("# Threads\n\n## Active Threads\n\n" + "".join(
            f"### Konu {i}\n**Durum:** Sürüyor, ayrıntı aşağıda.\n**Sonraki adım:** Belgeyi hazırla.\n\n"
            for i in range(12)), encoding="utf-8", newline="\n")
        for style in ("## ", "### "):
            with self.subTest(style=style):
                path.write_bytes(original)
                request = {"card": {"label": "Teklif", "body": body.replace("## ", style)}, "now": "2026-11-22T10:00:00"}
                run_checkpoint(self.sync, self.vault, self.state, request, session=session)
                # A line typed below the end mark still belongs to the card above it.
                written = path.read_text(encoding="utf-8").replace("\n\n## 2026-11-01", "\nELLE satır.\n\n## 2026-11-01")
                path.write_text(written, encoding="utf-8", newline="\n")
                for rules in (60, 70, 80, 90):
                    (self.comp / "Kurallar.md").write_text("# Kurallar\n\n" + "".join(
                        f"- **kural:** Kural {i}: müşteri işlerinde kaynak notu yaz ve tarih ekle.\n" for i in range(rules)),
                        encoding="utf-8", newline="\n")
                    self.sync.sync()
                    opening = context(self.sync.store, 8000, "", "claude")
                    self.assertIn("KAPORA iste.", opening, rules)
                    self.assertIn("AYSE aranacak.", opening, rules)
                older = written.index("## 2026-11-01")
                self.assertEqual(handoff_card(written), written[:older].rstrip() + "\n")
                self.assertIn("ELLE satır.", handoff_card(written))

                other = {"card": {"label": "Başka iş", "body": "Paralel not."}, "now": "2026-11-22T10:30:00"}
                run_checkpoint(self.sync, self.vault, self.state, other, session="parallel")
                text = path.read_text(encoding="utf-8")
                self.assertEqual(own_card_span(text, session[:8]),
                                 text[text.index("## 2026-11-22 10:00"):text.index("## 2026-11-01")].rstrip())

    def test_a_card_without_its_own_end_mark_ends_at_the_next_heading(self):
        from beyin_v3_companion import handoff_card
        first, other = ("## 2026-11-22 10:%02d · Teklif · 1234567%d <!-- beyin-checkpoint:%s:%s -->\n"
                        % (30 - i, i, mark * 64, "f" * 64) for i, mark in enumerate("ab"))
        end = "<!-- /beyin-checkpoint:%s -->\n"
        for rest in ("## Not\nB\n", "## Not\nB\n" + end % ("b" * 64), other + "B\n" + end % ("a" * 64)):
            with self.subTest(rest=rest):
                self.assertEqual(handoff_card(first + "A\n" + rest), first + "A\n")
                history = first + "A\n" + rest.replace("## Not", "## Önceki oturumlar")
                self.assertEqual(excerpt("Last-Session.md", history), history.partition("## Önceki")[0])

    def test_a_previous_heading_in_a_card_body_does_not_start_the_history(self):
        session = "123456789012345678901234"
        body = "Bitti.\n\n## Önceki oturumdan kalan\n- KAPORA iste.\n\n## Previous notes\nAYSE aranacak."
        path = self.comp / "Last-Session.md"
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                path.write_bytes("# Last-Session\n\n## Önceki oturumlar\nESKI_KART\n".replace("\n", newline).encode("utf-8"))
                run_checkpoint(self.sync, self.vault, self.state, {"card": {"label": "Teklif", "body": body}}, session=session)
                written = path.read_bytes().decode("utf-8")
                self.assertEqual(excerpt("Last-Session.md", written), written[:written.index("## Önceki oturumlar")])

    def test_a_card_sent_with_the_typed_line_leaves_no_second_copy(self):
        path = self.comp / "Last-Session.md"
        request = {"card": {"label": "Teklif", "body": "Gövde."}, "now": "2026-11-22T10:00:00"}
        run_checkpoint(self.sync, self.vault, self.state, request, session="typed-note")
        path.write_text(path.read_text(encoding="utf-8").replace("Gövde.\n", "Gövde.\nElle not.\n"),
                        encoding="utf-8", newline="\n")
        request["card"]["body"] = "Gövde.\nElle not."
        result = run_checkpoint(self.sync, self.vault, self.state, request, session="typed-note")
        self.assertEqual(result["steps"]["card"], "written")
        self.assertEqual(path.read_text(encoding="utf-8").count("Elle not."), 1)

    def test_card_heading_uses_local_wall_time(self):
        # Hand-written cards and the hook's now= use local time; a card stamped with an
        # aware time in another offset (or the UTC default) must not read hours behind them.
        local = datetime(2026, 11, 23, 12, 0).astimezone().utcoffset()
        other = timezone(local + timedelta(hours=-3 if local >= timedelta(0) else 3))
        stamp = datetime(2026, 11, 23, 12, 0, tzinfo=other)
        request = {"card": {"label": "saat", "body": "gövde"}, "now": stamp.isoformat()}
        result = run_checkpoint(self.sync, self.vault, self.state, request, session="saat1234")
        self.assertEqual(result["steps"]["card"], "written")
        content = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
        self.assertIn(f"## {stamp.astimezone():%Y-%m-%d %H:%M} · saat · ", content)
        self.assertNotIn("## 2026-11-23 12:00 · saat", content)

        utc_now = datetime(2026, 11, 23, 15, 35, tzinfo=timezone.utc)
        with patch("beyin_v3_checkpoint.datetime", wraps=datetime) as clock:
            clock.now.return_value = utc_now
            run_checkpoint(self.sync, self.vault, self.state,
                           {"card": {"label": "varsayılan", "body": "gövde"}}, session="vars1234")
        content = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
        self.assertIn(f"## {utc_now.astimezone():%Y-%m-%d %H:%M} · varsayılan · ", content)

    def test_automatic_compaction(self):
        card = self.comp / "Last-Session.md"
        card.write_text("# Last-Session\n\n## 2026-11-02 10:00 · yeni\n" + "Güncel kart.\n" +
                        "\n## 2026-11-01 10:00 · eski\n" + "Eski kayıt.\n" * 320,
                        encoding="utf-8", newline="\n")
        before = card.read_bytes()

        req = {
            "card": {"label": "compaction test", "body": "Test kompaksiyon."},
        }
        req["now"] = "2026-11-21T10:00:00"
        preview = run_checkpoint(None, self.vault, self.state, req, dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "planned")
        self.assertEqual(card.read_bytes(), before)
        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session="session-compaction")
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["compact"], "compacted")
        self.assertIn("Eski kayıt.", (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8"))

    def test_archived_cards_keep_equal_decisions_under_their_own_headings(self):
        body = "Özet.\n\n## Kararlar\n**Karar:** Yayın ertelendi.\n\n" + "Ayrıntı cümlesi burada duruyor. " * 40
        headings = []
        for day in range(20, 24):
            result = run_checkpoint(self.sync, self.vault, self.state, {
                "now": f"2026-12-{day}T10:00:00", "card": {"label": f"proje {day}", "body": body},
            }, session=f"oturum-{day}")
            self.assertEqual(result["status"], "succeeded")
            live = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
            headings.append(next(line for line in live.splitlines() if f"proje {day}" in line))
        ledger = (self.comp / "Kararlar.md").read_text(encoding="utf-8")
        recorded = [line for line in ledger.splitlines() if line.startswith("## ")]
        archived = [heading for heading in headings if heading not in live]
        self.assertGreaterEqual(len(archived), 2)
        self.assertCountEqual(recorded, archived)
        self.assertEqual(ledger.count("**Karar:** Yayın ertelendi."), len(archived))

    def test_card_retry_recognizes_a_compacted_card(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
        old = {"card": {"body": "Eski kartın sonucu.\n" * 190}, "now": "2026-11-18T12:00:00"}
        run_checkpoint(self.sync, self.vault, self.state, old, session="older")
        run_checkpoint(self.sync, self.vault, self.state,
                       {"card": {"body": "Güncel kart."}, "now": "2026-11-19T12:00:00"}, session="newer")
        limits.unlink()

        retry = run_checkpoint(self.sync, self.vault, self.state, dict(old, now="2026-11-21T12:00:00"),
                               session="older")
        self.assertEqual(retry["steps"]["compact"], "compacted")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        content = (self.comp / "Last-Session.md").read_text(encoding="utf-8")
        self.assertIn("Güncel kart.", content)
        self.assertNotIn("Eski kartın sonucu.", content)

    def _archive_checkpoint_card(self):
        old = {
            "card": {"label": "previous", "body": "Synthetic previous card. " * 35},
            "receipt": {"event_id": "checkpoint-previous", "summary": "Synthetic result",
                        "refs": ["knowledge/test.md"]},
            "now": "2026-11-18T12:00:00",
        }
        first = run_checkpoint(self.sync, self.vault, self.state, old, "claude", "archive-owner")
        self.assertEqual(first["steps"]["card"], "written")
        self.assertEqual(first["steps"]["receipt"], "succeeded")
        newer = {"card": {"body": "Synthetic filler. " * 128}, "now": "2026-11-18T14:01:00"}
        moved = run_checkpoint(self.sync, self.vault, self.state, newer, "claude", "other-owner")
        self.assertEqual(moved["steps"]["compact"], "compacted")
        archive = self.comp / "Ar\u015fiv" / "Last-Session-2026-11.md"
        self.assertIn("Synthetic previous card.", archive.read_text(encoding="utf-8"))
        self.assertNotIn("Synthetic previous card.", (self.comp / "Last-Session.md").read_text(encoding="utf-8"))
        return old, archive

    def test_checkpoint_reports_its_different_archived_revision_without_card_text(self):
        old, archive = self._archive_checkpoint_card()
        retry = run_checkpoint(self.sync, self.vault, self.state, old, "claude", "archive-owner")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        self.assertEqual(retry["steps"]["receipt"], "succeeded")
        self.assertNotIn("previous_card_archived", retry)

        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T14:02:00"}
        other = run_checkpoint(self.sync, self.vault, self.state, new, "claude", "unrelated-owner")
        self.assertNotIn("previous_card_archived", other)

        before_archive = archive.read_bytes()
        resumed = run_checkpoint(self.sync, self.vault, self.state, new, "claude", "archive-owner")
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
        repeated = run_checkpoint(self.sync, self.vault, self.state, new, "claude", "archive-owner")
        self.assertEqual(repeated["steps"]["card"], "unchanged")
        self.assertNotIn("previous_card_archived", repeated)

    def test_checkpoint_archive_notice_reads_a_leading_bom_before_a_card_or_fence(self):
        from beyin_v3_checkpoint import _prepare_card
        from beyin_v3_compact import _record

        old, archive = self._archive_checkpoint_card()
        path = self.comp / "Last-Session.md"
        source = path.relative_to(self.vault).as_posix()
        card, *_ = _prepare_card("", old["card"], "archive-owner", datetime.fromisoformat(old["now"]))
        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T14:02:00"}
        for fenced in (False, True):
            with self.subTest(fenced=fenced):
                path.write_bytes(b"# Last-Session\r\n")
                payload = "~~~md\n" + card + "~~~\n" if fenced else card
                record = _record("move", source, "example", "\ufeff" + payload, "\n")
                archive.write_bytes(record.encode())
                result = run_checkpoint(self.sync, self.vault, self.state, new, "claude", "archive-owner")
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
                result = run_checkpoint(self.sync, self.vault, self.state, new, "claude", "archive-owner")
                self.assertEqual(result["steps"]["card"], "written")
                self.assertNotIn("previous_card_archived", result)

    def test_disabled_compaction_limit_uses_characters_and_stays_off(self):
        limits = self.state / "companion-limits.json"
        limits.write_text(json.dumps({"Last-Session.md": 0, "Threads.md": 1000}),
                          encoding="utf-8", newline="\n")
        (self.comp / "Last-Session.md").write_text("a" * 5000, encoding="utf-8")
        (self.comp / "Threads.md").write_text("Ş" * 900, encoding="utf-8")
        result = run_checkpoint(self.sync, self.vault, self.state, {})
        self.assertEqual(result["steps"]["compact"], "skipped_within_limit")
        self.assertFalse((self.comp / ".beyin-compact.lock").exists())

    def test_invalid_limits_report_partial_without_archiving(self):
        (self.state / "companion-limits.json").write_text('{"Last-Session.md": "yanlış"}', encoding="utf-8")
        result = run_checkpoint(self.sync, self.vault, self.state, {"card": {"body": "İş tamamlandı"}})
        self.assertEqual(result["steps"]["compact"], "needs_attention")
        self.assertEqual(result["steps"]["card"], "written")
        self.assertEqual(result["status"], "partial")
        self.assertFalse((self.comp / "Arşiv").exists())

    def test_partial_error_handling(self):
        req = {
            "card": {"label": "hata testi", "body": "Test hata."},
            "receipt": {
                "event_id": "ev-err",
                "summary": "bozuk ref",
                "refs": ["olmayan-dosya.md"]
            }
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session="session-error")
        self.assertEqual(res["status"], "partial")
        self.assertIsInstance(res["steps"]["receipt"], dict)
        self.assertEqual(res["steps"]["receipt"]["status"], "error")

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
            result = run_checkpoint(self.sync, self.vault, self.state, request, 'claude', 'a' * 24)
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
            steps = run_checkpoint(self.sync, self.vault, self.state, request, 'claude', session)['steps']
        return steps, path.read_bytes() == edited[0], path.read_text(encoding='utf-8')

    def test_an_edit_inside_the_own_card_is_a_conflict_and_stays(self):
        def card(body):
            return {'card': {'label': 'kapanış', 'body': body}}

        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                path = self.comp / 'Last-Session.md'
                path.write_bytes('# Last-Session\n\n## 2026-11-01 10:00 · eski · 12345678\nEski kart.\n'.replace('\n', newline).encode('utf-8'))
                run_checkpoint(self.sync, self.vault, self.state, card('v1'), 'claude', 'a' * 24)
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
                path = self.comp / 'Last-Session.md'
                path.write_text('# Last-Session\n\nSON\n', encoding='utf-8', newline=newline)
                other = _prepare_card('', {'label': 'kapanış', 'body': body}, 'a' * 24, datetime(2026, 11, 2, 9))[0]
                steps, untouched, _ = self.edited_in_between(request, 'Last-Session.md', 'SON\n', other)
                status = steps['card'] if isinstance(steps['card'], str) else steps['card']['status']
                self.assertEqual((status, untouched), (expected, True))

    def test_an_edit_of_the_topic_a_step_changes_is_a_conflict_and_stays(self):
        path = self.comp / 'Threads.md'
        step, swap = {'heading': 'Fatura', 'next_step': 'gönder'}, {'old': '- KDV', 'new': '- KDV ödendi'}
        for name, item, old, new, status in (
                ('a line in the topic', step, '- KDV\n', '- KDV\n- onay bekle\n', 'error'),
                ('the topic is gone', step, '### Fatura\n- KDV\n', 'Fatura işi bitti.\n', 'error'),
                ('the line to replace', swap, '- KDV\n', '- KDV (iptal)\n', 'error'),
                ('another topic', step, '- su\n', '- su, akşam\n', 'written'),
                ('another topic, a replacement', swap, '- su\n', '- su, akşam\n', 'written')):
            for newline in ('\n', '\r\n'):
                with self.subTest(name, newline=newline):
                    path.write_text('# Threads\n\n### Fatura\n- KDV\n\n### Sera\n- su\n', encoding='utf-8', newline=newline)
                    steps, untouched, text = self.edited_in_between({'threads': [item]}, 'Threads.md', old, new)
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
            result = run_checkpoint(self.sync, self.vault, self.state, request, session="checkpoint-retry")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertEqual(result["steps"]["learn"]["status"], "error")
        request["threads"][0]["next_step"] = " Şifreyi yenile "
        request["learn"][0]["candidate"] = " İstanbul ılık "
        retry = run_checkpoint(self.sync, self.vault, self.state, request, session="checkpoint-retry")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        threads = (self.comp / "Threads.md").read_text(encoding="utf-8")
        records = [json.loads(line) for line in
                   (self.state / "learning-state.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((threads.count("Şifreyi yenile"), len(records)), (1, 1))
        self.assertEqual(records[0]["candidate"], "İstanbul ılık")

    def test_redacted_candidate_retry_counts_only_the_stored_entry(self):
        request = {"learn": [{"candidate": "OPENAI_API_KEY=sk-" + "x" * 32}]}
        first = run_checkpoint(self.sync, self.vault, self.state, request, session="redaction")
        self.assertEqual(first["steps"]["learn"], {"status": "recorded", "count": 1})
        self.assertEqual(health(self.state)["total"], 1)
        retry = run_checkpoint(self.sync, self.vault, self.state, request, session="redaction")
        self.assertEqual(health(self.state)["total"], 1)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})

    def test_retry_repairs_threads_projection_after_note_replacement(self):
        request = {"threads": [{"heading": "Aktif İşler", "next_step": "İndeks onarılsın"}]}
        with patch.object(self.sync, "sync", side_effect=OSError("injected failure during readback")):
            interrupted = run_checkpoint(self.sync, self.vault, self.state, request, session="repair")
        self.assertEqual(interrupted["steps"]["threads"]["status"], "error")
        note = self.comp / "Threads.md"
        committed = note.read_bytes()
        self.assertIn("İndeks onarılsın".encode("utf-8"), committed)
        retry = run_checkpoint(self.sync, self.vault, self.state, request, session="repair")
        self.assertEqual(retry["steps"]["threads"], "unchanged")
        self.assertEqual(note.read_bytes(), committed)
        with self.sync.store._connect() as db:
            payload, = db.execute(
                "SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                (note.relative_to(self.vault).as_posix(),),
            ).fetchone()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(committed).hexdigest())

    def test_threads_matches_exact_headings_and_applies_a_batch(self):
        threads = self.comp / "Threads.md"
        initial = "# Threads\r\n\r\n### Müşteri Arşivi Eski\r\n- Eski\r\n"
        threads.write_bytes(initial.encode("utf-8"))
        request = {"threads": [
            {"heading": "Müşteri Arşivi", "next_step": "İlk iş"},
            {"heading": "Müşteri Arşivi", "next_step": "Ilık"},
            {"old": "- Ilık", "new": "- ılık"},
        ]}
        first = run_checkpoint(self.sync, self.vault, self.state, request, session="threads")
        self.assertEqual(first["steps"]["threads"], "written")
        written = threads.read_bytes()
        visible = b"".join(line for line in written.splitlines(keepends=True)
                           if not line.startswith(b"<!-- beyin-checkpoint-thread:"))
        self.assertTrue(visible.startswith(initial.encode("utf-8")))
        self.assertIn("### Müşteri Arşivi\r\n- İlk iş\r\n".encode("utf-8"), written)
        self.assertEqual(written.count("- ılık\r\n".encode("utf-8")), 1)
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
        second = run_checkpoint(self.sync, self.vault, self.state, request, session="threads")
        self.assertEqual(second["steps"]["threads"], "unchanged")
        self.assertEqual(threads.read_bytes(), written)

    def _checkpoint_thread_section(self, initial, heading="Deneme konusu", next_step="Sonraki adımı bitir"):
        threads = self.comp / "Threads.md"
        threads.write_bytes(initial.encode("utf-8"))
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "threads": [{"heading": heading, "next_step": next_step}],
        }, session="thread-section")
        self.assertEqual(result["steps"]["threads"], "written")
        return threads.read_bytes().decode("utf-8")

    def test_new_thread_precedes_default_closed_section(self):
        lines = self._checkpoint_thread_section(STARTERS["Threads.md"]).splitlines()
        self.assertLess(lines.index("### Deneme konusu"), lines.index("## Closed Threads"))

    def test_new_thread_is_visible_in_threads_excerpt(self):
        written = self._checkpoint_thread_section(STARTERS["Threads.md"])
        self.assertIn("- Sonraki adımı bitir", excerpt("Threads.md", written))

    def test_new_thread_appends_without_closed_section(self):
        initial = STARTERS["Threads.md"].partition("## Closed Threads")[0]
        written = self._checkpoint_thread_section(initial)
        # The starter sentence was the active section's whole body.
        self.assertEqual(written.split("\n", 2)[2],
                         "\n## Active Threads\n\n### Deneme konusu\n- Sonraki adımı bitir\n")

        preamble = "---\nvisibility: internal\n---\n"
        threads = self.comp / "Threads.md"
        threads.write_bytes((preamble + initial).encode("utf-8"))
        result = run_checkpoint(self.sync, self.vault, self.state, {"threads": [
            {"old": "visibility: internal", "new": "temporary intermediate text"},
            {"heading": "Deneme konusu", "next_step": "Sonraki adımı bitir"},
            {"old": "temporary intermediate text", "new": "visibility: internal"},
        ]}, session="thread-section")
        self.assertEqual(result["steps"]["threads"], "written")
        patched = threads.read_bytes().decode("utf-8")
        self.assertTrue(patched.startswith(preamble))
        self.assertTrue(patched.endswith("### Deneme konusu\n- Sonraki adımı bitir\n"))

    def test_existing_active_thread_updates_in_place(self):
        initial = ("# Threads\n\n## Active Threads\n\n### Aktif İşler\n- eski görev\n\n"
                   "## Closed Threads\n\n### Eski İş\n- tamamlandı\n")
        written = self._checkpoint_thread_section(initial, "Aktif İşler", "yeni adım")
        self.assertEqual(written,
                         "# Threads\n<!-- beyin-checkpoint-thread:"
                         "30c12bffb4a0c8c7a3dc0dfacf9702121ce184b6f91171adcda2d205b9706f1b -->\n"
                         "\n## Active Threads\n\n### Aktif İşler\n- eski görev\n- yeni adım\n\n"
                         "## Closed Threads\n\n### Eski İş\n- tamamlandı\n")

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
        cases = [(style, top, newline) for style in self._UPDATE_STYLES
                 for top in ("**Durum:** sürüyor\n", "", "\n", fence) for newline in ("\n", "\r\n")]
        threads = self.comp / "Threads.md"
        for number, (style, top, newline) in enumerate(cases):
            with self.subTest(style=style, top=top, newline=newline):
                shutil.rmtree(self.comp / "Arşiv", ignore_errors=True)
                threads.write_bytes(self._dated_topic(range(24, 0, -1), style, top, newline).encode("utf-8"))
                session = f"yeni-ustte-{number}"
                result = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
                self.assertEqual(result["steps"], {"threads": "written", "compact": "compacted"})
                written = threads.read_bytes()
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
                retry = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
                self.assertEqual(retry["steps"], {"threads": "unchanged", "compact": "skipped_within_limit"})
                self.assertEqual(threads.read_bytes(), written)
                other = run_checkpoint(self.sync, self.vault, self.state, request, session=session + "-b")
                self.assertEqual(other["steps"]["threads"], "unchanged")
                self.assertEqual(threads.read_bytes(), written)

    def test_next_step_stays_live_when_a_newer_update_brings_its_own_next_step_field(self):
        # The topic's only field below the updates is live; with a second one it belongs to the oldest update.
        from beyin_v3_compact import plan
        initial = self._dated_topic((24, 23, 22)).replace("\n\n## Closed", "\n\n**Sonraki adım:** ESKI\n\n## Closed")
        self.assertIn("ESKI", initial)
        written = self._checkpoint_thread_section(initial, "Fatura")
        later = written.replace("- 2026-12-24:", "2026-12-25: yeni\n\n**Sonraki adım:** YENI\n\n- 2026-12-24:", 1)
        result = plan(later, "Threads.md", 1000, "Arşivlenen metin: `x`")
        self.assertIn("**Sonraki adım:** ESKI", result["archive"])
        self.assertIn("- Sonraki adımı bitir\n", result["live"])

    def test_next_step_above_a_dated_paragraph_leaves_that_update_its_own_entry(self):
        from beyin_v3_compact import LINE, blocks
        for style, top in [(style, top) for style in self._UPDATE_STYLES for top in ("**Durum:** sürüyor\n", "")]:
            with self.subTest(style=style, top=top):
                initial = self._dated_topic((24, 23, 22), style, top, repeat=1)
                written = self._checkpoint_thread_section(initial, "Fatura")
                dates = [[block["key"][0] for block in blocks(LINE.findall(text), "Threads.md")
                          if block["kind"] == "entry"] for text in (initial, written)]
                self.assertEqual(dates[0], ["2026-12-24", "2026-12-23", "2026-12-22"])
                self.assertEqual(dates[1], dates[0])

    def test_next_step_goes_above_the_structure_that_holds_the_newest_update(self):
        updates = ("2026-12-24: yeni", "2026-12-23: orta", "2026-12-22: eski")
        structures = {
            "callout": "> [!note] Güncellemeler\n" + "".join(f"> {text}\n" for text in updates),
            "nested list": "- Güncellemeler\n\n" + "\n".join(f"  - {text}\n" for text in updates),
            "comment": "<!--\n" + "".join(f"- {text}\n" for text in updates) + "-->\n",
            "details": "<details>\n<summary>Geçmiş</summary>\n\n" + "".join(
                f"- {text}\n" for text in updates) + "</details>\n",
        }
        threads = self.comp / "Threads.md"
        for number, (name, structure) in enumerate(structures.items()):
            for top in ("**Durum:** sürüyor\n\n", ""):
                for newline in ("\n", "\r\n"):
                    with self.subTest(structure=name, top=top, newline=newline):
                        head = "# Threads\n\n## Active Threads\n### Fatura\n" + top
                        threads.write_bytes((head + structure + "\n## Closed Threads\n")
                                            .replace("\n", newline).encode("utf-8"))
                        result = run_checkpoint(self.sync, self.vault, self.state, {"threads": [
                            {"heading": "Fatura", "next_step": "Birinci"}, {"heading": "Fatura", "next_step": "İkinci"},
                        ]}, session=f"yapi-{number}-{len(top)}-{len(newline)}")
                        self.assertEqual(result["steps"]["threads"], "written")
                        live = threads.read_bytes().decode("utf-8").replace("\r\n", "\n")
                        self.assertIn(structure, live)
                        self.assertLess(live.index("- Birinci\n"), live.index("- İkinci\n"))
                        self.assertLess(live.index("- İkinci\n"), live.index(structure))

    def test_next_step_never_lands_inside_the_block_above_the_newest_update(self):
        updates = "- 2026-12-24: yeni\n- 2026-12-23: eski\n"
        indented = "\n  - 2026-12-24: yeni\n\n  - 2026-12-23: eski\n"
        cases = {
            "comment mark in a fence": ("```html\n<!-- başlık\n```\n", updates),
            "details mark in a fence": ("~~~html\n<details>\n~~~\n", updates),
            "fence above indented updates": ("```\nkod\n```\n", indented),
            "table above indented updates": ("| A | B |\n|---|---|\n| 1 | 2 |\n", indented),
        }
        for name, (above, below) in cases.items():
            for newline in ("\n", "\r\n"):
                with self.subTest(case=name, newline=newline):
                    initial = ("# Threads\n\n## Active Threads\n### Fatura\n" + above + below
                               + "\n## Closed Threads\n").replace("\n", newline)
                    written = self._checkpoint_thread_section(initial, "Fatura").replace("\r\n", "\n")
                    self.assertIn(above + "- Sonraki adımı bitir\n", written)
                    self.assertIn(below, written)

    def test_two_steps_of_one_call_keep_their_order_above_the_newest_update(self):
        # The first step's own date must not make it look like the newest update.
        from beyin_v3_checkpoint import _prepare_threads
        for newline in ("\n", "\r\n"):
            content = ("# Threads\n\n## Active Threads\n### Fatura\n- 2026-12-24: yeni\n- 2026-12-23: eski\n"
                       "\n## Closed Threads\n").replace("\n", newline)
            steps = ["2026-12-25 öncesi hazırla", "Gönder", "Yanıtı bekle"]
            written = _prepare_threads(content, [{"heading": "Fatura", "next_step": step} for step in steps], "s")[0]
            at = [written.index("- " + step + newline) for step in steps] + [written.index("- 2026-12-24: yeni")]
            self.assertEqual(at, sorted(at), written)

    def test_next_step_stays_below_a_heading_with_an_open_html_mark(self):
        for heading in ("Fatura <!-- not", "Fatura <details"):
            with self.subTest(heading=heading):
                initial = self._dated_topic((24, 23), repeat=1).replace("### Fatura", "### " + heading)
                written = self._checkpoint_thread_section(initial, heading)
                self.assertEqual(written.count("### " + heading), 1)
                self.assertLess(written.index("### " + heading), written.index("- Sonraki adımı bitir"))
                self.assertLess(written.index("- Sonraki adımı bitir"), written.index("- 2026-12-24"))

    def test_steps_of_a_batch_keep_their_order_above_the_newest_update(self):
        threads = self.comp / "Threads.md"
        threads.write_bytes(self._dated_topic((24, 23), repeat=1).encode("utf-8"))
        result = run_checkpoint(self.sync, self.vault, self.state, {"threads": [
            {"heading": "Fatura", "next_step": "Birinci"}, {"heading": "Fatura", "next_step": "İkinci"},
        ]}, session="toplu")
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertIn("### Fatura\n**Durum:** sürüyor\n- Birinci\n- İkinci\n- 2026-12-24:",
                      threads.read_bytes().decode("utf-8"))

    def test_next_step_still_ends_a_topic_whose_end_is_not_an_older_update(self):
        fence = "```\n- 2026-12-24: örnek\n- 2026-12-01: örnek\n```\n"
        topics = {
            "newest last": self._dated_topic((22, 23, 24), repeat=1),
            "one update": self._dated_topic((24,), repeat=1),
            "equal dates": self._dated_topic((24, 24), repeat=1),
            "undated": self._dated_topic((), repeat=1),
            "fenced dates only": self._dated_topic((), top=fence),
            "fenced dates above newest last": self._dated_topic((23, 24), top=fence, repeat=1),
            "undated heading after newest first": self._dated_topic((24, 23), repeat=1).replace(
                "\n\n## Closed", "\n#### Notlar\n- serbest not\n\n## Closed"),
        }
        for name, initial in topics.items():
            for newline in ("\n", "\r\n"):
                with self.subTest(topic=name, newline=newline):
                    written = self._checkpoint_thread_section(initial.replace("\n", newline), "Fatura")
                    visible = "".join(line for line in written.splitlines(keepends=True)
                                      if not line.startswith("<!-- beyin-checkpoint-thread:"))
                    self.assertEqual(visible, initial.replace(
                        "\n\n## Closed", "\n- Sonraki adımı bitir\n\n## Closed").replace("\n", newline))

    def _hidden_thread_step(self, initial, heading, dry_run=False):
        threads = self.comp / "Threads.md"
        threads.write_bytes(initial.encode("utf-8"))
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "threads": [{"heading": heading, "next_step": "Kapalı konuya adım"}],
        }, session="thread-section", dry_run=dry_run)
        self.assertEqual(threads.read_bytes().decode("utf-8"), initial)
        if not dry_run:
            self.assertNotEqual(result["status"], "succeeded")
        return result["steps"]["threads"]

    def test_next_step_outside_opening_section_is_refused(self):
        # #1407: the opening shows only the active section, so a step under a closed
        # heading was reported written yet never seen. The file stays as the user left it.
        layouts = [("# Threads\n\n## Active Threads\n### Açık konu\n- açık adım\n\n"
                    f"{closed}\n### Eski iş\n- Bitti.\n") for closed in
                   ("## Closed Threads", "## Kapalı konular", "## Kapanan")]
        layouts.append("# Threads\n## Closed Threads\n### Eski iş\n- Bitti.\n## Active Threads\n### Açık\n")
        # #1412: a BOM right before the active heading must not hide that heading.
        layouts.append("\ufeff## Active Threads\n### Açık\n- a\n\n## Closed Threads\n### Eski iş\n- b\n")
        for initial in layouts:
            for dry_run in (True, False):
                with self.subTest(initial=initial, dry_run=dry_run):
                    step = self._hidden_thread_step(initial, "Eski iş", dry_run)
                    self.assertEqual(step["status"], "needs_attention")
                    self.assertIn("Eski iş", step["message"])

    def test_batch_with_hidden_heading_writes_no_threads_step(self):
        threads = self.comp / "Threads.md"
        initial = ("# Threads\n\n## Active Threads\n### Açık konu\n- açık adım\n\n"
                   "## Closed Threads\n### Eski iş\n- Bitti.\n").encode("utf-8")
        threads.write_bytes(initial)
        result = run_checkpoint(self.sync, self.vault, self.state, {"threads": [
            {"heading": "Açık konu", "next_step": "Aktif konuya adım"},
            {"heading": "Eski iş", "next_step": "Kapalı konuya adım"},
        ]}, session="thread-batch")
        self.assertEqual(threads.read_bytes(), initial)
        self.assertEqual(result["steps"]["threads"]["status"], "needs_attention")
        self.assertIn("no Threads step of this request was written", result["steps"]["threads"]["message"])

    def test_active_heading_below_frontmatter_is_written(self):
        # The section bounds are body offsets; a long frontmatter must not shift the heading
        # past the closed boundary.
        frontmatter = ("---\ntitle: Konular\ndescription: " + "Açık işler, kapanmış işler ve sıradaki adımlar; " * 6
                       + "\n---\n")
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                initial = (frontmatter + "# Threads\n\n## Active Threads\n### Açık konu\n- açık adım\n\n"
                           "## Closed Threads\n### Eski iş\n- Bitti.\n").replace("\n", newline)
                threads = self.comp / "Threads.md"
                threads.write_bytes(initial.encode("utf-8"))
                result = run_checkpoint(self.sync, self.vault, self.state, {"threads": [
                    {"heading": "Açık konu", "next_step": "Önbellek şemasını güncelle"},
                ]}, session="thread-frontmatter-" + str(len(newline)))
                self.assertEqual(result["steps"]["threads"], "written")
                written = threads.read_bytes().decode("utf-8")
                self.assertIn(f"- açık adım{newline}- Önbellek şemasını güncelle{newline}", written)
                self.assertIn("- Önbellek şemasını güncelle", excerpt("Threads.md", written))

    def test_next_step_without_active_heading_still_written(self):
        # Without an active heading the opening shows the whole file, closed part included.
        initial = "# Threads\n\n### Açık konu\n- açık adım\n\n## Closed Threads\n### Eski iş\n- Bitti.\n"
        written = self._checkpoint_thread_section(initial, "Eski iş", "yeni adım")
        self.assertIn("- yeni adım", excerpt("Threads.md", written))

    def test_new_thread_precedes_kapanan_heading(self):
        initial = STARTERS["Threads.md"].replace("## Closed Threads", "## Kapanan konular")
        lines = self._checkpoint_thread_section(initial).splitlines()
        self.assertLess(lines.index("### Deneme konusu"), lines.index("## Kapanan konular"))

    def test_new_thread_precedes_kapali_heading(self):
        initial = STARTERS["Threads.md"].replace("## Closed Threads", "## Kapalı konular")
        lines = self._checkpoint_thread_section(initial).splitlines()
        self.assertLess(lines.index("### Deneme konusu"), lines.index("## Kapalı konular"))

    def test_new_thread_precedes_closed_section_with_crlf(self):
        initial = STARTERS["Threads.md"].replace("\n", "\r\n")
        written = self._checkpoint_thread_section(initial)
        self.assertIn("\r\n\r\n### Deneme konusu\r\n- Sonraki adımı bitir\r\n\r\n## Closed Threads\r\n",
                      written)
        self.assertNotIn("\n", written.replace("\r\n", ""))

    def test_new_thread_with_archive_above_active_section(self):
        initial = "# Threads\n## Closed Threads\nEski adım\n## Active Threads\n"
        written = self._checkpoint_thread_section(initial)
        self.assertIn("- Sonraki adımı bitir", excerpt("Threads.md", written))
        self.assertLess(written.index("## Active Threads"), written.index("### Deneme konusu"))
        # The starter sentence is the whole active section here too, so it goes.
        written = self._checkpoint_thread_section(initial + "Henüz açık bir konu kaydedilmedi.\n")
        self.assertTrue(written.endswith("## Active Threads\n\n### Deneme konusu\n- Sonraki adımı bitir\n"))
        self.assertIn("## Closed Threads\nEski adım\n", written)

    def test_new_thread_preserves_fenced_example(self):
        # A fenced example is the user's text: its starter sentence stays and its heading is
        # no section boundary, for the writer and for the opening alike.
        example = "```text\nHenüz açık bir konu kaydedilmedi.\n## Closed Threads\n```\n"
        initial = "# Threads\n## Active Threads\n" + example + "\n## Closed Threads\nEski adım\n"
        written = self._checkpoint_thread_section(initial)
        self.assertIn(example, written)
        self.assertLess(written.index(example) + len(example), written.index("### Deneme konusu"))
        self.assertLess(written.index("### Deneme konusu"), written.index("\n## Closed Threads\nEski adım"))
        opening = excerpt("Threads.md", written)
        self.assertIn("- Sonraki adımı bitir", opening)
        self.assertNotIn("Eski adım", opening)

    def test_checkpoint_and_excerpt_agree_on_first_closed_heading(self):
        for candidate in ("## Closed Threads", "## cLoSeD-history", "## KAPANAN", "## KAPALI",
                          "### Closed Threads", " ## Closed Threads", "##  Closed Threads",
                          "## Reopened", "## Geçmiş"):
            with self.subTest(candidate=candidate):
                preamble = "---\n## Closed is a frontmatter comment\n---\n"
                initial = (preamble + "# Threads\n\n## Active Threads\nAçık işler\n\n"
                           f"{candidate}\nBölüm içeriği\n\n## Closed\nArşiv içeriği\n")
                expected_boundary = candidate if candidate not in excerpt("Threads.md", initial) else "## Closed"
                written = self._checkpoint_thread_section(initial)
                self.assertTrue(written.startswith(preamble))
                lines = written.splitlines()
                boundary_index = lines.index("### Deneme konusu") + 3
                self.assertEqual(lines[boundary_index:boundary_index + 1], [expected_boundary])

    def test_first_thread_removes_only_the_active_starter_placeholder(self):
        active, closed, tail = STARTERS["Threads.md"].partition("## Closed Threads")
        placeholder = active.rstrip().splitlines()[-1]
        initial = active.replace(placeholder, "  " + placeholder + "  ") + closed + tail + placeholder + "\n"
        written = self._checkpoint_thread_section(initial)
        self.assertEqual(written.split("\n", 2)[2],
                         "\n## Active Threads\n\n### Deneme konusu\n- Sonraki adımı bitir\n\n" +
                         closed + tail + placeholder + "\n")

    def test_first_thread_preserves_user_sentence(self):
        active, closed, tail = STARTERS["Threads.md"].partition("## Closed Threads")
        placeholder = active.rstrip().splitlines()[-1]
        sentence = "  " + placeholder + " Bu haftaki not.  "
        initial = active.replace(placeholder, sentence) + "\n \t\n" + closed + tail
        written = self._checkpoint_thread_section(initial)
        self.assertEqual(written.split("\n", 2)[2],
                         "\n## Active Threads\n" + sentence +
                         "\n\n### Deneme konusu\n- Sonraki adımı bitir\n\n" + closed + tail)

    def test_threads_can_create_missing_note(self):
        (self.comp / "Threads.md").unlink()
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "threads": [{"heading": "Müşteri Arşivi", "next_step": "İlk iş"}],
        }, session="threads")
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertIn("### Müşteri Arşivi\n- İlk iş\n",
                      (self.comp / "Threads.md").read_text(encoding="utf-8"))

    def test_checkpoint_preserves_fenced_heading_examples(self):
        card = self.comp / "Last-Session.md"
        threads = self.comp / "Threads.md"
        example = "```md\n## Örnek kart\n### Aktif İşler\n- örnek\n```\n"
        card.write_text("# Son oturum\n\n" + example, encoding="utf-8", newline="\n")
        threads.write_text("# Threads\n\n" + example + "\n### Aktif İşler\n- gerçek\n",
                           encoding="utf-8", newline="\n")
        result = run_checkpoint(self.sync, self.vault, self.state, {
            "card": {"body": "Güncel kart."},
            "threads": [{"heading": "Aktif İşler", "next_step": "Güncel iş."}],
        }, session="example-session")
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(example, card.read_text(encoding="utf-8"))
        self.assertIn(example + "\n### Aktif İşler\n- gerçek\n- Güncel iş.\n",
                      threads.read_text(encoding="utf-8"))

    def test_a_status_that_comes_back_in_the_same_session_is_written_again(self):
        threads = self.comp / "Threads.md"
        initial = "# Threads\n\n### Bağlantı\n**Durum:** bekliyor\n\n### Fatura\n**Durum:** bitti\n"
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                threads.write_bytes(initial.replace("\n", newline).encode("utf-8"))
                for old, new in (("bekliyor", "sürüyor"), ("sürüyor", "bekliyor"), ("bekliyor", "sürüyor")):
                    request = {"threads": [{"old": "### Bağlantı\n**Durum:** " + old,
                                            "new": "### Bağlantı\n**Durum:** " + new}]}
                    result = run_checkpoint(self.sync, self.vault, self.state, request, session="status")
                    self.assertEqual(result["steps"]["threads"], "written")
                    written = threads.read_bytes().decode("utf-8")
                    self.assertIn("**Durum:** " + new, written)
                    self.assertNotIn("**Durum:** " + old, written)
                    retry = run_checkpoint(self.sync, self.vault, self.state, request, session="status")
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertNotIn("threads_not_written", retry)
                    self.assertEqual(threads.read_bytes().decode("utf-8"), written)
                # The third edit reuses the mark of the first one.
                self.assertEqual(written.count("<!-- beyin-checkpoint-thread:"), 2)

    def test_a_retried_edit_that_kept_its_old_text_is_not_applied_twice(self):
        threads = self.comp / "Threads.md"
        batch = {"threads": [{"old": "- eski görev", "new": "- eski görev\n- ek görev"},
                             {"heading": "Aktif İşler", "next_step": "ara adım"},
                             {"old": "- ara adım", "new": "- son adım"}]}
        first = run_checkpoint(self.sync, self.vault, self.state, batch, session="append")
        self.assertEqual(first["steps"]["threads"], "written")
        written = threads.read_bytes()
        retry = run_checkpoint(self.sync, self.vault, self.state, batch, session="append")
        self.assertEqual(retry["steps"]["threads"], "unchanged")
        self.assertNotIn("threads_not_written", retry)  # this request itself reworded the step
        self.assertEqual(threads.read_bytes(), written)

    def test_a_retried_insert_is_not_added_again_when_its_place_changed(self):
        # The documented retry after a partial result: the same request again. An insert keeps its old text, so
        # that text says nothing about whether the edit is still there.
        threads = self.comp / "Threads.md"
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
                    session = f"insert-{number}"
                    threads.write_bytes(initial.replace("\n", newline).encode("utf-8"))
                    first = run_checkpoint(self.sync, self.vault, self.state, {"threads": edits}, session=session)
                    self.assertEqual(first["steps"]["threads"], "written")
                    if since:
                        threads.write_bytes(threads.read_bytes().replace(
                            *(part.replace("\n", newline).encode("utf-8") for part in since), 1))
                    before = threads.read_bytes()
                    for _ in range(2):
                        retry = run_checkpoint(self.sync, self.vault, self.state, {"threads": edits}, session=session)
                        self.assertEqual(retry["steps"]["threads"], "unchanged")
                        self.assertEqual(threads.read_bytes(), before)
                        named = retry.get("threads_not_written", [])
                        self.assertEqual([missing in text for text in named], [True] if missing else [])

    def test_a_retry_never_edits_another_topic_and_names_what_is_missing(self):
        threads = self.comp / "Threads.md"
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
                    threads.write_bytes(("# Threads\n\n" + start).replace("\n", newline).encode("utf-8"))
                    run = lambda: run_checkpoint(self.sync, self.vault, self.state, {"threads": edits}, session=f"place-{number}")
                    self.assertEqual(run()["steps"]["threads"], "written")
                    if since is not None:
                        marks = re.findall(r"<!-- beyin-checkpoint-thread:.*?-->", threads.read_text(encoding="utf-8"))
                        threads.write_bytes(("# Threads\n" + "\n".join(marks) + "\n\n" + since).replace("\n", newline).encode("utf-8"))
                    before = threads.read_bytes()
                    retry = run()
                    self.assertEqual(threads.read_bytes(), before)
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertEqual(len(retry.get("threads_not_written", [])), missing)

    def test_a_removed_step_that_is_asked_for_again_is_named(self):
        threads = self.comp / "Threads.md"
        request = {"threads": [{"heading": "Aktif İşler", "next_step": "Raporu gönder"}]}
        for session in ("weekly", None):
            with self.subTest(session=session):
                threads.write_text("# Threads\n\n### Aktif İşler\n- eski görev\n", encoding="utf-8", newline="\n")
                first = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
                self.assertEqual(first["steps"]["threads"], "written")
                self.assertNotIn("threads_not_written", first)
                retry = run_checkpoint(self.sync, self.vault, self.state, request, session=session)
                self.assertNotIn("threads_not_written", retry)
                threads.write_text(threads.read_text(encoding="utf-8").replace("- Raporu gönder\n", ""),
                                   encoding="utf-8", newline="\n")
                removed = threads.read_bytes()
                for dry_run in (True, False):
                    again = run_checkpoint(self.sync, self.vault, self.state, request, session=session, dry_run=dry_run)
                    self.assertEqual(again["threads_not_written"], ["Raporu gönder"])
                    self.assertEqual(again["steps"]["threads"], "planned" if dry_run else "unchanged")
                    self.assertEqual(threads.read_bytes(), removed)
        script = Path(__file__).resolve().parents[1] / "scripts" / "beyin_entry.py"
        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(script))
        self.assertIn("yeniden yazılmadı: Raporu gönder.", entry["human_result"](again, "checkpoint"))

    def test_replay_marks_stay_out_of_the_opening_without_an_active_heading(self):
        import beyin_v3_companion
        threads = self.comp / "Threads.md"
        topic = "### Vergi\n**Durum:** Belgeler hazır.\n"
        for number, (head, newline) in enumerate((head, newline) for newline in ("\n", "\r\n") for head in (
                "# Konular\n\n## Devam eden konular\n\n", "# Konular\n\n", "")):
            with self.subTest(head=head, newline=newline):
                threads.write_bytes((head + topic).replace("\n", newline).encode("utf-8"))
                requests = [{"threads": [{"heading": "Vergi", "next_step": f"Adım {step}"}]} for step in range(3)]
                for request in requests:
                    result = run_checkpoint(self.sync, self.vault, self.state, request, session=f"mark-{number}")
                    self.assertEqual(result["steps"]["threads"], "written")
                written = threads.read_bytes().decode("utf-8")
                self.assertEqual(written.count("<!-- beyin-checkpoint-thread:"), 3)
                visible = (head + topic + "- Adım 0\n- Adım 1\n- Adım 2\n").replace("\n", newline)
                self.assertEqual(excerpt("Threads.md", written), visible)
                opening = beyin_v3_companion.context(self.sync.store, 12000, f"mark-{number}", "claude")
                self.assertIn("- Adım 2", opening)
                self.assertNotIn("beyin-checkpoint-thread", opening)
                # The file keeps its marks: a retry is still recognized.
                retry = run_checkpoint(self.sync, self.vault, self.state, requests[0], session=f"mark-{number}")
                self.assertEqual(retry["steps"]["threads"], "unchanged")
                self.assertEqual(threads.read_bytes().decode("utf-8"), written)

    def test_threads_retry_keeps_replacement_key_after_closed_threads_are_compacted(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Threads.md": 0}', encoding="utf-8")
        threads = self.comp / "Threads.md"
        threads.write_text("# Threads\n\n## Active Threads\n### Açık iş\n- önceki adım\n"
                           "\n## Closed Threads\n" + "- eski not\n" * 1000,
                           encoding="utf-8", newline="\n")
        request = {"threads": [{"old": "- önceki adım", "new": "- güncel adım"}]}
        first = run_checkpoint(self.sync, self.vault, self.state, request, session="archive")
        self.assertEqual(first["steps"]["threads"], "written")
        limits.unlink()
        retry = run_checkpoint(self.sync, self.vault, self.state, request, session="archive")
        self.assertEqual(retry["steps"]["compact"], "compacted")
        self.assertEqual(retry["steps"]["threads"], "unchanged")

    def test_trace_retry_across_month_boundary(self):
        beyin_v3_chat_trace.configure(self.state, True)
        request = {"chat_trace": "Sohbet özeti"}
        for day in (datetime(2026, 10, 31, 12), datetime(2026, 11, 1, 12)):
            with patch("beyin_v3_chat_trace.datetime") as clock:
                clock.now.return_value = day
                result = run_checkpoint(self.sync, self.vault, self.state, request,
                                        session="123456789012345678901234")
            self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"]["chat_trace"], "unchanged")
        traces = sorted((self.vault / "knowledge" / "conversations").glob("*.md"))
        self.assertEqual([path.name for path in traces], ["2026-10.md"])
        self.assertEqual(traces[0].read_text(encoding="utf-8").count("Sohbet özeti"), 1)

    def test_a_password_already_in_the_file_is_not_blamed_on_a_clean_card(self):
        from beyin_v3_preferences import save
        save(self.vault, {"secret_filter": True})
        path = self.comp / "Last-Session.md"
        card = lambda body: {"card": {"label": "Teklif", "body": body}}
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, card("Bir."), session="s")["steps"]["card"], "written")
        clean = path.read_text(encoding="utf-8")
        path.write_text(clean.replace("Bir.", "Bir.\n**Şifre:** Qz7mKv2Lp9Wx"), encoding="utf-8")
        step = run_checkpoint(self.sync, self.vault, self.state, card("İki."), session="s")["steps"]["card"]
        self.assertEqual(step["status"], "needs_attention")
        self.assertIn("Last-Session.md already holds", step["message"])
        self.assertNotIn("Qz7m", step["message"])
        path.write_text(clean, encoding="utf-8")
        step = run_checkpoint(self.sync, self.vault, self.state, card("**Şifre:** Qz7mKv2Lp9Wx"), session="s")["steps"]["card"]
        self.assertNotIn("already holds", str(step))
        titled = {"card": {"title": "Sifre: Qz7mKv2Lp9Wx", "body": "b"}}
        step = run_checkpoint(self.sync, self.vault, self.state, titled, session="s")["steps"]["card"]
        self.assertNotIn("already holds", str(step))
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, card("İki."), session="s")["steps"]["card"], "written")

    def test_learning_rejects_private_and_sensitive_sources_before_sync(self):
        sources = {
            "Müşteri Kayıtları/not.md": "# Dizin adı korunmalı",
            "knowledge/özel not.md": "---\nvisibility: private\n---\n# Not korunmalı",
        }
        for source, body in sources.items():
            with self.subTest(source=source):
                path = self.vault / source
                path.parent.mkdir(exist_ok=True)
                path.write_text(body, encoding="utf-8", newline="\n")
                result = run_checkpoint(self.sync, self.vault, self.state, {
                    "learn": [{"candidate": "KORUNAN_İÇERİK", "source": source}],
                })
                self.assertEqual(result["steps"]["learn"]["status"], "error")
                self.assertNotIn(source, json.dumps(result, ensure_ascii=False))
                self.assertNotIn("KORUNAN_İÇERİK", json.dumps(result, ensure_ascii=False))
                self.assertFalse((self.state / "learning-state.jsonl").exists())

    def test_checkpoint_uses_the_same_live_gate_for_indirect_and_hidden_learning_sources(self):
        (self.vault / 'private-note.md').write_text('---\nvisibility: private\n---\n# Hidden', encoding='utf-8')
        receipt = self.sync.receipt('restricted', 'Synthetic', ['private-note.md'], 'claude')
        (self.vault / '.hidden').mkdir()
        (self.vault / '.hidden/topic.md').write_text('# Hidden', encoding='utf-8')
        (self.vault / 'private-note.txt').write_text('---\nvisibility: private\n---\n# Hidden', encoding='utf-8')
        for source in (receipt['source'], '.hidden/topic.md', 'private-note.txt'):
            with self.subTest(source=source):
                result = run_checkpoint(self.sync, self.vault, self.state, {
                    'learn': [{'candidate': 'SENTINEL', 'source': source}],
                }, harness='claude', session='check')
                self.assertEqual(result['steps']['learn']['status'], 'error')
                self.assertNotIn('SENTINEL', json.dumps(result))
                self.assertFalse((self.state / 'learning-state.jsonl').exists())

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
                result = run_checkpoint(self.sync, self.vault, self.state, {
                    'card': {'body': 'SÖZ ' + name}, 'receipt': {'event_id': 'yeni ' + name, 'summary': 'Bitti.',
                                                                 'refs': [cited.get(name, name)]}},
                    harness='claude', session='s')
                self.assertEqual(result['steps']['receipt'], 'succeeded')
                self.assertEqual(('SÖZ ' + name) in (self.comp / 'Last-Session.md').read_text(encoding='utf-8'), open_, result)

    def test_quickstart_checkpoint_example(self):
        quickstart = Path(__file__).resolve().parents[1] / "docs" / "v3" / "QUICKSTART.md"
        section = quickstart.read_text(encoding="utf-8").split("### Oturum kontrol noktası", 1)[1]
        payload = json.loads(section.split("```json\n", 1)[1].split("\n```", 1)[0])
        (self.vault / payload["receipt"]["refs"][0]).write_text("# Kaynak\n", encoding="utf-8")
        result = run_checkpoint(self.sync, self.vault, self.state, payload,
                                harness="claude", session="123456789012345678901234")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"]["receipt"], "succeeded")

    def test_checkpoint_receipt_does_not_immediately_distill_same_call_learn_candidates(self):
        session_id = "123456789012345678901234"
        prior = stage_candidate(self.state, session_id, "Önceki ders", source="knowledge/test.md")
        req = {
            "learn": [{"candidate": "Yeni oturum dersi", "source": "knowledge/test.md"}],
            "receipt": {
                "event_id": "cp-learn-001",
                "summary": "Toplantı notu doğrulandı.",
                "refs": ["knowledge/test.md"],
            },
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session=session_id)
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["learn"], {"status": "recorded", "count": 1})
        self.assertEqual(res["steps"]["receipt"], "succeeded")

        open_rows = list_candidates(self.state, status="candidate")
        self.assertEqual([r["candidate"] for r in open_rows], ["Yeni oturum dersi"])
        self.assertEqual(open_candidates_summary(self.state)[0], 1)

        all_by_id = {r["id"]: r for r in list_candidates(self.state, status=None)}
        self.assertEqual(all_by_id[prior["id"]]["status"], "distilled")

        # Retrying the same checkpoint stays idempotent and keeps the new candidate open.
        retry = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session=session_id)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        self.assertEqual(retry["steps"]["receipt"], "succeeded")
        self.assertEqual([r["candidate"] for r in list_candidates(self.state, status="candidate")],
                         ["Yeni oturum dersi"])

        # A later receipt referencing the same source resolves the candidate normally.
        later = self.sync.receipt(
            event_id="cp-learn-002",
            summary="Yeni oturum dersi nota damıtıldı.",
            refs=["knowledge/test.md"],
            harness="claude",
            session=session_id,
        )
        self.assertEqual(later.get("candidates_resolved"), 1)
        self.assertEqual(list_candidates(self.state, status="candidate"), [])

    def test_later_checkpoint_receipt_distills_learning_for_invalid_short_session(self):
        source = "knowledge/test.md"
        for raw in ("a:b", " ab "):
            with self.subTest(session=raw):
                candidate = f"Lesson for {raw!r}"
                learn = {"learn": [{"candidate": candidate, "source": source}]}
                result = run_checkpoint(self.sync, self.vault, self.state, learn, "hermes", raw)
                self.assertEqual(result["steps"]["learn"], {"status": "recorded", "count": 1})
                row = next(r for r in list_candidates(self.state, status="candidate")
                           if r["candidate"] == candidate)

                receipt = {"receipt": {"event_id": f"cp-learn-{raw!r}",
                                       "summary": "Lesson recorded in the note.", "refs": [source]}}
                result = run_checkpoint(self.sync, self.vault, self.state, receipt, "hermes", raw)
                self.assertEqual(result["steps"]["receipt"], "succeeded")
                updated = next(r for r in list_candidates(self.state, status=None) if r["id"] == row["id"])
                self.assertEqual(updated["status"], "distilled")

    def test_legacy_invalid_learning_key_matches_raw_lookup_and_checkpoint_receipt(self):
        from beyin_v3_learning import LEARNING_STATE_FILE, has_candidates

        raw, source, candidate = "a:b", "knowledge/test.md", "Legacy lesson"
        key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        identity = json.dumps(["checkpoint-learn", raw, candidate, source, "global"], ensure_ascii=False)
        row = {"id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
               "created_at": datetime.now(timezone.utc).isoformat(), "session": raw,
               "candidate": candidate, "source": source, "scope": "global", "status": "candidate"}
        ledger = self.state / LEARNING_STATE_FILE
        ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")

        learn = {"learn": [{"candidate": candidate, "source": source}]}
        retry = run_checkpoint(self.sync, self.vault, self.state, learn, "hermes", raw)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        self.assertEqual(list_candidates(self.state), [row])
        for lookup in (raw, key):
            with self.subTest(lookup=lookup):
                self.assertEqual(list_candidates(self.state, lookup, include_cli_fallback=False), [row])
                self.assertTrue(has_candidates(self.state, lookup))

        receipt = {"receipt": {"event_id": "cp-learn-legacy", "summary": "Legacy lesson distilled.",
                               "refs": [source]}}
        result = run_checkpoint(self.sync, self.vault, self.state, receipt, "hermes", raw)
        self.assertEqual(result["steps"]["receipt"], "succeeded")
        updated, = list_candidates(self.state, status=None)
        self.assertEqual((updated["id"], updated["session"], updated["status"]), (row["id"], raw, "distilled"))
        before_retry = ledger.read_bytes()
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, receipt, "hermes", raw)
                         ["steps"]["receipt"], "succeeded")
        self.assertEqual(ledger.read_bytes(), before_retry)

    def test_padded_learning_lookup_does_not_alias_valid_stripped_key(self):
        row = stage_candidate(self.state, "ab", "Valid-session lesson", source="knowledge/test.md")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])
        self.assertEqual(list_candidates(self.state, " ab ", include_cli_fallback=False), [])
        receipt = {"receipt": {"event_id": "cp-learn-padded", "summary": "Separate session.",
                               "refs": ["knowledge/test.md"]}}
        result = run_checkpoint(self.sync, self.vault, self.state, receipt, "hermes", " ab ")
        self.assertEqual(result["steps"]["receipt"], "succeeded")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])

    def test_long_raw_session_receipt_takes_the_card_and_hook_key(self):
        # Hermes Desktop passes `local-` + 64 hex (#1415): the card took the hook's key but the
        # receipt kept the raw value and was refused, leaving a card without its receipt.
        from beyin_v3_hook import _get_session_receipt
        raw = "local-" + "ab" * 32
        key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]  # the hook's `Receipt session=`
        req = {"card": {"label": "hermes", "body": "uzun kimlik"},
               "receipt": {"event_id": "ev-1415", "summary": "uzun kimlik", "refs": ["knowledge/test.md"]}}
        res = run_checkpoint(self.sync, self.vault, self.state, req, "hermes", raw)
        self.assertEqual((res["status"], res["steps"]["receipt"]), ("succeeded", "succeeded"), res)
        receipt = _get_session_receipt(self.state / "memory.sqlite3", "hermes", key, 0)
        self.assertIsNotNone(receipt)
        card = next(line for line in (self.comp / "Last-Session.md").read_text(encoding="utf-8").splitlines()
                    if " · hermes · " in line)
        self.assertIn(" · hermes · " + key[:8] + " <!-- beyin-checkpoint:", card)
        # An ID the receipt already accepts is stored as given, byte for byte as before.
        req["receipt"]["event_id"] = "ev-1415-accepted"
        accepted = "3f2a9c1e-8b7d-4e2f-9a1b-0c5d6e7f8a9b"
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, req, "hermes", accepted)["status"], "succeeded")
        with self.sync.store._connect() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id='ev-1415-accepted'").fetchone()
        self.assertEqual(json.loads(row[0])["session"], accepted)
        # A short ID is refused for its characters, not its length: it takes the key too.
        req["receipt"]["event_id"] = "ev-1415-short"
        self.assertEqual(run_checkpoint(self.sync, self.vault, self.state, req, "hermes", "kisa.kimlik")["status"], "succeeded")
        with self.sync.store._connect() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id='ev-1415-short'").fetchone()
        self.assertEqual(json.loads(row[0])["session"], hashlib.sha256(b"kisa.kimlik").hexdigest()[:24])

    def test_cli_checkpoint_and_human_result(self):
        req_file = Path(self.test_dir) / "checkpoint_req.json"
        req_file.write_text(json.dumps({"card": {"label": "cli", "body": "CLI testi."}}),
                            encoding="utf-8", newline="\n")

        script_path = Path(__file__).resolve().parent.parent / "scripts" / "beyin_v3.py"
        proc = subprocess.run(
            [sys.executable, str(script_path), "--vault", str(self.vault), "--state", str(self.state),
             "checkpoint", "--file", str(req_file), "--harness", "claude"],
            capture_output=True, text=True, encoding="utf-8",
            env=inherited_env(CLAUDE_CODE_SESSION_ID="checkpoint-test-session"), timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["session"], hashlib.sha256(b"checkpoint-test-session").hexdigest()[:24])

        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(script_path.with_name("beyin_entry.py")))
        human_text = entry["human_result"](data, "checkpoint")
        self.assertIn("Oturum kontrol noktası (succeeded):", human_text)

    def test_antigravity_checkpoint_with_chat_trace_succeeds(self):
        beyin_v3_chat_trace.configure(self.state, True)
        session_id = "abcdef1234567890abcdef12"
        req = {
            "card": {"label": "antigravity oturum", "body": "Antigravity ilerleme kaydedildi."},
            "receipt": {
                "event_id": "ev-ag-001",
                "summary": "antigravity checkpoint testi",
                "refs": ["knowledge/test.md"],
            },
            "chat_trace": "Antigravity sohbet izi özeti.",
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="antigravity", session=session_id)
        self.assertEqual(res["status"], "succeeded", res)
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["receipt"], "succeeded")
        self.assertEqual(res["steps"]["chat_trace"], "written")

        # Replay via CLI --harness antigravity succeeds cleanly and is idempotent.
        req_file = Path(self.test_dir) / "checkpoint_ag_req.json"
        req_file.write_text(json.dumps(req), encoding="utf-8", newline="\n")
        script_path = Path(__file__).resolve().parent.parent / "scripts" / "beyin_v3.py"
        proc = subprocess.run(
            [sys.executable, str(script_path), "--vault", str(self.vault), "--state", str(self.state),
             "checkpoint", "--file", str(req_file), "--harness", "antigravity", "--session", session_id],
            capture_output=True, text=True, encoding="utf-8",
            env=inherited_env(), timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "succeeded", data)
        self.assertEqual(data["steps"]["chat_trace"], "unchanged")

    def test_dry_run_leaves_entire_tree_unchanged(self):
        root = Path(self.test_dir)
        source = Path(__file__).resolve().parents[1]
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
                        after = snapshot()
                        changed = {str(path) for path in before.keys() | after.keys()
                                   if before.get(path) != after.get(path)}
                        self.assertEqual(changed, set())
                        self.assertEqual(after, before)

    def test_post_write_compaction_when_new_card_pushes_over_limit(self):
        # Issue #952: file starts below 3,000 chars (~2,312 chars), new ~1,500-char card pushes it
        # past 3,000; checkpoint must compact older cards after writing rather than reporting
        # skipped_within_limit while leaving Last-Session.md over limit.
        card = self.comp / "Last-Session.md"
        older_a = "## 2026-11-01 10:00 · eski a · aaaaaaaa\nESKI_KART_A " + ("detay satırı. " * 78) + "\n"
        older_b = "## 2026-11-02 10:00 · eski b · bbbbbbbb\nESKI_KART_B " + ("not satırı. " * 90) + "\n"
        initial = "# Last-Session\n\n" + older_b + "\n" + older_a
        self.assertGreater(len(initial), 2200)
        self.assertLess(len(initial), 2500)
        card.write_text(initial, encoding="utf-8", newline="\n")
        before = card.read_bytes()

        new_body = "YENI_KART_952 " + ("güncel çalışma özeti. " * 68)
        self.assertGreater(len(new_body), 1400)
        req = {"card": {"label": "güncel", "body": new_body}, "now": "2026-11-21T10:00:00"}

        preview = run_checkpoint(None, self.vault, self.state, req, session="post-write-952", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "planned")
        self.assertEqual(card.read_bytes(), before)
        self.assertFalse((self.comp / "Arşiv").exists())

        res = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session="post-write-952")
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "compacted")

        live = card.read_text(encoding="utf-8")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("YENI_KART_952", live)
        self.assertNotIn("ESKI_KART_A", live)
        archive = (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("ESKI_KART_A", archive)

        with self.sync.store._connect() as db:
            payload, = db.execute(
                "SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                (card.relative_to(self.vault).as_posix(),),
            ).fetchone()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(card.read_bytes()).hexdigest())

        compacted_bytes = card.read_bytes()
        retry = run_checkpoint(self.sync, self.vault, self.state, req, harness="claude", session="post-write-952")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        self.assertEqual(retry["steps"]["compact"], "skipped_within_limit")
        self.assertEqual(card.read_bytes(), compacted_bytes)

    def test_post_write_compaction_reports_needs_rewrite_when_single_card_exceeds_limit(self):
        card = self.comp / "Last-Session.md"
        card.write_text("# Last-Session\n", encoding="utf-8", newline="\n")
        before = card.read_bytes()

        req = {
            "card": {"label": "tek büyük kart", "body": "TEK_BUYUK_KART " + ("uzun içerik satırı. " * 165)},
            "now": "2026-11-21T10:00:00",
        }
        preview = run_checkpoint(None, self.vault, self.state, req, session="oversized-single", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        self.assertEqual(preview["status"], "partial")
        self.assertEqual(card.read_bytes(), before)
        self.assertFalse((self.comp / "Arşiv").exists())

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="oversized-single")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "needs_rewrite")
        self.assertEqual(res["status"], "partial")
        self.assertIn("TEK_BUYUK_KART", card.read_text(encoding="utf-8"))
        archive = (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("TEK_BUYUK_KART", archive)

    def test_post_write_compaction_defers_when_parallel_sessions_protect_all_cards(self):
        from beyin_v3_compact import compact as companion_compact
        from beyin_v3_parallel import receipt_session, touch

        card = self.comp / "Last-Session.md"
        peer_session = "parallel-peer-session"
        peer_short = receipt_session(peer_session)[:8]
        now_dt = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc)
        touch(self.state, "claude", peer_session, now=now_dt.timestamp(), vault=self.vault)

        peer_card = (
            f"# Last-Session\n\n## 2026-11-21 09:50 · paralel · {peer_short}\n"
            "PARALEL_KART " + ("aktif oturum ayrıntısı. " * 85) + "\n"
        )
        self.assertLess(len(peer_card), 3000)
        card.write_text(peer_card, encoding="utf-8", newline="\n")

        req = {
            "card": {"label": "ikinci oturum", "body": "BENIM_KARTIM " + ("yeni oturum ayrıntısı. " * 60)},
            "now": now_dt.isoformat(),
        }
        preview = run_checkpoint(None, self.vault, self.state, req, session="second-parallel-session", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "deferred_active_sessions")
        self.assertEqual(preview["status"], "succeeded")

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="second-parallel-session")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "deferred_active_sessions")
        self.assertEqual(res["status"], "succeeded")
        live = card.read_text(encoding="utf-8")
        self.assertIn("PARALEL_KART", live)
        self.assertIn("BENIM_KARTIM", live)
        self.assertFalse((self.comp / "Arşiv" / "Last-Session-2026-11.md").exists())

        dry = companion_compact(self.vault, self.state, dry_run=True, now=now_dt)
        self.assertEqual(dry["status"], "dry_run")
        # Without touching second-parallel-session in active sessions, only peer_session is active.
        touch(self.state, "claude", "second-parallel-session", now=now_dt.timestamp(), vault=self.vault)
        dry = companion_compact(self.vault, self.state, dry_run=True, now=now_dt)
        entry = dry["files"]["Last-Session.md"]
        self.assertEqual(entry["status"], "deferred_active_sessions")
        self.assertEqual(entry["protected_cards"], 2)
        self.assertEqual(
            entry["reason"],
            "Taşınabilir içerik yok; kartlar süren oturumlara ait ya da son iki saatte yazılmış, sonra arşivlenecek.",
        )

        # When a third active session joins and Last-Session already has a pointer-only history section,
        # all 3 cards remain protected and compaction still defers cleanly.
        third_session = "third-parallel-session"
        touch(self.state, "claude", third_session, now=now_dt.timestamp(), vault=self.vault)
        req3 = {
            "card": {"label": "ucuncu oturum", "body": "UCUNCU_KART " + ("ek oturum ayrıntısı. " * 30)},
            "now": now_dt.isoformat(),
        }
        card.write_text(
            live.rstrip() + "\n\n## Önceki oturumlar\n\nArşivlenen metin: `Companion/Arşiv/Last-Session-2026-11.md`\n",
            encoding="utf-8",
            newline="\n",
        )
        res3 = run_checkpoint(self.sync, self.vault, self.state, req3, session=third_session)
        self.assertEqual(res3["steps"]["compact"], "deferred_active_sessions")
        self.assertEqual(res3["status"], "succeeded")
        live_comp = companion_compact(self.vault, self.state, dry_run=False, now=now_dt)
        self.assertEqual(live_comp["status"], "deferred_active_sessions")
        self.assertEqual(live_comp["files"]["Last-Session.md"]["protected_cards"], 3)

        # One old card can move. The rest are still active, not a rewrite request.
        active = card.read_text(encoding="utf-8")
        mixed = active.replace("## Önceki oturumlar", "## 2026-10-01 · old\nOLD_CARD\n\n## Önceki oturumlar")
        card.write_text(mixed, encoding="utf-8", newline="\n")
        for dry_run in (True, False):
            compacted = companion_compact(self.vault, self.state, dry_run=dry_run, now=now_dt)
            entry = compacted["files"]["Last-Session.md"]
            self.assertEqual(entry["status"], "planned" if dry_run else "compacted")
            self.assertEqual(entry["protected_cards"], 3)
            self.assertFalse(entry["within_limit_after"])
            self.assertNotIn("backup", entry)
        self.assertNotIn("OLD_CARD", card.read_text(encoding="utf-8"))
        saved = (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("OLD_CARD", saved)
        self.assertNotIn("BENIM_KARTIM", saved)

        # Non-card notes alone can fill the entire budget.
        card.write_text("# Last-Session\n" + "X" * 3100 + "\n" + active, encoding="utf-8", newline="\n")
        static = companion_compact(self.vault, self.state, dry_run=True, now=now_dt)
        self.assertEqual(static["files"]["Last-Session.md"]["status"], "needs_rewrite")

    def test_active_cards_after_bom_defer_without_a_backup(self):
        from beyin_v3_compact import compact as companion_compact
        from beyin_v3_parallel import receipt_session, touch

        card = self.comp / "Last-Session.md"
        now = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc)
        parts = []
        for session in ("first", "second"):
            touch(self.state, "claude", session, now=now.timestamp(), vault=self.vault)
            parts.append(f"## 2026-11-21 09:50 · active · {receipt_session(session)[:8]}\n"
                         "### 2026-11-20 09:00 · quoted heading\n" + "detail " * 250)
        original = ("\ufeff" + "\n\n".join(parts) + "\n").encode("utf-8")
        card.write_bytes(original)
        for dry in (True, False):
            result = companion_compact(self.vault, self.state, dry_run=dry, now=now)
            entry = result["files"]["Last-Session.md"]
            self.assertEqual(entry["status"], "deferred_active_sessions")
            self.assertEqual(entry["protected_cards"], 2)
            self.assertNotIn("backup", entry)
            self.assertEqual(card.read_bytes(), original)
            self.assertFalse((self.comp / "Arşiv").exists())

    def test_post_write_compaction_never_archives_freshly_written_card_with_older_timestamp(self):
        card = self.comp / "Last-Session.md"
        future_card = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + ("ileri saat notu. " * 75) + "\n"
        old_card = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + ("eski kayıt. " * 120) + "\n"
        initial = "# Last-Session\n\n" + future_card + "\n" + old_card
        self.assertLess(len(initial), 3000)
        card.write_text(initial, encoding="utf-8", newline="\n")

        req = {
            "card": {"label": "taze kart", "body": "TAZE_KART " + ("yeni içerik. " * 70)},
            "now": "2026-11-21T10:00:00",
        }
        res = run_checkpoint(self.sync, self.vault, self.state, req, session="fresh-older-clock")
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "compacted")
        live = card.read_text(encoding="utf-8")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("TAZE_KART", live)
        self.assertIn("ILERI_KART", live)
        self.assertNotIn("ESKI_KART", live)

        # When only the ahead-clock card and the freshly written card exist and together exceed
        # the limit, compaction must protect both rather than archiving the card just written.
        card.write_text("# Last-Session\n\n" + future_card, encoding="utf-8", newline="\n")
        req2 = {
            "card": {"label": "korunan taze kart", "body": "KORUNAN_TAZE_KART " + ("yeni detay. " * 165)},
            "now": "2026-11-21T10:05:00",
        }
        res2 = run_checkpoint(self.sync, self.vault, self.state, req2, session="fresh-protected-only")
        self.assertEqual(res2["steps"]["card"], "written")
        self.assertEqual(res2["steps"]["compact"], "needs_rewrite")
        self.assertEqual(res2["status"], "partial")
        live2 = card.read_text(encoding="utf-8")
        self.assertIn("KORUNAN_TAZE_KART", live2)
        self.assertIn("ILERI_KART", live2)

    def test_post_write_stays_skipped_within_limit_when_file_remains_under_limit(self):
        req = {
            "card": {"label": "kısa", "body": "Kısa oturum özeti."},
            "threads": [{"heading": "Aktif İşler", "next_step": "kısa adım"}],
            "now": "2026-11-21T10:00:00",
        }
        preview = run_checkpoint(None, self.vault, self.state, req, session="within-limit", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "skipped_within_limit")
        self.assertEqual(preview["status"], "succeeded")

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="within-limit")
        self.assertEqual(res["steps"]["compact"], "skipped_within_limit")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["threads"], "written")
        self.assertEqual(res["status"], "succeeded")
        self.assertFalse((self.comp / "Arşiv").exists())

    def test_post_write_compaction_when_threads_update_pushes_over_limit(self):
        from beyin_v3_companion import companion_chars

        threads = self.comp / "Threads.md"
        active_block = "# Threads\n\n## Active Threads\n### Aktif İşler\n" + ("- aktif ayrıntı satırı burada yer alır.\n" * 115)
        closed_block = "\n## Closed Threads\n" + ("- kapanan eski iş kaydı ayrıntısı.\n" * 80)
        initial = active_block + closed_block
        self.assertGreater(len(initial), 7000)
        self.assertLess(len(initial), 7800)
        threads.write_text(initial, encoding="utf-8", newline="\n")
        before = threads.read_bytes()

        new_step = "YENI_THREAD_ADIMI " + ("uzun yeni görev açıklaması " * 40).strip()
        req = {"threads": [{"heading": "Aktif İşler", "next_step": new_step}], "now": "2026-11-21T10:00:00"}

        preview = run_checkpoint(None, self.vault, self.state, req, session="threads-952", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "planned")
        self.assertEqual(threads.read_bytes(), before)
        self.assertFalse((self.comp / "Arşiv").exists())

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="threads-952")
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["threads"], "written")
        self.assertEqual(res["steps"]["compact"], "compacted")
        live = threads.read_text(encoding="utf-8")
        self.assertLessEqual(companion_chars("Threads.md", live), 8000)
        self.assertIn("YENI_THREAD_ADIMI", live)
        self.assertNotIn("kapanan eski iş kaydı", live)
        archive = (self.comp / "Arşiv" / "Threads-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("kapanan eski iş kaydı", archive)

        # If Threads.md has no movable history/dated entries and the update pushes over limit,
        # checkpoint must honestly report needs_rewrite instead of skipped_within_limit.
        threads.write_text(
            "# Threads\n\n## Active Threads\n### Aktif İşler\n" + ("- aktif sabit madde satırı burada.\n" * 215),
            encoding="utf-8", newline="\n",
        )
        self.assertLess(companion_chars("Threads.md", threads.read_text(encoding="utf-8")), 8000)
        req_over = {
            "threads": [{"heading": "Aktif İşler", "next_step": "TASAN_ADIM " + ("uzun ekleme " * 80).strip()}],
            "now": "2026-11-21T10:05:00",
        }
        res_over = run_checkpoint(self.sync, self.vault, self.state, req_over, session="threads-952-over")
        self.assertEqual(res_over["steps"]["threads"], "written")
        self.assertEqual(res_over["steps"]["compact"], "needs_rewrite")
        self.assertEqual(res_over["status"], "partial")

    def test_already_oversized_single_old_card_compacts_cleanly_after_new_card(self):
        card = self.comp / "Last-Session.md"
        card.write_text(
            "# Last-Session\n\n## 2026-11-01 10:00 · eski büyük · 11111111\n"
            "ESKI_BUYUK_KART " + ("eski ayrıntı satırı. " * 165) + "\n",
            encoding="utf-8", newline="\n",
        )
        self.assertGreater(len(card.read_text(encoding="utf-8")), 3000)
        req = {"card": {"label": "yeni kısa", "body": "YENI_KISA_KART özeti."}, "now": "2026-11-21T10:00:00"}

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="replace-oversized-old")
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "compacted")
        live = card.read_text(encoding="utf-8")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("YENI_KISA_KART", live)
        self.assertNotIn("ESKI_BUYUK_KART", live)
        archive = (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("ESKI_BUYUK_KART", archive)
        self.assertNotIn("needs_rewrite", archive)

    def test_post_write_partial_compaction_still_over_limit_reports_needs_rewrite(self):
        from beyin_v3_compact import compact as companion_compact

        with self.assertRaises(ValueError):
            companion_compact(self.vault, self.state, dry_run=False, overrides={"Last-Session.md": "x"})

        card = self.comp / "Last-Session.md"
        card.write_text(
            "# Last-Session\n\n## 2026-11-01 10:00 · eski · 11111111\nESKI_KART_MOVE " + ("eski not. " * 100) + "\n",
            encoding="utf-8", newline="\n",
        )
        self.assertLess(len(card.read_text(encoding="utf-8")), 3000)
        before = card.read_bytes()

        req = {
            "card": {"label": "dev kart", "body": "DEV_KART " + ("çok uzun kart içeriği. " * 145)},
            "now": "2026-11-21T10:00:00",
        }
        preview = run_checkpoint(None, self.vault, self.state, req, session="still-over-after-compact", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        self.assertEqual(preview["status"], "partial")
        self.assertEqual(card.read_bytes(), before)

        res = run_checkpoint(self.sync, self.vault, self.state, req, session="still-over-after-compact")
        self.assertEqual(res["steps"]["card"], "written")
        self.assertEqual(res["steps"]["compact"], "needs_rewrite")
        self.assertEqual(res["status"], "partial")
        live = card.read_text(encoding="utf-8")
        self.assertIn("DEV_KART", live)
        self.assertNotIn("ESKI_KART_MOVE", live)
        archive = (self.comp / "Arşiv" / "Last-Session-2026-11.md").read_text(encoding="utf-8")
        self.assertIn("ESKI_KART_MOVE", archive)
        self.assertIn("DEV_KART", archive)

    def test_dry_run_recognizes_already_archived_card_replay(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
        old = {"card": {"body": "Eski arşivlik kart.\n" * 190}, "now": "2026-11-18T12:00:00"}
        run_checkpoint(self.sync, self.vault, self.state, old, session="archived-replay")
        run_checkpoint(self.sync, self.vault, self.state,
                       {"card": {"body": "Güncel kısa kart."}, "now": "2026-11-19T12:00:00"}, session="newer-short")
        limits.unlink()

        # First live retry compacts the old oversized card into Arşiv.
        first = run_checkpoint(self.sync, self.vault, self.state, dict(old, now="2026-11-21T12:00:00"),
                               session="archived-replay")
        self.assertEqual(first["steps"]["compact"], "compacted")
        self.assertEqual(first["steps"]["card"], "unchanged")

        # Subsequent dry-run and live replay recognize the archived card without over-limit false alarms.
        replay_req = dict(old, now="2026-11-21T13:00:00")
        preview = run_checkpoint(None, self.vault, self.state, replay_req, session="archived-replay", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "skipped_within_limit")
        self.assertEqual(preview["status"], "succeeded")
        second = run_checkpoint(self.sync, self.vault, self.state, replay_req, session="archived-replay")
        self.assertEqual(second["steps"]["card"], "unchanged")
        self.assertEqual(second["steps"]["compact"], "skipped_within_limit")
        self.assertEqual(second["status"], "succeeded")

    def _own_card_marks(self, req, session):
        from beyin_v3_checkpoint import _prepare_card
        _, owner, marker, end, _ = _prepare_card("", req["card"], session, datetime.fromisoformat(req["now"]))
        return owner, marker, end

    def _archive_moves(self, name="Last-Session.md", vault=None):
        from beyin_v3_compact import _records
        vault = vault or self.vault
        comp = vault / self.comp.name
        source = f"{comp.relative_to(vault).as_posix()}/{name}"
        payloads = []
        archive_dir = comp / "Arşiv"
        if archive_dir.is_dir():
            for path in sorted(archive_dir.glob(f"{Path(name).stem}-*.md")):
                moves, _, _, _ = _records(path.read_text(encoding="utf-8"), source)
                payloads.extend(moves.values())  # verbatim moved text, one entry per move record
        return payloads

    def test_retry_after_needs_rewrite_keeps_own_card_live(self):
        # A retry of the same request finds its card live and still leading the file. Compaction
        # must protect it again; otherwise the ahead-clock card stays and the handoff leaves.
        card = self.comp / "Last-Session.md"
        future_card = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + ("ileri saat notu. " * 75) + "\n"
        card.write_text("# Last-Session\n\n" + future_card, encoding="utf-8", newline="\n")
        req = {"card": {"label": "taze", "body": "TAZE_KART " + ("yeni detay. " * 165)}, "now": "2026-11-21T10:05:00"}
        _, marker, end = self._own_card_marks(req, "retry-own-card")

        first = run_checkpoint(self.sync, self.vault, self.state, req, session="retry-own-card")
        self.assertEqual(first["steps"]["compact"], "needs_rewrite")
        preview = run_checkpoint(None, self.vault, self.state, req, session="retry-own-card", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "needs_rewrite")
        retry = run_checkpoint(self.sync, self.vault, self.state, req, session="retry-own-card")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        self.assertEqual(retry["steps"]["compact"], "needs_rewrite")
        live = card.read_text(encoding="utf-8")
        self.assertIn(marker, live)
        self.assertIn(end, live)
        self.assertFalse(any(marker in moved for moved in self._archive_moves()))

    def test_retry_after_interrupted_compaction_reuses_the_committed_move(self):
        import beyin_v3_compact

        card = self.comp / "Last-Session.md"
        future_card = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + ("ileri saat notu. " * 60) + "\n"
        old_card = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + ("eski kayıt. " * 40) + "\n"
        card.write_text("# Last-Session\n\n" + future_card + "\n" + old_card, encoding="utf-8", newline="\n")
        req = {"card": {"label": "taze", "body": "TAZE_KART " + ("yeni detay. " * 170)}, "now": "2026-11-21T10:05:00"}
        _, marker, end = self._own_card_marks(req, "interrupted")
        real_write = beyin_v3_compact._write

        def crash_before_live_replace(path, text):
            if Path(path).name == "Last-Session.md":
                raise OSError("simulated interruption after the archive append")
            return real_write(path, text)

        with patch.object(beyin_v3_compact, "_write", crash_before_live_replace):
            first = run_checkpoint(self.sync, self.vault, self.state, req, session="interrupted")
        self.assertEqual(first["steps"]["card"], "written")
        self.assertEqual(first["steps"]["compact"]["status"], "error")
        self.assertEqual(len(self._archive_moves()), 1)

        retry = run_checkpoint(self.sync, self.vault, self.state, req, session="interrupted")
        self.assertEqual(retry["steps"]["card"], "unchanged")
        moves = self._archive_moves()
        self.assertEqual(len(moves), 1, "the retry must reuse the interrupted run's archive move")
        self.assertIn("ESKI_KART", moves[0])
        self.assertNotIn(marker, moves[0])
        live = card.read_text(encoding="utf-8")
        self.assertIn(marker, live)
        self.assertIn(end, live)
        self.assertNotIn("ESKI_KART", live)

    def test_post_write_threads_compaction_keeps_replay_markers_live(self):
        # #877: compaction now runs after the Threads write. The keys it just committed must stay
        # in the live preamble, so a retry is recognized even after the edited thread moved.
        threads = self.comp / "Threads.md"
        closed = "\n## Closed Threads\n" + "".join(
            f"### Eski iş {i}\n- 2026-10-{i + 1:02d} kapanan eski iş kaydı {i}.\n" for i in range(20))
        threads.write_text("# Threads\n\n## Active Threads\n### Aktif İşler\n"
                           + ("- aktif ayrıntı satırı burada yer alır.\n" * 110) + closed
                           + ("- kapanan dolgu satırı.\n" * 60), encoding="utf-8", newline="\n")
        step = "YENI_ADIM " + ("uzun yeni görev açıklaması " * 40).strip()
        req = {"threads": [{"heading": "Aktif İşler", "next_step": step},
                           {"old": "### Eski iş 3\n", "new": "### Eski iş 3 (taşındı)\n"}],
               "now": "2026-11-21T10:00:00"}
        first = run_checkpoint(self.sync, self.vault, self.state, req, session="threads-877")
        self.assertEqual(first["steps"], {"threads": "written", "compact": "compacted"})
        live = threads.read_text(encoding="utf-8")
        self.assertNotIn("Eski iş 3 (taşındı)", live)
        self.assertEqual(len(re.findall(r"^<!-- beyin-checkpoint-thread:[a-f0-9]{64} -->$", live, re.MULTILINE)), 2)
        for _ in range(2):
            retry = run_checkpoint(self.sync, self.vault, self.state, req, session="threads-877")
            self.assertEqual(retry["steps"], {"threads": "unchanged", "compact": "skipped_within_limit"})
            self.assertEqual(threads.read_text(encoding="utf-8"), live)

    def test_own_card_never_leaves_live_file_and_nothing_is_lost_grid(self):
        # Invariant over a fixed grid: after a checkpoint and its retry (no newer card written
        # above it in between), the request's own card is whole in the live file, never in an
        # archive move, and every other line of the file before the call is either still live
        # or in an archive move. A retry superseded by a newer card may still archive its own
        # card (test_card_retry_recognizes_a_compacted_card).
        from itertools import product

        futures = ([], [("2026-11-25 12:00", 300)], [("2026-11-26 09:00", 1400), ("2026-11-25 12:00", 300)])
        olds = ([], [("2026-11-02 10:00", 600)], [("2026-11-03 10:00", 600), ("2026-11-02 10:00", 1200)])

        def card_text(stamp, size, tag):
            return f"## {stamp} · {tag} · {tag[:8]:0<8}\n{tag.upper()}_GOVDE " + ("x" * size) + "\n"

        for index, (future, old, history, prior, size) in enumerate(
                product(futures, olds, (False, True), (False, True), (80, 1200, 3300))):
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
                owner, marker, end = self._own_card_marks(req, session)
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
                            if line.strip() and "ONCEKI_SURUM" not in line and owner not in line
                            and line not in kept]
                    self.assertEqual(lost, [], attempt)

if __name__ == "__main__":
    unittest.main()
