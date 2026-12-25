"""Only fictional project folders and transcripts are used."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import weekly as w
else:
    import weekly as w


NOW = datetime(2026, 10, 9, 15, tzinfo=timezone.utc)
NOTE = "1" * 64


class Weekly(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.proj = self.root / "-Kule"
        self.proj.mkdir()
        self.state = self.root / "private"
        self.path = self.proj / "source-session.jsonl"
        # Even when installed in a vault, tests should never consult real user state.
        fake = patch.object(w.ozet, "motor", return_value=None)
        fake.start()
        self.addCleanup(fake.stop)

    def add(self, text="Kurgusal kule için çizim", role="user", path=None, age=1, **flags):
        row = dict(type=role, timestamp=(NOW - timedelta(days=age)).isoformat(),
                   message=dict(content=text), **flags)
        with (path or self.path).open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def view(self, **kwargs):
        return w.preview(self.proj, self.state, enabled=True, now=NOW, **kwargs)

    def done(self, view, decisions=None, **kwargs):
        return w.close(self.proj, self.state, view["batch"], decisions or [], confirmed=True,
                       enabled=True, now=NOW, **kwargs)

    def decision(self, choice, ids, **kwargs):
        return {**dict(topic="İlk çizim", decision=choice, reason="Kule tasarımı değişti",
                       source_ids=ids), **kwargs}

    def test_default_off_before_any_io(self):
        with self.assertRaises(PermissionError):
            w.preview(self.root / "missing", self.state)
        with self.assertRaises(PermissionError):
            w.history(self.proj, self.state)
        with self.assertRaises(PermissionError):
            w.close(self.proj, self.state, "", [], enabled=True)
        with self.assertRaises(ValueError):
            w.preview(self.proj, self.proj / "unsafe", enabled=True)
        self.assertFalse(self.state.exists())

    def test_only_direct_selected_project_and_humans(self):
        self.add("eski", age=8)
        self.add("posttooluse hook")
        self.add("yalnız özet", isCompactSummary=True)
        self.add("başka ajan", isSidechain=True)
        self.add("yönerge", isMeta=True)
        self.add("gelecek", age=-1)
        self.add("tek başına", "assistant", self.proj / "assistant.jsonl")
        self.add("dış kayıt", path=self.root / "outside.jsonl")
        nested = self.proj / "subagents"
        nested.mkdir()
        self.add("alt kayıt", path=nested / "sub.jsonl")
        self.add([{"type": "text", "text": "Kule"}, {"type": "tool_result", "text": "araç"}])
        self.add("bitti<system-reminder>kanca</system-reminder>", "assistant")
        view = self.view()
        self.assertEqual([m["text"] for m in view["messages"]], ["Kule", "bitti"])
        self.assertEqual(view["sessions"], 1)
        self.assertNotIn(self.path.stem, json.dumps(view))
        self.assertTrue(view["local_only"])
        self.assertFalse(self.state.exists())

    def test_redaction_before_truncation_no_persistent_chat(self):
        for text in ("[nosave] gizli", "Barış <fake@example.invalid>", "sk-" + "w" * 31,
                     "Belge 123456789", "A" * 601 + " Authorization: bearer abc",
                     "C:\\Data\\sample\\data", "https://example.invalid"):
            self.add(text)
        self.add()
        view = self.view()
        self.assertEqual(view["skipped_private"], 7)
        self.done(view)
        raw = next(self.state.rglob("*.json")).read_text(encoding="utf-8")
        for unsafe in ("example", "source-session", "Kurgusal", "123456789", "abc", "-Kule"):
            self.assertNotIn(unsafe if unsafe != "abc" else "bearer abc", raw)

    def test_stale_closure_and_late_equal_timestamp(self):
        self.add()
        first = self.view()
        self.add("eş zamanlı")
        with self.assertRaises(ValueError):
            self.done(first)
        self.assertEqual(w.history(self.proj, self.state, enabled=True), [])
        second = self.view()
        self.assertEqual(len(second["messages"]), 2)
        self.done(second)
        self.assertEqual(self.view()["messages"], [])
        with self.assertRaises(ValueError):
            self.done(second)
        self.add("aynı saat")
        self.add("geç ulaştı", age=2)
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["geç ulaştı", "aynı saat"])

    def test_bad_row_does_not_advance(self):
        self.add()
        self.done(self.view())
        self.add("yeni")
        with self.path.open("a") as out:
            out.write('{"type":')
        with self.assertRaises(ValueError):
            self.view()
        self.assertEqual(len(w.history(self.proj, self.state, enabled=True)), 1)

    def test_damaged_file_older_than_the_first_bound_does_not_block(self):
        old = self.proj / "old-session.jsonl"
        old.write_text('{"type":', encoding="utf-8")
        stamp = (NOW - timedelta(days=90)).timestamp()
        os.utime(old, (stamp, stamp))
        self.add()
        self.done(self.view())
        self.add("yeni")
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["yeni"])
        os.utime(old)  # touched inside the reviewed range: it may hold a lost message again
        with self.assertRaises(ValueError):
            self.view()

    def test_an_old_session_resumed_during_the_scan_is_not_passed_over(self):
        self.add("eski", age=60)
        stamp = (NOW - timedelta(days=60)).timestamp()
        os.utime(self.path, (stamp, stamp))
        read = w.ozet.sohbet_kaydi

        def resumed(row, previous):
            if self.path.stat().st_mtime == stamp:
                self.add("yeni")
                os.utime(self.path, (NOW.timestamp(), NOW.timestamp()))
            return read(row, previous)
        with patch.object(w.ozet, "sohbet_kaydi", resumed), self.assertRaisesRegex(ValueError, "güncelleniyor"):
            self.view()
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["yeni"])

    def test_bad_evidence_and_rule_need_two_user_sessions(self):
        self.add()
        self.add("Peki", role="assistant")
        self.add("Tekrar yapalım")
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        for d in (self.decision("accept", ids, kind="rule"), self.decision("accept", ids[1:2]),
                  self.decision("reject", [NOTE]), self.decision("reject", ids, reason=""),
                  self.decision("reject", ids, reason="Parola: örnek")):
            with self.assertRaises(ValueError):
                self.done(view, [d])
        self.add("Tekrar", path=self.proj / "second.jsonl")
        view = self.view()
        self.done(view, [self.decision("accept", [m["id"] for m in view["messages"]], kind="rule")])

    def test_reasons_and_accepted_or_rejected_topics_not_repeated(self):
        self.add()
        view = self.view()
        ids = [view["messages"][0]["id"]]
        d = self.decision("reject", ids)
        with self.assertRaises(ValueError):
            self.done(view, [d, d])
        self.done(view, [d, self.decision("accept", ids, topic="Yedek çizim")])
        self.add("sıradaki")
        next_view = self.view()
        self.assertEqual(next_view["rejected"][0]["reason"], d["reason"])
        candidates = [dict(topic=x) for x in ("İLK-ÇİZİM!", "Yedek çizim", "Başka tasarım")]
        self.assertEqual(w.filter_rejected(next_view, candidates), candidates[2:])
        with self.assertRaises(ValueError):
            self.done(next_view, [self.decision("accept", [next_view["messages"][0]["id"]])])

    def test_pending_to_accept_without_new_messages(self):
        self.add()
        first = self.view()
        ids = [first["messages"][0]["id"]]
        self.done(first, [self.decision("defer", ids)])
        second = self.view()
        self.assertEqual(second["messages"], [])
        self.assertEqual(second["pending"][0]["source_ids"], ids)
        with self.assertRaises(ValueError):
            self.done(second, [self.decision("defer", ids)])
        saved = self.done(second, [self.decision("accept", ids)])
        self.assertEqual(saved["decisions"][0]["source_ids"], ids)
        self.assertFalse(self.view()["pending"])
        self.assertEqual(len(w.history(self.proj, self.state, enabled=True)), 2)

    def test_pending_recheck_does_not_drop_old_reference(self):
        self.add()
        first = self.view()
        ids = [first["messages"][0]["id"]]
        self.done(first, [self.decision("defer", ids)])
        self.path.write_text("", encoding="utf-8")
        self.add("farklı ileti")
        second = self.view()
        with self.assertRaises(ValueError):
            self.done(second, [self.decision("accept", [second["messages"][0]["id"]])])

    def test_note_only_open_needs_revalidated_note(self):
        view = self.view()
        d = self.decision("defer", [NOTE], kind="open")
        with self.assertRaises(ValueError):
            self.done(view, [d])
        self.done(view, [d], note_ids=[NOTE])
        view = self.view()
        self.assertIsNone(view["through"])
        with self.assertRaises(ValueError):
            self.done(view, [dict(d, decision="accept")])
        self.done(view, [dict(d, decision="accept")], note_ids=[NOTE])
        self.assertFalse(self.view()["pending"])

    def test_pending_preserved_during_next_week(self):
        self.add()
        view = self.view()
        d = self.decision("defer", [view["messages"][0]["id"]])
        self.done(view, [d])
        self.add("Kule planına devam")
        self.assertEqual(self.done(self.view(), [d])["decisions"], [])
        self.assertEqual(len(self.view()["pending"]), 1)

    def test_note_merge_and_link_need_distinct_support(self):
        view = self.view()
        for kind in ("merge", "link", "skill", "stale", "rule"):
            with self.assertRaises(ValueError):
                self.done(view, [self.decision("accept", [NOTE, NOTE], kind=kind)], note_ids=[NOTE])
        both = [NOTE, "2" * 64]
        self.done(view, [self.decision("accept", both, kind="merge")], note_ids=both)

    def test_repeated_request_in_one_session_closes_as_a_skill(self):
        for age in (5, 3):
            self.add("nedir durum", age=age)
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        with self.assertRaises(ValueError):
            self.done(view, [self.decision("accept", ids, kind="skill")])
        self.add("nedir durum", age=1)
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        with self.assertRaises(ValueError):
            self.done(view, [self.decision("accept", ids, kind="link")])
        self.assertEqual(len(self.done(view, [self.decision("accept", ids, kind="skill")])["decisions"]), 1)

    def test_large_needs_explicit_consent(self):
        self.add("Kule " * 60001)
        with self.assertRaises(PermissionError):
            self.view()
        self.done(self.view(allow_large=True), allow_large=True)

    def test_separate_projects_and_corrupt_state(self):
        self.add()
        self.done(self.view())
        other = self.root / "other" / self.proj.name
        other.mkdir(parents=True)
        self.add(path=other / self.path.name)
        self.assertEqual(len(w.preview(other, self.state, enabled=True, now=NOW)["messages"]), 1)
        statefile = next(self.state.rglob("*.json"))
        statefile.write_text(statefile.read_text(encoding="utf-8").replace('"weeks"', '"bad"'), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.view()

    def test_linked_file_is_not_read(self):
        self.add(path=self.root / "external.jsonl")
        os.link(self.root / "external.jsonl", self.path)
        view = self.view()
        self.assertEqual(view["messages"], [])
        self.assertEqual(view["skipped_links"], 1)

    def test_write_failure_no_history_advance(self):
        self.add()
        view = self.view()
        with patch.object(w.ozet, "iz_yaz", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.done(view)
        self.assertEqual(self.view(), view)


if __name__ == "__main__":
    unittest.main()
