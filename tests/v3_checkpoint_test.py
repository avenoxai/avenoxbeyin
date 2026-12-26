"""The session checkpoint: its card, learning, receipt, chat trace and the compaction after the write.

The Threads step has its own file, v3_checkpoint_threads_test.py.
"""
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import product
import json
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_chat_trace
import beyin_v3_checkpoint as checkpoint
from beyin_v3_checkpoint import _prepare_card, goal_setting, run_checkpoint, session_goal
import beyin_v3_compact
from beyin_v3_compact import (LINE, _checkpoint_ranges, _record, _records, compact as companion_compact, decisions,
                              open_items, plan, relink_for_archive)
from beyin_v3_companion import context, excerpt, handoff_card, own_card_span
from beyin_v3_hook import _get_session_receipt
from beyin_v3_learning import (LEARNING_STATE_FILE, has_candidates, list_candidates, open_candidates_summary,
                               stage_candidate)
from beyin_v3_parallel import receipt_session, touch
from beyin_v3_preferences import save as save_preferences
from beyin_v3_secrets import health
from beyin_v3_sync import SyncEngine
from tests.v3_in_process import run_here
from tests.v3_package_helpers import inherited_env, run_python

SESSION = "123456789012345678901234"
NOW = "2026-11-21T10:00:00"


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.test_dir, ignore_errors=True)
        self.vault = Path(self.test_dir) / "vault"
        self.state = Path(self.test_dir) / "state"
        self.state.mkdir()
        self.comp = self.vault / "🔮 850-Companion"
        self.comp.mkdir(parents=True)
        self.last = self.comp / "Last-Session.md"
        self.threads = self.comp / "Threads.md"
        self.put("# Last-Session\n\n## 2026-11-01 10:00 · eski oturum · 12345678\nEski kart gövdesi\n")
        self.threads.write_text("# Threads\n\n### Aktif İşler\n- eski görev\n", encoding="utf-8")
        (self.vault / "knowledge").mkdir()
        (self.vault / "knowledge/test.md").write_text("Test knowledge content", encoding="utf-8")
        self.sync = SyncEngine(self.vault, self.state)
        self.sync.sync()

    def save(self, request, *args, **options):
        return run_checkpoint(self.sync, self.vault, self.state, request, *args, **options)

    def plan(self, request, **options):
        """A dry run: it needs no sync engine."""
        return run_checkpoint(None, self.vault, self.state, request, dry_run=True, **options)

    def save_card(self, body, session="s", label="is", **options):
        """Save a card that must be written; the live file after it."""
        result = self.save({"card": {"label": label, "body": body}, **options}, session=session)
        self.assertEqual(result["steps"]["card"], "written")
        return self.text()

    def put(self, text, newline="\n"):
        self.last.write_bytes(text.replace("\n", newline).encode("utf-8"))

    def text(self):
        return self.last.read_bytes().decode("utf-8")

    def archive(self, month="2026-11"):
        return (self.comp / "Arşiv" / f"Last-Session-{month}.md").read_text(encoding="utf-8")

    def human(self, result):
        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(ROOT / "scripts/beyin_entry.py"))
        return entry["human_result"](result, "checkpoint")

    def assertIndexed(self, path):
        """The index holds the note as it is on the disk."""
        with self.sync.store._connect() as db:
            payload, = db.execute(
                "SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                (path.relative_to(self.vault).as_posix(),),
            ).fetchone()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    # The request

    def test_local_goal_is_filtered_once_and_shared_only_on_request(self):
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
            self.assertNotIn(goal, self.text())
            card['include_goal'] = True
            self.save({'card': card}, 'claude', key)
            self.assertIn('Hedefte adı geçmeyen notlar: notes/B.md', self.text())
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        updated = session_goal(self.sync.store, 'claude', key, 'new goal ' + secret, replace=True)
        self.assertNotIn(secret, updated)
        self.assertEqual(session_goal(self.sync.store, 'claude', key, history=True), [goal, updated])

    def test_a_malformed_request_is_refused_before_anything_is_written(self):
        self.save_card("Devir notu.")
        before = self.last.read_bytes(), self.threads.read_bytes()
        card = {"label": "tur", "body": "yazilmamali"}
        cases = (({"card": "duz metin"}, "card must be an object"),
                 ({"card": card, "threads": {"heading": "Kira", "next_step": "ara"}}, "threads must be a list"),
                 ({"card": card, "threads": ["Kira: ara"]}, "threads must be a list"),
                 ({"card": card, "learn": {"candidate": "ders"}}, "learn must be a list"),
                 ({"card": card, "receipt": "ozet"}, "receipt must be an object"),
                 ({"card": {"label": 5, "body": "yazilmamali"}}, "card label must be a text"),
                 ({"card": {"label": "tur", "body": 5}}, "card body must be a text"),
                 ({"card": {"label": "tur", "body": 0}}, "card body must be a text"),
                 ({"card": {"label": "tur", "body": False}}, "card body must be a text"),
                 ({"card": {"label": "tur", "body": []}}, "card body must be a text"),
                 ({"card": card, "threads": [{"heading": 5, "next_step": "ara"}]},
                  "threads item heading must be a text"),
                 ({"card": card, "chat_trace": 5}, "chat_trace must be a text"),
                 ({"card": {"label": "iş", "text": "Güncel durum."}}, "unknown field: text "),
                 ({"card": card, "receipts": {"event_id": "a"}}, "unknown field: receipts "),
                 ({"card": card, "threads": [{"title": "Aktif İşler", "next_step": "y"}]}, "unknown field: title "))
        for request, expected in cases:
            for save in (self.save, self.plan):
                with self.subTest(request=request, save=save.__name__):
                    with self.assertRaisesRegex(ValueError, expected):
                        save(request, session="s")
                    self.assertEqual((self.last.read_bytes(), self.threads.read_bytes()), before)

    def test_an_empty_or_unread_value_stops_nothing(self):
        # An empty value still means "no such step", but a request of nothing else saved nothing.
        empty = {"card": None, "threads": [], "learn": "", "receipt": {}, "chat_trace": None}
        self.assertEqual(self.save(empty)["status"], "failed")
        # A number in a field nobody reads, or one that is recorded as text, stops nothing.
        card = {"label": "tur", "body": "metin"}
        result = self.save({**empty, "card": {**card, "title": 2026},
                            "learn": [{"candidate": 1984, "source": "knowledge/test.md"}]})
        self.assertNotIn("error", str(result["steps"]["learn"]))
        result = self.save({**empty, "card": {"label": "bos", "body": None}})
        self.assertEqual((result["status"], result["steps"]["card"]), ("succeeded", "written"))
        self.assertEqual(self.save({**empty, "card": card})["status"], "succeeded")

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

    def test_single_checkpoint_creates_and_updates(self):
        beyin_v3_chat_trace.configure(self.state, True)
        result = self.save({
            "card": {"label": "yeni oturum", "body": "Harika ilerleme kaydedildi."},
            "threads": [{"heading": "Aktif İşler", "next_step": "yeni adım"}],
            "learn": [{"candidate": "Önemli ders", "source": "knowledge/test.md", "scope": "global"}],
            "receipt": {"event_id": "ev-001", "summary": "checkpoint testi", "refs": ["knowledge/test.md"]},
            "chat_trace": "Bugün checkpoint tamamlandı.",
        }, harness="claude", session=SESSION)
        self.assertEqual(result["status"], "succeeded")
        self.assertLessEqual({"card", "threads", "learn", "receipt", "chat_trace"}, result["steps"].keys())
        for text in ("12345678", "Harika ilerleme kaydedildi.", "Eski kart gövdesi"):
            self.assertIn(text, self.text())
        self.assertIn("yeni adım", self.threads.read_text(encoding="utf-8"))

    def test_a_checkpoint_that_saves_nothing_does_not_say_it_succeeded(self):
        self.save_card("KORUNACAK gövde.", SESSION)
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
                    result = self.save(request, harness="claude", session=SESSION, dry_run=dry_run)
                    self.assertEqual(result["status"], "failed", result)
                    self.assertIn("Nothing of this session was saved", result["message"])
                    self.assertEqual({path.name: path.read_bytes() for path in self.comp.glob("*.md")}, before)
        self.assertIn("hiçbir şey kaydedilmedi", self.human(self.save({})))

        # What can be saved still is.
        result = self.save({
            "card": {"title": "başlık", "body": "gövde"},
            "threads": [{"heading": "Aktif İşler", "next_step": "gerçek adım"}, {"heading": "eksik"}]},
            harness="claude", session=SESSION)
        self.assertEqual((result["status"], result["steps"]["card"], result["steps"]["threads"]),
                         ("succeeded", "written", "written"))
        self.assertNotIn("message", result)
        result = self.save({"card": {"label": "yalnız etiket"}, "learn": [{"text": "ders"}]},
                           harness="claude", session=SESSION)
        self.assertEqual((result["status"], result["steps"]["card"], result["steps"]["learn"]["status"]),
                         ("partial", "written", "needs_attention"))

    def test_partial_error_handling(self):
        result = self.save({
            "card": {"label": "hata testi", "body": "Test hata."},
            "receipt": {"event_id": "ev-err", "summary": "bozuk ref", "refs": ["olmayan-dosya.md"]},
        }, harness="claude", session="session-error")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["steps"]["receipt"]["status"], "error")

    def test_quickstart_checkpoint_example(self):
        quickstart = (ROOT / "docs/v3/QUICKSTART.md").read_text(encoding="utf-8")
        section = quickstart.split("### Oturum kontrol noktası", 1)[1]
        payload = json.loads(section.split("```json\n", 1)[1].split("\n```", 1)[0])
        (self.vault / payload["receipt"]["refs"][0]).write_text("# Kaynak\n", encoding="utf-8")
        result = self.save(payload, harness="claude", session=SESSION)
        self.assertEqual((result["status"], result["steps"]["receipt"]), ("succeeded", "succeeded"))

    # The card of the session

    def test_card_updates_only_its_session_with_shared_prefix(self):
        self.put("# Son oturum\n")
        self.save_card("birinci gövde", "abcdabcd1111111111111111", "İstanbul")
        self.save_card("ikinci gövde", "abcdabcd2222222222222222", "ılık")
        content = self.save_card("güncel gövde", "abcdabcd1111111111111111", "Arşiv")
        self.assertTrue(content.startswith("# Son oturum\n"))
        self.assertIn("ikinci gövde", content)
        self.assertIn("güncel gövde", content)
        self.assertNotIn("birinci gövde", content)
        result = self.save({"card": {"label": "Arşiv", "body": "güncel gövde"}, "now": "2026-11-23T10:12:00"},
                           session="abcdabcd1111111111111111")
        self.assertEqual(result["steps"]["card"], "unchanged")
        self.assertEqual(self.text(), content)

    def test_new_card_is_not_inserted_at_a_pseudo_heading_in_the_preamble(self):
        # str.splitlines() breaks at U+2028, Markdown and the opening do not.
        self.put("# Son oturum\nÖnsöz\u2028## Sahte başlık\n\n## 2026-11-01 10:00 · eski · 12345678\nEski kart\n")
        text = self.save_card("Yeni gövde.", SESSION)
        self.assertIn("Önsöz\u2028## Sahte başlık\n", text)
        self.assertNotIn("\n## Sahte", text)
        self.assertLess(text.index("Yeni gövde."), text.index("Eski kart"))

    def test_checkpoint_preserves_fenced_heading_examples(self):
        example = "```md\n## Örnek kart\n### Aktif İşler\n- örnek\n```\n"
        self.put("# Son oturum\n\n" + example)
        self.threads.write_text("# Threads\n\n" + example + "\n### Aktif İşler\n- gerçek\n",
                                encoding="utf-8", newline="\n")
        result = self.save({"card": {"body": "Güncel kart."},
                            "threads": [{"heading": "Aktif İşler", "next_step": "Güncel iş."}]}, session="s")
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(example, self.text())
        self.assertIn(example + "\n### Aktif İşler\n- gerçek\n- Güncel iş.\n", self.threads.read_text(encoding="utf-8"))

    def test_first_card_updates_in_place_after_a_bom(self):
        first = {"card": {"label": "Original", "body": "First body"}, "now": "2026-11-22T10:00:00"}
        results = []
        for bom in (b"", b"\xef\xbb\xbf"):
            with self.subTest(bom=bool(bom)):
                self.last.write_bytes(bom)
                self.assertEqual(self.save(first, session=SESSION)["steps"]["card"], "written")
                first_bytes = self.last.read_bytes()
                self.assertTrue(first_bytes.startswith(bom + b"## 2026-11-22 10:00"))
                self.assertEqual(self.save(first, session=SESSION)["steps"]["card"], "unchanged")
                self.assertEqual(self.last.read_bytes(), first_bytes)
                self.save_card("Second body", SESSION, "Updated", now="2026-11-22T10:30:00")
                result = self.last.read_bytes().removeprefix(bom)
                self.assertTrue(result.startswith(b"## 2026-11-22 10:30"))
                self.assertEqual(result.count(b"<!-- beyin-checkpoint:"), 1)
                self.assertNotIn(b"First body", result)
                results.append(result)
        self.assertEqual(results[0], results[1])

    def test_existing_first_card_and_sibling_keep_bom_and_crlf(self):
        request = {"card": {"label": "Original", "body": "First body"}, "now": "2026-11-22T10:00:00"}
        self.last.write_bytes(b"")
        self.save(request, session=SESSION)
        sibling = b"\r\n## 2026-11-20 10:00 - sibling\r\nSibling body\r\n"
        original = b"\xef\xbb\xbf" + self.last.read_bytes().replace(b"\n", b"\r\n") + sibling
        self.last.write_bytes(original)
        self.assertEqual(self.save(request, session=SESSION)["steps"]["card"], "unchanged")
        self.assertEqual(self.last.read_bytes(), original)

        request["card"]["body"] = "Replacement body"
        self.assertEqual(self.save(request, session=SESSION)["steps"]["card"], "written")
        content = self.last.read_bytes()
        self.assertTrue(content.startswith(b"\xef\xbb\xbf## 2026-11-22 10:00"))
        self.assertTrue(content.endswith(sibling))
        self.assertNotIn(b"\n", content.replace(b"\r\n", b""))
        self.assertNotIn(b"First body", content)
        self.assertEqual(content.count(b"<!-- beyin-checkpoint:"), 1)

    def test_card_heading_uses_local_wall_time(self):
        # Hand-written cards and the hook's now= use local time; a card stamped with an
        # aware time in another offset (or the UTC default) must not read hours behind them.
        local = datetime(2026, 11, 23, 12, 0).astimezone().utcoffset()
        other = timezone(local + timedelta(hours=-3 if local >= timedelta(0) else 3))
        stamp = datetime(2026, 11, 23, 12, 0, tzinfo=other)
        content = self.save_card("gövde", "saat1234", "saat", now=stamp.isoformat())
        self.assertIn(f"## {stamp.astimezone():%Y-%m-%d %H:%M} · saat · ", content)
        self.assertNotIn("## 2026-11-23 12:00 · saat", content)

        utc_now = datetime(2026, 11, 23, 15, 35, tzinfo=timezone.utc)
        with patch("beyin_v3_checkpoint.datetime", wraps=datetime) as clock:
            clock.now.return_value = utc_now
            content = self.save_card("gövde", "vars1234", "varsayılan")
        self.assertIn(f"## {utc_now.astimezone():%Y-%m-%d %H:%M} · varsayılan · ", content)

    # Text a person or another device put into the card

    def test_a_card_interleaved_by_a_union_merge_is_not_overwritten(self):
        def save(session, body, hour):
            return self.save_card(body, session, session, now=f"2026-12-25T{hour}:00:00")

        def card(text, label):
            start = text.rindex("## ", 0, text.index(f"· {label} ·"))
            return text[start:text.index("\n", text.index("<!-- /beyin-checkpoint:", start)) + 1]

        shared = "\n\n**Açık kalan**\n- yok\n\n**Kaynaklar**\n- knowledge/index.md\n\n"
        for session in ("is-pc", "ev-pc"):
            with self.subTest(refreshed=session):
                self.put("# Last-Session\n")
                first = card(save("is-pc", f"Rapor taslağı.{shared}Raporu gönder.", 12), "is-pc")
                self.put("# Last-Session\n")
                second = card(save("ev-pc", f"Fatura kesildi.{shared}Faturayı öde.", 13), "ev-pc")
                # What `git merge-file --union` writes: the shared lines appear once, inside both cards.
                a, b = first.splitlines(True), second.splitlines(True)
                merged = "".join(a[:2] + b[:-2] + a[-2:] + b[-2:])
                self.put("# Last-Session\n\n" + merged)
                text = save(session, "Bitti.", 14)
                self.assertIn(merged, text)
                self.assertLess(text.index("Bitti."), text.index("Rapor taslağı."))
                # The new card is whole, so the next save replaces it in place.
                text = save(session, "Yayınlandı.", 15)
                self.assertNotIn("Bitti.", text)
                self.assertIn(merged, text)
                # Compaction can archive the half that holds the end marker; the session still saves its card.
                rest = "".join((a if session == "is-pc" else b)[:3])
                self.put("# Last-Session\n\n" + rest)
                self.assertIn(rest, save(session, "Sonraki iş.", 16))

    def test_only_a_card_that_changed_since_its_save_is_kept_beside_the_new_one(self):
        def save(body, time):
            return self.save_card(body, "is-pc", now=f"2026-12-25T{time}:00")

        other = "a" * 64
        quoted = (f"Örnek kart:\n\n```\n## 2026-12-24 10:00 · ev · 12345678 <!-- beyin-checkpoint:{other}:{other} -->\n"
                  f"metin\n<!-- /beyin-checkpoint:{other} -->\n```\n\n## Sonuç\n")
        self.put("# Last-Session\n")
        for hour in range(12, 16):  # its own headings and a quoted marker add no copy
            text = save(quoted + f"Tur {hour}.", f"{hour}:00")
            self.assertEqual(text.count("Örnek kart:"), 1)
        self.assertIn("Tur 15.", text)
        self.put(text.replace("Tur 15.", "Tur 15, elle düzeltildi."))
        text = save("## Yapılan\n- bir\n\nTur 15.", "15:20")
        self.assertEqual(text.count("Tur 15, elle düzeltildi."), 1)  # an edited card stays below the new one, once
        self.put(text.replace("- bir", "- [x] bir"))
        text = save("## Yapılan\n- iki\n\nTur 15.", "15:25")
        self.assertEqual((text.count("- [x] bir"), text.count("- iki")), (1, 1))
        # A union merge can leave a hand-written card inside this one; it has no marker.
        self.put(text.replace("Tur 15.", "Tur 15.\n\n## 2026-12-25 15:30 · elle\nElle yazılan not."))
        text = save("Bitti.", "16:00")
        self.assertIn("Elle yazılan not.", text)
        self.assertLess(text.index("Bitti."), text.index("Elle yazılan not."))
        text = save("Yayınlandı.", "17:00")
        self.assertNotIn("Bitti.", text)
        # It can also leave two opening lines of this session around somebody's text.
        opening = next(line for line in text.splitlines(True) if line.startswith("## "))
        self.put(text.replace(opening, opening + "\n## Fikir\nElle yazılan fikir.\n\n" + opening, 1))
        for hour in (18, 19):
            text = save(f"Tur {hour}.", f"{hour}:00")
            self.assertIn("Elle yazılan fikir.", text)
        self.assertNotIn("Tur 18.", text)

    def test_a_card_whose_closing_line_is_gone_stays_and_the_new_one_is_saved(self):
        self.put("# Last-Session\n")
        text = self.save_card("Eski metin.", now="2026-12-25T12:00:00")
        end = next(line for line in text.splitlines(True) if line.startswith("<!-- /beyin-checkpoint:"))
        self.put(text.replace(end, ""))
        self.save_card("Tur 13.", now="2026-12-25T13:00:00")
        text = self.save_card("Tur 14.", now="2026-12-25T14:00:00")
        self.assertNotIn("Tur 13.", text)
        self.assertLess(text.index("Tur 14."), text.index("Eski metin."))

    def test_a_line_added_by_hand_to_a_card_survives_the_next_checkpoint(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.put("# Last-Session\n", newline)
                for body in ("", "Rapor sürüyor.\n\n- a\n  ```\n  kod", "Rapor bitti."):
                    text = self.save_card(body, label="tez · 2")
                    self.assertEqual(text.count("## 20"), 1)  # an untouched card is replaced
                added = f"Rapor bitti.{newline}Ayşe 14:30'da arasın."
                self.put(text.replace("Rapor bitti.", added), "\n")
                text = self.save_card("Rapor gönderildi.", label="tez · 2")
                self.assertLess(text.index("Rapor gönderildi."), text.index(added + newline))
                self.assertEqual(text.count("<!-- beyin-checkpoint:"), 2)  # the kept card has a mark of its own
                self.assertEqual(text.count("<!-- beyin-checkpoint-replaced -->"), 1)
                text = self.save_card("Kapandı.", label="tez · 2")
                self.assertNotIn("Rapor gönderildi.", text)
                self.assertEqual((text.count(added), text.count("## 20")), (1, 2))

    def test_a_line_typed_into_the_live_card_survives_the_next_checkpoint(self):
        original = self.text()
        note = "Benim notum: Ayşe Hanım indirim istedi."
        first = {"card": {"label": "Teklif · taslak", "body": "## Durum\nİlk gövde.\n\n## Açık\nTeklif"},
                 "now": "2026-11-22T10:00:00"}
        second = {"card": {"label": "Teklif", "body": "İkinci gövde."}, "now": "2026-11-22T10:30:00"}
        third = {"card": {"label": "Teklif", "body": "Üçüncü gövde."}, "now": "2026-11-22T11:00:00"}
        _, _, end = self._own_card_marks(first, "typed-note")
        edits = {
            "in the body": ("İlk gövde.", "İlk gövde.\n" + note),
            "above the end mark": (end, note + "\n" + end),
            "in the heading": ("Teklif · taslak", "Teklif · taslak, " + note),
        }
        for newline in ("\n", "\r\n"):
            for name, (old, new) in edits.items():
                with self.subTest(edit=name, newline=newline):
                    self.put(original)
                    self.save(first, session="typed-note")
                    typed = self.text().replace(old, new)
                    self.assertEqual(typed.count(note), 1)
                    self.put(typed, newline)

                    self.assertEqual(self.save(second, session="typed-note")["steps"]["card"], "written")
                    raw = self.text()
                    self.assertEqual(raw.count("\n"), raw.count(newline))
                    live = raw.replace("\r\n", "\n")
                    self.assertEqual(live.count(note), 1)
                    # The edited card stays whole below the new one, as a card no session owns.
                    self.assertLess(live.index("İkinci gövde."), live.index("## 2026-11-22 10:00 · Teklif · taslak"))
                    self.assertLess(live.index(note), live.index("Eski kart gövdesi"))
                    self.assertEqual(live.count(end), 1)
                    cards = self._live_cards(live)
                    self.assertEqual(len(cards), 2)
                    self.assertIn(note, cards[1])
                    self.assertIn("## Açık\nTeklif\n", cards[1])

                    self.assertEqual(self.save(second, session="typed-note")["steps"]["card"], "unchanged")
                    self.assertEqual(self.text(), raw)
                    # The new card is the agent's own text, so the next update leaves no copy of it.
                    self.save(third, session="typed-note")
                    live = self.text()
                    self.assertNotIn("İkinci gövde.", live)
                    self.assertEqual((live.count("Üçüncü gövde."), live.count(note)), (1, 1))

    def test_a_word_typed_beside_the_time_of_the_card_survives(self):
        text = self.save_card("İlk.", label="Teklif", now="2026-11-22T10:00:00")
        self.put(text.replace("10:00 · Teklif", "10:00(öğlen) · Teklif"))
        text = self.save_card("İkinci.", label="Teklif", now="2026-11-22T10:00:00")
        self.assertIn("10:00(öğlen) · Teklif", text)

    def test_a_card_sent_with_the_typed_line_leaves_no_second_copy(self):
        text = self.save_card("Gövde.", now="2026-11-22T10:00:00")
        self.put(text.replace("Gövde.\n", "Gövde.\nElle not.\n"))
        text = self.save_card("Gövde.\nElle not.", now="2026-11-22T10:00:00")
        self.assertEqual(text.count("Elle not."), 1)

    # Code blocks and headings inside a card

    def test_a_card_edited_in_its_heading_or_with_an_open_fence_hides_no_card(self):
        for old, new in ((" · is · ", " (Ayşe 14:30 ara) · is · "), ("A bir", "A bir\n```\nkopya")):
            with self.subTest(new):
                self.put("# Last-Session\n")
                self.save_card("B bir", "bbb")
                self.put(self.save_card("A bir", "aaa").replace(old, new, 1))
                self.save_card("A iki", "aaa")
                text = self.save_card("B iki", "bbb")
                self.assertIn(new, text)
                self.assertNotIn("B bir", text)
                self.assertEqual(text.count("<!-- beyin-checkpoint:"), 3)

    def test_open_code_fence_in_a_card_does_not_hide_the_cards_below(self):
        original = self.text()
        cases = (("```\nTraceback", "```\nTraceback\n```\n"),
                 ("~~~~text\n~~~\nTraceback", "~~~~text\n~~~\nTraceback\n~~~~\n"),
                 ("```\nTraceback\n```", "```\nTraceback\n```\n"),  # already closed: unchanged
                 # In a list item it is closed at its own indent.
                 *((opened, f"{opened}\n{indent}```\n") for indent in ("  ", "   ", "\t")
                   for opened in [f"- Hata:\n{indent}```\n{indent}Traceback"]),
                 # On the line of a list item: closed already, so it gets no second closing line.
                 *((body, body + "\n") for body in (
                     "- ```sh\n  echo hi\n  ```\n\nBitti.", "1. ~~~\n   echo hi\n   ~~~",
                     "~~~md\n- ```sh\n~~~\nBitti.", "- ```sh\n  echo hi\n- sonraki")))
        for newline in ("\n", "\r\n"):
            for body, closed in cases:
                with self.subTest(body=body, newline=newline):
                    self.put(original, newline)
                    self.save_card("İş sürüyor.", "open-session", "open")
                    text = self.save_card(body, "other-session")
                    self.assertIn(f" -->\n{closed}<!-- /beyin-checkpoint:".replace("\n", newline), text)
                    # The session below still finds its own card and replaces it.
                    text = self.save_card("İş bitti.", "open-session", "open")
                    self.assertNotIn("İş sürüyor.", text)
                    self.assertEqual(text.count("· open ·"), 1)

    def test_a_code_block_typed_open_into_the_card_does_not_take_the_cards_below(self):
        original = self.text()
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.put(original, newline)
                text = self.save_card("Gövde.", now="2026-11-22T10:00:00")
                self.put(text.replace("Gövde.", f"Gövde.{newline}```sh{newline}ls -la"))
                text = self.save_card("Yeni gövde.", now="2026-11-22T10:00:00")
                kept = self._live_cards(text)
                self.assertEqual(len(kept), 2)
                self.assertIn(f"```sh{newline}ls -la{newline}```{newline}<!--", kept[1])
                self.assertNotIn("Eski kart gövdesi", kept[1])
                self.assertEqual(text.count("\n"), text.count(newline))

    def test_archiving_a_card_with_an_open_fence_keeps_an_active_card_below_it(self):
        self.put("# Last-Session\n")
        now = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
        touch(self.state, "claude", "open-session", now=now.timestamp(), vault=self.vault)
        for session, body in (("open-session", "İş sürüyor."), ("other-session", "```\nTraceback"),
                              ("last-session", "x" * 3000)):
            result = self.save({"card": {"label": session, "body": body}, "now": now.isoformat()}, session=session)
            now += timedelta(minutes=1)
        self.assertEqual(result["steps"]["compact"], "compacted")
        self.assertNotIn("Traceback", self.text())  # the finished session's card moved to the archive
        self.assertIn("İş sürüyor.", self.text())

    def test_level_two_headings_in_a_card_body_do_not_end_it_in_the_opening(self):
        original = self.text()
        done = "".join(f"- Yapılan iş {i}: kaynak notu güncellendi ve doğrulandı.\n" for i in range(18))
        body = ("## Yapılanlar\n" + done + "\n```md\n<!-- /beyin-checkpoint:" + "a" * 64 + " -->\n## Örnek\n```\n"
                "\n## Açık kalanlar\n- KAPORA iste.\n\n## Sonraki adım\nAYSE aranacak.")
        self.threads.write_text("# Threads\n\n## Active Threads\n\n" + "".join(
            f"### Konu {i}\n**Durum:** Sürüyor, ayrıntı aşağıda.\n**Sonraki adım:** Belgeyi hazırla.\n\n"
            for i in range(12)), encoding="utf-8", newline="\n")
        for style in ("## ", "### "):
            with self.subTest(style=style):
                self.put(original)
                text = self.save_card(body.replace("## ", style), SESSION, now="2026-11-22T10:00:00")
                # A line typed below the end mark still belongs to the card above it.
                written = text.replace("\n\n## 2026-11-01", "\nELLE satır.\n\n## 2026-11-01")
                self.put(written)
                for rules in (60, 70, 80, 90):
                    (self.comp / "Kurallar.md").write_text("# Kurallar\n\n" + "".join(
                        f"- **kural:** Kural {i}: müşteri işlerinde kaynak notu yaz ve tarih ekle.\n"
                        for i in range(rules)), encoding="utf-8", newline="\n")
                    self.sync.sync()
                    opening = context(self.sync.store, 8000, "", "claude")
                    self.assertIn("KAPORA iste.", opening, rules)
                    self.assertIn("AYSE aranacak.", opening, rules)
                older = written.index("## 2026-11-01")
                self.assertEqual(handoff_card(written), written[:older].rstrip() + "\n")
                self.assertIn("ELLE satır.", handoff_card(written))
                text = self.save_card("Paralel not.", "parallel", now="2026-11-22T10:30:00")
                self.assertEqual(own_card_span(text, SESSION[:8]),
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
        body = "Bitti.\n\n## Önceki oturumdan kalan\n- KAPORA iste.\n\n## Previous notes\nAYSE aranacak."
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.put("# Last-Session\n\n## Önceki oturumlar\nESKI_KART\n", newline)
                written = self.save_card(body, SESSION)
                self.assertEqual(excerpt("Last-Session.md", written), written[:written.index("## Önceki oturumlar")])

    def test_last_session_history_at_file_start_stays_out_of_the_opening_after_a_bom(self):
        for heading in ("## Previous Sessions", "## Önceki oturumlar"):
            for pointer in ("", "Arşiv: `Archive.md`\r\n"):
                with self.subTest(heading=heading, pointer=bool(pointer)):
                    text = heading + "\r\n" + pointer + "## 2026-11-01 12:00\r\nOLD_CARD\r\n"
                    plain = excerpt("Last-Session.md", text)
                    self.assertNotIn("OLD_CARD", plain)
                    self.assertEqual(excerpt("Last-Session.md", "\ufeff" + text), plain)

    # A write that meets another write

    def test_a_parallel_save_between_read_and_write_costs_no_step(self):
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
        for path, mine in ((self.last, 'Kartım.'), (self.threads, '- yeni adım')):
            text = path.read_text(encoding='utf-8')
            self.assertEqual((text.count(mine), text.count('### Diğer oturum')), (1, 1))

    def edited_in_between(self, request, path, old, new):
        """Run the checkpoint while someone replaces old with new after its first read of the note."""
        apply, edited = checkpoint.note_apply, []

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
            steps = self.save(request, 'claude', 'a' * 24)['steps']
        return steps, path.read_bytes() == edited[0], path.read_text(encoding='utf-8')

    def test_an_edit_inside_the_own_card_is_a_conflict_and_stays(self):
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                self.put('# Last-Session\n\n## 2026-11-01 10:00 · eski · 12345678\nEski kart.\n', newline)
                self.save({'card': {'body': 'v1'}}, 'claude', 'a' * 24)
                steps, untouched, text = self.edited_in_between(
                    {'card': {'body': 'v2'}}, self.last, 'v1\n', 'v1\nHukuk onayı gelmeden gönderme.\n')
                self.assertEqual(steps['card']['status'], 'error')
                self.assertIn('edited while', steps['card']['message'])
                self.assertTrue(untouched)
                # The next checkpoint has read the edit; one outside the card still costs nothing.
                steps, _, text = self.edited_in_between(
                    {'card': {'body': 'v2, onay bekleniyor'}}, self.last, 'Eski kart.', 'Eski kart, düzeltildi.')
                self.assertEqual(steps['card'], 'written')
                self.assertIn('v2, onay bekleniyor', text)
                self.assertIn('Eski kart, düzeltildi.', text)

    def test_a_card_the_same_session_saved_in_between_is_replaced_only_by_the_same_text(self):
        request = {'card': {'label': 'kapanış', 'body': 'v2'}}
        for body, expected in (('v2', 'unchanged'), ('v3', 'error')):
            for newline in ('\n', '\r\n'):
                with self.subTest(body=body, newline=newline):
                    self.put('# Last-Session\n\nSON\n', newline)
                    other = _prepare_card('', {'label': 'kapanış', 'body': body}, 'a' * 24, datetime(2026, 11, 2, 9))[0]
                    steps, untouched, _ = self.edited_in_between(request, self.last, 'SON\n', other)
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
                    self.threads.write_text('# Threads\n\n### Fatura\n- KDV\n\n### Sera\n- su\n',
                                            encoding='utf-8', newline=newline)
                    steps, untouched, text = self.edited_in_between({'threads': [item]}, self.threads, old, new)
                    self.assertEqual(steps['threads'] if status == 'written' else steps['threads']['status'], status)
                    self.assertEqual(untouched, status == 'error')
                    self.assertIn(new, text)

    # Chat trace and secrets

    def test_trace_retry_across_month_boundary(self):
        beyin_v3_chat_trace.configure(self.state, True)
        for day in (datetime(2026, 10, 31, 12), datetime(2026, 11, 1, 12)):
            with patch("beyin_v3_chat_trace.datetime") as clock:
                clock.now.return_value = day
                result = self.save({"chat_trace": "Sohbet özeti"}, session=SESSION)
            self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"]["chat_trace"], "unchanged")
        trace, = (self.vault / "knowledge/conversations").glob("*.md")
        self.assertEqual(trace.name, "2026-10.md")
        self.assertEqual(trace.read_text(encoding="utf-8").count("Sohbet özeti"), 1)

    def test_a_password_already_in_the_file_is_not_blamed_on_a_clean_card(self):
        def step(body):
            return self.save({"card": {"label": "Teklif", "body": body}}, session="s")["steps"]["card"]

        save_preferences(self.vault, {"secret_filter": True})
        clean = self.save_card("Bir.", label="Teklif")
        self.put(clean.replace("Bir.", "Bir.\n**Şifre:** Qz7mKv2Lp9Wx"))
        result = step("İki.")
        self.assertEqual(result["status"], "needs_attention")
        self.assertIn("Last-Session.md already holds", result["message"])
        self.assertNotIn("Qz7m", result["message"])
        self.put(clean)
        self.assertNotIn("already holds", str(step("**Şifre:** Qz7mKv2Lp9Wx")))
        titled = {"card": {"title": "Sifre: Qz7mKv2Lp9Wx", "body": "b"}}
        self.assertNotIn("already holds", str(self.save(titled, session="s")["steps"]["card"]))
        self.assertEqual(step("İki."), "written")

    # Learning and the receipt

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
        self.assertEqual((result["status"], result["steps"]["threads"], result["steps"]["learn"]["status"]),
                         ("partial", "written", "error"))
        request["threads"][0]["next_step"] = " Şifreyi yenile "
        request["learn"][0]["candidate"] = " İstanbul ılık "
        retry = self.save(request, session="checkpoint-retry")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        self.assertEqual(self.threads.read_text(encoding="utf-8").count("Şifreyi yenile"), 1)
        record, = (self.state / "learning-state.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(record)["candidate"], "İstanbul ılık")

    def test_redacted_candidate_retry_counts_only_the_stored_entry(self):
        request = {"learn": [{"candidate": "OPENAI_API_KEY=sk-" + "x" * 32}]}
        for expected in ({"status": "recorded", "count": 1}, {"status": "unchanged", "count": 0}):
            self.assertEqual(self.save(request, session="redaction")["steps"]["learn"], expected)
            self.assertEqual(health(self.state)["total"], 1)

    def test_learning_from_a_private_or_hidden_source_is_refused_without_naming_it(self):
        private = "---\nvisibility: private\n---\n# Not korunmalı"
        sources = {"Müşteri Kayıtları/not.md": "# Dizin adı korunmalı", "knowledge/özel not.md": private,
                   ".hidden/topic.md": "# Hidden", "private-note.txt": private, "private-note.md": private}
        for source, body in sources.items():
            path = self.vault / source
            path.parent.mkdir(exist_ok=True)
            path.write_text(body, encoding="utf-8", newline="\n")
        receipt = self.sync.receipt("restricted", "Synthetic", ["private-note.md"], "claude")
        for source in (*sources, receipt["source"]):
            with self.subTest(source=source):
                result = self.save({"learn": [{"candidate": "KORUNAN_İÇERİK", "source": source}]}, "claude", "check")
                self.assertEqual(result["steps"]["learn"]["status"], "error")
                self.assertNotIn(source, json.dumps(result, ensure_ascii=False))
                self.assertNotIn("KORUNAN_İÇERİK", json.dumps(result, ensure_ascii=False))
                self.assertFalse((self.state / "learning-state.jsonl").exists())

    def test_checkpoint_receipt_does_not_immediately_distill_same_call_learn_candidates(self):
        def open_candidates():
            return [row["candidate"] for row in list_candidates(self.state, status="candidate")]

        prior = stage_candidate(self.state, SESSION, "Önceki ders", source="knowledge/test.md")
        request = {
            "learn": [{"candidate": "Yeni oturum dersi", "source": "knowledge/test.md"}],
            "receipt": {"event_id": "cp-learn-001", "summary": "Toplantı notu doğrulandı.",
                        "refs": ["knowledge/test.md"]},
        }
        # Retrying the same checkpoint stays idempotent and keeps the new candidate open.
        for learned in ({"status": "recorded", "count": 1}, {"status": "unchanged", "count": 0}):
            result = self.save(request, harness="claude", session=SESSION)
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual((result["steps"]["learn"], result["steps"]["receipt"]), (learned, "succeeded"))
            self.assertEqual(open_candidates(), ["Yeni oturum dersi"])
        self.assertEqual(open_candidates_summary(self.state)[0], 1)
        all_by_id = {row["id"]: row for row in list_candidates(self.state, status=None)}
        self.assertEqual(all_by_id[prior["id"]]["status"], "distilled")

        # A later receipt referencing the same source resolves the candidate normally.
        later = self.sync.receipt(event_id="cp-learn-002", summary="Yeni oturum dersi nota damıtıldı.",
                                  refs=["knowledge/test.md"], harness="claude", session=SESSION)
        self.assertEqual(later.get("candidates_resolved"), 1)
        self.assertEqual(open_candidates(), [])

    def test_later_checkpoint_receipt_distills_learning_for_invalid_short_session(self):
        source = "knowledge/test.md"
        for raw in ("a:b", " ab "):
            with self.subTest(session=raw):
                candidate = f"Lesson for {raw!r}"
                result = self.save({"learn": [{"candidate": candidate, "source": source}]}, "hermes", raw)
                self.assertEqual(result["steps"]["learn"], {"status": "recorded", "count": 1})
                row = next(r for r in list_candidates(self.state, status="candidate") if r["candidate"] == candidate)
                receipt = {"event_id": f"cp-learn-{raw!r}", "summary": "Lesson recorded in the note.", "refs": [source]}
                self.assertEqual(self.save({"receipt": receipt}, "hermes", raw)["steps"]["receipt"], "succeeded")
                updated = next(r for r in list_candidates(self.state, status=None) if r["id"] == row["id"])
                self.assertEqual(updated["status"], "distilled")

    def test_legacy_invalid_learning_key_matches_raw_lookup_and_checkpoint_receipt(self):
        raw, source, candidate = "a:b", "knowledge/test.md", "Legacy lesson"
        key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        identity = json.dumps(["checkpoint-learn", raw, candidate, source, "global"], ensure_ascii=False)
        row = {"id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
               "created_at": datetime.now(timezone.utc).isoformat(), "session": raw,
               "candidate": candidate, "source": source, "scope": "global", "status": "candidate"}
        ledger = self.state / LEARNING_STATE_FILE
        ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")

        retry = self.save({"learn": [{"candidate": candidate, "source": source}]}, "hermes", raw)
        self.assertEqual(retry["steps"]["learn"], {"status": "unchanged", "count": 0})
        self.assertEqual(list_candidates(self.state), [row])
        for lookup in (raw, key):
            with self.subTest(lookup=lookup):
                self.assertEqual(list_candidates(self.state, lookup, include_cli_fallback=False), [row])
                self.assertTrue(has_candidates(self.state, lookup))

        receipt = {"receipt": {"event_id": "cp-learn-legacy", "summary": "Legacy lesson distilled.", "refs": [source]}}
        self.assertEqual(self.save(receipt, "hermes", raw)["steps"]["receipt"], "succeeded")
        updated, = list_candidates(self.state, status=None)
        self.assertEqual((updated["id"], updated["session"], updated["status"]), (row["id"], raw, "distilled"))
        before_retry = ledger.read_bytes()
        self.assertEqual(self.save(receipt, "hermes", raw)["steps"]["receipt"], "succeeded")
        self.assertEqual(ledger.read_bytes(), before_retry)

    def test_padded_learning_lookup_does_not_alias_valid_stripped_key(self):
        row = stage_candidate(self.state, "ab", "Valid-session lesson", source="knowledge/test.md")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])
        self.assertEqual(list_candidates(self.state, " ab ", include_cli_fallback=False), [])
        receipt = {"event_id": "cp-learn-padded", "summary": "Separate session.", "refs": ["knowledge/test.md"]}
        self.assertEqual(self.save({"receipt": receipt}, "hermes", " ab ")["steps"]["receipt"], "succeeded")
        self.assertEqual(list_candidates(self.state, "ab", include_cli_fallback=False), [row])

    def test_long_raw_session_receipt_takes_the_card_and_hook_key(self):
        # Hermes Desktop passes `local-` + 64 hex; an ID the receipt already accepts is stored as given.
        def short_key(raw):
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]  # the hook's `Receipt session=`

        raw, accepted = "local-" + "ab" * 32, "3f2a9c1e-8b7d-4e2f-9a1b-0c5d6e7f8a9b"
        for number, (session, stored) in enumerate(((raw, short_key(raw)), (accepted, accepted),
                                                    # Short, but refused for its characters.
                                                    ("kisa.kimlik", short_key("kisa.kimlik")))):
            with self.subTest(session=session):
                receipt = {"event_id": f"ev-{number}", "summary": "uzun kimlik", "refs": ["knowledge/test.md"]}
                result = self.save({"card": {"label": "hermes", "body": "uzun kimlik"}, "receipt": receipt},
                                   "hermes", session)
                self.assertEqual((result["status"], result["steps"]["receipt"]), ("succeeded", "succeeded"), result)
                with self.sync.store._connect() as db:
                    row = db.execute("SELECT payload FROM receipts WHERE id=?", (receipt["event_id"],)).fetchone()
                self.assertEqual(json.loads(row[0])["session"], stored)
                if session == raw:
                    self.assertIsNotNone(_get_session_receipt(self.state / "memory.sqlite3", "hermes", stored, 0))
                    self.assertIn(" · hermes · " + stored[:8] + " <!-- beyin-checkpoint:", self.text())

    # The command

    def test_cli_checkpoint_and_human_result(self):
        beyin_v3_chat_trace.configure(self.state, True)
        request = {
            "card": {"label": "cli", "body": "CLI testi."},
            "receipt": {"summary": "checkpoint testi", "refs": ["knowledge/test.md"]},
        }
        request_file = Path(self.test_dir) / "checkpoint_req.json"
        request_file.write_text(json.dumps(request), encoding="utf-8", newline="\n")
        args = ["--vault", str(self.vault), "--state", str(self.state), "checkpoint", "--file", str(request_file)]
        env = inherited_env(CLAUDE_CODE_SESSION_ID="checkpoint-test-session")
        script = ROOT / "scripts/beyin_v3.py"
        for start, options, session, status in (
                (run_python, ["--harness", "claude"],
                 hashlib.sha256(b"checkpoint-test-session").hexdigest()[:24], "written"),
                (run_here, ["--harness", "antigravity", "--session", SESSION], SESSION, "written"),
                (run_here, ["--harness", "antigravity", "--session", SESSION], SESSION, "unchanged")):
            with self.subTest(options=options, status=status):
                if status == "written":
                    request["receipt"]["event_id"] = "ev-" + session
                    request["chat_trace"] = "Sohbet izi özeti " + session
                    request_file.write_text(json.dumps(request), encoding="utf-8", newline="\n")
                done = start(script, [*args, *options], self.vault, env)
                self.assertEqual(done.returncode, 0, done.stderr)
                data = json.loads(done.stdout)
                self.assertEqual((data["status"], data["session"]), ("succeeded", session), data)
                self.assertEqual((data["steps"]["card"], data["steps"]["chat_trace"], data["steps"]["receipt"]),
                                 (status, status, "succeeded"))
        self.assertIn("Oturum kontrol noktası (succeeded):", self.human(data))

    def test_dry_run_leaves_entire_tree_unchanged(self):
        root = Path(self.test_dir)
        installed = self.vault / ".claude/scripts"
        shutil.copytree(ROOT / "template/.claude/scripts", installed, ignore=shutil.ignore_patterns("__pycache__"))
        cli = installed / "beyin_v3_cli.py"
        shutil.copyfile(ROOT / "scripts/beyin_v3.py", cli)
        entry = self.vault / "beyin.py"
        shutil.copyfile(ROOT / "scripts/beyin_entry.py", entry)
        scratch = root / "temp"
        scratch.mkdir()
        env = inherited_env(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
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
        # A real process where the state is missing: only that can show what a start leaves behind.
        for state, start in ((root / "missing", run_python), (empty_state, run_here), (self.state, run_here)):
            (self.vault / ".beyin-runtime.json").write_text(
                json.dumps({"state": str(state)}), encoding="utf-8", newline="\n")
            for script, args in ((entry, ["--json"]), (cli, ["--vault", str(self.vault), "--state", str(state)])):
                with self.subTest(state=state.name, script=script.name):
                    before = snapshot()
                    done = start(script, [*args, "checkpoint", "--dry-run"], self.vault, env, payload)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    steps = json.loads(done.stdout)["steps"]
                    self.assertTrue(all(steps[key] == "planned" for key in payload))
                    after = snapshot()
                    changed = {str(path) for path in before.keys() | after.keys()
                               if before.get(path) != after.get(path)}
                    self.assertEqual(changed, set())

    # Compaction after the write

    def _own_card_marks(self, req, session):
        _, owner, marker, end, _ = _prepare_card("", req["card"], session, datetime.fromisoformat(req["now"]))
        return owner, marker, end

    def _live_cards(self, text):
        lines = LINE.findall(text)
        return ["".join(lines[start:stop + 1]) for start, (stop, _, _) in _checkpoint_ranges(lines, 0).items()]

    def _archive_moves(self):
        """The moved texts, word for word, one per move record."""
        source = self.last.relative_to(self.vault).as_posix()
        return [moved for path in sorted((self.comp / "Arşiv").glob("Last-Session-*.md"))
                for moved in _records(path.read_text(encoding="utf-8"), source)[0].values()]

    def test_automatic_compaction(self):
        self.put("# Last-Session\n\n## 2026-11-02 10:00 · yeni\nGüncel kart.\n"
                 "\n## 2026-11-01 10:00 · eski\n" + "Eski kayıt.\n" * 320)
        before = self.text()
        request = {"card": {"label": "compaction test", "body": "Test kompaksiyon."}, "now": NOW}
        self.assertEqual(self.plan(request)["steps"]["compact"], "planned")
        self.assertEqual(self.text(), before)
        result = self.save(request, harness="claude", session="session-compaction")
        self.assertEqual((result["status"], result["steps"]["compact"]), ("succeeded", "compacted"))
        self.assertIn("Eski kayıt.", self.archive())

    def test_archived_cards_keep_equal_decisions_under_their_own_headings(self):
        body = "Özet.\n\n## Kararlar\n**Karar:** Yayın ertelendi.\n\n" + "Ayrıntı cümlesi burada duruyor. " * 40
        headings = []
        for day in range(20, 24):
            live = self.save_card(body, f"oturum-{day}", f"proje {day}", now=f"2026-12-{day}T10:00:00")
            headings.append(next(line for line in live.splitlines() if f"proje {day}" in line))
        ledger = (self.comp / "Kararlar.md").read_text(encoding="utf-8")
        archived = [heading for heading in headings if heading not in live]
        self.assertGreaterEqual(len(archived), 2)
        self.assertCountEqual([line for line in ledger.splitlines() if line.startswith("## ")], archived)
        self.assertEqual(ledger.count("**Karar:** Yayın ertelendi."), len(archived))

    def test_card_retry_recognizes_a_compacted_card(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
        old = {"card": {"body": "Eski kartın sonucu.\n" * 190}, "now": "2026-11-18T12:00:00"}
        self.save(old, session="older")
        self.save_card("Güncel kart.", "newer", now="2026-11-19T12:00:00")
        limits.unlink()
        retry = self.save(dict(old, now="2026-11-21T12:00:00"), session="older")
        self.assertEqual(retry["steps"], {"card": "unchanged", "compact": "compacted"})
        self.assertIn("Güncel kart.", self.text())
        self.assertNotIn("Eski kartın sonucu.", self.text())
        # A later dry run and replay find the archived card without a false alarm about the limit.
        later = dict(old, now="2026-11-21T13:00:00")
        for run in (self.plan, self.save):
            result = run(later, session="older")
            self.assertEqual((result["status"], result["steps"]["compact"]), ("succeeded", "skipped_within_limit"))
        self.assertEqual(result["steps"]["card"], "unchanged")

    def _archive_checkpoint_card(self):
        old = {
            "card": {"label": "previous", "body": "Synthetic previous card. " * 35},
            "receipt": {"event_id": "checkpoint-previous", "summary": "Synthetic result",
                        "refs": ["knowledge/test.md"]},
            "now": "2026-11-18T12:00:00",
        }
        first = self.save(old, "claude", "archive-owner")
        self.assertEqual((first["steps"]["card"], first["steps"]["receipt"]), ("written", "succeeded"))
        newer = {"card": {"body": "Synthetic filler. " * 128}, "now": "2026-11-18T12:46:00"}
        self.assertEqual(self.save(newer, "claude", "other-owner")["steps"]["compact"], "compacted")
        self.assertIn("Synthetic previous card.", self.archive())
        self.assertNotIn("Synthetic previous card.", self.text())
        return old, self.comp / "Arşiv/Last-Session-2026-11.md"

    def test_checkpoint_reports_its_different_archived_revision_without_card_text(self):
        old, archive = self._archive_checkpoint_card()
        retry = self.save(old, "claude", "archive-owner")
        self.assertEqual((retry["steps"]["card"], retry["steps"]["receipt"]), ("unchanged", "succeeded"))
        self.assertNotIn("previous_card_archived", retry)

        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T12:47:00"}
        self.assertNotIn("previous_card_archived", self.save(new, "claude", "unrelated-owner"))
        before_archive = archive.read_bytes()
        resumed = self.save(new, "claude", "archive-owner")
        self.assertEqual(resumed["steps"]["card"], "written")
        self.assertIs(resumed.get("previous_card_archived"), True)
        self.assertNotIn("Synthetic previous card.", json.dumps(resumed))
        self.assertNotIn(archive.name, json.dumps(resumed))
        self.assertEqual(archive.read_bytes(), before_archive)
        rendered = self.human(resumed)
        self.assertIn("Bu oturumun önceki devir kartı arşivde.", rendered)
        self.assertNotIn("Synthetic previous card.", rendered)
        repeated = self.save(new, "claude", "archive-owner")
        self.assertEqual(repeated["steps"]["card"], "unchanged")
        self.assertNotIn("previous_card_archived", repeated)

    def test_checkpoint_archive_notice_requires_verified_move_and_shareable_live_note(self):
        old, archive = self._archive_checkpoint_card()
        live, saved = self.text(), archive.read_text(encoding="utf-8")
        source = self.last.relative_to(self.vault).as_posix()
        card, *_ = _prepare_card("", old["card"], "archive-owner", datetime.fromisoformat(old["now"]))
        bom_card = _record("move", source, "example", "\ufeff" + card, "\n")
        bom_fence = _record("move", source, "example", "\ufeff~~~md\n" + card + "~~~\n", "\n")
        fenced = _record("move", source, "example", "```md\n" + card + "```\n", "\n")
        corrupt = saved.replace("Synthetic previous card.", "Synthetic altered card.")
        new = {"card": {"body": "Synthetic returned card."}, "now": "2026-11-18T12:47:00"}
        for label, prefix, content, notice in (
            ("a BOM before the card", "", bom_card, True),
            ("a BOM before the fence", "", bom_fence, None),
            ("private", "---\nvisibility: private\n---\n", saved, None),
            ("remote disallowed", "---\nremote_allowed: false\n---\n", saved, None),
            ("remote disallowed, other case", "---\nRemote_allowed: false\n---\n", saved, None),
            ("corrupt move", "", corrupt, None),
            ("fenced example", "", fenced, None),
        ):
            with self.subTest(label=label):
                self.put(prefix + live)
                archive.write_text(content, encoding="utf-8", newline="\n")
                result = self.save(new, "claude", "archive-owner")
                self.assertEqual(result["steps"]["card"], "written")
                self.assertIs(result.get("previous_card_archived"), notice)
                if label.startswith("a BOM"):
                    self.assertEqual(archive.read_text(encoding="utf-8"), content)

    def test_disabled_compaction_limit_uses_characters_and_stays_off(self):
        (self.state / "companion-limits.json").write_text(json.dumps({"Last-Session.md": 0, "Threads.md": 1000}),
                                                          encoding="utf-8", newline="\n")
        self.put("a" * 5000)
        self.threads.write_text("Ş" * 900, encoding="utf-8")
        self.assertEqual(self.save({})["steps"]["compact"], "skipped_within_limit")
        self.assertFalse((self.comp / ".beyin-compact.lock").exists())

    def test_invalid_limits_report_partial_without_archiving(self):
        (self.state / "companion-limits.json").write_text('{"Last-Session.md": "yanlış"}', encoding="utf-8")
        result = self.save({"card": {"body": "İş tamamlandı"}})
        self.assertEqual((result["status"], result["steps"]),
                         ("partial", {"card": "written", "compact": "needs_attention"}))
        self.assertFalse((self.comp / "Arşiv").exists())
        with self.assertRaises(ValueError):
            companion_compact(self.vault, self.state, dry_run=False, overrides={"Last-Session.md": "x"})

    def test_bom_does_not_hide_the_just_written_card_from_compaction(self):
        # The newer timestamp protects the sibling. Ownership must also protect our card.
        sibling = "## 2026-11-25 12:00 · future · ffffffff\r\nFUTURE " + "x" * 1300 + "\r\n"
        original = "\ufeff" + sibling
        self.put(original)
        request = {"card": {"label": "fresh", "body": "FRESH " + "x" * 2000}, "now": "2026-11-21T10:05:00"}
        self.assertEqual(self.plan(request, session="fresh")["steps"]["compact"], "needs_rewrite")
        self.assertEqual(self.text(), original)
        for action in ("written", "unchanged"):
            result = self.save(request, session="fresh")
            self.assertEqual(result["steps"], {"card": action, "compact": "needs_rewrite"})
            live = self.text()
            self.assertTrue(live.startswith("\ufeff## 2026-11-21"))
            self.assertIn("FRESH", live)
            self.assertTrue(live.endswith(sibling))

    def test_bom_stays_live_when_the_first_card_moves(self):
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

    def checkpoint_over_limit(self, live, request, status, compact, session="s"):
        """Dry run, then save: both name the same outcome and only the save writes."""
        self.put(live)
        preview = self.plan(request, session=session)
        self.assertEqual((preview["status"], preview["steps"]["compact"]),
                         (status, "planned" if compact == "compacted" else compact))
        self.assertEqual(self.text(), live)
        self.assertFalse((self.comp / "Arşiv").exists())
        result = self.save(request, session=session)
        self.assertEqual((result["status"], result["steps"]), (status, {"card": "written", "compact": compact}))
        return self.text()

    def test_compaction_when_new_card_pushes_over_limit(self):
        older_a = "## 2026-11-01 10:00 · eski a · aaaaaaaa\nESKI_KART_A " + "detay satırı. " * 78 + "\n"
        older_b = "## 2026-11-02 10:00 · eski b · bbbbbbbb\nESKI_KART_B " + "not satırı. " * 90 + "\n"
        initial = "# Last-Session\n\n" + older_b + "\n" + older_a
        self.assertGreater(len(initial), 2200)
        self.assertLess(len(initial), 2500)
        request = {"card": {"label": "güncel", "body": "YENI_KART " + "güncel çalışma özeti. " * 68}, "now": NOW}
        self.assertGreater(len(request["card"]["body"]), 1400)
        live = self.checkpoint_over_limit(initial, request, "succeeded", "compacted")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("YENI_KART", live)
        self.assertNotIn("ESKI_KART_A", live)
        self.assertIn("ESKI_KART_A", self.archive())
        self.assertIndexed(self.last)
        retry = self.save(request, session="s")
        self.assertEqual((retry["status"], retry["steps"]),
                         ("succeeded", {"card": "unchanged", "compact": "skipped_within_limit"}))
        self.assertEqual(self.text(), live)

    def test_an_old_card_over_the_limit_moves_after_a_new_card(self):
        initial = ("# Last-Session\n\n## 2026-11-01 10:00 · eski büyük · 11111111\n"
                   "ESKI_BUYUK_KART " + "eski ayrıntı satırı. " * 165 + "\n")
        self.assertGreater(len(initial), 3000)
        request = {"card": {"label": "yeni kısa", "body": "YENI_KISA_KART özeti."}, "now": NOW}
        live = self.checkpoint_over_limit(initial, request, "succeeded", "compacted")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("YENI_KISA_KART", live)
        self.assertNotIn("ESKI_BUYUK_KART", live)
        self.assertIn("ESKI_BUYUK_KART", self.archive())
        self.assertNotIn("needs_rewrite", self.archive())

    def test_a_card_over_the_limit_asks_for_a_rewrite_and_has_a_copy(self):
        old = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + "eski not. " * 100 + "\n"
        request = {"card": {"label": "dev kart", "body": "DEV_KART " + "çok uzun kart içeriği. " * 145}, "now": NOW}
        for initial in ("# Last-Session\n", "# Last-Session\n\n" + old):
            with self.subTest(initial=initial[:40]):
                shutil.rmtree(self.comp / "Arşiv", ignore_errors=True)
                live = self.checkpoint_over_limit(initial, request, "partial", "needs_rewrite")
                self.assertIn("DEV_KART", live)
                self.assertIn("DEV_KART", self.archive())
                self.assertNotIn("ESKI_KART", live)
        self.assertIn("ESKI_KART", self.archive())

    def test_nothing_moves_while_the_file_stays_under_the_limit(self):
        request = {
            "card": {"label": "kısa", "body": "Kısa oturum özeti."},
            "threads": [{"heading": "Aktif İşler", "next_step": "kısa adım"}],
            "now": NOW,
        }
        for run, step in ((self.plan, "planned"), (self.save, "written")):
            result = run(request, session="s")
            self.assertEqual((result["status"], result["steps"]),
                             ("succeeded", {"card": step, "threads": step, "compact": "skipped_within_limit"}))
        self.assertFalse((self.comp / "Arşiv").exists())

    def test_compaction_defers_when_parallel_sessions_protect_all_cards(self):
        def report(dry_run=True):
            result = companion_compact(self.vault, self.state, dry_run=dry_run, now=now)
            return result["status"], result["files"].get("Last-Session.md")

        now = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc)
        touch(self.state, "claude", "peer", now=now.timestamp(), vault=self.vault)
        peer_card = (f"# Last-Session\n\n## 2026-11-21 09:50 · paralel · {receipt_session('peer')[:8]}\n"
                     "PARALEL_KART " + "aktif oturum ayrıntısı. " * 85 + "\n")
        self.assertLess(len(peer_card), 3000)
        request = {"card": {"label": "ikinci oturum", "body": "BENIM_KARTIM " + "yeni oturum ayrıntısı. " * 60},
                   "now": now.isoformat()}
        live = self.checkpoint_over_limit(peer_card, request, "succeeded", "deferred_active_sessions", "second")
        self.assertIn("PARALEL_KART", live)
        self.assertIn("BENIM_KARTIM", live)
        self.assertFalse((self.comp / "Arşiv/Last-Session-2026-11.md").exists())

        self.assertEqual(report()[0], "dry_run")  # only the peer is active
        touch(self.state, "claude", "second", now=now.timestamp(), vault=self.vault)
        _, entry = report()
        self.assertEqual((entry["status"], entry["protected_cards"]), ("deferred_active_sessions", 2))
        self.assertIn("kartlar çalışan oturumlara ait", entry["reason"])

        # With a third active session and a history section that only points to the archive, all three stay.
        touch(self.state, "claude", "third", now=now.timestamp(), vault=self.vault)
        self.put(live.rstrip() + "\n\n## Önceki oturumlar\n\n"
                 "Arşivlenen metin: `Companion/Arşiv/Last-Session-2026-11.md`\n")
        result = self.save({"card": {"label": "ucuncu", "body": "UCUNCU_KART " + "ek oturum ayrıntısı. " * 30},
                            "now": now.isoformat()}, session="third")
        self.assertEqual((result["status"], result["steps"]["compact"]), ("succeeded", "deferred_active_sessions"))
        status, entry = report(dry_run=False)
        self.assertEqual((status, entry["protected_cards"]), ("deferred_active_sessions", 3))

        # One old card can move. The rest are still active, not a rewrite request.
        active = self.text()
        self.put(active.replace("## Önceki oturumlar", "## 2026-10-01 · old\nOLD_CARD\n\n## Önceki oturumlar"))
        for dry_run in (True, False):
            _, entry = report(dry_run)
            self.assertEqual((entry["status"], entry["protected_cards"], entry["within_limit_after"]),
                             ("planned" if dry_run else "compacted", 3, False))
            self.assertNotIn("backup", entry)
        self.assertNotIn("OLD_CARD", self.text())
        self.assertIn("OLD_CARD", self.archive())
        self.assertNotIn("BENIM_KARTIM", self.archive())

        # Non-card notes alone can fill the entire budget.
        self.put("# Last-Session\n" + "X" * 3100 + "\n" + active)
        self.assertEqual(report()[1]["status"], "needs_rewrite")

    def test_active_cards_after_bom_defer_without_a_backup(self):
        now = datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc)
        parts = []
        for session in ("first", "second"):
            touch(self.state, "claude", session, now=now.timestamp(), vault=self.vault)
            parts.append(f"## 2026-11-21 09:50 · active · {receipt_session(session)[:8]}\n"
                         "### 2026-11-20 09:00 · quoted heading\n" + "detail " * 250)
        original = "\ufeff" + "\n\n".join(parts) + "\n"
        self.put(original)
        for dry_run in (True, False):
            result = companion_compact(self.vault, self.state, dry_run=dry_run, now=now)
            entry = result["files"]["Last-Session.md"]
            self.assertEqual((entry["status"], entry["protected_cards"]), ("deferred_active_sessions", 2))
            self.assertNotIn("backup", entry)
            self.assertEqual(self.text(), original)
            self.assertFalse((self.comp / "Arşiv").exists())

    def test_compaction_never_archives_the_card_just_written_with_an_older_time(self):
        future = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + "ileri saat notu. " * 75 + "\n"
        old = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + "eski kayıt. " * 120 + "\n"
        initial = "# Last-Session\n\n" + future + "\n" + old
        self.assertLess(len(initial), 3000)
        request = {"card": {"label": "taze kart", "body": "TAZE_KART " + "yeni içerik. " * 70}, "now": NOW}
        live = self.checkpoint_over_limit(initial, request, "succeeded", "compacted")
        self.assertLessEqual(len(live), 3000)
        self.assertIn("TAZE_KART", live)
        self.assertIn("ILERI_KART", live)
        self.assertNotIn("ESKI_KART", live)

        # Only the ahead-clock card and the new one are left: both stay, also on a retry of the same request.
        shutil.rmtree(self.comp / "Arşiv")
        request = {"card": {"label": "taze", "body": "KORUNAN_KART " + "yeni detay. " * 165}, "now": NOW}
        _, marker, end = self._own_card_marks(request, "own")
        live = self.checkpoint_over_limit("# Last-Session\n\n" + future, request, "partial", "needs_rewrite", "own")
        self.assertEqual(self.plan(request, session="own")["steps"]["compact"], "needs_rewrite")
        self.assertEqual(self.save(request, session="own")["steps"], {"card": "unchanged", "compact": "needs_rewrite"})
        for text in ("KORUNAN_KART", "ILERI_KART", marker, end):
            self.assertIn(text, live)
            self.assertIn(text, self.text())
        self.assertFalse(any(marker in moved for moved in self._archive_moves()))

    def test_retry_after_interrupted_compaction_reuses_the_committed_move(self):
        future = "## 2026-11-25 12:00 · ileride · ffffffff\nILERI_KART " + "ileri saat notu. " * 60 + "\n"
        old = "## 2026-11-01 10:00 · eski · 11111111\nESKI_KART " + "eski kayıt. " * 40 + "\n"
        self.put("# Last-Session\n\n" + future + "\n" + old)
        request = {"card": {"label": "taze", "body": "TAZE_KART " + "yeni detay. " * 170}, "now": "2026-11-21T10:05:00"}
        _, marker, end = self._own_card_marks(request, "interrupted")
        real_write = beyin_v3_compact._write

        def crash_before_live_replace(path, text):
            if Path(path).name == "Last-Session.md":
                raise OSError("simulated interruption after the archive append")
            return real_write(path, text)

        with patch.object(beyin_v3_compact, "_write", crash_before_live_replace):
            first = self.save(request, session="interrupted")
        self.assertEqual((first["steps"]["card"], first["steps"]["compact"]["status"]), ("written", "error"))
        self.assertEqual(len(self._archive_moves()), 1)

        self.assertEqual(self.save(request, session="interrupted")["steps"]["card"], "unchanged")
        moved, = self._archive_moves()  # the retry reuses the interrupted run's archive move
        self.assertIn("ESKI_KART", moved)
        self.assertNotIn(marker, moved)
        live = self.text()
        self.assertIn(marker, live)
        self.assertIn(end, live)
        self.assertNotIn("ESKI_KART", live)

    def test_own_card_never_leaves_live_file_and_nothing_is_lost_grid(self):
        # After a checkpoint and its retry, the request's own card is whole in the live file, never in
        # an archive move, and every other line of the file before the call is live or in a move.
        futures = ([], [("2026-11-25 12:00", 300)], [("2026-11-26 09:00", 1400), ("2026-11-25 12:00", 300)])
        olds = ([], [("2026-11-02 10:00", 600)], [("2026-11-03 10:00", 600), ("2026-11-02 10:00", 1200)])

        def card_text(stamp, size, tag):
            return f"## {stamp} · {tag} · {tag[:8]:0<8}\n{tag.upper()}_GOVDE " + ("x" * size) + "\n\n"

        for index, (future, old, history, prior, size) in enumerate(
                product(futures, olds, (False, True), (False, True), (80, 1200, 3300))):
            with self.subTest(future=len(future), old=len(old), history=history, prior=prior, size=size):
                shutil.rmtree(self.comp / "Arşiv", ignore_errors=True)
                session = f"grid-{index}"
                parts = ["# Last-Session\n\n"]
                parts += [card_text(stamp, n, f"ileri{i}") for i, (stamp, n) in enumerate(future)]
                parts += [card_text(stamp, n, f"eski{i}") for i, (stamp, n) in enumerate(old)]
                if history:
                    parts.append("## Önceki oturumlar\n- 2026-10-01 GECMIS_SATIRI " + ("y" * 200) + "\n")
                self.put("".join(parts))
                if prior:
                    limits = self.state / "companion-limits.json"
                    limits.write_text('{"Last-Session.md": 0}', encoding="utf-8")
                    self.save_card("ONCEKI_SURUM " + ("z" * 400), session, "önceki", now="2026-11-20T09:00:00")
                    limits.unlink()
                before = self.text()
                request = {"card": {"label": "taze", "body": "TAZE_GOVDE " + ("t" * size)}, "now": NOW}
                owner, marker, end = self._own_card_marks(request, session)
                for attempt in ("call", "retry"):
                    result = self.save(request, session=session)
                    self.assertIn(result["steps"]["compact"], ("compacted", "needs_rewrite", "skipped_within_limit"),
                                  (attempt, result))
                    live = self.text()
                    for part in (marker, end, "TAZE_GOVDE " + ("t" * size)):
                        self.assertIn(part, live, attempt)
                    moved = self._archive_moves()
                    self.assertFalse(any(marker in payload for payload in moved), attempt)
                    kept = set(live.splitlines()) | {line for payload in moved for line in payload.splitlines()}
                    lost = [line for line in before.splitlines()
                            if line.strip() and "ONCEKI_SURUM" not in line and owner not in line
                            and line not in kept]
                    self.assertEqual(lost, [], attempt)


if __name__ == "__main__":
    unittest.main()
